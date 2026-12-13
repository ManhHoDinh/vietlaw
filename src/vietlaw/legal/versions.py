"""Version resolution with evidence (FR-12): which version of a work applied on a date, why, and how sure.

Builds on the single as-of definition in ``temporal``. Besides the answer it returns the stored evidence for it
(the effective-date clause, the replacing document), the works that replaced or were replaced by this one with
whatever applied on that date, and every reason the answer may be incomplete.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, RelationshipType, VersionStatus
from vietlaw.legal.citations import path_label
from vietlaw.legal.temporal import in_force_clause, version_in_force, versions_of

_CLOSING = (RelationshipType.REPLACES, RelationshipType.REPEALS)
_PARTIAL = (
    RelationshipType.AMENDS,
    RelationshipType.SUPPLEMENTS,
    RelationshipType.REPEALS,
    RelationshipType.PARTIALLY_REPEALS,
)
_SNIPPET_CHARS = 300


class ResolutionStatus(StrEnum):
    IN_FORCE = "in_force"
    NOT_YET_EFFECTIVE = "not_yet_effective"
    NO_LONGER_IN_FORCE = "no_longer_in_force"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Evidence:
    kind: str  # effective_date | replaces | repeals | ...
    text: str
    document_id: str | None
    location: str | None  # provision path inside the document, when known
    date: dt.date | None


@dataclass(frozen=True, slots=True)
class RelatedWork:
    """A work that this one replaced (``predecessor``) or that replaced this one (``successor``)."""

    relation: Literal["predecessor", "successor"]
    work_id: str
    title: str | None  # None when the work is referenced but not stored
    relationship: str  # replaces | repeals
    effective_date: dt.date | None
    version_in_force: m.LegalVersion | None  # on the resolved date
    needs_review: bool


@dataclass(slots=True)
class VersionResolution:
    work: m.LegalWork
    as_of: dt.date
    status: ResolutionStatus
    version: m.LegalVersion | None
    candidates: list[m.LegalVersion]
    explanation: str
    evidence: list[Evidence] = field(default_factory=list[Evidence])
    uncertainties: list[str] = field(default_factory=list[str])
    related: list[RelatedWork] = field(default_factory=list[RelatedWork])


def find_work(session: Session, reference: str) -> m.LegalWork | None:
    """Accept a work id ('work:45-2019-qh14'), a document id, or a document number ('45/2019/QH14')."""
    found = session.get(m.LegalWork, reference)
    if found is not None:
        return found
    document = (
        session.get(m.LegalDocument, reference)
        or session.scalars(
            sa.select(m.LegalDocument).where(
                sa.func.upper(m.LegalDocument.document_number) == reference.strip().upper()
            )
        ).first()
    )
    return session.get(m.LegalWork, document.legal_work_id) if document and document.legal_work_id else None


def _document_ids(session: Session, work_id: str) -> list[str]:
    return list(session.scalars(sa.select(m.LegalDocument.id).where(m.LegalDocument.legal_work_id == work_id)).all())


def edge_scope(edge: m.LegalRelationship) -> str | None:
    """The provisions an edge touches, as text: the scope column (v2), else the legacy JSON evidence."""
    if edge.scope and edge.scope.get("text"):
        return str(edge.scope["text"])
    legacy = (edge.evidence or {}).get("scope")
    return str(legacy) if legacy else None


def _whole_document(edge: m.LegalRelationship) -> bool:
    return edge_scope(edge) is None


def _edge_evidence(edge: m.LegalRelationship) -> Evidence:
    evidence = edge.evidence or {}
    return Evidence(
        kind=edge.relationship_type.value,
        text=str(evidence.get("snippet") or "")[:_SNIPPET_CHARS],
        document_id=edge.source_document_id,
        location=evidence.get("location"),
        date=edge.effective_date,
    )


def closing_edges(session: Session, work_id: str) -> list[m.LegalRelationship]:
    """Whole-document REPLACES/REPEALS edges that end this work."""
    edges = session.scalars(
        sa.select(m.LegalRelationship)
        .where(
            m.LegalRelationship.target_entity_type == EntityType.WORK,
            m.LegalRelationship.target_entity_id == work_id,
            m.LegalRelationship.relationship_type.in_(_CLOSING),
        )
        .order_by(m.LegalRelationship.effective_date, m.LegalRelationship.source_entity_id)
    ).all()
    return [edge for edge in edges if _whole_document(edge)]


def _related_works(session: Session, work: m.LegalWork, as_of: dt.date) -> list[RelatedWork]:
    related: list[RelatedWork] = []
    for edge in closing_edges(session, work.id):
        source = session.get(m.LegalDocument, edge.source_entity_id)
        successor = session.get(m.LegalWork, source.legal_work_id) if source and source.legal_work_id else None
        if successor is None or successor.id == work.id:
            continue
        related.append(
            RelatedWork(
                "successor", successor.id, successor.canonical_title, edge.relationship_type.value,
                edge.effective_date, version_in_force(session, successor.id, as_of), edge.needs_review,
            )
        )  # fmt: skip
    outgoing = session.scalars(
        sa.select(m.LegalRelationship)
        .where(
            m.LegalRelationship.source_entity_id.in_(_document_ids(session, work.id)),
            m.LegalRelationship.target_entity_type == EntityType.WORK,
            m.LegalRelationship.relationship_type.in_(_CLOSING),
        )
        .order_by(m.LegalRelationship.target_entity_id)
    ).all()
    for edge in outgoing:
        if not _whole_document(edge) or edge.target_entity_id == work.id:
            continue
        predecessor = session.get(m.LegalWork, edge.target_entity_id)
        related.append(
            RelatedWork(
                "predecessor", edge.target_entity_id, predecessor.canonical_title if predecessor else None,
                edge.relationship_type.value, edge.effective_date,
                version_in_force(session, predecessor.id, as_of) if predecessor else None, edge.needs_review,
            )
        )  # fmt: skip
    return related


def _in_gap(day: dt.date, version: m.LegalVersion, as_of: dt.date) -> str | None:
    """'earlier' / 'later' when ``as_of`` falls between ``day`` and the version's start, else None."""
    if day < version.valid_from and day <= as_of < version.valid_from:
        return "earlier"
    if day > version.valid_from and version.valid_from <= as_of < day:
        return "later"
    return None


