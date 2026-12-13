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

from vietlaw.db.base import ID, ID_LENGTH, Base, TimestampMixin, str_enum
from vietlaw.db.enums import (
    ApplicabilityCondition,
    AuthorityLevel,
    ChangeKind,
    ChunkChange,
    CitationContextKind,
    CitationOutcome,
    CitationStatus,
    ConceptMatchKind,
    DocumentRole,
    DocumentType,
    EntityType,
    EvidenceRole,
    FactStatus,
    FactType,
    FeedbackKind,
    IndexStatus,
    LegalStatus,
    MonitoringStatus,
    ObservationStatus,
    ProposalKind,
    ProposalStatus,
    ProvisionType,
    PublicationKind,
    RelationshipType,
    ResolutionMethod,
    ReviewDecision,
    SourceType,
    TemporalCertainty,
    TermScopeKind,
    TrustLevel,
    UpdateJobStatus,
    VersionPolicy,
    VersionStatus,
    WorkflowStage,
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
    # Rank matters for validation: a lower-ranked authority cannot repeal a higher one's document (V-R1).
    authority_level: Mapped[AuthorityLevel] = mapped_column(
        str_enum(AuthorityLevel), server_default=AuthorityLevel.UNKNOWN.value
    )
    parent_authority_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_authorities.id"))


class LegalWork(TimestampMixin, Base):
    """A legal instrument across its whole lifecycle (e.g. 'Bộ luật Lao động')."""

    __tablename__ = "legal_works"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    canonical_title: Mapped[str] = mapped_column(sa.Text)
    document_type: Mapped[DocumentType] = mapped_column(str_enum(DocumentType))
    issuing_authority_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_authorities.id"))
    aliases: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    legal_area: Mapped[str | None] = mapped_column(sa.String(255))
    # The normalised key that decides "is this the same instrument?" (ontology.identity.work_identity_key).
    # Central documents: type + number root; local documents: issuer + type + number root, because the same
    # local number recurs in every province. NULL = identity not established yet (validation rule V-I2).
    identity_key: Mapped[str | None] = mapped_column(sa.String(ID_LENGTH), unique=True)
    identity_method: Mapped[str | None] = mapped_column(sa.String(50))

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
    # Where effective_date came from: stated in the text, only reported by the source page, conflicting, unknown.
    effective_date_certainty: Mapped[TemporalCertainty] = mapped_column(
        str_enum(TemporalCertainty, constraint_name="effective_date_certainty"),
        server_default=TemporalCertainty.UNRESOLVED.value,
    )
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
    # How sure we are of valid_from / valid_to (e.g. CONFLICTING when the gazette page and the text disagree).
    temporal_certainty: Mapped[TemporalCertainty] = mapped_column(
        str_enum(TemporalCertainty, constraint_name="temporal_certainty"),
        server_default=TemporalCertainty.STATED.value,
    )
    # Light bitemporality (O-3): when we recorded this row, how it was built, and the row that corrects it.
    # superseded_record_id is about our records (a corrected rebuild), not legal succession (that is valid_to).
    recorded_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    build_method: Mapped[str | None] = mapped_column(sa.String(100))
    superseded_record_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_versions.id"))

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
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)
    # The date written in the text, which can differ from effective_date.
    mentioned_date: Mapped[dt.date | None]
    # Which provisions the edge touches, e.g. {"paths": ["dieu-2/khoan-3"]}; required for PARTIALLY_REPEALS.
    scope: Mapped[dict[str, Any] | None]
    recorded_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    reviewed_by: Mapped[str | None] = mapped_column(sa.String(255))
    reviewed_at: Mapped[dt.datetime | None]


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


