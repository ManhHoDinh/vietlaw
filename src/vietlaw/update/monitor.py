"""Source monitoring (FR-1, FR-17 steps 1-4): look at a source's listings and propose what is new.

Deterministic and polite: only the listing pages configured for the source are read, through the source's
allowlisted fetcher, and at most a configured number of new documents is fetched per check.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import MonitoringStatus, ObservationStatus
from vietlaw.logs import get_logger
from vietlaw.sources import congbao
from vietlaw.sources.adapters import SourceAdapter
from vietlaw.sources.fetch import fetch_congbao
from vietlaw.update.service import UpdateService
from vietlaw.update.workflow import SourceEvent, UpdateWorkflow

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


@dataclass(slots=True)
class SourceRunReport:
    source_id: str
    trigger: str
    listed: int = 0
    already_known: int = 0
    submitted: list[str] = field(default_factory=list[str])  # update job ids created by this pass
    removed_from_source: list[str] = field(default_factory=list[str])  # identifiers no longer listed
    left_for_next_check: int = 0
    outcomes: dict[str, str] = field(default_factory=dict[str, str])  # job id -> status after running
    errors: list[str] = field(default_factory=list[str])


def _save(session: Session, workflow: UpdateWorkflow) -> None:
    if workflow.commit_checkpoints:
        session.commit()
    else:
        session.flush()


def _last_observations(session: Session, source_id: str) -> dict[str, ObservationStatus | None]:
    """Latest observation status per source identifier (append-only table: the newest row wins)."""
    rows = session.execute(
        sa.select(m.SourceObservation.source_identifier, m.SourceObservation.status)
        .where(m.SourceObservation.source_id == source_id, m.SourceObservation.source_identifier.is_not(None))
        .order_by(m.SourceObservation.observed_at, m.SourceObservation.id)
    ).all()
    latest: dict[str, ObservationStatus | None] = {}
    for identifier, status in rows:
        latest[str(identifier)] = status
    return latest


def run_source(
    session: Session,
    adapter: SourceAdapter,
    workflow: UpdateWorkflow,
    *,
    actor: str,
    limit: int,
    trigger: str = "manual",
    run: bool = True,
) -> SourceRunReport:
    """One controlled pass over an adapter-backed source (M6 manual trigger; the scheduler calls the same thing).

    Discover -> submit one idempotent event per record (an unchanged record maps to its existing job and is
    counted as already known) -> optionally run the new jobs up to the approval gate. For complete listings,
    records that disappeared are recorded as REMOVED_FROM_SOURCE observations; nothing about the law changes.
    """
    source = session.get(m.LegalSource, adapter.source_id)
    if source is None:
        raise MonitorError(f"unknown source {adapter.source_id!r}")
    if not source.enabled or source.monitoring_status is MonitoringStatus.PAUSED:
        raise MonitorError(f"source {source.id!r} is disabled or paused")
    report = SourceRunReport(source.id, trigger)
    workflow.adapters.setdefault(source.id, adapter)  # the fetch stage downloads through the same adapter
    source.last_checked_at = dt.datetime.now(dt.UTC)
    try:
        items = adapter.discover()
    except Exception as exc:  # unreachable or changed pages: record it, do not crash the worker
        source.consecutive_failures += 1
        error = f"{type(exc).__name__}: {exc}"[:1000]
        source.last_error = error
        if source.consecutive_failures >= FAILURES_BEFORE_FAILING:
            source.monitoring_status = MonitoringStatus.FAILING
        report.errors.append(error)
        _save(session, workflow)
        return report
    report.listed = len(items)
    events = [SourceEvent.from_item(item, trigger=trigger) for item in items]
    keys = [event.idempotency_key() for event in events]
    known = set(session.scalars(sa.select(m.UpdateJob.idempotency_key).where(m.UpdateJob.idempotency_key.in_(keys))))
    new = [event for event, key in zip(events, keys, strict=True) if key not in known]
    report.already_known = len(events) - len(new)
    report.left_for_next_check = max(0, len(new) - limit)

    if adapter.complete_listing:
        listed = {item.identifier for item in items}
        for identifier, status in sorted(_last_observations(session, source.id).items()):
            if identifier not in listed and status is not ObservationStatus.REMOVED_FROM_SOURCE:
                session.add(
                    m.SourceObservation(
                        source_id=source.id, url=identifier, source_identifier=identifier,
                        status=ObservationStatus.REMOVED_FROM_SOURCE,
                        listing_payload={"note": "no longer listed by the source; not evidence of a repeal",
                                         "trigger": trigger},
                    )
                )  # fmt: skip
                report.removed_from_source.append(identifier)

    for event in new[:limit]:
        try:
            result = workflow.submit(event, actor=actor)
            report.submitted.append(str(result.job.id))
        except Exception as exc:  # one bad record must not stop the pass
            log.warning("monitor_submit_failed", identifier=event.identifier, error=str(exc)[:300])
            report.errors.append(f"{event.identifier}: {type(exc).__name__}: {exc}"[:500])
    source.consecutive_failures = 0
    source.last_error = None
    source.last_success_at = dt.datetime.now(dt.UTC)
    source.monitoring_status = MonitoringStatus.ACTIVE
    _save(session, workflow)
    if run:
        for job_id in report.submitted:
            try:
                job = workflow.run(uuid.UUID(job_id), actor=actor)
                report.outcomes[job_id] = job.status.value
            except Exception as exc:  # recorded on the job by the workflow; keep the pass going
                report.errors.append(f"{job_id}: {type(exc).__name__}: {exc}"[:500])
    return report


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
