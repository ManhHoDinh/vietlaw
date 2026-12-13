"""Grounding, citation resolution and review endpoints (M3).

Read endpoints are open like the rest of the read API; every write (grounding a file, review decisions) needs the
admin token, and the decision is recorded in the audit log under that actor.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field

from vietlaw.api.deps import AdminActor, DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, EntityType
from vietlaw.grounding import review
from vietlaw.grounding.metrics import corpus_metrics
from vietlaw.grounding.pipeline import GroundingPipeline
from vietlaw.ingest.extract import UnsupportedFormatError, media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

router = APIRouter(tags=["grounding"])
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class ResolutionOut(BaseModel):
    id: str
    target_entity_type: str
    target_entity_id: str
    target_path: str | None
    method: str
    confidence: float
    status: str
    rank: int
    selected: bool
    reasons: list[str]
    evidence_text: str | None
    resolver_version: str | None
    reviewed_by: str | None
    review_note: str | None


class MentionOut(BaseModel):
    id: str
    from_provision_id: str
    raw_text: str
    char_start: int | None
    char_end: int | None
    context_kind: str
    target_key: str
    outcome: str | None
    parser_version: str
    resolver_version: str | None
    normalized: dict[str, Any]
    resolutions: list[ResolutionOut]


def _resolution(r: m.CitationResolution) -> ResolutionOut:
    return ResolutionOut(
        id=r.id, target_entity_type=r.target_entity_type.value, target_entity_id=r.target_entity_id,
        target_path=r.target_path, method=r.method.value, confidence=r.confidence, status=r.status.value,
        rank=r.rank, selected=r.selected, reasons=r.reasons, evidence_text=r.evidence_text,
        resolver_version=r.resolver_version, reviewed_by=r.reviewed_by, review_note=r.review_note,
    )  # fmt: skip


@router.get("/citations/mentions", response_model=list[MentionOut])
def list_mentions(
    session: DbSession,
    provision_id: Annotated[str, Query(min_length=1, max_length=800)],
) -> list[MentionOut]:
    """Citations written in one provision, with every candidate resolution and its reasons."""
    mentions = session.scalars(
        sa.select(m.CitationMention).where(m.CitationMention.from_provision_id == provision_id)
        .order_by(m.CitationMention.char_start, m.CitationMention.id)
    ).all()  # fmt: skip
    out: list[MentionOut] = []
    for mention in mentions:
        rows = session.scalars(sa.select(m.CitationResolution).where(
            m.CitationResolution.mention_id == mention.id).order_by(m.CitationResolution.rank)).all()  # fmt: skip
        out.append(MentionOut(
            id=mention.id, from_provision_id=mention.from_provision_id, raw_text=mention.raw_text,
            char_start=mention.char_start, char_end=mention.char_end, context_kind=mention.context_kind.value,
            target_key=mention.target_key, outcome=mention.outcome.value if mention.outcome else None,
            parser_version=mention.parser_version, resolver_version=mention.resolver_version,
            normalized=mention.normalized, resolutions=[_resolution(r) for r in rows],
        ))  # fmt: skip
    return out


@router.get("/citations/metrics")
def get_citation_metrics(session: DbSession) -> dict[str, Any]:
    """Outcome, method and certification counts over stored mentions (coverage, not correctness)."""
    return corpus_metrics(session)


class QueueItemOut(BaseModel):
    mention_id: str
    raw_text: str
    outcome: str
    target_key: str
    from_provision_id: str
    group_key: str
    group_size: int
    candidates: list[dict[str, Any]]
    reasons: list[str]


@router.get("/review/citations", response_model=list[QueueItemOut])
def get_review_queue(
    session: DbSession, limit: int = Query(50, ge=1, le=500), outcome: CitationOutcome | None = None
) -> list[QueueItemOut]:
    """Mentions waiting for a reviewer, largest instrument groups first, then lowest confidence."""
    return [QueueItemOut(**asdict(item)) for item in review.queue(session, limit=limit, outcome=outcome)]


class Decision(BaseModel):
    # In the body, not the path: resolution ids contain "#" and "/" (they embed provision ids).
    resolution_id: str = Field(min_length=1, max_length=1200)
    note: str | None = Field(default=None, max_length=2000)


class Correction(BaseModel):
    mention_id: str = Field(min_length=1, max_length=800)
    target_type: EntityType
    target_id: str = Field(min_length=1, max_length=800)
    target_path: str | None = Field(default=None, max_length=500)
    note: str = Field(min_length=1, max_length=2000)


def _decide(action: str, session: DbSession, actor: str, **kwargs: Any) -> ResolutionOut:
    try:
        resolution = getattr(review, action)(session, actor=actor, **kwargs)
    except review.ReviewError as exc:
        session.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    session.commit()
    return _resolution(resolution)


@router.post("/admin/review/approve", response_model=ResolutionOut)
def approve_resolution(body: Decision, actor: AdminActor, session: DbSession) -> ResolutionOut:
    return _decide("approve", session, actor, resolution_id=body.resolution_id, note=body.note)


@router.post("/admin/review/reject", response_model=ResolutionOut)
def reject_resolution(body: Decision, actor: AdminActor, session: DbSession) -> ResolutionOut:
    return _decide("reject", session, actor, resolution_id=body.resolution_id, note=body.note)


@router.post("/admin/review/corrections", response_model=ResolutionOut)
def correct_mention(body: Correction, actor: AdminActor, session: DbSession) -> ResolutionOut:
    return _decide("correct", session, actor, mention_id=body.mention_id, target_type=body.target_type,
                   target_id=body.target_id, target_path=body.target_path, note=body.note)  # fmt: skip


@router.post("/admin/ground")
def ground_document(
    actor: AdminActor,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    file: Annotated[UploadFile, File(description="PDF, DOCX, HTML or TXT of one legal document")],
    source_url: Annotated[str | None, Form()] = None,
    dry_run: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    """Run the grounding pipeline on an upload. Dry run by default: every stage runs, nothing is stored."""
    try:
        media_type = media_type_for(file.filename or "", file.content_type)
    except UnsupportedFormatError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "empty file or file too large")
    ensure_default_sources(session)
    raw = RawInput(MANUAL_SOURCE_ID, [RawPart(data, media_type, file.filename or "upload", source_url)], source_url)
    report = GroundingPipeline(session, RawStore(settings.raw_store_dir)).run(raw, actor=actor, dry_run=dry_run)
    if dry_run:
        session.rollback()  # not even the source observation is kept
    else:
        session.commit()
    return report.summary() | {"dry_run": dry_run, "stored": asdict(report.stored) if report.stored else None}