class SourceObservation(Base):
    """Append-only: each time a source listing showed a document, and what fetching it returned."""

    __tablename__ = "source_observations"
    __table_args__ = (sa.Index("ix_source_observations_source_url", "source_id", "url"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_sources.id"))
    url: Mapped[str] = mapped_column(sa.Text)
    observed_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())  # listing seen
    fetched_at: Mapped[dt.datetime | None]  # bytes retrieved
    http_status: Mapped[int | None]
    raw_hash: Mapped[str | None] = mapped_column(HASH)
    listing_payload: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    legal_document_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_documents.id"))
    # M6 raw-source preservation: the source's own identifier, what happened, and where the bytes are kept.
    source_identifier: Mapped[str | None] = mapped_column(sa.Text)
    status: Mapped[ObservationStatus | None] = mapped_column(str_enum(ObservationStatus))
    raw_uri: Mapped[str | None] = mapped_column(sa.Text)
    content_hash: Mapped[str | None] = mapped_column(HASH)  # normalized text, once parsed
    error: Mapped[str | None] = mapped_column(sa.Text)


class EvidenceSpan(Base):
    """A pointer to the exact source text that supports a fact."""

    __tablename__ = "evidence_spans"
    __table_args__ = (
        sa.CheckConstraint("char_start IS NULL OR (char_start >= 0 AND char_end > char_start)", name="offsets"),
        sa.UniqueConstraint(
            "legal_document_id",
            "provision_id",
            "char_start",
            "char_end",
            "quote_hash",
            name="uq_evidence_spans_location",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    legal_document_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_documents.id"), index=True)
    provision_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    raw_hash: Mapped[str | None] = mapped_column(HASH)  # hash of the text the offsets refer to
    char_start: Mapped[int | None]
    char_end: Mapped[int | None]
    quote: Mapped[str] = mapped_column(sa.Text)
    quote_hash: Mapped[str] = mapped_column(HASH)
    extractor: Mapped[str] = mapped_column(sa.String(100))
    extracted_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())


class FactEvidence(Base):
    """GROUNDED_BY: links any fact to the evidence spans that support (or contradict) it."""

    __tablename__ = "fact_evidence"
    __table_args__ = (sa.Index("ix_fact_evidence_fact", "fact_type", "fact_id"),)

    fact_type: Mapped[FactType] = mapped_column(str_enum(FactType), primary_key=True)
    fact_id: Mapped[str] = mapped_column(ID, primary_key=True)
    evidence_span_id: Mapped[str] = mapped_column(
        sa.ForeignKey("evidence_spans.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[EvidenceRole] = mapped_column(str_enum(EvidenceRole), server_default=EvidenceRole.PRIMARY.value)


class CitationMention(TimestampMixin, Base):
    """A string in a provision's text that refers to law. What it means is a separate fact (CitationResolution)."""

    __tablename__ = "citation_mentions"
    __table_args__ = (
        sa.CheckConstraint("char_start IS NULL OR (char_start >= 0 AND char_end > char_start)", name="offsets"),
        sa.UniqueConstraint(
            "from_provision_id",
            "char_start",
            "char_end",
            "raw_text",
            "target_key",
            name="uq_citation_mentions_location",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    from_provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    char_start: Mapped[int | None]
    char_end: Mapped[int | None]
    raw_text: Mapped[str] = mapped_column(sa.Text)
    context_kind: Mapped[CitationContextKind] = mapped_column(str_enum(CitationContextKind))
    parser_version: Mapped[str] = mapped_column(sa.String(100))
    # One mention per cited target. "các khoản 1, 2 và 3 Điều 36" is one surface string (kept whole in raw_text)
    # and three mentions; target_key is the canonical single reference, e.g. "self|dieu-36/khoan-2".
    target_key: Mapped[str] = mapped_column(sa.String(500), server_default="")
    # The parsed citation: instrument (type, number, name, issuer, date text), article/clause/point, flags.
    normalized: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    outcome: Mapped[CitationOutcome | None] = mapped_column(str_enum(CitationOutcome))
    resolver_version: Mapped[str | None] = mapped_column(sa.String(100))
    resolved_at: Mapped[dt.datetime | None]


class CitationResolution(TimestampMixin, Base):
    """One candidate meaning of a mention. Several may exist per mention, ranked; at most one is selected."""

    __tablename__ = "citation_resolutions"
    __table_args__ = (
        _confidence_check("confidence"),
        sa.UniqueConstraint(
            "mention_id",
            "target_entity_type",
            "target_entity_id",
            "target_path",
            name="uq_citation_resolutions_target",
            postgresql_nulls_not_distinct=True,
        ),
        # At most one selected resolution per mention.
        sa.Index("uq_citation_resolutions_selected", "mention_id", unique=True, postgresql_where=sa.text("selected")),
        sa.Index("ix_citation_resolutions_target", "target_entity_type", "target_entity_id"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    mention_id: Mapped[str] = mapped_column(sa.ForeignKey("citation_mentions.id", ondelete="CASCADE"))
    target_entity_type: Mapped[EntityType] = mapped_column(str_enum(EntityType))
    target_entity_id: Mapped[str] = mapped_column(ID)
    target_path: Mapped[str | None] = mapped_column(sa.String(500))  # e.g. "dieu-101/khoan-3"
    version_policy: Mapped[VersionPolicy] = mapped_column(str_enum(VersionPolicy))
    resolved_as_of: Mapped[dt.date | None]
    method: Mapped[ResolutionMethod] = mapped_column(str_enum(ResolutionMethod))
    confidence: Mapped[float] = mapped_column(server_default="1.0")
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)
    rank: Mapped[int] = mapped_column(server_default="1")
    selected: Mapped[bool] = mapped_column(server_default=sa.false())
    recorded_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    # Why this candidate: one line per resolution step ("instrument: same document", "version in force on ...").
    reasons: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    evidence_text: Mapped[str | None] = mapped_column(sa.Text)  # the target provision's text, as matched
    resolver_version: Mapped[str | None] = mapped_column(sa.String(100))
    reviewed_by: Mapped[str | None] = mapped_column(sa.String(255))
    reviewed_at: Mapped[dt.datetime | None]
    review_note: Mapped[str | None] = mapped_column(sa.Text)


class LegalTerm(TimestampMixin, Base):
    """A term defined in one provision. Identity is (label, defining provision), never the label alone."""

    __tablename__ = "legal_terms"
    __table_args__ = (
        sa.UniqueConstraint("normalized_label", "defining_provision_id"),
        sa.Index("ix_legal_terms_normalized_label", "normalized_label"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    label: Mapped[str] = mapped_column(sa.String(500))
    normalized_label: Mapped[str] = mapped_column(sa.String(500))
    definition_text: Mapped[str] = mapped_column(sa.Text)
    defining_provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)
    scope_kind: Mapped[TermScopeKind] = mapped_column(str_enum(TermScopeKind))
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)
    method: Mapped[str] = mapped_column(sa.String(100))


class LegalConcept(TimestampMixin, Base):
    """A cross-document concept (SKOS-like) that groups terms with the same meaning."""

    __tablename__ = "legal_concepts"

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    pref_label: Mapped[str] = mapped_column(sa.String(500), unique=True)
    alt_labels: Mapped[list[str]] = mapped_column(server_default=sa.text("'[]'::jsonb"))
    broader_concept_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_concepts.id"))
    legal_area: Mapped[str | None] = mapped_column(sa.String(255))
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)


class TermConcept(Base):
    __tablename__ = "term_concepts"

    term_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_terms.id", ondelete="CASCADE"), primary_key=True)
    concept_id: Mapped[str] = mapped_column(
        sa.ForeignKey("legal_concepts.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    match_kind: Mapped[ConceptMatchKind] = mapped_column(str_enum(ConceptMatchKind))
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)
    method: Mapped[str] = mapped_column(sa.String(100))


class ApplicabilityRule(TimestampMixin, Base):
    """A transition rule: which facts a provision (or an older version) still governs. Surfaced, not applied (O-4)."""

    __tablename__ = "applicability_rules"
    __table_args__ = (
        sa.CheckConstraint(
            "fact_date_before IS NULL OR fact_date_from IS NULL OR fact_date_before > fact_date_from",
            name="fact_window",
        ),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)
    provision_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_provisions.id"), index=True)  # the rule's text
    applies_to_work_id: Mapped[str] = mapped_column(sa.ForeignKey("legal_works.id"), index=True)
    condition_kind: Mapped[ApplicabilityCondition] = mapped_column(str_enum(ApplicabilityCondition))
    condition_text: Mapped[str] = mapped_column(sa.Text)
    fact_date_from: Mapped[dt.date | None]
    fact_date_before: Mapped[dt.date | None]
    governing_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("legal_versions.id"))
    status: Mapped[FactStatus] = mapped_column(str_enum(FactStatus), server_default=FactStatus.CANDIDATE.value)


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
    # Incremental builds (M6): the text and payload this member was indexed with, and what the build did.
    content_hash: Mapped[str | None] = mapped_column(HASH)
    metadata_hash: Mapped[str | None] = mapped_column(HASH)
    change: Mapped[ChunkChange | None] = mapped_column(str_enum(ChunkChange))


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
    source_observation_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("source_observations.id"))
    approved_by: Mapped[str | None] = mapped_column(sa.String(255))
    approved_at: Mapped[dt.datetime | None]
    approval_note: Mapped[str | None] = mapped_column(sa.Text)
    error: Mapped[str | None] = mapped_column(sa.Text)
    completed_at: Mapped[dt.datetime | None]
    # Workflow reliability (M6). The idempotency key makes a repeated event map to the same job.
    idempotency_key: Mapped[str | None] = mapped_column(HASH, unique=True)
    trigger: Mapped[str | None] = mapped_column(sa.String(40))  # manual | upload | monitor | schedule | directory
    stage: Mapped[WorkflowStage | None] = mapped_column(str_enum(WorkflowStage))  # next stage to run
    attempts: Mapped[int] = mapped_column(server_default="0")  # attempts of the current stage
    next_attempt_at: Mapped[dt.datetime | None]
    # Completed stages, their outputs (parse/grounding reports, change set), and the status to resume from.
    checkpoint: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    lease_owner: Mapped[str | None] = mapped_column(sa.String(255))
    lease_until: Mapped[dt.datetime | None]
    # Hash of what the staged evaluation would publish; approval publishes only this exact plan.
    plan_fingerprint: Mapped[str | None] = mapped_column(HASH)


class UpdateJobEvent(Base):
    """Append-only trace of one update job: every stage start, success, failure, retry and decision."""

    __tablename__ = "update_job_events"
    __table_args__ = (sa.UniqueConstraint("update_job_id", "seq"),)

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    update_job_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("update_jobs.id", ondelete="CASCADE"))
    seq: Mapped[int]
    stage: Mapped[str] = mapped_column(sa.String(40))
    event: Mapped[str] = mapped_column(sa.String(40))  # started | completed | failed | retry_scheduled | ...
    attempt: Mapped[int] = mapped_column(server_default="0")
    status: Mapped[str] = mapped_column(sa.String(40))  # job status after the event
    duration_ms: Mapped[float | None]
    detail: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    trace_id: Mapped[str | None] = mapped_column(sa.String(64))
    occurred_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())


class UpdateReview(Base):
    """Approval history: every human decision on an update job, with the plan and evaluation it was based on."""

    __tablename__ = "update_reviews"

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    update_job_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("update_jobs.id"), index=True)
    decision: Mapped[ReviewDecision] = mapped_column(str_enum(ReviewDecision))
    actor: Mapped[str] = mapped_column(sa.String(255))
    note: Mapped[str | None] = mapped_column(sa.Text)
    plan_fingerprint: Mapped[str | None] = mapped_column(HASH)
    evaluation_digest: Mapped[str | None] = mapped_column(HASH)  # hash of the validation report shown
    outcome: Mapped[str | None] = mapped_column(sa.String(40))  # e.g. released, superseded, rejected
    occurred_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())


class PublicationEvent(Base):
    """History of what production served: each publish and rollback, never deleted."""

    __tablename__ = "publication_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[PublicationKind] = mapped_column(str_enum(PublicationKind))
    update_job_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("update_jobs.id"), index=True)
    index_version_id: Mapped[str] = mapped_column(sa.ForeignKey("index_versions.id"))
    previous_index_version_id: Mapped[str | None] = mapped_column(sa.ForeignKey("index_versions.id"))
    actor: Mapped[str] = mapped_column(sa.String(255))
    note: Mapped[str | None] = mapped_column(sa.Text)
    plan_fingerprint: Mapped[str | None] = mapped_column(HASH)
    # Dataset changes made visible (or reverted): versions activated, closed, drafted, reopened.
    dataset: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    occurred_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())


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


