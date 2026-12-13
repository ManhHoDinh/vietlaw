"""Closed vocabularies for the legal ontology and the update workflow.

Stored as VARCHAR + CHECK constraints (not native PG enums) so adding a value is a cheap migration.
"""

from __future__ import annotations

from enum import StrEnum


class SourceType(StrEnum):
    OFFICIAL_PORTAL = "official_portal"
    OFFICIAL_DATABASE = "official_database"
    OTHER = "other"
    MANUAL_UPLOAD = "manual_upload"


class TrustLevel(StrEnum):
    OFFICIAL = "official"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class MonitoringStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    FAILING = "failing"


class DocumentType(StrEnum):
    HIEN_PHAP = "hien_phap"  # Constitution
    BO_LUAT = "bo_luat"  # Code
    LUAT = "luat"  # Law
    NGHI_QUYET = "nghi_quyet"  # Resolution
    PHAP_LENH = "phap_lenh"  # Ordinance
    LENH = "lenh"  # Order
    QUYET_DINH = "quyet_dinh"  # Decision
    NGHI_DINH = "nghi_dinh"  # Decree
    THONG_TU = "thong_tu"  # Circular
    THONG_TU_LIEN_TICH = "thong_tu_lien_tich"  # Joint circular
    VAN_BAN_HOP_NHAT = "van_ban_hop_nhat"  # Consolidated text
    OTHER = "other"


class DocumentRole(StrEnum):
    """How a document relates to its legal work."""

    ORIGINAL = "original"
    AMENDMENT = "amendment"
    CONSOLIDATED = "consolidated"
    REPLACEMENT = "replacement"
    OTHER = "other"


class LegalStatus(StrEnum):
    NOT_YET_EFFECTIVE = "not_yet_effective"
    EFFECTIVE = "effective"
    PARTIALLY_EFFECTIVE = "partially_effective"
    EXPIRED = "expired"
    REPEALED = "repealed"
    SUSPENDED = "suspended"
    UNKNOWN = "unknown"


class VersionStatus(StrEnum):
    DRAFT = "draft"  # not released (or rolled back): ignored when resolving which law applies
    ACTIVE = "active"  # usable for retrieval
    SUPERSEDED = "superseded"
    NEEDS_REVIEW = "needs_review"


class ProvisionType(StrEnum):
    PART = "part"  # Phần
    CHAPTER = "chapter"  # Chương
    SECTION = "section"  # Mục
    SUBSECTION = "subsection"  # Tiểu mục
    ARTICLE = "article"  # Điều
    CLAUSE = "clause"  # Khoản
    POINT = "point"  # Điểm
    PREAMBLE = "preamble"
    APPENDIX = "appendix"  # Phụ lục


class EntityType(StrEnum):
    WORK = "work"
    DOCUMENT = "document"
    VERSION = "version"
    PROVISION = "provision"
    TOPIC = "topic"
    AUTHORITY = "authority"
    TERM = "term"
    CONCEPT = "concept"


class RelationshipType(StrEnum):
    CONTAINS = "contains"
    AMENDS = "amends"
    REPLACES = "replaces"
    REPEALS = "repeals"
    PARTIALLY_REPEALS = "partially_repeals"  # never collapsed into REPEALS; scope says which provisions
    SUPPLEMENTS = "supplements"
    IMPLEMENTS = "implements"
    REFERENCES = "references"
    RELATED_TO = "related_to"
    HAS_VERSION = "has_version"
    ISSUED_BY = "issued_by"
    DEFINES = "defines"  # provision -> legal term


