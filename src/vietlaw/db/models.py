"""Relational model for the legal ontology, temporal versions, index versions, and the update audit trail.

Design rules (see docs/ARCHITECTURE.md §2):
- IDs are stable and independent of text; content hashes live in separate columns.
- Versions and provisions are never overwritten: a new state is a new row, the old one gets ``valid_to``.
- Every node and edge keeps provenance (source document, evidence, confidence).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from vietlaw.db.base import ID, Base, TimestampMixin, str_enum
from vietlaw.db.enums import (
    ChangeKind,
    CitationStatus,
    DocumentRole,
    DocumentType,
    EntityType,
    IndexStatus,
    LegalStatus,
    MonitoringStatus,
    ProvisionType,
    RelationshipType,
    SourceType,
    TrustLevel,
    UpdateJobStatus,
    VersionStatus,
)

HASH = sa.String(71)  # "sha256:" + 64 hex chars


def _confidence_check(column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} >= 0 AND {column} <= 1", name=f"{column}_range")


class LegalSource(TimestampMixin, Base):
    __tablename__ = "legal_sources"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(255))
    url: Mapped[str | None] = mapped_column(sa.Text)
    source_type: Mapped[SourceType] = mapped_column(str_enum(SourceType))
    trust_level: Mapped[TrustLevel] = mapped_column(str_enum(TrustLevel))
    enabled: Mapped[bool] = mapped_column(server_default=sa.true())
    monitoring_strategy: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    monitoring_status: Mapped[MonitoringStatus] = mapped_column(
        str_enum(MonitoringStatus), server_default=MonitoringStatus.ACTIVE.value
    )
    # Hostnames the fetcher may contact for this source (FR-25 allowlist).
    allowed_hosts: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    last_checked_at: Mapped[dt.datetime | None]
    last_success_at: Mapped[dt.datetime | None]
    consecutive_failures: Mapped[int] = mapped_column(server_default="0")
    last_error: Mapped[str | None] = mapped_column(sa.Text)


class LegalAuthority(TimestampMixin, Base):
    __tablename__ = "legal_authorities"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(500), unique=True)
    aliases: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))


class LegalWork(TimestampMixin, Base):
    """A legal instrument across its whole lifecycle (e.g. 'Bộ luật Lao động')."""

    __tablename__ = "legal_works"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    canonical_title: Mapped[str] = mapped_column(sa.Text)
    document_type: Mapped[DocumentType] = mapped_column(str_enum(DocumentType))
    issuing_authority_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_authorities.id"))
    aliases: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    legal_area: Mapped[str | None] = mapped_column(sa.String(255))

    documents: Mapped[list[LegalDocument]] = relationship(back_populates="legal_work")
    versions: Mapped[list[LegalVersion]] = relationship(back_populates="legal_work")


class LegalDocument(TimestampMixin, Base):
    """A concrete publication: an original text, an amending document, or a consolidated text."""

    __tablename__ = "legal_documents"
    __table_args__ = (
        sa.UniqueConstraint("source_id", "content_hash"),
        _confidence_check("identity_confidence"),
        sa.CheckConstraint(
            "expiration_date IS NULL OR effective_date IS NULL OR expiration_date > effective_date",
            name="expiration_after_effective",
        ),
        sa.Index("ix_legal_documents_document_number", "document_number"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    # Nullable: identity resolution may be uncertain, in which case the document waits for review (FR-3).
    legal_work_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_works.id"), index=True)
    document_number: Mapped[str | None] = mapped_column(sa.String(100))
    title: Mapped[str] = mapped_column(sa.Text)
    document_type: Mapped[DocumentType] = mapped_column(str_enum(DocumentType))
    document_role: Mapped[DocumentRole] = mapped_column(str_enum(DocumentRole))
    issuing_authority_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_authorities.id"))

    # Temporal facts are kept distinct; none is inferred from another (FR-5).
    promulgation_date: Mapped[dt.date | None]
    publication_date: Mapped[dt.date | None]
    effective_date: Mapped[dt.date | None]
    expiration_date: Mapped[dt.date | None]
    status: Mapped[LegalStatus] = mapped_column(str_enum(LegalStatus), server_default=LegalStatus.UNKNOWN.value)

    # Provenance.
    source_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_sources.id"))
    source_url: Mapped[str | None] = mapped_column(sa.Text)
    raw_uri: Mapped[str | None] = mapped_column(sa.Text)  # where the original bytes are stored
    raw_media_type: Mapped[str | None] = mapped_column(sa.String(100))
    content_hash: Mapped[str] = mapped_column(HASH)  # hash of normalized full text
    raw_hash: Mapped[str | None] = mapped_column(HASH)  # hash of the original bytes
    observed_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())

    identity_confidence: Mapped[float] = mapped_column(server_default="1.0")
    needs_review: Mapped[bool] = mapped_column(server_default=sa.false())
    extra: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))

    legal_work: Mapped[LegalWork | None] = relationship(back_populates="documents")


class LegalVersion(TimestampMixin, Base):
    """The consolidated state of a legal work over ``[valid_from, valid_to)``."""

    __tablename__ = "legal_versions"
    __table_args__ = (
        sa.CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="valid_range"),
        _confidence_check("resolution_confidence"),
        sa.Index("ix_legal_versions_work_validity", "legal_work_id", "valid_from", "valid_to"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    legal_work_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_works.id"))
    version_label: Mapped[str | None] = mapped_column(sa.String(255))
    valid_from: Mapped[dt.date]
    valid_to: Mapped[dt.date | None]  # exclusive; NULL = open-ended
    status: Mapped[VersionStatus] = mapped_column(str_enum(VersionStatus), server_default=VersionStatus.DRAFT.value)
    version_evidence: Mapped[list[Any]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    resolution_confidence: Mapped[float] = mapped_column(server_default="1.0")

    legal_work: Mapped[LegalWork] = relationship(back_populates="versions")
    provisions: Mapped[list[LegalProvision]] = relationship(back_populates="legal_version")


class LegalVersionDocument(Base):
    """Which documents a version was built from (original text, each amendment applied, consolidation)."""

    __tablename__ = "legal_version_documents"

    legal_version_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_versions.id"), primary_key=True)
    legal_document_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_documents.id"), primary_key=True)
    role: Mapped[DocumentRole] = mapped_column(str_enum(DocumentRole))
    ordinal: Mapped[int] = mapped_column(server_default="0")


class LegalProvision(TimestampMixin, Base):
    """A structural node (Phần/Chương/Mục/Điều/Khoản/Điểm) inside one legal version."""

    __tablename__ = "legal_provisions"
    __table_args__ = (
        sa.UniqueConstraint("legal_version_id", "path"),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_from IS NULL OR effective_to > effective_from",
            name="effective_range",
        ),
        sa.Index("ix_legal_provisions_content_hash", "content_hash"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    legal_version_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_versions.id"), index=True)
    parent_provision_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    provision_type: Mapped[ProvisionType] = mapped_column(str_enum(ProvisionType))
    provision_number: Mapped[str | None] = mapped_column(sa.String(50))  # "10", "2", "a", "IV"
    # Structural path within the version, e.g. "chuong-2/dieu-10/khoan-2/diem-a". Stable across versions,
    # so the same path in two versions aligns old and new text.
    path: Mapped[str] = mapped_column(sa.String(500))
    ordinal: Mapped[int]
    heading: Mapped[str | None] = mapped_column(sa.Text)
    exact_text: Mapped[str] = mapped_column(sa.Text)
    content_hash: Mapped[str] = mapped_column(HASH)
    # Provision-level overrides when a provision's effectiveness differs from its version's.
    effective_from: Mapped[dt.date | None]
    effective_to: Mapped[dt.date | None]
    provenance: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))

    legal_version: Mapped[LegalVersion] = relationship(back_populates="provisions")


class LegalRelationship(TimestampMixin, Base):
    """A typed edge in the legal ontology, with the evidence that supports it."""

    __tablename__ = "legal_relationships"
    __table_args__ = (
        _confidence_check("confidence"),
        # Re-processing the same document must not create a second identical edge. NULLs compare equal
        # (PG 15+), so an edge with unknown effective date or source document is still deduplicated.
        sa.UniqueConstraint(
            "source_entity_type",
            "source_entity_id",
            "relationship_type",
            "target_entity_type",
            "target_entity_id",
            "effective_date",
            "source_document_id",
            name="uq_legal_relationships_edge",
            postgresql_nulls_not_distinct=True,
        ),
        sa.Index("ix_legal_relationships_source", "source_entity_type", "source_entity_id"),
        sa.Index("ix_legal_relationships_target", "target_entity_type", "target_entity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_entity_type: Mapped[EntityType] = mapped_column(str_enum(EntityType, constraint_name="source_entity_type"))
    source_entity_id: Mapped[str] = mapped_column(ID)
    relationship_type: Mapped[RelationshipType] = mapped_column(str_enum(RelationshipType))
    target_entity_type: Mapped[EntityType] = mapped_column(str_enum(EntityType, constraint_name="target_entity_type"))
    target_entity_id: Mapped[str] = mapped_column(ID)
    effective_date: Mapped[dt.date | None]
    # The document that establishes this relationship (e.g. the amending law).
    source_document_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_documents.id"))
    evidence: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    confidence: Mapped[float] = mapped_column(server_default="1.0")
    needs_review: Mapped[bool] = mapped_column(server_default=sa.false())
    extracted_by: Mapped[str] = mapped_column(sa.String(100), server_default="manual")  # parser|llm:<model>|manual


class Citation(TimestampMixin, Base):
    """A reference found in a provision's text, and what it resolved to."""

    __tablename__ = "citations"
    __table_args__ = (_confidence_check("confidence"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    from_provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    raw_text: Mapped[str] = mapped_column(sa.Text)
    target_document_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_documents.id"))
    target_provision_path: Mapped[str | None] = mapped_column(sa.String(500))
    status: Mapped[CitationStatus] = mapped_column(str_enum(CitationStatus))
    candidates: Mapped[list[Any]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    confidence: Mapped[float] = mapped_column(server_default="1.0")


class Topic(TimestampMixin, Base):
    __tablename__ = "topics"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(255), unique=True)
    parent_topic_id: Mapped[str | None] = mapped_column(sa.ForeignKey("topics.id"))


class ProvisionTopic(Base):
    __tablename__ = "provision_topics"

    provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), primary_key=True)
    topic_id: Mapped[str] = mapped_column(sa.ForeignKey("topics.id"), primary_key=True)