class Feedback(Base):
    """One piece of user feedback on an answer (M7). Free text is redacted before it is stored."""

    __tablename__ = "feedback"
    __table_args__ = (sa.Index("ix_feedback_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    actor: Mapped[str] = mapped_column(sa.String(255))
    kind: Mapped[FeedbackKind] = mapped_column(str_enum(FeedbackKind))
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("agent_runs.id", ondelete="SET NULL"), index=True)
    question: Mapped[str | None] = mapped_column(sa.Text)
    as_of: Mapped[dt.date | None]
    # What the feedback points at; plain strings, so feedback about something not in the corpus can be stored.
    provision_id: Mapped[str | None] = mapped_column(ID)
    version_id: Mapped[str | None] = mapped_column(ID)
    document_number: Mapped[str | None] = mapped_column(sa.String(255))
    expected: Mapped[str | None] = mapped_column(sa.Text)  # what the user says is right
    comment: Mapped[str | None] = mapped_column(sa.Text)
    details: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))


class ImprovementProposal(Base):
    """A reviewable suggestion generated from feedback. Approving it records the decision and changes nothing
    else: a maintainer carries the change out through the workflow named in ``payload.suggested_action``."""

    __tablename__ = "improvement_proposals"
    __table_args__ = (sa.Index("ix_improvement_proposals_status", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    feedback_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("feedback.id", ondelete="CASCADE"), index=True)
    kind: Mapped[ProposalKind] = mapped_column(str_enum(ProposalKind))
    status: Mapped[ProposalStatus] = mapped_column(
        str_enum(ProposalStatus), server_default=ProposalStatus.PROPOSED.value
    )
    title: Mapped[str] = mapped_column(sa.String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(server_default=sa.text("'{}'::jsonb"))
    reviewed_by: Mapped[str | None] = mapped_column(sa.String(255))
    reviewed_at: Mapped[dt.datetime | None]
    review_note: Mapped[str | None] = mapped_column(sa.Text)
