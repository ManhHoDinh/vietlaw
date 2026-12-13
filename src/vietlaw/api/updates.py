"""Source monitoring and update proposals (FR-17, FR-24, FR-25).

Reading sources, update jobs and index versions is public. Everything that changes state (checking a source,
uploading a document as a proposal, approving, rejecting, rolling back) needs the admin token, and every such
action is written to the audit log by the update service.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import asdict
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field

from vietlaw.api.deps import AdminActor, DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import UpdateJobStatus
from vietlaw.ingest.extract import UnsupportedFormatError, media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.sources import congbao
from vietlaw.sources.adapters import AdapterError, adapter_for
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources
from vietlaw.update import monitor
from vietlaw.update.service import UpdateError, UpdateService
from vietlaw.update.workflow import WorkflowBusyError, job_preview, job_trace, publication_history

router = APIRouter(tags=["updates"])

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class SourceOut(BaseModel):
    id: str
    name: str
    url: str | None
    source_type: str
    trust_level: str
    enabled: bool
    monitoring_status: str
    monitoring_strategy: dict[str, Any]
    last_checked_at: dt.datetime | None
    last_success_at: dt.datetime | None
    consecutive_failures: int
    last_error: str | None


class CheckOut(BaseModel):
    source_id: str
    listed: int
    already_known: int
    proposed: list[str]
    left_for_next_check: int
    errors: list[str]


class UpdateSummary(BaseModel):
    id: uuid.UUID
    source_id: str
    status: str
    change_kind: str | None
    discovered_at: dt.datetime
    discovered_url: str | None
    completed_at: dt.datetime | None
    error: str | None


class UpdateDetail(UpdateSummary):
    stage: str | None = None
    trigger: str | None = None
    attempts: int = 0
    next_attempt_at: dt.datetime | None = None
    plan_fingerprint: str | None = None
    discovered_document_id: str | None
    previous_document_id: str | None
    previous_version_id: str | None
    proposed_version_id: str | None
    previous_hash: str | None
    new_hash: str | None
    diff: dict[str, Any] | None
    impact_report: dict[str, Any] | None
    validation_report: dict[str, Any] | None
    staged_index_version_id: str | None
    approved_by: str | None
    approved_at: dt.datetime | None
    approval_note: str | None
    audit: list[dict[str, Any]]


class DecisionBody(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class IndexVersionOut(BaseModel):
    id: str
    status: str
    created_at: dt.datetime
    released_at: dt.datetime | None
    parent_index_version_id: str | None
    embedding_model_version: str
    chunking_version: str
    build_stats: dict[str, Any]
    approved_by: str | None


def _summary(job: m.UpdateJob) -> UpdateSummary:
    return UpdateSummary(
        id=job.id, source_id=job.source_id, status=job.status.value,
        change_kind=job.change_kind.value if job.change_kind else None, discovered_at=job.discovered_at,
        discovered_url=job.discovered_url, completed_at=job.completed_at, error=job.error,
    )  # fmt: skip


def _detail(session: DbSession, job: m.UpdateJob) -> UpdateDetail:
    audit = session.scalars(
        sa.select(m.AuditLog).where(m.AuditLog.update_job_id == job.id).order_by(m.AuditLog.id)
    ).all()
    return UpdateDetail(
        **_summary(job).model_dump(),
        stage=job.stage.value if job.stage else None,
        trigger=job.trigger,
        attempts=job.attempts,
        next_attempt_at=job.next_attempt_at,
        plan_fingerprint=job.plan_fingerprint,
        discovered_document_id=job.discovered_document_id,
        previous_document_id=job.previous_document_id,
        previous_version_id=job.previous_version_id,
        proposed_version_id=job.proposed_version_id,
        previous_hash=job.previous_hash,
        new_hash=job.new_hash,
        diff=job.diff,
        impact_report=job.impact_report,
        validation_report=job.validation_report,
        staged_index_version_id=job.staged_index_version_id,
        approved_by=job.approved_by,
        approved_at=job.approved_at,
        approval_note=job.approval_note,
        audit=[
            {"at": a.occurred_at.isoformat(), "actor": a.actor, "action": a.action, "details": a.details} for a in audit
        ],
    )


def _service(session: DbSession, settings: Settings) -> UpdateService:
    embedder = get_embedder(settings)
    if embedder is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the embedding model is not installed on this server")
    return UpdateService(session, RawStore(settings.raw_store_dir), get_qdrant(settings), embedder, settings)


def _job(session: DbSession, job_id: uuid.UUID) -> m.UpdateJob:
    job = session.get(m.UpdateJob, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"update {job_id} not found")
    return job


@router.get("/sources", response_model=list[SourceOut])
def list_sources(session: DbSession) -> list[SourceOut]:
    sources = session.scalars(sa.select(m.LegalSource).order_by(m.LegalSource.id)).all()
    return [
        SourceOut(
            id=s.id,
            name=s.name,
            url=s.url,
            source_type=s.source_type.value,
            trust_level=s.trust_level.value,
            enabled=s.enabled,
            monitoring_status=s.monitoring_status.value,
            monitoring_strategy=s.monitoring_strategy,
            last_checked_at=s.last_checked_at,
            last_success_at=s.last_success_at,
            consecutive_failures=s.consecutive_failures,
            last_error=s.last_error,
        )
        for s in sources
    ]


@router.post("/admin/sources/{source_id}/check", response_model=CheckOut)
def check_source(
    source_id: str,
    actor: AdminActor,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> CheckOut:
    """Read the source's listings now and turn each new document into an update proposal."""
    service = _service(session, settings)
    try:
        with congbao.CongBaoClient() as client:
            report = monitor.check_source(
                session, source_id, client, service, actor=actor, limit=settings.update_max_new_per_check
            )
    except monitor.MonitorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    session.commit()
    return CheckOut(
        source_id=report.source_id, listed=report.listed, already_known=report.already_known,
        proposed=report.proposed, left_for_next_check=report.left_for_next_check, errors=report.errors,
    )  # fmt: skip