class LegalChunk(TimestampMixin, Base):
    """A retrieval unit derived deterministically from a provision under one chunking configuration."""

    __tablename__ = "legal_chunks"
    __table_args__ = (
        sa.UniqueConstraint("provision_id", "chunking_version", "chunk_index"),
        sa.Index("ix_legal_chunks_search_vector", "search_vector", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    legal_version_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_versions.id"), index=True)
    chunk_index: Mapped[int] = mapped_column(server_default="0")
    chunk_text: Mapped[str] = mapped_column(sa.Text)  # exact legal text
    embedding_text: Mapped[str] = mapped_column(sa.Text)  # breadcrumb header + exact text, as encoded
    content_hash: Mapped[str] = mapped_column(HASH, index=True)  # hash of embedding_text
    chunking_version: Mapped[str] = mapped_column(sa.String(50))
    char_start: Mapped[int | None]
    char_end: Mapped[int | None]
    token_count: Mapped[int | None]
    # Paths of the provisions whose text this chunk contains, e.g. ["dieu-113/khoan-1", "dieu-113/khoan-2"].
    provision_paths: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    # Accent-stripped, lower-cased embedding_text, so "nghi phep" finds "nghỉ phép".
    search_ascii: Mapped[str] = mapped_column(sa.Text, server_default="")
    # Lexical index over both forms (FR-9). 'simple' config: no stemming or stopwords, which Vietnamese lacks.
    search_vector: Mapped[str] = mapped_column(
        postgresql.TSVECTOR,
        sa.Computed("to_tsvector('simple'::regconfig, embedding_text || ' ' || search_ascii)", persisted=True),
    )


class EmbeddingCache(Base):
    """Embeddings keyed by exact input, model, and prompt: unchanged text is never re-encoded (FR-20)."""

    __tablename__ = "embedding_cache"

    content_hash: Mapped[str] = mapped_column(HASH, primary_key=True)
    embedding_model_version: Mapped[str] = mapped_column(sa.String(255), primary_key=True)
    prompt_name: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    dimension: Mapped[int]
    vector: Mapped[list[float]] = mapped_column(postgresql.ARRAY(sa.REAL))
    created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())


class IndexVersion(TimestampMixin, Base):
    """One build of the retrieval index. Production reads whichever version is RELEASED (via Qdrant alias)."""

    __tablename__ = "index_versions"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    collection_name: Mapped[str] = mapped_column(sa.String(255), unique=True)
    status: Mapped[IndexStatus] = mapped_column(str_enum(IndexStatus), server_default=IndexStatus.BUILDING.value)
    parent_index_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("index_versions.id"))
    embedding_model_version: Mapped[str] = mapped_column(sa.String(255))
    chunking_version: Mapped[str] = mapped_column(sa.String(50))
    retrieval_config: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    build_stats: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    evaluation_report: Mapped[dict[str, Any] | None]
    released_at: Mapped[dt.datetime | None]
    approved_by: Mapped[str | None] = mapped_column(sa.String(255))