def _split_effective_notes(session: Session, version: m.LegalVersion, as_of: dt.date) -> list[str]:
    """Provisions whose effective date differs from the version's, when the asked date falls in between.

    Provisions the law dates itself carry ``effective_from`` (set at ingestion): those are named with their
    ids, so they can be looked up and cited. A dated clause whose provisions could not be identified is
    quoted instead, rather than guessed.
    """
    notes: list[str] = []
    dated = session.scalars(
        sa.select(m.LegalProvision)
        .where(
            m.LegalProvision.legal_version_id == version.id,
            m.LegalProvision.effective_from.is_not(None),
            m.LegalProvision.effective_from != version.valid_from,
        )
        .order_by(m.LegalProvision.ordinal)
    ).all()
    by_day: dict[dt.date, list[m.LegalProvision]] = {}
    for provision in dated:
        if provision.effective_from is not None:
            by_day.setdefault(provision.effective_from, []).append(provision)
    for day, provisions in sorted(by_day.items()):
        gap = _in_gap(day, version, as_of)
        if gap is None:
            continue
        paths = {p.path for p in provisions}
        top = [p for p in provisions if not any(p.path.startswith(f"{other}/") for other in paths)]
        listed = ", ".join(f"{path_label(p.path)} [{p.id}]" for p in top)
        if gap == "earlier":
            notes.append(
                f"{listed} take(s) effect earlier, on {day}, and apply on {as_of} although {version.id} as a "
                f"whole starts on {version.valid_from}."
            )
        else:
            notes.append(f"{listed} take(s) effect only on {day} and do not apply yet on {as_of}.")

    documents = session.scalars(
        sa.select(m.LegalDocument)
        .join(m.LegalVersionDocument, m.LegalVersionDocument.legal_document_id == m.LegalDocument.id)
        .where(m.LegalVersionDocument.legal_version_id == version.id)
        .order_by(m.LegalDocument.id)
    ).all()
    for document in documents:
        for raw in cast(list[Any], document.extra.get("partial_effective_dates") or []):
            entry = cast(dict[str, Any], raw)
            try:
                day = dt.date.fromisoformat(str(entry.get("date")))
            except ValueError:
                continue
            if entry.get("provisions") or day in by_day or _in_gap(day, version, as_of) is None:
                continue  # dated provisions are named above
            clause = " ".join(str(entry.get("snippet") or "").split())[:_SNIPPET_CHARS]
            where = f"{document.id} {entry.get('location') or ''}".strip()
            notes.append(
                f"Some provisions take effect on {day} instead of {version.valid_from}, and the system could not "
                f'tell which; check the effectivity clause ({where}): "{clause}"'
            )
    return notes


