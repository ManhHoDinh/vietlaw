"""Chunks that contain provisions in force before their version starts (FR-5, FR-10).

A law can put some provisions in force earlier than the rest ("khoản 1 Điều 1 có hiệu lực từ 01/01/2027"
in a law that starts on 01/03/2027). Those provisions carry ``effective_from``; a chunk covering one of them
must be searchable from that date even though its version is not in force yet. This module gives the SQL
condition for lexical search and the per-chunk early date for the vector payload and for search hits.

The opposite case, provisions that start after their version, is handled after ranking: ``late_by_chunk`` drops
chunks with nothing in force yet and names the late provisions of the rest.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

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


@dataclass(frozen=True, slots=True)
class LateProvision:
    """A provision covered by a chunk that takes effect only after its version starts and after the search date."""

    path: str
    effective_from: dt.date


@dataclass(frozen=True, slots=True)
class LateCoverage:
    provisions: list[LateProvision]
    whole: bool  # every provision the chunk covers is late, so nothing in it applies yet


def _related(a: str, b: str) -> bool:
    return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")


def late_by_chunk(session: Session, chunk_ids: Iterable[str], as_of: dt.date) -> dict[str, LateCoverage]:
    """Chunks that cover provisions not yet in force on ``as_of`` although their version is (the opposite of
    early provisions: "điểm b khoản 1 Điều 2 có hiệu lực từ 01/01/2018" in a law in force from 2016).

    Ingestion dates a provision's children too, so a covered path is late when it or an ancestor is dated."""
    ids = list(chunk_ids)
    if not ids:
        return {}
    chunks = session.execute(
        sa.select(m.LegalChunk.id, m.LegalChunk.legal_version_id, m.LegalChunk.provision_paths).where(
            m.LegalChunk.id.in_(ids)
        )
    ).all()
    version_ids = {version_id for _, version_id, _ in chunks}
    rows = session.execute(
        sa.select(m.LegalProvision.legal_version_id, m.LegalProvision.path, m.LegalProvision.effective_from)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalProvision.legal_version_id)
        .where(
            m.LegalProvision.legal_version_id.in_(version_ids),
            m.LegalProvision.effective_from.is_not(None),
            m.LegalProvision.effective_from > as_of,
            m.LegalProvision.effective_from > m.LegalVersion.valid_from,
        )
        .order_by(m.LegalProvision.path)
    ).all()
    dated: dict[str, list[LateProvision]] = defaultdict(list)
    for version_id, path, effective_from in rows:
        if effective_from is not None:  # filtered in SQL; narrows the type
            dated[version_id].append(LateProvision(path, effective_from))
    result: dict[str, LateCoverage] = {}
    for chunk_id, version_id, covered in chunks:
        late = [p for p in dated.get(version_id, []) if any(_related(p.path, c) for c in covered)]
        if not late:
            continue
        # Report the outermost dated provisions only; their children carry the same date.
        top = [p for p in late if not any(p.path.startswith(f"{q.path}/") for q in late)]
        whole = bool(covered) and all(any(c == p.path or c.startswith(f"{p.path}/") for p in late) for c in covered)
        result[chunk_id] = LateCoverage(top, whole)
    return result