class IndexVersionChunk(Base):
    """Membership of chunks in an index version, with the vector point that holds their embedding."""

    __tablename__ = "index_version_chunks"

    index_version_id: Mapped[str] = mapped_column(sa.ForeignKey("index_versions.id"), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_chunks.id"), primary_key=True, index=True)
    vector_id: Mapped[uuid.UUID]
    embedding_reused: Mapped[bool] = mapped_column(server_default=sa.false())


class UpdateJob(TimestampMixin, Base):
    """One pass of the legal update workflow for one discovered document (AC-3)."""

    __tablename__ = "update_jobs"
    __table_args__ = (sa.Index("ix_update_jobs_status", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_sources.id"), index=True)
    status: Mapped[UpdateJobStatus] = mapped_column(str_enum(UpdateJobStatus))
    change_kind: Mapped[ChangeKind | None] = mapped_column(str_enum(ChangeKind))
    discovered_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    discovered_url: Mapped[str | None] = mapped_column(sa.Text)
    discovered_document_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_documents.id"))
    previous_document_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_documents.id"))
    previous_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_versions.id"))
    proposed_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_versions.id"))
    previous_hash: Mapped[str | None] = mapped_column(HASH)
    new_hash: Mapped[str | None] = mapped_column(HASH)
    # The discovered document's raw files in the raw store, kept so an approved proposal can be applied.
    input: Mapped[dict[str, Any] | None]
    diff: Mapped[dict[str, Any] | None]
    impact_report: Mapped[dict[str, Any] | None]
    validation_report: Mapped[dict[str, Any] | None]
    staged_index_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("index_versions.id"))
    approved_by: Mapped[str | None] = mapped_column(sa.String(255))
    approved_at: Mapped[dt.datetime | None]
    approval_note: Mapped[str | None] = mapped_column(sa.Text)
    error: Mapped[str | None] = mapped_column(sa.Text)
    completed_at: Mapped[dt.datetime | None]


class AuditLog(Base):
    """Append-only record of state-changing actions (releases, approvals, rollbacks, source edits)."""

    __tablename__ = "audit_log"
    __table_args__ = (sa.Index("ix_audit_log_entity", "entity_type", "entity_id"),)

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    occurred_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    actor: Mapped[str] = mapped_column(sa.String(255))
    action: Mapped[str] = mapped_column(sa.String(100))
    entity_type: Mapped[str] = mapped_column(sa.String(100))
    entity_id: Mapped[str] = mapped_column(sa.String(255))
    update_job_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("update_jobs.id"))
    details: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))


class AgentRun(Base):
    """One research-agent run: question, outcome, verification, usage (FR-22). Its steps are in agent_steps."""

    __tablename__ = "agent_runs"
    __table_args__ = (sa.Index("ix_agent_runs_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    actor: Mapped[str] = mapped_column(sa.String(255))
    question: Mapped[str] = mapped_column(sa.Text)
    as_of: Mapped[dt.date | None]
    status: Mapped[str] = mapped_column(sa.String(40))
    model: Mapped[str] = mapped_column(sa.String(255))
    prompt_version: Mapped[str] = mapped_column(sa.String(50))
    index_version_id: Mapped[str | None] = mapped_column(sa.String(255))
    answer: Mapped[dict[str, Any] | None]
    verification: Mapped[list[Any]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    usage: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    duration_ms: Mapped[float | None]
    error: Mapped[str | None] = mapped_column(sa.Text)


class AgentStep(Base):
    """One tool call within an agent run, with a compact summary of its result."""

    __tablename__ = "agent_steps"

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int]
    tool: Mapped[str] = mapped_column(sa.String(100))
    args: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    summary: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    duration_ms: Mapped[float]
    error: Mapped[str | None] = mapped_column(sa.Text)