def _version_evidence(session: Session, version: m.LegalVersion) -> list[Evidence]:
    document_id = session.scalar(
        sa.select(m.LegalVersionDocument.legal_document_id)
        .where(m.LegalVersionDocument.legal_version_id == version.id)
        .order_by(m.LegalVersionDocument.ordinal)
    )
    items: list[Evidence] = []
    for raw in version.version_evidence:
        if not isinstance(raw, dict):
            continue
        entry = cast(dict[str, Any], raw)
        items.append(
            Evidence(
                kind=str(entry.get("kind") or "version"),
                text=str(entry.get("snippet") or "")[:_SNIPPET_CHARS],
                document_id=document_id,
                location=entry.get("location"),
                date=version.valid_from,
            )
        )
    return items


def resolve_version(session: Session, work: m.LegalWork, as_of: dt.date) -> VersionResolution:
    candidates = list(versions_of(session, work.id))
    applying = list(
        session.scalars(
            sa.select(m.LegalVersion)
            .where(m.LegalVersion.legal_work_id == work.id, in_force_clause(as_of))
            .order_by(m.LegalVersion.valid_from.desc())
        ).all()
    )
    current = applying[0] if applying else None
    closers = closing_edges(session, work.id)

    if current is not None:
        status = ResolutionStatus.IN_FORCE
        until = f", last day {current.valid_to - dt.timedelta(days=1)}" if current.valid_to else ""
        explanation = f"Version {current.id} applies on {as_of} (in force from {current.valid_from}{until})."
    elif candidates and all(v.valid_from > as_of for v in candidates):
        status = ResolutionStatus.NOT_YET_EFFECTIVE
        first = candidates[0]
        explanation = f"Not yet effective on {as_of}; takes effect on {first.valid_from}."
    elif candidates:
        status = ResolutionStatus.NO_LONGER_IN_FORCE
        ended = max((v.valid_to for v in candidates if v.valid_to is not None), default=None)
        last_day = ended - dt.timedelta(days=1) if ended else None
        explanation = f"No version applies on {as_of}; the last version was in force until {last_day} inclusive."
    else:
        status = ResolutionStatus.UNKNOWN
        explanation = "No version with known validity dates is stored."

    resolution = VersionResolution(work, as_of, status, current, candidates, explanation)
    # The version the evidence is about: the one in force, else the first (not yet effective) or last one.
    subject = current or (candidates[0] if status is ResolutionStatus.NOT_YET_EFFECTIVE else None)
    if subject is None and candidates:
        subject = candidates[-1]
    if subject is not None:
        resolution.evidence.extend(_version_evidence(session, subject))
        resolution.evidence.extend(
            _edge_evidence(edge)
            for edge in closers
            if subject.valid_to is not None and edge.effective_date == subject.valid_to
        )
    resolution.related = _related_works(session, work, as_of)

    notes = resolution.uncertainties
    if subject is not None:
        split = _split_effective_notes(session, subject, as_of)
        if split:
            notes.extend(split)
            resolution.explanation += " Some provisions take effect on a different date (see uncertainties)."
    if len(applying) > 1:
        notes.append(f"{len(applying)} versions overlap on this date: {', '.join(v.id for v in applying)}.")
    if subject is not None:
        if subject.status in {VersionStatus.DRAFT, VersionStatus.NEEDS_REVIEW}:
            notes.append(f"Version {subject.id} is marked '{subject.status.value}' and has not been reviewed.")
        if subject.resolution_confidence < 1.0:
            notes.append(f"Version {subject.id} was resolved with confidence {subject.resolution_confidence:.2f}.")
        if not resolution.evidence:
            notes.append(f"No evidence is stored for the validity dates of version {subject.id}.")
    for edge in closers:
        if edge.needs_review:
            notes.append(
                f"The '{edge.relationship_type.value}' relationship from {edge.source_entity_id} has not been "
                f"reviewed (confidence {edge.confidence:.2f})."
            )
    if current is not None:
        partial = session.scalars(
            sa.select(m.LegalRelationship)
            .where(
                m.LegalRelationship.target_entity_type == EntityType.WORK,
                m.LegalRelationship.target_entity_id == work.id,
                m.LegalRelationship.relationship_type.in_(_PARTIAL),
            )
            .order_by(m.LegalRelationship.effective_date, m.LegalRelationship.source_entity_id)
        ).all()
        merged = set(
            session.scalars(
                sa.select(m.LegalVersionDocument.legal_document_id).where(
                    m.LegalVersionDocument.legal_version_id == current.id
                )
            ).all()
        )
        for edge in partial:
            if edge.source_document_id in merged:
                continue  # applied: this version was consolidated from the amending document
            scope = edge_scope(edge)
            if scope is None or (edge.effective_date is not None and edge.effective_date > as_of):
                continue
            if edge.effective_date is not None and edge.effective_date <= current.valid_from:
                continue  # already part of this version's starting text
            since = f" from {edge.effective_date}" if edge.effective_date else " (effective date unknown)"
            notes.append(
                f"{edge.source_entity_id} {edge.relationship_type.value} {scope}{since}; "
                "the stored text may not include this change."
            )
    return resolution