class CitationStatus(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


class IndexStatus(StrEnum):
    BUILDING = "building"
    STAGED = "staged"
    VALIDATED = "validated"
    RELEASED = "released"
    REJECTED = "rejected"
    RETIRED = "retired"
    ROLLED_BACK = "rolled_back"


class UpdateJobStatus(StrEnum):
    """The last checkpoint an update job reached (M6 state machine: ``update/workflow.py`` ``TRANSITIONS``)."""

    QUEUED = "queued"  # event accepted, no stage run yet
    DISCOVERED = "discovered"
    FETCHED = "fetched"
    PARSED = "parsed"
    GROUNDED = "grounded"
    VALIDATED = "validated"
    IDENTIFIED = "identified"
    DIFFED = "diffed"
    INDEXED = "indexed"
    RETRY_WAIT = "retry_wait"  # a transient failure; the stage runs again at next_attempt_at
    DEAD_LETTER = "dead_letter"  # retries exhausted; an operator resumes or rejects it
    IMPACT_ANALYZED = "impact_analyzed"
    PROPOSED = "proposed"
    STAGED = "staged"
    EVALUATED = "evaluated"
    AWAITING_APPROVAL = "awaiting_approval"
    RELEASED = "released"
    REJECTED = "rejected"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    SKIPPED_DUPLICATE = "skipped_duplicate"


class ChangeKind(StrEnum):
    NEW_DOCUMENT = "new_document"
    DUPLICATE_DOCUMENT = "duplicate_document"
    CHANGED_DOCUMENT = "changed_document"
    METADATA_ONLY = "metadata_only"
    MISSING_DOCUMENT = "missing_document"
    SUPERSEDED_DOCUMENT = "superseded_document"


class WorkflowStage(StrEnum):
    """The next stage an update job will run (M6). Order: ``update/workflow.py`` ``STAGE_ORDER``."""

    DISCOVER = "discover"
    FETCH = "fetch"
    PARSE = "parse"
    GROUND = "ground"
    VALIDATE = "validate"
    DETECT_CHANGES = "detect_changes"
    ANALYZE_IMPACT = "analyze_impact"
    STAGE = "stage"
    INDEX = "index"
    EVALUATE = "evaluate"
    APPROVAL = "approval"  # waiting for a human
    PUBLISH = "publish"
    DONE = "done"


class ChangeClass(StrEnum):
    """What changed, at any level (source, document, metadata, version, provision, text, structure)."""

    NEW = "new"
    MODIFIED = "modified"
    UNCHANGED = "unchanged"
    REMOVED_FROM_SOURCE = "removed_from_source"  # no longer listed: never read as "repealed"
    REPLACED = "replaced"
    AMENDED = "amended"
    REPEALED = "repealed"
    UNKNOWN = "unknown"


class ChunkChange(StrEnum):
    """How an incremental index build treated one chunk (M6)."""

    UNCHANGED = "unchanged"  # same text, same payload: vector and payload copied from the parent index
    PAYLOAD_UPDATED = "payload_updated"  # same text, new metadata (e.g. valid_to): vector copied, payload rewritten
    ADDED_REUSED = "added_reused"  # new to the index; its text was embedded before (cache hit)
    ADDED_ENCODED = "added_encoded"  # new text: encoded with the configured model


class ObservationStatus(StrEnum):
    LISTED = "listed"
    FETCHED = "fetched"
    FETCH_FAILED = "fetch_failed"
    REMOVED_FROM_SOURCE = "removed_from_source"


class PublicationKind(StrEnum):
    PUBLISH = "publish"
    ROLLBACK = "rollback"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    ROLLBACK = "rollback"
    RESUME = "resume"


class FactStatus(StrEnum):
    """How far a fact (edge, term, resolution, rule) may be trusted. Only VALIDATED and STRUCTURAL drive answers."""

    CANDIDATE = "candidate"  # proposed (parser with low confidence, or LLM); waits for validation or review
    VALIDATED = "validated"  # passed the validation rules, or a human confirmed it
    STRUCTURAL = "structural"  # follows from document structure itself (a version of a work, issued by)
    FLAGGED = "flagged"  # a validation rule failed; in the review queue
    REJECTED = "rejected"  # reviewed and refused; kept so re-extraction does not bring it back


class TemporalCertainty(StrEnum):
    """Where a date came from. Lets callers tell a date stated in the law from a guess or a gap."""

    STATED = "stated"  # written in the official text ("có hiệu lực từ ngày ...")
    DERIVED = "derived"  # computed by a rule from stated facts (e.g. the day a replacing law takes effect)
    REPORTED = "reported"  # only in source metadata, not confirmed by the text
    CONFLICTING = "conflicting"  # sources disagree; the stored value is provisional and needs review
    UNRESOLVED = "unresolved"  # not known


class AuthorityLevel(StrEnum):
    CENTRAL = "central"
    PROVINCIAL = "provincial"
    DISTRICT = "district"
    COMMUNE = "commune"
    UNKNOWN = "unknown"


class CitationContextKind(StrEnum):
    EXPLICIT_NUMBER = "explicit_number"  # "Luật số 58/2014/QH13"
    LAW_NAME = "law_name"  # "Bộ luật Lao động"
    ANAPHORA = "anaphora"  # "Luật này", "Nghị định nêu trên"
    RELATIVE = "relative"  # "khoản 2 Điều này"
    UNKNOWN = "unknown"


class VersionPolicy(StrEnum):
    STATIC = "static"  # pinned to one version (the number or date freezes it)
    DYNAMIC = "dynamic"  # the cited law as in force on the date in question


class ResolutionMethod(StrEnum):
    EXACT_NUMBER = "exact_number"
    PREFIX = "prefix"
    FUZZY_NAME = "fuzzy_name"
    ANAPHORA = "anaphora"
    ADJACENT_NUMBER = "adjacent_number"
    SOLE_REFERENCE = "sole_reference"
    RELATIVE_PATH = "relative_path"
    MANUAL = "manual"
    EXACT_TITLE = "exact_title"  # instrument named by its title ("Bộ luật Lao động"), no number
    SAME_DOCUMENT = "same_document"  # bare "Điều 15" read as the citing document itself (drafting convention)


class TermScopeKind(StrEnum):
    DOCUMENT = "document"  # "Trong Luật này, ..."
    CHAPTER = "chapter"
    ARTICLE = "article"
    UNSPECIFIED = "unspecified"


class ConceptMatchKind(StrEnum):
    """SKOS mapping relations between a term and a concept."""

    EXACT = "exact"
    CLOSE = "close"
    BROADER = "broader"
    NARROWER = "narrower"
    RELATED = "related"


class EvidenceRole(StrEnum):
    PRIMARY = "primary"
    SUPPORTING = "supporting"
    CONTRADICTING = "contradicting"


class FactType(StrEnum):
    """Kinds of fact that can be GROUNDED_BY an evidence span."""

    RELATIONSHIP = "relationship"
    VERSION_BOUNDARY = "version_boundary"
    DOCUMENT_DATE = "document_date"
    TERM_DEFINITION = "term_definition"
    CITATION_RESOLUTION = "citation_resolution"
    PROVISION_EFFECTIVE_DATE = "provision_effective_date"
    APPLICABILITY_RULE = "applicability_rule"


class ApplicabilityCondition(StrEnum):
    """What a transition rule conditions on (Điều khoản chuyển tiếp)."""

    CONTRACT_CONCLUDED_BEFORE = "contract_concluded_before"
    FACT_OCCURRED_BEFORE = "fact_occurred_before"
    PROCEEDING_STARTED_BEFORE = "proceeding_started_before"
    OTHER = "other"


class CitationOutcome(StrEnum):
    """What resolving one citation mention achieved (M3)."""

    RESOLVED = "resolved"  # instrument, version and the exact provision found; one candidate
    PARTIALLY_RESOLVED = "partially_resolved"  # instrument (and maybe version) found, the cited provision is not
    AMBIGUOUS = "ambiguous"  # several instruments or versions fit; candidates kept, none certified
    UNRESOLVED = "unresolved"  # the instrument is not in the corpus or cannot be identified
    INVALID = "invalid"  # structurally impossible: the cited provision exists in no version of the instrument


class FeedbackKind(StrEnum):
    """What a user says about an answer (M7). Feedback only ever produces reviewable proposals."""

    CORRECT_ANSWER = "correct_answer"
    INCORRECT_ANSWER = "incorrect_answer"
    MISSING_CITATION = "missing_citation"
    WRONG_LEGAL_VERSION = "wrong_legal_version"
    WRONG_PROVISION = "wrong_provision"
    MISSING_DOCUMENT = "missing_document"
    OUTDATED_SOURCE = "outdated_source"
    RETRIEVAL_FAILURE = "retrieval_failure"
    PARSING_ERROR = "parsing_error"
    ONTOLOGY_ISSUE = "ontology_issue"


class ProposalKind(StrEnum):
    """Kinds of improvement a feedback row can propose; a human carries out an approved one."""

    ALIAS_CORRECTION = "alias_correction"
    ENTITY_RESOLUTION_CORRECTION = "entity_resolution_correction"
    CITATION_CORRECTION = "citation_correction"
    VERSION_CORRECTION = "version_correction"
    RELATIONSHIP_CORRECTION = "relationship_correction"
    PARSER_FIX = "parser_fix"
    RETRIEVAL_TUNING = "retrieval_tuning"
    BENCHMARK_ADDITION = "benchmark_addition"


class ProposalStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
