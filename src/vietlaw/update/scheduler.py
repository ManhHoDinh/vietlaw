"""Scheduled source monitoring (master prompt §13 step 1).

A long-running worker wakes up every `tick`, asks which sources are due, and runs one monitoring pass for each.
It only ever *proposes*: every new document still goes through staging, release gates and human approval.

- Due: an enabled, monitorable source whose last check is older than its interval. A failing source backs off
  (interval x 2^failures, at most 16x) so a broken site is not hammered.
- One worker at a time: each pass takes a transaction-scoped PostgreSQL advisory lock; a second worker skips
  the pass instead of proposing the same documents twice. The monitor's own "already known URL" check keeps a
  pass idempotent too.
- A crash inside one pass is logged and the loop continues.
"""

from __future__ import annotations

import datetime as dt
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import MonitoringStatus
from vietlaw.logs import get_logger
from vietlaw.update.monitor import CheckReport

log = get_logger(__name__)

# Arbitrary constant naming the "monitor pass" advisory lock.
_LOCK_KEY = 0x5649_4554  # "VIET"
_MAX_BACKOFF = 16

Check = Callable[[Session, str], CheckReport]


@dataclass(slots=True)
class PassReport:
    started_at: dt.datetime
    skipped_locked: bool = False
    due: list[str] = field(default_factory=list[str])
    reports: list[CheckReport] = field(default_factory=list[CheckReport])
    errors: list[str] = field(default_factory=list[str])


def effective_interval(source: m.LegalSource, interval: dt.timedelta) -> dt.timedelta:
    if source.monitoring_status is MonitoringStatus.FAILING or source.consecutive_failures:
        return interval * min(2**source.consecutive_failures, _MAX_BACKOFF)
    return interval


def due_sources(session: Session, now: dt.datetime, interval: dt.timedelta) -> list[str]:
    sources = session.scalars(
        sa.select(m.LegalSource)
        .where(m.LegalSource.enabled.is_(True), m.LegalSource.monitoring_status != MonitoringStatus.PAUSED)
        .order_by(m.LegalSource.id)
    ).all()
    due: list[str] = []
    for source in sources:
        if (source.monitoring_strategy or {}).get("kind") != "listing":
            continue  # e.g. manual upload: nothing to poll
        last = source.last_checked_at
        if last is None or now - last >= effective_interval(source, interval):
            due.append(source.id)
    return due


def run_pass(
    sessions: Callable[[], AbstractContextManager[Session]],
    check: Check,
    *,
    interval: dt.timedelta,
    now: dt.datetime | None = None,
) -> PassReport:
    """One scheduler tick. Each source is checked in its own transaction, so one failure rolls back only itself."""
    report = PassReport(started_at=now or dt.datetime.now(dt.UTC))
    # The outer session holds a transaction-scoped advisory lock for the whole pass and is released when it ends.
    # (A session-level lock could leak: after a commit, SQLAlchemy may run the unlock on another connection.)
    with sessions() as session:
        if not session.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(_LOCK_KEY))):
            report.skipped_locked = True
            log.info("monitor_pass_skipped", reason="another worker holds the lock")
            return report
        report.due = due_sources(session, report.started_at, interval)
        for source_id in report.due:
            try:
                with sessions() as source_session:
                    result = check(source_session, source_id)
                    source_session.commit()
                report.reports.append(result)
                log.info("monitor_source_checked", source_id=source_id, proposed=len(result.proposed),
                         errors=len(result.errors))  # fmt: skip
            except Exception as exc:  # keep the worker alive; the next tick retries
                report.errors.append(f"{source_id}: {type(exc).__name__}: {exc}"[:500])
                log.exception("monitor_source_failed", source_id=source_id)
    return report


def run_forever(
    sessions: Callable[[], AbstractContextManager[Session]],
    check: Check,
    *,
    interval: dt.timedelta,
    tick: dt.timedelta,
    stop: threading.Event | None = None,
) -> None:
    """Loop until `stop` is set (or the process is stopped). Sources become due on their own interval."""
    stop = stop or threading.Event()
    log.info("monitor_scheduler_started", interval_s=interval.total_seconds(), tick_s=tick.total_seconds())
    while not stop.is_set():
        try:
            run_pass(sessions, check, interval=interval)
        except Exception:  # database down, for example: log and try again next tick
            log.exception("monitor_pass_failed")
        stop.wait(tick.total_seconds())


def parse_duration(text: str) -> dt.timedelta:
    """'90s', '15m', '6h', '1d' -> timedelta."""
    units = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
    text = text.strip().lower()
    if len(text) < 2 or text[-1] not in units or not text[:-1].isdigit() or int(text[:-1]) <= 0:
        raise ValueError(f"invalid duration {text!r}: use a positive number followed by s, m, h or d")
    return dt.timedelta(**{units[text[-1]]: int(text[:-1])})