def previous_versions(session: Session, version: m.LegalVersion) -> list[m.LegalVersion]:
    """The version(s) that applied just before ``version``: of the same work, else of the works it replaced."""
    earlier = session.scalars(
        sa.select(m.LegalVersion)
        .where(m.LegalVersion.legal_work_id == version.legal_work_id, m.LegalVersion.valid_from < version.valid_from)
        .order_by(m.LegalVersion.valid_from.desc())
    ).first()
    if earlier is not None:
        return [earlier]
    work = session.get(m.LegalWork, version.legal_work_id)
    if work is None:
        return []
    day_before = version.valid_from - dt.timedelta(days=1)
    found: list[m.LegalVersion] = []
    for related in _related_works(session, work, day_before):
        if related.relation == "predecessor" and related.version_in_force is not None:
            found.append(related.version_in_force)
    return found


def next_versions(session: Session, version: m.LegalVersion) -> list[m.LegalVersion]:
    """The version(s) that applied right after ``version``: of the same work, else of the works replacing it."""
    later = session.scalars(
        sa.select(m.LegalVersion)
        .where(m.LegalVersion.legal_work_id == version.legal_work_id, m.LegalVersion.valid_from > version.valid_from)
        .order_by(m.LegalVersion.valid_from)
    ).first()
    if later is not None:
        return [later]
    work = session.get(m.LegalWork, version.legal_work_id)
    if work is None or version.valid_to is None:
        return []
    found: list[m.LegalVersion] = []
    for related in _related_works(session, work, version.valid_to):
        if related.relation == "successor" and related.version_in_force is not None:
            found.append(related.version_in_force)
    return found