@router.post("/admin/updates", response_model=UpdateDetail, status_code=status.HTTP_201_CREATED)
def propose_upload(
    actor: AdminActor,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    file: Annotated[UploadFile, File(description="PDF, DOCX, HTML or TXT of one legal document")],
    source_url: Annotated[str | None, Form(description="Where the file came from, for provenance")] = None,
) -> UpdateDetail:
    """Propose an update from an uploaded document. Nothing changes until the proposal is approved."""
    try:
        media_type = media_type_for(file.filename or "", file.content_type)
    except UnsupportedFormatError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"file exceeds {MAX_UPLOAD_BYTES} bytes")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "empty file")
    ensure_default_sources(session)
    raw = RawInput(MANUAL_SOURCE_ID, [RawPart(data, media_type, file.filename or "upload", source_url)], source_url)
    job = _service(session, settings).propose(raw, actor=actor)
    session.commit()
    return _detail(session, job)


@router.get("/updates", response_model=list[UpdateSummary])
def list_updates(
    session: DbSession,
    status_filter: Annotated[UpdateJobStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[UpdateSummary]:
    statement = sa.select(m.UpdateJob).order_by(m.UpdateJob.discovered_at.desc()).limit(limit)
    if status_filter is not None:
        statement = statement.where(m.UpdateJob.status == status_filter)
    return [_summary(job) for job in session.scalars(statement).all()]


@router.get("/updates/{job_id}", response_model=UpdateDetail)
def get_update(job_id: uuid.UUID, session: DbSession) -> UpdateDetail:
    """A proposal with its diff, impact report, gate results and audit trail."""
    return _detail(session, _job(session, job_id))


def _decide(
    job_id: uuid.UUID, body: DecisionBody, actor: str, session: DbSession, settings: Settings, action: str
) -> UpdateDetail:
    _job(session, job_id)
    service = _service(session, settings)
    try:
        if action == "approve":
            job = service.approve(job_id, actor=actor, note=body.note)
        elif action == "reject":
            job = service.reject(job_id, actor=actor, note=body.note)
        elif action == "resume":
            job = service.resume(job_id, actor=actor, note=body.note)
        else:
            job = service.rollback(job_id, actor=actor, note=body.note)
    except UpdateError as exc:  # includes WorkflowBusyError: another worker holds the job
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.commit()
    return _detail(session, job)


@router.post("/admin/updates/{job_id}/approve", response_model=UpdateDetail)
def approve_update(
    job_id: uuid.UUID, body: DecisionBody, actor: AdminActor, session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> UpdateDetail:  # fmt: skip
    """Apply the proposal, re-run the release gates, and release the new index if they pass."""
    return _decide(job_id, body, actor, session, settings, "approve")


@router.post("/admin/updates/{job_id}/reject", response_model=UpdateDetail)
def reject_update(
    job_id: uuid.UUID, body: DecisionBody, actor: AdminActor, session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> UpdateDetail:  # fmt: skip
    return _decide(job_id, body, actor, session, settings, "reject")


@router.post("/admin/updates/{job_id}/rollback", response_model=UpdateDetail)
def rollback_update(
    job_id: uuid.UUID, body: DecisionBody, actor: AdminActor, session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> UpdateDetail:  # fmt: skip
    """Put the previous index back in production and reopen the versions this update had ended."""
    return _decide(job_id, body, actor, session, settings, "rollback")


@router.post("/admin/updates/{job_id}/resume", response_model=UpdateDetail)
def resume_update(
    job_id: uuid.UUID, body: DecisionBody, actor: AdminActor, session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> UpdateDetail:  # fmt: skip
    """Restart a dead-lettered or parked job at the stage that failed (fetched bytes and embeddings are reused)."""
    return _decide(job_id, body, actor, session, settings, "resume")


@router.get("/updates/{job_id}/trace")
def get_update_trace(job_id: uuid.UUID, session: DbSession) -> list[dict[str, Any]]:
    """Every stage event of the job: start, completion, failure, retry, decision (oldest first)."""
    _job(session, job_id)
    return job_trace(session, job_id)


@router.get("/updates/{job_id}/preview")
def get_update_preview(job_id: uuid.UUID, session: DbSession) -> dict[str, Any]:
    """What a reviewer reads before deciding: change levels, diff, impact, evaluation, approvals, publications."""
    return job_preview(session, _job(session, job_id))


@router.get("/publications")
def list_publications(session: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict[str, Any]]:
    """History of what production served: every publish and rollback."""
    return publication_history(session, limit)


@router.post("/admin/sources/{source_id}/run")
def run_source(
    source_id: str,
    actor: AdminActor,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    execute: Annotated[bool, Query(alias="run", description="run new jobs up to the approval gate")] = True,
) -> dict[str, Any]:
    """Manual trigger for an adapter-backed source: discover, submit idempotent events, stage what is new."""
    source = session.get(m.LegalSource, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"source {source_id} not found")
    service = _service(session, settings)
    try:
        adapter = adapter_for(source)
    except AdapterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    try:
        report = monitor.run_source(session, adapter, service, actor=actor, limit=settings.update_max_new_per_check,
                                    trigger="manual", run=execute)  # fmt: skip
    except monitor.MonitorError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    finally:
        adapter.close()
    session.commit()
    return asdict(report)


@router.post("/admin/updates/process", response_model=list[UpdateSummary])
def process_updates(
    actor: AdminActor, session: DbSession, settings: Annotated[Settings, Depends(get_app_settings)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> list[UpdateSummary]:  # fmt: skip
    """Worker step: run queued jobs and parked retries whose time has come."""
    try:
        jobs = _service(session, settings).process_due(actor=actor, limit=limit)
    except WorkflowBusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.commit()
    return [_summary(job) for job in jobs]


@router.get("/index/versions", response_model=list[IndexVersionOut])
def list_index_versions(session: DbSession) -> list[IndexVersionOut]:
    rows = session.scalars(sa.select(m.IndexVersion).order_by(m.IndexVersion.created_at.desc())).all()
    return [
        IndexVersionOut(
            id=r.id,
            status=r.status.value,
            created_at=r.created_at,
            released_at=r.released_at,
            parent_index_version_id=r.parent_index_version_id,
            embedding_model_version=r.embedding_model_version,
            chunking_version=r.chunking_version,
            build_stats=r.build_stats,
            approved_by=r.approved_by,
        )
        for r in rows
    ]
