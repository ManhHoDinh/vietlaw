"""Review workflow for citation resolutions: queue, approve, reject, correct, with an audit trail.

Machines propose; people certify what machines may not. The queue holds every mention whose outcome is not a
certified RESOLVED, ranked by payoff: mentions that share an instrument key are grouped, so one decision about
"title:bo luat lao dong" can settle hundreds of identical references.

Every decision writes ``reviewed_by`` / ``reviewed_at`` / ``review_note`` on the resolution and a row in
``audit_log``. Re-running the resolver never overwrites a reviewed mention (``store_outcomes``).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import (
    CitationOutcome,
    EntityType,
    FactStatus,
    FactType,
    ResolutionMethod,
    VersionPolicy,
)
from vietlaw.ontology.domain import NewEvidence
from vietlaw.ontology.repositories import add_evidence, entity_exists


class ReviewError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class QueueItem:
    mention_id: str
    raw_text: str
    outcome: str
    target_key: str
    from_provision_id: str
    group_key: str  # the instrument part of target_key
    group_size: int  # mentions in the queue with the same instrument
    candidates: list[dict[str, object]]
    reasons: list[str]


def queue(session: Session, *, limit: int = 50, outcome: CitationOutcome | None = None) -> list[QueueItem]:
    """Mentions waiting for a human, largest groups first, then lowest confidence."""
    mention, resolution = m.CitationMention, m.CitationResolution
    certified = sa.exists().where(
        resolution.mention_id == mention.id, resolution.selected, resolution.status == FactStatus.VALIDATED
    )
    reviewed = sa.exists().where(resolution.mention_id == mention.id, resolution.reviewed_by.is_not(None))
    statement = sa.select(mention).where(mention.outcome.is_not(None), ~certified, ~reviewed)
    if outcome is not None:
        statement = statement.where(mention.outcome == outcome)
    pending = list(session.scalars(statement))
    groups: dict[str, int] = {}
    for item in pending:
        key = item.target_key.split("|", 1)[0]
        groups[key] = groups.get(key, 0) + 1
    by_mention: dict[str, list[m.CitationResolution]] = {}
    ids_ = [p.id for p in pending]
    for row in session.scalars(sa.select(resolution).where(resolution.mention_id.in_(ids_)).order_by(resolution.rank)):
        by_mention.setdefault(row.mention_id, []).append(row)

    def confidence(item: m.CitationMention) -> float:
        rows = by_mention.get(item.id, [])
        return rows[0].confidence if rows else 0.0

    pending.sort(key=lambda p: (-groups[p.target_key.split("|", 1)[0]], confidence(p), p.id))
    out: list[QueueItem] = []
    for item in pending[:limit]:
        key = item.target_key.split("|", 1)[0]
        out.append(
            QueueItem(
                mention_id=item.id,
                raw_text=item.raw_text,
                outcome=item.outcome.value if item.outcome else "",
                target_key=item.target_key,
                from_provision_id=item.from_provision_id,
                group_key=key,
                group_size=groups[key],
                candidates=[
                    {
                        "resolution_id": r.id,
                        "target": r.target_entity_id,
                        "path": r.target_path,
                        "confidence": r.confidence,
                        "method": r.method.value,
                        "rank": r.rank,
                        "selected": r.selected,
                        "reasons": r.reasons,
                    }
                    for r in by_mention.get(item.id, [])
                ],
                reasons=list(item.normalized.get("reasons", [])),
            )
        )
    return out


def _audit(session: Session, actor: str, action: str, entity_id: str, details: dict[str, object]) -> None:
    session.add(
        m.AuditLog(actor=actor, action=action, entity_type="citation_resolution", entity_id=entity_id, details=details)
    )


def _mark(resolution: m.CitationResolution, actor: str, note: str | None, status: FactStatus) -> None:
    resolution.status = status
    resolution.reviewed_by = actor
    resolution.reviewed_at = dt.datetime.now(dt.UTC)
    resolution.review_note = note


def approve(session: Session, resolution_id: str, *, actor: str, note: str | None = None) -> m.CitationResolution:
    """Certify one candidate: it becomes the selected, validated meaning of its mention."""
    resolution = session.get(m.CitationResolution, resolution_id)
    if resolution is None:
        raise ReviewError(f"no resolution {resolution_id}")
    if resolution.target_entity_type is EntityType.PROVISION and not entity_exists(
        session, EntityType.PROVISION, resolution.target_entity_id
    ):
        raise ReviewError(f"cannot approve: provision {resolution.target_entity_id} no longer exists")
    for other in session.scalars(
        sa.select(m.CitationResolution).where(
            m.CitationResolution.mention_id == resolution.mention_id, m.CitationResolution.id != resolution.id
        )
    ):
        other.selected = False
    session.flush()  # the partial unique index allows one selected row per mention
    resolution.selected = True
    _mark(resolution, actor, note, FactStatus.VALIDATED)
    _audit(session, actor, "citation.approved", resolution.id, {"mention": resolution.mention_id, "note": note})
    session.flush()
    return resolution


def reject(session: Session, resolution_id: str, *, actor: str, note: str | None = None) -> m.CitationResolution:
    """Refuse a candidate. It stays (so re-resolution does not bring it back unnoticed) but is never used."""
    resolution = session.get(m.CitationResolution, resolution_id)
    if resolution is None:
        raise ReviewError(f"no resolution {resolution_id}")
    resolution.selected = False
    _mark(resolution, actor, note, FactStatus.REJECTED)
    _audit(session, actor, "citation.rejected", resolution.id, {"mention": resolution.mention_id, "note": note})
    session.flush()
    return resolution


def correct(
    session: Session,
    mention_id: str,
    *,
    target_type: EntityType,
    target_id: str,
    target_path: str | None,
    actor: str,
    note: str,
) -> m.CitationResolution:
    """Record the right target by hand. A note is required: a correction without a reason cannot be audited."""
    if not note.strip():
        raise ReviewError("a manual correction needs a note explaining it")
    mention = session.get(m.CitationMention, mention_id)
    if mention is None:
        raise ReviewError(f"no mention {mention_id}")
    if not entity_exists(session, target_type, target_id):
        raise ReviewError(f"{target_type.value} {target_id} does not exist")
    if target_type is EntityType.PROVISION:
        provision = session.get(m.LegalProvision, target_id)
        if provision is not None and target_path and provision.path != target_path:
            raise ReviewError(f"provision {target_id} is at {provision.path}, not {target_path}")
    for other in session.scalars(sa.select(m.CitationResolution).where(m.CitationResolution.mention_id == mention_id)):
        other.selected = False
    session.flush()
    resolution = session.get(m.CitationResolution, f"{mention_id}->manual:{target_id}")
    if resolution is None:
        resolution = m.CitationResolution(
            id=f"{mention_id}->manual:{target_id}",
            mention_id=mention_id,
            target_entity_type=target_type,
            target_entity_id=target_id,
            target_path=target_path,
            version_policy=VersionPolicy.DYNAMIC,
            method=ResolutionMethod.MANUAL,
            confidence=1.0,
            rank=0,
            reasons=[f"manual: {note}"],
        )
        session.add(resolution)
    resolution.selected = True
    _mark(resolution, actor, note, FactStatus.VALIDATED)
    session.flush()
    provision = session.get(m.LegalProvision, mention.from_provision_id)
    if provision is not None and mention.char_start is not None and mention.char_end is not None:
        document_id = session.scalar(
            sa.select(m.LegalVersionDocument.legal_document_id)
            .where(m.LegalVersionDocument.legal_version_id == provision.legal_version_id)
            .order_by(m.LegalVersionDocument.ordinal)
        )
        quote = provision.exact_text[mention.char_start : mention.char_end]
        if document_id and quote:
            add_evidence(
                session,
                FactType.CITATION_RESOLUTION,
                resolution.id,
                NewEvidence(
                    legal_document_id=document_id,
                    provision_id=provision.id,
                    quote=quote,
                    char_start=mention.char_start,
                    char_end=mention.char_end,
                    raw_hash=provision.content_hash,
                    extractor=f"manual:{actor}",
                ),
            )
    _audit(
        session,
        actor,
        "citation.corrected",
        resolution.id,
        {"mention": mention_id, "target": target_id, "path": target_path, "note": note},
    )
    session.flush()
    return resolution


def approve_group(session: Session, group_key: str, target_work_id: str, *, actor: str, note: str) -> int:
    """Approve, for every queued mention of one instrument key, the candidate inside ``target_work_id``.

    Example: all "khoản N Điều M của Bộ luật Lao động" in the 2020 decree -> the 2019 code. Each mention is still
    approved individually (and audited); mentions without a candidate in that work are left in the queue.
    """
    if not note.strip():
        raise ReviewError("a group approval needs a note explaining it")
    approved = 0
    for item in queue(session, limit=10_000):
        if item.group_key != group_key:
            continue
        for candidate in item.candidates:
            if candidate["path"] is None or not item.target_key.endswith(f"|{candidate['path']}"):
                continue  # only the exact provision the mention names
            work = session.scalar(
                sa.select(m.LegalVersion.legal_work_id)
                .join(m.LegalProvision, m.LegalProvision.legal_version_id == m.LegalVersion.id)
                .where(m.LegalProvision.id == str(candidate["target"]))
            )
            if work == target_work_id:
                approve(session, str(candidate["resolution_id"]), actor=actor, note=f"[group {group_key}] {note}")
                approved += 1
                break
    return approved
