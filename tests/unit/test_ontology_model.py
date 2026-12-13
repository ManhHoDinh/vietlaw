"""Ontology rules that need no database: identity keys, the relationship vocabulary, write-command validation."""

from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError

from vietlaw.db.enums import EntityType, FactStatus, RelationshipType
from vietlaw.ingest import ids
from vietlaw.ingest.text import normalize_label
from vietlaw.ontology.domain import NewEvidence, NewRelationship, NewVersion
from vietlaw.ontology.vocabulary import EDGE_SPECS, RELATIONSHIPS, RelationshipError, Storage, check_edge

E, R = EntityType, RelationshipType


# --- Identity ----------------------------------------------------------------------------------------------
def test_central_identity_is_the_number_root_and_ignores_the_page_type() -> None:
    # The gazette labels the 2019 Labour Code "Nghị quyết"; the key must not depend on the type.
    assert ids.work_identity_key("45/2019/QH14") == ("vn:45-2019-qh14", "number_root")
    assert ids.work_id("45/2019/QH14") == "work:45-2019-qh14"


def test_local_numbers_need_the_issuer() -> None:
    a = ids.work_identity_key("01/2024/QĐ-UBND", "authority:ubnd-tinh-a")
    b = ids.work_identity_key("01/2024/QĐ-UBND", "authority:ubnd-tinh-b")
    assert a[0] != b[0]
    assert ids.work_id("01/2024/QĐ-UBND", "authority:ubnd-tinh-a") != ids.work_id(
        "01/2024/QĐ-UBND", "authority:ubnd-tinh-b"
    )
    assert ids.work_identity_key("01/2024/QĐ-UBND") == ("vn:?:01-2024-qd-ubnd", "local_number_without_issuer")
    assert ids.is_local_number("15/2023/NQ-HĐND")
    assert not ids.is_local_number("145/2020/NĐ-CP")


def test_provision_ids_are_version_scoped() -> None:
    old = ids.provision_id(ids.version_id("10/2012/QH13", dt.date(2013, 5, 1)), "dieu-1")
    new = ids.provision_id(ids.version_id("45/2019/QH14", dt.date(2021, 1, 1)), "dieu-1")
    assert old != new  # "Điều 1" of two versions are two provisions
    assert new == "ver:45-2019-qh14:2021-01-01#dieu-1"


def test_terms_are_identified_by_label_and_defining_provision() -> None:
    assert ids.term_id("Người lao động", "p1") != ids.term_id("Người lao động", "p2")
    assert normalize_label("  Người   Lao động ") == "người lao động"
    assert normalize_label("lương") != normalize_label("luong")  # accents carry meaning


# --- Vocabulary --------------------------------------------------------------------------------------------
def test_every_relationship_the_brief_lists_is_in_the_vocabulary() -> None:
    required = {"CONTAINS", "AMENDS", "REPLACES", "REPEALS", "PARTIALLY_REPEALS", "SUPPLEMENTS", "IMPLEMENTS",
                "REFERENCES", "DEFINES", "ISSUED_BY", "CITED_BY", "GROUNDED_BY", "VALID_DURING"}  # fmt: skip
    assert required <= set(RELATIONSHIPS)
    assert RELATIONSHIPS["CITED_BY"].storage is Storage.DERIVED
    assert RELATIONSHIPS["GROUNDED_BY"].storage is Storage.TABLE
    assert RELATIONSHIPS["VALID_DURING"].storage is Storage.COLUMNS
    assert all(spec.storage is not Storage.DERIVED for spec in EDGE_SPECS.values())


@pytest.mark.parametrize(
    ("source", "kind", "target", "scope", "message"),
    [
        (E.PROVISION, R.REPEALS, E.WORK, False, "cannot start from a provision"),
        (E.DOCUMENT, R.REPEALS, E.PROVISION, False, "cannot point to a provision"),
        (E.DOCUMENT, R.PARTIALLY_REPEALS, E.WORK, False, "needs a scope"),
        (E.DOCUMENT, R.DEFINES, E.TERM, False, "cannot start from a document"),
        (E.WORK, R.CONTAINS, E.PROVISION, False, "not stored as an edge"),
    ],
)
def test_edges_outside_the_ontology_are_rejected_with_a_reason(
    source: EntityType, kind: RelationshipType, target: EntityType, scope: bool, message: str
) -> None:
    with pytest.raises(RelationshipError, match=message):
        check_edge(source, kind, target, has_scope=scope)


def test_allowed_edges_pass() -> None:
    check_edge(E.DOCUMENT, R.PARTIALLY_REPEALS, E.WORK, has_scope=True)
    check_edge(E.PROVISION, R.DEFINES, E.TERM, has_scope=False)
    check_edge(E.DOCUMENT, R.IMPLEMENTS, E.WORK, has_scope=False)


# --- Write commands ----------------------------------------------------------------------------------------
def _edge(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_entity_type": "document", "source_entity_id": "d1", "relationship_type": "repeals",
        "target_entity_type": "work", "target_entity_id": "w1",
    }  # fmt: skip
    return {**base, **overrides}


def test_validated_relationship_needs_primary_evidence() -> None:
    with pytest.raises(ValidationError, match="primary evidence"):
        NewRelationship.model_validate(_edge(status="validated"))
    evidence = {"legal_document_id": "d1", "quote": "hết hiệu lực"}
    ok = NewRelationship.model_validate(_edge(status="validated", evidence=[evidence]))
    assert ok.status is FactStatus.VALIDATED


def test_relationship_command_applies_the_vocabulary() -> None:
    with pytest.raises(ValidationError, match="needs a scope"):
        NewRelationship.model_validate(_edge(relationship_type="partially_repeals"))
    with pytest.raises(ValidationError, match="confidence"):
        NewRelationship.model_validate(_edge(confidence=1.5))


def test_evidence_offsets_must_match_the_quote() -> None:
    with pytest.raises(ValidationError, match="both char_start and char_end"):
        NewEvidence(legal_document_id="d", quote="abc", char_start=0)
    with pytest.raises(ValidationError, match="quote is 3 characters"):
        NewEvidence(legal_document_id="d", quote="abc", char_start=0, char_end=5)
    assert NewEvidence(legal_document_id="d", quote="abc", char_start=4, char_end=7).char_end == 7


def test_version_interval_is_half_open_and_must_cite_sources() -> None:
    with pytest.raises(ValidationError, match="exclusive"):
        NewVersion(id="v", legal_work_id="w", valid_from=dt.date(2021, 1, 1), valid_to=dt.date(2021, 1, 1),
                   source_document_ids=["d"])  # fmt: skip
    with pytest.raises(ValidationError, match="source_document_ids"):
        NewVersion(id="v", legal_work_id="w", valid_from=dt.date(2021, 1, 1), source_document_ids=[])
