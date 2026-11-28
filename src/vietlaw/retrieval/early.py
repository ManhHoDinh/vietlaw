"""Chunks that contain provisions in force before their version starts (FR-5, FR-10).

A law can put some provisions in force earlier than the rest ("khoản 1 Điều 1 có hiệu lực từ 01/01/2027"
in a law that starts on 01/03/2027). Those provisions carry ``effective_from``; a chunk covering one of them
must be searchable from that date even though its version is not in force yet. This module gives the SQL
condition for lexical search and the per-chunk early date for the vector payload and for search hits.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import VersionStatus
from vietlaw.legal.temporal import in_force_clause

# Correlated with the outer query's legal_chunks and legal_versions rows. A covered path matches a dated
# provision when it is that provision or one of its ancestors (ingestion dates a provision's children too).
_EARLY_PROVISION = sa.text(
    "EXISTS (SELECT 1 FROM legal_provisions AS early, "
    "jsonb_array_elements_text(legal_chunks.provision_paths) AS covered(path) "
    "WHERE early.legal_version_id = legal_chunks.legal_version_id "
    "AND early.effective_from IS NOT NULL "
    "AND early.effective_from <= :early_as_of "
    "AND early.effective_from < legal_versions.valid_from "
    "AND (early.path = covered.path OR early.path LIKE covered.path || '/%'))"
)


def chunk_in_force_clause(as_of: dt.date) -> sa.ColumnElement[bool]:
    """In force on ``as_of``: the chunk's version is, or the chunk covers a provision already in force although
    its version starts later. Needs legal_chunks and legal_versions in the query."""
    early = sa.and_(
        m.LegalVersion.status != VersionStatus.DRAFT,
        sa.or_(m.LegalVersion.valid_to.is_(None), m.LegalVersion.valid_to > as_of),
        _EARLY_PROVISION.bindparams(early_as_of=as_of),
    )
    return sa.or_(in_force_clause(as_of), early)


def _overlaps(path: str, covered: Iterable[str]) -> bool:
    return any(path == c or path.startswith(f"{c}/") for c in covered)


def early_from_by_chunk(session: Session, chunks: Iterable[tuple[m.LegalChunk, m.LegalVersion]]) -> dict[str, dt.date]:
    """Earliest effective date before its version's start among the provisions each chunk covers."""
    pairs = list(chunks)
    version_ids = {version.id for _, version in pairs}
    if not version_ids:
        return {}
    rows = session.execute(
        sa.select(m.LegalProvision.legal_version_id, m.LegalProvision.path, m.LegalProvision.effective_from)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalProvision.legal_version_id)
        .where(
            m.LegalProvision.legal_version_id.in_(version_ids),
            m.LegalProvision.effective_from.is_not(None),
            m.LegalProvision.effective_from < m.LegalVersion.valid_from,
        )
    ).all()
    dated: dict[str, list[tuple[str, dt.date]]] = defaultdict(list)
    for version_id, path, effective_from in rows:
        if effective_from is not None:  # filtered in SQL; narrows the type
            dated[version_id].append((path, effective_from))
    result: dict[str, dt.date] = {}
    for chunk, version in pairs:
        days = [day for path, day in dated.get(version.id, []) if _overlaps(path, chunk.provision_paths)]
        if days:
            result[chunk.id] = min(days)
    return result
