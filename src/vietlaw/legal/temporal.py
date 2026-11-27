"""As-of-date resolution (FR-5, FR-12): which version of a work applied on a given day.

A version applies on day d when valid_from <= d < valid_to (valid_to NULL = still open) and it is not a
draft (a version whose release was rolled back). This is the single definition used by retrieval filters,
citation resolution, and the agent's tools.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import VersionStatus


def in_force_clause(as_of: dt.date) -> sa.ColumnElement[bool]:
    return sa.and_(
        m.LegalVersion.valid_from <= as_of,
        sa.or_(m.LegalVersion.valid_to.is_(None), m.LegalVersion.valid_to > as_of),
        m.LegalVersion.status != VersionStatus.DRAFT,
    )


def version_in_force(session: Session, work_id: str, as_of: dt.date) -> m.LegalVersion | None:
    return session.scalars(
        sa.select(m.LegalVersion)
        .where(m.LegalVersion.legal_work_id == work_id, in_force_clause(as_of))
        .order_by(m.LegalVersion.valid_from.desc())
    ).first()


def versions_of(session: Session, work_id: str) -> Sequence[m.LegalVersion]:
    return session.scalars(
        sa.select(m.LegalVersion).where(m.LegalVersion.legal_work_id == work_id).order_by(m.LegalVersion.valid_from)
    ).all()


def latest_version(session: Session, work_id: str) -> m.LegalVersion | None:
    return session.scalars(
        sa.select(m.LegalVersion)
        .where(m.LegalVersion.legal_work_id == work_id)
        .order_by(m.LegalVersion.valid_from.desc())
    ).first()
