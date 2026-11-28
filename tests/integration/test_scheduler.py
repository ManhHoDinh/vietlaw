"""Scheduled monitoring: which sources are due, back-off, one worker at a time, failures contained."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import MonitoringStatus
from vietlaw.sources.registry import ensure_default_sources
from vietlaw.update import scheduler
from vietlaw.update.monitor import CheckReport

pytestmark = pytest.mark.integration

NOW = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)
SIX_HOURS = dt.timedelta(hours=6)


@pytest.fixture
def sessions(db_session: Session) -> Callable[[], AbstractContextManager[Session]]:
    ensure_default_sources(db_session)
    db_session.commit()
    engine = db_session.get_bind()

    @contextmanager
    def scope() -> Generator[Session]:
        with Session(engine, expire_on_commit=False) as session:
            yield session
            session.commit()

    return scope


def _congbao(session: Session) -> m.LegalSource:
    source = session.get(m.LegalSource, "congbao")
    assert source is not None
    return source


def test_due_sources_respect_interval_backoff_and_strategy(db_session: Session) -> None:
    ensure_default_sources(db_session)
    source = _congbao(db_session)
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == ["congbao"]  # never checked; manual is not polled

    source.last_checked_at = NOW - dt.timedelta(hours=2)
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == []
    source.last_checked_at = NOW - dt.timedelta(hours=7)
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == ["congbao"]

    source.consecutive_failures = 2  # back-off: 6h x 4
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == []
    source.last_checked_at = NOW - dt.timedelta(hours=25)
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == ["congbao"]

    source.monitoring_status = MonitoringStatus.PAUSED
    assert scheduler.due_sources(db_session, NOW, SIX_HOURS) == []


def test_pass_checks_due_sources_and_contains_failures(
    sessions: Callable[[], AbstractContextManager[Session]],
) -> None:
    checked: list[str] = []

    def check(session: Session, source_id: str) -> CheckReport:
        checked.append(source_id)
        _congbao(session).last_checked_at = NOW
        return CheckReport(source_id, listed=3, already_known=3)

    report = scheduler.run_pass(sessions, check, interval=SIX_HOURS, now=NOW)
    assert checked == ["congbao"] and report.errors == [] and not report.skipped_locked
    # The check's own transaction committed: the source is no longer due.
    assert scheduler.run_pass(sessions, check, interval=SIX_HOURS, now=NOW).due == []

    def broken(session: Session, source_id: str) -> CheckReport:
        raise RuntimeError("site changed its markup")

    later = NOW + dt.timedelta(hours=7)
    report = scheduler.run_pass(sessions, broken, interval=SIX_HOURS, now=later)
    assert report.due == ["congbao"] and report.errors and "markup" in report.errors[0]


def test_a_second_worker_skips_while_the_first_holds_the_lock(
    sessions: Callable[[], AbstractContextManager[Session]],
) -> None:
    inner: list[scheduler.PassReport] = []

    def check(session: Session, source_id: str) -> CheckReport:
        # A second worker starts while this pass is running.
        inner.append(scheduler.run_pass(sessions, lambda s, i: CheckReport(i), interval=SIX_HOURS, now=NOW))
        return CheckReport(source_id)

    outer = scheduler.run_pass(sessions, check, interval=SIX_HOURS, now=NOW)
    assert outer.due == ["congbao"] and not outer.skipped_locked
    assert inner[0].skipped_locked and inner[0].reports == []
    # The lock was released with the outer transaction.
    with sessions() as session:
        assert session.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(0x5649_4554)))


def test_parse_duration() -> None:
    assert scheduler.parse_duration("90s") == dt.timedelta(seconds=90)
    assert scheduler.parse_duration("6h") == dt.timedelta(hours=6)
    for bad in ("", "h", "0m", "5w", "-1h"):
        with pytest.raises(ValueError, match="invalid duration"):
            scheduler.parse_duration(bad)
