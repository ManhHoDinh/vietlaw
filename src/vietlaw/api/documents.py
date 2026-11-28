"""Document endpoints: manual upload (admin) and read access to documents, versions, and provisions."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel

from vietlaw.api.deps import AdminActor, DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType
from vietlaw.ingest.extract import UnsupportedFormatError, media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestOutcome, RawInput, RawPart
from vietlaw.legal.temporal import provision_window
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

MAX_UPLOAD_BYTES = 50 * 1024 * 1024

router = APIRouter(tags=["documents"])


class IngestResponse(BaseModel):
    outcome: IngestOutcome
    document_id: str | None
    work_id: str | None
    version_id: str | None
    provisions: int
    relationships: int
    citations: int
    closed_versions: list[str]
    issues: list[str]


class VersionSummary(BaseModel):
    id: str
    valid_from: dt.date
    valid_to: dt.date | None
    status: str


class DocumentSummary(BaseModel):
    id: str
    document_number: str | None
    title: str
    document_type: str
    status: str
    promulgation_date: dt.date | None
    effective_date: dt.date | None
    source_id: str
    source_url: str | None
    needs_review: bool


class DocumentDetail(DocumentSummary):
    legal_work_id: str | None
    content_hash: str
    versions: list[VersionSummary]
    issues: list[str]
    effective_evidence: dict[str, Any] | None


class ProvisionOut(BaseModel):
    id: str
    legal_version_id: str
    provision_type: str
    provision_number: str | None
    path: str
    heading: str | None
    exact_text: str
    parent_provision_id: str | None
    # The provision's own window: a clause may take effect on a different date than its version.
    valid_from: dt.date | None = None
    valid_to: dt.date | None = None


class ProvisionNode(BaseModel):
    id: str
    provision_type: str
    provision_number: str | None
    path: str
    heading: str | None


def _summary(document: m.LegalDocument) -> DocumentSummary:
    return DocumentSummary(
        id=document.id,
        document_number=document.document_number,
        title=document.title,
        document_type=document.document_type.value,
        status=document.status.value,
        promulgation_date=document.promulgation_date,
        effective_date=document.effective_date,
        source_id=document.source_id,
        source_url=document.source_url,
        needs_review=document.needs_review,
    )


@router.post("/admin/documents", response_model=IngestResponse, status_code=status.HTTP_201_CREATED)
def upload_document(
    actor: AdminActor,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    file: Annotated[UploadFile, File(description="PDF, DOCX, HTML or TXT of one legal document")],
    source_url: Annotated[str | None, Form(description="Where the file came from, for provenance")] = None,
) -> IngestResponse:
    """Manual upload. The file is untrusted data: it is parsed, never executed, and kept for inspection."""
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
    result = IngestionService(session, RawStore(settings.raw_store_dir)).ingest(raw, actor=actor)
    session.commit()
    return IngestResponse(
        outcome=result.outcome,
        document_id=result.document_id,
        work_id=result.legal_work_id,
        version_id=result.version_id,
        provisions=result.provisions,
        relationships=result.relationships,
        citations=result.citations,
        closed_versions=result.closed_versions,
        issues=result.issues,
    )


@router.get("/documents", response_model=list[DocumentSummary])
def list_documents(
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentSummary]:
    documents = session.scalars(
        sa.select(m.LegalDocument).order_by(m.LegalDocument.promulgation_date.desc().nulls_last(), m.LegalDocument.id)
        .limit(limit).offset(offset)
    ).all()  # fmt: skip
    return [_summary(document) for document in documents]


@router.get("/documents/{document_id}", response_model=DocumentDetail)
def get_document(document_id: str, session: DbSession) -> DocumentDetail:
    document = session.get(m.LegalDocument, document_id)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"document {document_id!r} not found")
    versions: Sequence[m.LegalVersion] = (
        session.scalars(
            sa.select(m.LegalVersion)
            .where(m.LegalVersion.legal_work_id == document.legal_work_id)
            .order_by(m.LegalVersion.valid_from)
        ).all()
        if document.legal_work_id
        else []
    )
    return DocumentDetail(
        **_summary(document).model_dump(),
        legal_work_id=document.legal_work_id,
        content_hash=document.content_hash,
        versions=[
            VersionSummary(id=v.id, valid_from=v.valid_from, valid_to=v.valid_to, status=v.status.value)
            for v in versions
        ],
        issues=list(document.extra.get("issues", [])),
        effective_evidence=document.extra.get("effective_evidence"),
    )


@router.get("/provisions/{provision_id:path}", response_model=ProvisionOut)
def get_provision(provision_id: str, session: DbSession) -> ProvisionOut:
    provision = session.get(m.LegalProvision, provision_id)
    if provision is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"provision {provision_id!r} not found")
    version = session.get(m.LegalVersion, provision.legal_version_id)
    start, end = provision_window(provision, version) if version else (None, None)
    return ProvisionOut(
        id=provision.id,
        legal_version_id=provision.legal_version_id,
        provision_type=provision.provision_type.value,
        provision_number=provision.provision_number,
        path=provision.path,
        heading=provision.heading,
        exact_text=provision.exact_text,
        parent_provision_id=provision.parent_provision_id,
        valid_from=start,
        valid_to=end,
    )


_OUTLINE_TYPES = (ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION, ProvisionType.ARTICLE)


@router.get("/versions/{version_id}/provisions", response_model=list[ProvisionNode])
def list_version_provisions(version_id: str, session: DbSession) -> list[ProvisionNode]:
    """Outline of one version: parts, chapters, sections and articles in document order (clauses via the article)."""
    if session.get(m.LegalVersion, version_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"version {version_id!r} not found")
    provisions = session.scalars(
        sa.select(m.LegalProvision)
        .where(m.LegalProvision.legal_version_id == version_id, m.LegalProvision.provision_type.in_(_OUTLINE_TYPES))
        .order_by(m.LegalProvision.ordinal)
    ).all()
    return [
        ProvisionNode(
            id=p.id, provision_type=p.provision_type.value, provision_number=p.provision_number, path=p.path,
            heading=p.heading,
        )
        for p in provisions
    ]  # fmt: skip
