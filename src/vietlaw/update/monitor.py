"""Source monitoring (FR-1, FR-17 steps 1-4): look at a source's listings and propose what is new.

Deterministic and polite: only the listing pages configured for the source are read, through the source's
allowlisted fetcher, and at most a configured number of new documents is fetched per check.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import MonitoringStatus
from vietlaw.logs import get_logger
from vietlaw.sources import congbao
from vietlaw.sources.fetch import fetch_congbao
from vietlaw.update.service import UpdateService

log = get_logger(__name__)

FAILURES_BEFORE_FAILING = 3


class MonitorError(ValueError):
    """The source cannot be checked (unknown, disabled, or no monitoring strategy)."""


@dataclass(slots=True)
class CheckReport:
    source_id: str
    listed: int = 0
    already_known: int = 0
    proposed: list[str] = field(default_factory=list[str])  # update job ids
    left_for_next_check: int = 0
    errors: list[str] = field(default_factory=list[str])


def _known_urls(session: Session, source_id: str) -> set[str]:
    stored = session.scalars(
        sa.select(m.LegalDocument.source_url).where(
            m.LegalDocument.source_id == source_id, m.LegalDocument.source_url.is_not(None)
        )
    ).all()
    seen = session.scalars(
        sa.select(m.UpdateJob.discovered_url).where(
            m.UpdateJob.source_id == source_id, m.UpdateJob.discovered_url.is_not(None)
        )
    ).all()
    return {url for url in [*stored, *seen] if url}


def check_source(
    session: Session,
    source_id: str,
    client: congbao.CongBaoClient,
    service: UpdateService,
    *,
    actor: str,
    limit: int,
) -> CheckReport:
    """One monitoring pass. Each new document becomes an update job; failures are recorded on the source."""
    source = session.get(m.LegalSource, source_id)
    if source is None:
        raise MonitorError(f"unknown source {source_id!r}")
    if not source.enabled or source.monitoring_status is MonitoringStatus.PAUSED:
        raise MonitorError(f"source {source_id!r} is disabled or paused")
    strategy = source.monitoring_strategy or {}
    if strategy.get("kind") != "listing" or source_id != congbao.SOURCE_ID:
        raise MonitorError(f"source {source_id!r} has no supported monitoring strategy")

    report = CheckReport(source_id)
    source.last_checked_at = dt.datetime.now(dt.UTC)
    try:
        urls: dict[str, None] = {}
        for listing in strategy.get("listings", []):
            for url in client.latest(str(listing)):
                urls.setdefault(url, None)
    except Exception as exc:  # the source is unreachable or changed its pages: record it, do not crash the worker
        source.consecutive_failures += 1
        error = f"{type(exc).__name__}: {exc}"[:1000]
        source.last_error = error
        if source.consecutive_failures >= FAILURES_BEFORE_FAILING:
            source.monitoring_status = MonitoringStatus.FAILING
        report.errors.append(error)
        session.flush()
        return report

    known = _known_urls(session, source_id)
    report.listed = len(urls)
    new = [url for url in urls if url not in known]
    report.already_known = len(urls) - len(new)
    report.left_for_next_check = max(0, len(new) - limit)
    for url in new[:limit]:
        try:
            job = service.propose(fetch_congbao(url, client), actor=actor, discovered_url=url)
            report.proposed.append(str(job.id))
        except Exception as exc:  # one bad document must not stop the pass
            log.warning("monitor_document_failed", url=url, error=str(exc)[:300])
            report.errors.append(f"{url}: {type(exc).__name__}: {exc}"[:500])
    source.consecutive_failures = 0
    source.last_error = None
    source.last_success_at = dt.datetime.now(dt.UTC)
    source.monitoring_status = MonitoringStatus.ACTIVE
    session.flush()
    return report
