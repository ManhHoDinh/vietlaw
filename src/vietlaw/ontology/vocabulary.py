"""The ontology as data: which relationships exist, between which entity types, and how each is stored.

This module is the *ontology* in the narrow sense: the meaning of the vocabulary, independent of tables. The
schema (``db/models.py``) is one way to store it; the validation rules and the diagram in
``docs/architecture/09_ontology_and_data_model.md`` are generated from, or checked against, this table.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from vietlaw.db.enums import EntityType, RelationshipType

E = EntityType


class Storage(StrEnum):
    """Where a relationship lives. First-class edges are rows; some are better stored another way."""

    EDGE = "edge"  # a row in legal_relationships, with provenance, status and evidence
    FOREIGN_KEY = "foreign_key"  # a column (e.g. parent_provision_id); exported as an edge
    TABLE = "table"  # its own table (fact_evidence for GROUNDED_BY)
    COLUMNS = "columns"  # an interval on the entity (valid_from / valid_to)
    DERIVED = "derived"  # computed, never stored (CITED_BY is the inverse of REFERENCES)


@dataclass(frozen=True, slots=True)
class RelationshipSpec:
    name: str
    domain: frozenset[EntityType]  # allowed source types
    range: frozenset[EntityType]  # allowed target types
    storage: Storage
    meaning: str
    requires_scope: bool = False
    stored_type: RelationshipType | None = None  # the legal_relationships value, when stored as an edge
    eli: str | None = None  # the ELI / SKOS / PROV property used in the RDF export


def _spec(
    name: str,
    domain: set[EntityType],
    range_: set[EntityType],
    storage: Storage,
    meaning: str,
    *,
    requires_scope: bool = False,
    eli: str | None = None,
) -> RelationshipSpec:
    stored = RelationshipType(name.lower()) if name.lower() in RelationshipType._value2member_map_ else None
    return RelationshipSpec(name, frozenset(domain), frozenset(range_), storage, meaning, requires_scope, stored, eli)


RELATIONSHIPS: dict[str, RelationshipSpec] = {
    spec.name: spec
    for spec in [
        _spec("CONTAINS", {E.VERSION, E.PROVISION}, {E.PROVISION}, Storage.FOREIGN_KEY,
              "A version or provision contains a provision (Chương > Điều > Khoản > Điểm).", eli="eli:has_part"),
        _spec("AMENDS", {E.DOCUMENT}, {E.WORK, E.PROVISION}, Storage.EDGE,
              "A document changes the text of a work; consolidation builds a new version from it.", eli="eli:amends"),
        _spec("SUPPLEMENTS", {E.DOCUMENT}, {E.WORK, E.PROVISION}, Storage.EDGE,
              "A document inserts provisions into a work (bổ sung).", eli="vl:supplements"),
        _spec("REPLACES", {E.DOCUMENT, E.WORK}, {E.WORK}, Storage.EDGE,
              "A new instrument takes the place of a whole work (thay thế); the old work's last version closes.",
              eli="vl:replaces"),
        _spec("REPEALS", {E.DOCUMENT}, {E.WORK}, Storage.EDGE,
              "A document ends a whole work (bãi bỏ / hết hiệu lực).", eli="eli:repeals"),
        _spec("PARTIALLY_REPEALS", {E.DOCUMENT}, {E.WORK, E.PROVISION}, Storage.EDGE,
              "A document ends some provisions of a work; the scope says which. Never treated as REPEALS.",
              requires_scope=True, eli="vl:partially_repeals"),
        _spec("IMPLEMENTS", {E.DOCUMENT}, {E.WORK, E.PROVISION}, Storage.EDGE,
              "A decree or circular details or guides a law (quy định chi tiết, hướng dẫn).", eli="eli:implements"),
        _spec("REFERENCES", {E.PROVISION}, {E.PROVISION, E.WORK, E.DOCUMENT}, Storage.EDGE,
              "A provision cites another provision or work (from a selected citation resolution).",
              eli="eli:cites"),
        _spec("CITED_BY", {E.PROVISION, E.WORK, E.DOCUMENT}, {E.PROVISION}, Storage.DERIVED,
              "Inverse of REFERENCES; computed at query time.", eli="eli:cited_by"),
        _spec("DEFINES", {E.PROVISION}, {E.TERM}, Storage.EDGE,
              "A provision defines a legal term (Giải thích từ ngữ).", eli="skos:definition"),
        _spec("ISSUED_BY", {E.DOCUMENT, E.WORK}, {E.AUTHORITY}, Storage.EDGE,
              "The authority that issued a document.", eli="eli:passed_by"),
        _spec("HAS_VERSION", {E.WORK}, {E.VERSION}, Storage.EDGE,
              "A work's consolidated state over a period.", eli="eli:is_realized_by"),
        _spec("RELATED_TO", set(EntityType), set(EntityType), Storage.EDGE, "Untyped link (avoid; kept for review)."),
        _spec("GROUNDED_BY", set(EntityType), set(), Storage.TABLE,
              "A fact is supported by an evidence span (fact_evidence).", eli="prov:wasDerivedFrom"),
        _spec("VALID_DURING", {E.VERSION, E.PROVISION}, set(), Storage.COLUMNS,
              "The interval in which a version or provision is the law ([valid_from, valid_to)).",
              eli="eli:first_date_entry_in_force / eli:date_no_longer_in_force"),
    ]
}  # fmt: skip

EDGE_SPECS: dict[RelationshipType, RelationshipSpec] = {
    spec.stored_type: spec for spec in RELATIONSHIPS.values() if spec.stored_type is not None
}


class RelationshipError(ValueError):
    """An edge the ontology does not allow. The message says what is allowed instead."""


def check_edge(
    source_type: EntityType, relationship: RelationshipType, target_type: EntityType, *, has_scope: bool
) -> None:
    spec = EDGE_SPECS.get(relationship)
    if spec is None or spec.storage is not Storage.EDGE:
        raise RelationshipError(f"{relationship.value} is not stored as an edge")
    if source_type not in spec.domain:
        allowed = ", ".join(sorted(t.value for t in spec.domain))
        raise RelationshipError(f"{spec.name} cannot start from a {source_type.value}; allowed sources: {allowed}")
    if target_type not in spec.range:
        allowed = ", ".join(sorted(t.value for t in spec.range))
        raise RelationshipError(f"{spec.name} cannot point to a {target_type.value}; allowed targets: {allowed}")
    if spec.requires_scope and not has_scope:
        raise RelationshipError(f"{spec.name} needs a scope naming the provisions it affects")
