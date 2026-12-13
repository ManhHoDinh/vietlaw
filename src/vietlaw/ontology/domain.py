"""Domain models: what services return and accept, independent of the ORM.

Read models (``Work``, ``Version``, ...) are frozen snapshots built from rows. Write commands (``NewWork``, ...)
validate their input *before* anything reaches the database, with messages that say how to fix the input. The
database constraints and triggers are the second line of defence, not the first.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietlaw.db.enums import (
    ApplicabilityCondition,
    AuthorityLevel,
    CitationContextKind,
    DocumentRole,
    DocumentType,
    EntityType,
    EvidenceRole,
    FactStatus,
    LegalStatus,
    ProvisionType,
    RelationshipType,
    ResolutionMethod,
    TemporalCertainty,
    TermScopeKind,
    VersionPolicy,
    VersionStatus,
)
from vietlaw.ontology.vocabulary import check_edge

_READ = ConfigDict(from_attributes=True, frozen=True)
_WRITE = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --- Read models -------------------------------------------------------------------------------------------
class Authority(BaseModel):
    model_config = _READ
    id: str
    name: str
    authority_level: AuthorityLevel
    parent_authority_id: str | None


class Work(BaseModel):
    model_config = _READ
    id: str
    canonical_title: str
    document_type: DocumentType
    issuing_authority_id: str | None
    identity_key: str | None
    identity_method: str | None
    aliases: list[str]
    legal_area: str | None


class Document(BaseModel):
    model_config = _READ
    id: str
    legal_work_id: str | None
    document_number: str | None
    title: str
    document_type: DocumentType
    document_role: DocumentRole
    issuing_authority_id: str | None
    promulgation_date: dt.date | None
    publication_date: dt.date | None
    effective_date: dt.date | None
    effective_date_certainty: TemporalCertainty
    expiration_date: dt.date | None
    status: LegalStatus
    # Provenance: where the bytes came from, when we saw them, and their hashes.
    source_id: str
    source_url: str | None
    raw_hash: str | None
    content_hash: str
    observed_at: dt.datetime
    created_at: dt.datetime  # ingestion time
    needs_review: bool


class Version(BaseModel):
    model_config = _READ
    id: str
    legal_work_id: str
    version_label: str | None
    valid_from: dt.date
    valid_to: dt.date | None  # exclusive
    status: VersionStatus
    temporal_certainty: TemporalCertainty
    build_method: str | None
    recorded_at: dt.datetime
    superseded_record_id: str | None


class Provision(BaseModel):
    model_config = _READ
    id: str
    legal_version_id: str
    parent_provision_id: str | None
    provision_type: ProvisionType
    provision_number: str | None
    path: str
    ordinal: int
    heading: str | None
    exact_text: str
    content_hash: str
    effective_from: dt.date | None
    effective_to: dt.date | None


class Relationship(BaseModel):
    model_config = _READ
    id: Any
    source_entity_type: EntityType
    source_entity_id: str
    relationship_type: RelationshipType
    target_entity_type: EntityType
    target_entity_id: str
    effective_date: dt.date | None
    mentioned_date: dt.date | None
    scope: dict[str, Any] | None
    source_document_id: str | None
    status: FactStatus
    confidence: float
    extracted_by: str
    recorded_at: dt.datetime


class Term(BaseModel):
    model_config = _READ
    id: str
    label: str
    definition_text: str
    defining_provision_id: str
    scope_kind: TermScopeKind
    status: FactStatus


class ApplicabilityRuleOut(BaseModel):
    model_config = _READ
    id: str
    provision_id: str
    applies_to_work_id: str
    condition_kind: ApplicabilityCondition
    condition_text: str
    fact_date_from: dt.date | None
    fact_date_before: dt.date | None
    governing_version_id: str | None
    status: FactStatus


class ProvisionContext(BaseModel):
    """A provision with its place in the hierarchy and the version it belongs to."""

    model_config = ConfigDict(frozen=True)
    provision: Provision
    version: Version
    ancestors: list[Provision]  # root first
    children: list[Provision]


AsOfStatus = Literal["in_force", "not_yet_effective", "no_longer_in_force", "unknown"]


class VersionAsOf(BaseModel):
    """Which version of a work applied on a date, and everything that might make that answer incomplete."""

    model_config = ConfigDict(frozen=True)
    work: Work
    as_of: dt.date
    fact_date: dt.date | None
    resolved_on: dt.date  # fact_date when given, else as_of
    status: AsOfStatus
    version: Version | None
    explanation: str
    uncertainties: list[str]
    # Transition rules that may make an older version govern facts that happened earlier. Surfaced, never applied.
    applicability_rules: list[ApplicabilityRuleOut]


# --- Write commands ----------------------------------------------------------------------------------------
class NewEvidence(BaseModel):
    model_config = _WRITE
    legal_document_id: str
    quote: str = Field(min_length=1)
    provision_id: str | None = None
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = None
    raw_hash: str | None = None
    extractor: str = "manual"
    role: EvidenceRole = EvidenceRole.PRIMARY

    @model_validator(mode="after")
    def _offsets(self) -> Self:
        if (self.char_start is None) != (self.char_end is None):
            raise ValueError("give both char_start and char_end, or neither")
        if self.char_start is not None and self.char_end is not None:
            if self.char_end <= self.char_start:
                raise ValueError("char_end must be greater than char_start")
            if self.char_end - self.char_start != len(self.quote):
                raise ValueError(
                    f"the quote is {len(self.quote)} characters but the offsets span {self.char_end - self.char_start}"
                )
        return self


class NewRelationship(BaseModel):
    model_config = _WRITE
    source_entity_type: EntityType
    source_entity_id: str = Field(min_length=1)
    relationship_type: RelationshipType
    target_entity_type: EntityType
    target_entity_id: str = Field(min_length=1)
    effective_date: dt.date | None = None
    mentioned_date: dt.date | None = None
    scope: dict[str, Any] | None = None
    source_document_id: str | None = None
    confidence: float = Field(default=1.0, ge=0, le=1)
    status: FactStatus = FactStatus.CANDIDATE
    extracted_by: str = "manual"
    evidence: list[NewEvidence] = Field(default_factory=list[NewEvidence])

    @model_validator(mode="after")
    def _allowed_by_ontology(self) -> Self:
        check_edge(self.source_entity_type, self.relationship_type, self.target_entity_type, has_scope=bool(self.scope))
        if self.status is FactStatus.VALIDATED and not any(e.role is EvidenceRole.PRIMARY for e in self.evidence):
            raise ValueError("a validated relationship needs at least one primary evidence span (rule V-E1)")
        return self


class NewVersion(BaseModel):
    model_config = _WRITE
    id: str = Field(min_length=1)
    legal_work_id: str
    valid_from: dt.date
    valid_to: dt.date | None = None
    version_label: str | None = None
    status: VersionStatus = VersionStatus.DRAFT
    temporal_certainty: TemporalCertainty = TemporalCertainty.STATED
    build_method: str = "manual"
    source_document_ids: list[str] = Field(min_length=1)
    # The clause that sets valid_from ("có hiệu lực thi hành từ ngày ..."): stored as a version_boundary fact.
    evidence: list[NewEvidence] = Field(default_factory=list[NewEvidence])

    @model_validator(mode="after")
    def _interval(self) -> Self:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError(
                f"valid_to ({self.valid_to}) must be after valid_from ({self.valid_from}); it is exclusive"
            )
        return self


class NewTerm(BaseModel):
    model_config = _WRITE
    label: str = Field(min_length=1)
    definition_text: str = Field(min_length=1)
    defining_provision_id: str
    scope_kind: TermScopeKind = TermScopeKind.DOCUMENT
    status: FactStatus = FactStatus.CANDIDATE
    method: str = "manual"


class NewCitationMention(BaseModel):
    model_config = _WRITE
    from_provision_id: str
    raw_text: str = Field(min_length=1)
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = None
    context_kind: CitationContextKind = CitationContextKind.EXPLICIT_NUMBER
    parser_version: str = "manual"


class NewCitationResolution(BaseModel):
    model_config = _WRITE
    target_entity_type: EntityType
    target_entity_id: str
    target_path: str | None = None
    version_policy: VersionPolicy = VersionPolicy.DYNAMIC
    resolved_as_of: dt.date | None = None
    method: ResolutionMethod = ResolutionMethod.MANUAL
    confidence: float = Field(default=1.0, ge=0, le=1)
    status: FactStatus = FactStatus.CANDIDATE
    rank: int = Field(default=1, ge=1)
    selected: bool = False
