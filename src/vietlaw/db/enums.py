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


class RelationshipType(StrEnum):
    CONTAINS = "contains"
    AMENDS = "amends"
    REPLACES = "replaces"
    REPEALS = "repeals"
    SUPPLEMENTS = "supplements"
    IMPLEMENTS = "implements"
    REFERENCES = "references"
    RELATED_TO = "related_to"
    HAS_VERSION = "has_version"
    ISSUED_BY = "issued_by"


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
    DISCOVERED = "discovered"
    FETCHED = "fetched"
    PARSED = "parsed"
    IDENTIFIED = "identified"
    DIFFED = "diffed"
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
