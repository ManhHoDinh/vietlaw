"""Schema invariants checked without a database, by inspecting metadata and compiling Postgres DDL."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from vietlaw.db import Base
from vietlaw.db.enums import RelationshipType

PRD_ENTITY_TABLES = {
    "legal_works",
    "legal_documents",
    "legal_versions",
    "legal_provisions",
    "legal_sources",
    "legal_authorities",
    "legal_relationships",
    "citations",
    "topics",
    "legal_chunks",
    "update_jobs",
}


def _ddl(table: str) -> str:
    return str(CreateTable(Base.metadata.tables[table]).compile(dialect=postgresql.dialect()))


def _check_names(table: str) -> set[str]:
    return {
        str(c.name)
        for c in Base.metadata.tables[table].constraints
        if isinstance(c, sa.CheckConstraint) and c.name
    }


def test_prd_entities_have_tables() -> None:
    assert set(Base.metadata.tables) >= PRD_ENTITY_TABLES


def test_every_table_compiles_for_postgres() -> None:
    for table in Base.metadata.tables:
        assert "CREATE TABLE" in _ddl(table)


def test_prd_relationship_types_are_complete() -> None:
    required = {
        "contains", "amends", "replaces", "repeals", "supplements",
        "implements", "references", "related_to", "has_version", "issued_by",
    }  # fmt: skip
    assert required <= {member.value for member in RelationshipType}


def test_temporal_dates_are_distinct_columns() -> None:
    columns = Base.metadata.tables["legal_documents"].columns
    for name in ("promulgation_date", "publication_date", "effective_date", "expiration_date"):
        assert columns[name].nullable  # unknown legal dates stay NULL rather than being inferred
    # The observation date is ours, not the law's, so it is always recorded.
    assert not columns["observed_at"].nullable


def test_version_validity_range_is_enforced() -> None:
    assert "ck_legal_versions_valid_range" in _check_names("legal_versions")
    assert Base.metadata.tables["legal_versions"].columns["valid_to"].nullable


def test_provision_path_is_unique_within_version() -> None:
    uniques = [
        {col.name for col in c.columns}
        for c in Base.metadata.tables["legal_provisions"].constraints
        if isinstance(c, sa.UniqueConstraint)
    ]
    assert {"legal_version_id", "path"} in uniques


def test_document_identity_may_be_unresolved() -> None:
    documents = Base.metadata.tables["legal_documents"].columns
    assert documents["legal_work_id"].nullable
    assert "needs_review" in documents
    assert "identity_confidence" in documents


def test_enum_columns_have_check_constraints() -> None:
    ddl = _ddl("legal_relationships")
    assert "CHECK (relationship_type IN (" in ddl
    assert "'amends'" in ddl


def test_update_job_carries_audit_fields() -> None:
    columns = set(Base.metadata.tables["update_jobs"].columns.keys())
    required = {
        "id", "source_id", "status", "discovered_at", "previous_hash", "new_hash", "previous_version_id",
        "proposed_version_id", "diff", "impact_report", "validation_report", "approved_by", "approved_at",
    }  # fmt: skip
    assert required <= columns


def test_chunk_records_embedding_inputs() -> None:
    columns = set(Base.metadata.tables["legal_chunks"].columns.keys())
    assert {"chunk_text", "embedding_text", "content_hash", "chunking_version"} <= columns
    index_columns = set(Base.metadata.tables["index_versions"].columns.keys())
    assert {
        "embedding_model_version",
        "chunking_version",
        "status",
        "parent_index_version_id",
    } <= index_columns


def test_constraint_names_are_unique_per_table() -> None:
    # Postgres rejects duplicate constraint names in one table (e.g. two columns of the same enum).
    for table in Base.metadata.tables.values():
        names = [str(c.name) for c in table.constraints if c.name]
        assert len(names) == len(set(names)), f"duplicate constraint names in {table.name}: {names}"
