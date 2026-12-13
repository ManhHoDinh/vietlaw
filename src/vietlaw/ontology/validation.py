"""Ontology validation: named integrity rules over the stored graph (the Validate stage).

Every rule has an id, a severity and a fix hint, and returns concrete violations ("version X overlaps version Y
from 2021-01-01"), never just a count. ``block`` violations must be fixed before a release; ``warn`` violations
go to review. Rules only read: they report, they never repair (design principle 6).

Constraints in the database already stop some of these (unique paths, valid ranges, at most one selected
resolution). The rules cover what a constraint cannot express: polymorphic references, hierarchies, cycles,
overlaps across rows, evidence, and the ontology's domain/range table.

Run: ``uv run vietlaw validate`` or ``GET /ontology/validation``.
"""

from __future__ import annotations

import hashlib
import itertools
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.orm import Session, aliased

from vietlaw.db import models as m
from vietlaw.db.enums import (
    AuthorityLevel,
    CitationOutcome,
    EntityType,
    EvidenceRole,
    FactStatus,
    FactType,
    ProvisionType,
    RelationshipType,
    ResolutionMethod,
    TemporalCertainty,
    VersionStatus,
)
from vietlaw.ontology.repositories import entity_table
from vietlaw.ontology.vocabulary import EDGE_SPECS, RelationshipError, check_edge


class Severity(StrEnum):
    BLOCK = "block"
    WARN = "warn"


class Violation(BaseModel):
    rule_id: str
    severity: Severity
    entity_type: str
    entity_id: str
    message: str
    hint: str


class RuleResult(BaseModel):
    rule_id: str
    title: str
    severity: Severity
    layer: str
    count: int
    violations: list[Violation]  # capped at ``limit``


class ValidationReport(BaseModel):
    ok: bool  # no blocking violations
    blocking: int
    warnings: int
    rules: list[RuleResult]


RuleFn = Callable[[Session], Iterable[tuple[str, str, str]]]  # -> (entity_type, entity_id, message)


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    title: str
    severity: Severity
    hint: str
    check: RuleFn = field(repr=False)

    @property
    def layer(self) -> str:
        return layer_of(self.id)


# Validation layers (M3), cheapest and most certain first. A rule's layer follows from its id.
LAYERS = ("structural", "referential", "temporal", "citation", "provenance")
_LAYER_BY_PREFIX = {
    "V-REQ": "structural", "V-P": "structural", "V-S": "structural", "V-DUP": "structural",
    "V-I": "referential", "V-REF": "referential", "V-ORPH": "referential", "V-R": "referential",
    "V-T": "temporal", "V-C": "citation", "V-D": "citation", "V-E": "provenance",
}  # fmt: skip


def layer_of(rule_id: str) -> str:
    for prefix in sorted(_LAYER_BY_PREFIX, key=len, reverse=True):
        if rule_id.startswith(prefix):
            return _LAYER_BY_PREFIX[prefix]
    return "other"


RULES: dict[str, Rule] = {}


def rule(rule_id: str, title: str, severity: Severity, hint: str) -> Callable[[RuleFn], RuleFn]:
    def register(fn: RuleFn) -> RuleFn:
        RULES[rule_id] = Rule(rule_id, title, severity, hint, fn)
        return fn

    return register


def run_validation(
    session: Session, rule_ids: Sequence[str] | None = None, *, limit: int = 50, layer: str | None = None
) -> ValidationReport:
    results: list[RuleResult] = []
    order = sorted(RULES, key=lambda r: (LAYERS.index(layer_of(r)) if layer_of(r) in LAYERS else 99, r))
    selected = [r for r in order if layer is None or layer_of(r) == layer]
    for rule_id in rule_ids or selected:
        if rule_id not in RULES:
            raise KeyError(f"unknown rule {rule_id!r}; known rules: {', '.join(sorted(RULES))}")
        spec = RULES[rule_id]
        found = [
            Violation(
                rule_id=spec.id, severity=spec.severity, entity_type=etype, entity_id=eid, message=msg, hint=spec.hint
            )
            for etype, eid, msg in spec.check(session)
        ]
        results.append(
            RuleResult(
                rule_id=spec.id,
                title=spec.title,
                severity=spec.severity,
                layer=spec.layer,
                count=len(found),
                violations=found[:limit],
            )
        )
    blocking = sum(r.count for r in results if r.severity is Severity.BLOCK)
    warnings = sum(r.count for r in results if r.severity is Severity.WARN)
    return ValidationReport(ok=blocking == 0, blocking=blocking, warnings=warnings, rules=results)


# --- Identity and duplicates -------------------------------------------------------------------------------
@rule(
    "V-I1",
    "One instrument, one work",
    Severity.BLOCK,
    "Merge the works: keep the one whose id matches ontology identity rules and repoint documents to it.",
)
def _duplicate_works(session: Session) -> Iterable[tuple[str, str, str]]:
    d = m.LegalDocument
    rows = session.execute(
        sa.select(
            sa.func.upper(d.document_number), d.issuing_authority_id, sa.func.array_agg(sa.distinct(d.legal_work_id))
        )
        .where(d.document_number.is_not(None), d.legal_work_id.is_not(None))
        .group_by(sa.func.upper(d.document_number), d.issuing_authority_id)
        .having(sa.func.count(sa.distinct(d.legal_work_id)) > 1)
    ).all()
    for number, issuer, works in rows:
        attached = sorted(w for w in works if w)
        yield "document_number", number, f"{number} (issuer {issuer}) is attached to works {attached}"


@rule(
    "V-I2",
    "Every work has an established identity",
    Severity.WARN,
    "Record the issuing authority (local numbers repeat across provinces), then recompute identity_key.",
)
def _missing_identity(session: Session) -> Iterable[tuple[str, str, str]]:
    w = m.LegalWork
    for work in session.scalars(
        sa.select(w).where(sa.or_(w.identity_key.is_(None), w.identity_method == "local_number_without_issuer"))
    ):
        reason = "has no identity key" if work.identity_key is None else "is a local number without an issuer"
        yield "work", work.id, f"work {work.id} {reason}"
    for document in session.scalars(sa.select(m.LegalDocument).where(m.LegalDocument.document_number.is_(None))):
        yield "document", document.id, f"document {document.id} has no document number"


@rule(
    "V-DUP1",
    "A term is defined once per version",
    Severity.WARN,
    "Keep the definition from the 'Giải thích từ ngữ' article; reject the other or narrow its scope_kind.",
)
def _duplicate_terms(session: Session) -> Iterable[tuple[str, str, str]]:
    t, p = m.LegalTerm, m.LegalProvision
    rows = session.execute(
        sa.select(t.normalized_label, p.legal_version_id, sa.func.array_agg(t.id))
        .join(p, p.id == t.defining_provision_id)
        .where(t.status != FactStatus.REJECTED)
        .group_by(t.normalized_label, p.legal_version_id)
        .having(sa.func.count() > 1)
    ).all()
    for label, version, terms in rows:
        yield "term", sorted(terms)[0], f"'{label}' is defined {len(terms)} times in version {version}"


# --- Required attributes and provenance --------------------------------------------------------------------
@rule(
    "V-REQ1",
    "Every released version cites its source documents",
    Severity.BLOCK,
    "Link the version to the document(s) it was built from in legal_version_documents.",
)
def _version_without_sources(session: Session) -> Iterable[tuple[str, str, str]]:
    v, vd = m.LegalVersion, m.LegalVersionDocument
    has_source = sa.exists().where(vd.legal_version_id == v.id)
    for version_id in session.scalars(sa.select(v.id).where(v.status != VersionStatus.DRAFT, ~has_source)):
        yield "version", version_id, f"version {version_id} has no source document"


@rule(
    "V-REQ2",
    "Every document has provenance",
    Severity.WARN,
    "Record source_url and raw_hash when the document is fetched; a document without them cannot be re-checked.",
)
def _document_without_provenance(session: Session) -> Iterable[tuple[str, str, str]]:
    d = m.LegalDocument
    for doc in session.scalars(sa.select(d).where(d.source_url.is_(None), d.raw_hash.is_(None))):
        yield "document", doc.id, f"document {doc.id} has neither source_url nor raw_hash"


# --- Referential integrity and orphans ---------------------------------------------------------------------
@rule(
    "V-REF1",
    "Edges point to entities that exist",
    Severity.BLOCK,
    "Edges are polymorphic, so no foreign key protects them: create the missing entity or delete the edge.",
)
def _dangling_sources(session: Session) -> Iterable[tuple[str, str, str]]:
    yield from _dangling(session, "source")


@rule(
    "V-REF2",
    "Edge targets have been ingested",
    Severity.WARN,
    "Ingest the target document; until then answers can only name it, not quote it.",
)
def _dangling_targets(session: Session) -> Iterable[tuple[str, str, str]]:
    yield from _dangling(session, "target")


def _dangling(session: Session, side: str) -> Iterable[tuple[str, str, str]]:
    r = m.LegalRelationship
    type_col, id_col = (
        (r.source_entity_type, r.source_entity_id) if side == "source" else (r.target_entity_type, r.target_entity_id)
    )
    for entity_type in EntityType:
        table = entity_table(entity_type)
        pk = table.__table__.c.id  # type: ignore[attr-defined]
        missing = session.execute(
            sa.select(r.id, r.relationship_type, id_col)
            .where(type_col == entity_type, ~sa.exists().where(pk == id_col))
            .order_by(id_col)
        ).all()
        for edge_id, relationship_type, entity_id in missing:
            yield (
                "relationship",
                str(edge_id),
                (f"{relationship_type.value} edge {side} {entity_type.value} {entity_id} does not exist"),
            )


@rule(
    "V-ORPH1",
    "No orphaned records",
    Severity.WARN,
    "Attach the record to its parent (work, version or fact) or remove it if it was created by mistake.",
)
def _orphans(session: Session) -> Iterable[tuple[str, str, str]]:
    d, v, p = m.LegalDocument, m.LegalVersion, m.LegalProvision
    for doc_id in session.scalars(sa.select(d.id).where(d.legal_work_id.is_(None), ~d.needs_review)):
        yield "document", doc_id, f"document {doc_id} belongs to no work and is not waiting for review"
    empty = ~sa.exists().where(p.legal_version_id == v.id)
    for version_id in session.scalars(sa.select(v.id).where(v.status != VersionStatus.DRAFT, empty)):
        yield "version", version_id, f"version {version_id} has no provisions"
    s, fe = m.EvidenceSpan, m.FactEvidence
    for span_id in session.scalars(sa.select(s.id).where(~sa.exists().where(fe.evidence_span_id == s.id))):
        yield "evidence_span", span_id, f"evidence span {span_id} supports no fact"
    mention, resolution = m.CitationMention, m.CitationResolution
    # An UNRESOLVED (or unplaceable) mention legitimately has no candidate: the raw citation is kept on purpose.
    # A mention that was never resolved, or claims a resolution without any candidate, is an orphan.
    no_candidate = ~sa.exists().where(resolution.mention_id == mention.id)
    claims = sa.or_(
        mention.outcome.is_(None),
        mention.outcome.in_([CitationOutcome.RESOLVED, CitationOutcome.PARTIALLY_RESOLVED]),
    )
    for mention_id in session.scalars(sa.select(mention.id).where(no_candidate, claims)):
        yield "citation_mention", mention_id, f"citation mention {mention_id} has no candidate resolution"


# --- Provision hierarchy -----------------------------------------------------------------------------------
_RANK = {
    ProvisionType.PART: 0,
    ProvisionType.CHAPTER: 1,
    ProvisionType.SECTION: 2,
    ProvisionType.SUBSECTION: 3,
    ProvisionType.ARTICLE: 4,
    ProvisionType.CLAUSE: 5,
    ProvisionType.POINT: 6,
}


# Paths are rooted at the article ("dieu-3/khoan-2"), so only paths below an article must extend the parent's.
_ARTICLE_LEVEL = {ProvisionType.ARTICLE, ProvisionType.CLAUSE, ProvisionType.POINT}


@rule(
    "V-P1",
    "Provision hierarchy is well formed",
    Severity.BLOCK,
    "Re-parse the version: a child must be in its parent's version, below it (Chương > Điều > Khoản > Điểm), "
    "and its path must extend the parent's path.",
)
def _hierarchy(session: Session) -> Iterable[tuple[str, str, str]]:
    child, parent = m.LegalProvision, aliased(m.LegalProvision)
    rows = session.execute(
        sa.select(
            child.id,
            child.provision_type,
            child.path,
            child.legal_version_id,
            parent.id,
            parent.provision_type,
            parent.path,
            parent.legal_version_id,
        ).join(parent, parent.id == child.parent_provision_id)
    ).all()
    for cid, ctype, cpath, cver, pid, ptype, ppath, pver in rows:
        if cver != pver:
            yield "provision", cid, f"{cid} has parent {pid} from another version ({pver})"
        elif ctype in _RANK and ptype in _RANK and _RANK[ctype] <= _RANK[ptype]:
            yield "provision", cid, f"{cid} is a {ctype.value} under a {ptype.value} ({pid})"
        elif ptype in _ARTICLE_LEVEL and not cpath.startswith(ppath + "/"):
            yield "provision", cid, f"path {cpath!r} does not extend its parent's path {ppath!r}"


# --- Relationships -----------------------------------------------------------------------------------------
@rule(
    "V-R1",
    "Repeals come from an authority of at least the same rank",
    Severity.WARN,
    "Check the repealing document; a lower-ranked authority cannot repeal a higher one's act. Flag the edge.",
)
def _authority_rank(session: Session) -> Iterable[tuple[str, str, str]]:
    order = {
        AuthorityLevel.CENTRAL: 3,
        AuthorityLevel.PROVINCIAL: 2,
        AuthorityLevel.DISTRICT: 1,
        AuthorityLevel.COMMUNE: 0,
    }
    r, d, w = m.LegalRelationship, m.LegalDocument, m.LegalWork
    src_auth, tgt_auth = aliased(m.LegalAuthority), aliased(m.LegalAuthority)
    rows = session.execute(
        sa.select(r.id, r.relationship_type, src_auth.authority_level, tgt_auth.authority_level, r.target_entity_id)
        .join(d, d.id == r.source_document_id)
        .join(src_auth, src_auth.id == d.issuing_authority_id)
        .join(w, sa.and_(r.target_entity_type == EntityType.WORK, w.id == r.target_entity_id))
        .join(tgt_auth, tgt_auth.id == w.issuing_authority_id)
        .where(
            r.relationship_type.in_(
                [RelationshipType.REPEALS, RelationshipType.REPLACES, RelationshipType.PARTIALLY_REPEALS]
            )
        )
    ).all()
    for edge_id, kind, source_level, target_level, target in rows:
        if source_level in order and target_level in order and order[source_level] < order[target_level]:
            yield (
                "relationship",
                str(edge_id),
                (f"a {source_level.value} authority {kind.value} {target}, issued by a {target_level.value} authority"),
            )


@rule(
    "V-R2",
    "REPLACES has no cycles",
    Severity.BLOCK,
    "One of the edges in the cycle has the wrong direction or target; review them and reject the wrong one.",
)
def _replace_cycles(session: Session) -> Iterable[tuple[str, str, str]]:
    r, d = m.LegalRelationship, m.LegalDocument
    rows = session.execute(
        sa.select(sa.func.coalesce(d.legal_work_id, r.source_entity_id), r.target_entity_id)
        .outerjoin(d, sa.and_(r.source_entity_type == EntityType.DOCUMENT, d.id == r.source_entity_id))
        .where(r.relationship_type == RelationshipType.REPLACES, r.status != FactStatus.REJECTED)
    ).all()
    graph: dict[str, set[str]] = defaultdict(set)
    for source, target in rows:
        graph[source].add(target)
    reported: set[frozenset[str]] = set()
    for start in list(graph):
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in graph.get(node, ()):
                if nxt == start:
                    key = frozenset(path)
                    if key not in reported:
                        reported.add(key)
                        yield "work", start, "REPLACES cycle: " + " -> ".join([*path, start])
                elif nxt not in path:
                    stack.append((nxt, [*path, nxt]))


@rule(
    "V-R4",
    "Partial repeals say what they repeal",
    Severity.BLOCK,
    'Set scope to the repealed provisions, e.g. {"text": "khoản 2 Điều 17"}; without it the edge is unusable.',
)
def _partial_without_scope(session: Session) -> Iterable[tuple[str, str, str]]:
    r = m.LegalRelationship
    for edge in session.scalars(
        sa.select(r).where(r.relationship_type == RelationshipType.PARTIALLY_REPEALS, r.scope.is_(None))
    ):
        yield "relationship", str(edge.id), f"partial repeal of {edge.target_entity_id} has no scope"


@rule(
    "V-R5",
    "Edges follow the ontology's domain and range",
    Severity.BLOCK,
    "Change the edge's type or endpoints to an allowed combination (ontology/vocabulary.py).",
)
def _domain_range(session: Session) -> Iterable[tuple[str, str, str]]:
    r = m.LegalRelationship
    rows = session.execute(
        sa.select(
            r.source_entity_type,
            r.relationship_type,
            r.target_entity_type,
            sa.func.min(sa.cast(r.id, sa.String)),
            sa.func.count(),
        ).group_by(r.source_entity_type, r.relationship_type, r.target_entity_type)
    ).all()
    for source_type, kind, target_type, example, count in rows:
        if kind not in EDGE_SPECS:
            continue
        try:
            check_edge(source_type, kind, target_type, has_scope=True)
        except RelationshipError as exc:
            yield "relationship", example, f"{count} edge(s): {exc}"


# --- Time --------------------------------------------------------------------------------------------------
@rule(
    "V-T1",
    "Versions of one work do not overlap",
    Severity.BLOCK,
    "Close the earlier version on the later one's valid_from, or mark one of them draft or superseded.",
)
def _overlaps(session: Session) -> Iterable[tuple[str, str, str]]:
    a, b = m.LegalVersion, aliased(m.LegalVersion)
    far = sa.cast(sa.literal("infinity"), sa.Date)
    rows = session.execute(
        sa.select(a.id, b.id, sa.func.greatest(a.valid_from, b.valid_from))
        .join(b, sa.and_(a.legal_work_id == b.legal_work_id, a.id < b.id))
        .where(
            a.status != VersionStatus.DRAFT,
            b.status != VersionStatus.DRAFT,
            a.superseded_record_id.is_(None),
            b.superseded_record_id.is_(None),
            a.valid_from < sa.func.coalesce(b.valid_to, far),
            b.valid_from < sa.func.coalesce(a.valid_to, far),
        )
    ).all()
    for first, second, since in rows:
        yield "version", first, f"version {first} overlaps {second} from {since}"


@rule(
    "V-T2",
    "Provision windows sit inside their version",
    Severity.WARN,
    "Check the clause that sets the provision's own date; a provision cannot take effect before its version.",
)
def _provision_windows(session: Session) -> Iterable[tuple[str, str, str]]:
    p, v = m.LegalProvision, m.LegalVersion
    rows = session.execute(
        sa.select(p.id, p.effective_from, v.valid_from, v.valid_to)
        .join(v, v.id == p.legal_version_id)
        .where(
            p.effective_from.is_not(None),
            sa.or_(p.effective_from < v.valid_from, sa.and_(v.valid_to.is_not(None), p.effective_from >= v.valid_to)),
        )
    ).all()
    for pid, start, valid_from, valid_to in rows:
        yield "provision", pid, f"{pid} takes effect {start}, outside its version [{valid_from}, {valid_to or '∞'})"


@rule(
    "V-T3",
    "Version start dates are backed by evidence",
    Severity.WARN,
    "Store the effective-date clause as version evidence, or mark the version's temporal_certainty unresolved.",
)
def _unsupported_start(session: Session) -> Iterable[tuple[str, str, str]]:
    v, vd, d = m.LegalVersion, m.LegalVersionDocument, m.LegalDocument
    has_evidence = v.version_evidence.contains([{"kind": "effective_date"}])
    matching_document = sa.exists().where(
        vd.legal_version_id == v.id, d.id == vd.legal_document_id, d.effective_date == v.valid_from
    )
    consolidated = v.version_evidence.contains([{"kind": "consolidation"}])
    for version_id, valid_from in session.execute(
        sa.select(v.id, v.valid_from).where(
            v.status != VersionStatus.DRAFT,
            ~has_evidence,
            ~matching_document,
            ~consolidated,
            v.temporal_certainty != TemporalCertainty.UNRESOLVED,
        )
    ):
        yield "version", version_id, f"nothing stored says why version {version_id} starts on {valid_from}"


@rule(
    "V-T4",
    "Documents take effect after they are promulgated",
    Severity.WARN,
    "Re-read the dates: an effective date before the promulgation date is usually a parsing error.",
)
def _effective_before_promulgation(session: Session) -> Iterable[tuple[str, str, str]]:
    d = m.LegalDocument
    for doc in session.scalars(sa.select(d).where(d.effective_date < d.promulgation_date)):
        yield (
            "document",
            doc.id,
            f"{doc.id} takes effect {doc.effective_date}, before promulgation {doc.promulgation_date}",
        )


@rule(
    "V-T5",
    "Unresolved or conflicting dates are listed for review",
    Severity.WARN,
    "Confirm the date from the official text, then set the certainty to 'stated' (or 'derived', with the rule).",
)
def _uncertain_dates(session: Session) -> Iterable[tuple[str, str, str]]:
    uncertain = [TemporalCertainty.CONFLICTING, TemporalCertainty.UNRESOLVED]
    d, v = m.LegalDocument, m.LegalVersion
    for doc in session.scalars(sa.select(d).where(d.effective_date_certainty.in_(uncertain))):
        yield "document", doc.id, f"{doc.id} effective date is {doc.effective_date_certainty.value}"
    for version in session.scalars(
        sa.select(v).where(v.temporal_certainty.in_(uncertain), v.status != VersionStatus.DRAFT)
    ):
        yield "version", version.id, f"{version.id} dates are {version.temporal_certainty.value}"


# --- Evidence ----------------------------------------------------------------------------------------------
@rule(
    "V-E1",
    "Validated facts have evidence",
    Severity.WARN,
    "Attach a primary evidence span (the sentence that states the fact). Edges with only legacy JSON evidence "
    "need a span backfilled.",
)
def _facts_without_evidence(session: Session) -> Iterable[tuple[str, str, str]]:
    r, fe = m.LegalRelationship, m.FactEvidence
    has_span = sa.exists().where(
        fe.fact_type == FactType.RELATIONSHIP, fe.fact_id == sa.cast(r.id, sa.String), fe.role == EvidenceRole.PRIMARY
    )
    rows = session.execute(
        sa.select(r.id, r.relationship_type, r.evidence["snippet"].astext).where(
            r.status == FactStatus.VALIDATED, ~has_span
        )
    ).all()
    for edge_id, kind, snippet in rows:
        detail = "only legacy JSON evidence" if snippet else "no evidence at all"
        yield "relationship", str(edge_id), f"validated {kind.value} edge has {detail}"
    t = m.LegalTerm
    term_span = sa.exists().where(fe.fact_type == FactType.TERM_DEFINITION, fe.fact_id == t.id)
    for term_id in session.scalars(sa.select(t.id).where(t.status == FactStatus.VALIDATED, ~term_span)):
        yield "term", term_id, f"validated term {term_id} has no evidence span"


@rule(
    "V-E2",
    "No validated fact rests only on contradicting evidence",
    Severity.BLOCK,
    "Re-review the fact: its only evidence contradicts it. Flag or reject it.",
)
def _contradicted(session: Session) -> Iterable[tuple[str, str, str]]:
    fe = m.FactEvidence
    rows = session.execute(
        sa.select(fe.fact_type, fe.fact_id)
        .group_by(fe.fact_type, fe.fact_id)
        .having(sa.func.bool_and(fe.role == EvidenceRole.CONTRADICTING))
    ).all()
    validated_edges = {
        str(i)
        for i in session.scalars(
            sa.select(m.LegalRelationship.id).where(m.LegalRelationship.status == FactStatus.VALIDATED)
        )
    }
    for fact_type, fact_id in rows:
        if fact_type is not FactType.RELATIONSHIP or fact_id in validated_edges:
            yield fact_type.value, fact_id, f"{fact_type.value} {fact_id} has only contradicting evidence"


@rule(
    "V-E3",
    "Evidence spans are internally consistent",
    Severity.BLOCK,
    "Recompute quote_hash from the quote and the offsets from the source text.",
)
def _span_integrity(session: Session) -> Iterable[tuple[str, str, str]]:
    for span in session.scalars(sa.select(m.EvidenceSpan)):
        expected = "sha256:" + hashlib.sha256(span.quote.encode("utf-8")).hexdigest()
        if span.quote_hash != expected:
            yield "evidence_span", span.id, f"span {span.id} quote_hash does not match its quote"
        elif (
            span.char_start is not None
            and span.char_end is not None
            and span.char_end - span.char_start != len(span.quote)
        ):
            yield (
                "evidence_span",
                span.id,
                f"span {span.id} offsets span {span.char_end - span.char_start} chars, quote has {len(span.quote)}",
            )
        elif span.provision_id is not None:
            provision = session.get(m.LegalProvision, span.provision_id)
            if provision is not None and span.quote not in provision.exact_text:
                yield "evidence_span", span.id, f"span {span.id} quote does not occur in provision {span.provision_id}"


# --- Terms and citations -----------------------------------------------------------------------------------
@rule(
    "V-D1",
    "A defined term occurs in its defining provision",
    Severity.WARN,
    "Check the extraction: the label should appear in the provision that defines it.",
)
def _term_in_text(session: Session) -> Iterable[tuple[str, str, str]]:
    t, p = m.LegalTerm, m.LegalProvision
    rows = session.execute(sa.select(t.id, t.label, p.exact_text).join(p, p.id == t.defining_provision_id)).all()
    for term_id, label, text in rows:
        if label.lower() not in text.lower():
            yield "term", term_id, f"'{label}' does not occur in its defining provision"


@rule(
    "V-C1",
    "Selected citation resolutions point to something that exists",
    Severity.WARN,
    "Re-resolve the mention, or ingest the cited document.",
)
def _citation_targets(session: Session) -> Iterable[tuple[str, str, str]]:
    res = m.CitationResolution
    for resolution in session.scalars(sa.select(res).where(res.selected)):
        table = entity_table(resolution.target_entity_type)
        if session.get(table, resolution.target_entity_id) is None:
            yield (
                "citation_resolution",
                resolution.id,
                (f"{resolution.target_entity_type.value} {resolution.target_entity_id} does not exist"),
            )


# --- M3: citation, temporal and completeness rules ----------------------------------------------------------
@rule(
    "V-C2",
    "A resolved citation points at the provision it names",
    Severity.BLOCK,
    "A citation must never be silently mapped to another provision: re-resolve it, or correct it by hand with a note.",
)
def _citation_remapped(session: Session) -> Iterable[tuple[str, str, str]]:
    mention, res = m.CitationMention, m.CitationResolution
    rows = session.execute(
        sa.select(mention.id, mention.target_key, res.target_path, res.method)
        .join(res, res.mention_id == mention.id)
        .where(res.selected, res.target_path.is_not(None), res.method != ResolutionMethod.MANUAL)
    ).all()
    for mention_id, target_key, path, _method in rows:
        named = target_key.split("|", 1)[1] if "|" in target_key else ""
        if named and path != named:
            yield "citation_mention", mention_id, f"names {named} but the selected resolution points at {path}"


@rule(
    "V-C3",
    "Citation evidence matches the source",
    Severity.BLOCK,
    "The mention text must occur at its offsets in the citing provision, and the evidence must be the target's text.",
)
def _citation_evidence(session: Session) -> Iterable[tuple[str, str, str]]:
    mention, res, p = m.CitationMention, m.CitationResolution, m.LegalProvision
    for mention_id, raw, start, end, text in session.execute(
        sa.select(mention.id, mention.raw_text, mention.char_start, mention.char_end, p.exact_text).join(
            p, p.id == mention.from_provision_id
        )
    ):
        if start is not None and end is not None and text[start:end] != raw:
            yield "citation_mention", mention_id, f"'{raw[:60]}' is not at offsets {start}-{end} of its provision"
    target = aliased(m.LegalProvision)
    for res_id, evidence, target_text in session.execute(
        sa.select(res.id, res.evidence_text, target.exact_text)
        .join(target, target.id == res.target_entity_id)
        .where(res.target_entity_type == EntityType.PROVISION, res.evidence_text.is_not(None))
    ):
        if evidence and evidence not in target_text:
            yield "citation_resolution", res_id, "evidence text does not occur in the target provision"


@rule(
    "V-C4",
    "A citation's version fits the date it is read on",
    Severity.WARN,
    "The cited law was not in force on the citing provision's date: check whether a later version or the "
    "replacing law is meant.",
)
def _citation_version_date(session: Session) -> Iterable[tuple[str, str, str]]:
    res, p, v = m.CitationResolution, m.LegalProvision, m.LegalVersion
    rows = session.execute(
        sa.select(res.id, res.resolved_as_of, v.id, v.valid_from, v.valid_to)
        .join(p, p.id == res.target_entity_id)
        .join(v, v.id == p.legal_version_id)
        .where(res.selected, res.target_entity_type == EntityType.PROVISION, res.resolved_as_of.is_not(None))
    ).all()
    for res_id, day, version_id, start, end in rows:
        if day is None:
            continue
        if day < start or (end is not None and day >= end):
            yield "citation_resolution", res_id, f"read on {day}, but {version_id} is in force [{start}, {end or '∞'})"


@rule(
    "V-C5",
    "Low-confidence mappings are never certified without review",
    Severity.BLOCK,
    "Set the resolution back to candidate; only a reviewer may certify it.",
)
def _auto_certified_low_confidence(session: Session) -> Iterable[tuple[str, str, str]]:
    res = m.CitationResolution
    for row in session.scalars(
        sa.select(res).where(res.status == FactStatus.VALIDATED, res.confidence < 0.9, res.reviewed_by.is_(None))
    ):
        yield "citation_resolution", row.id, f"validated with confidence {row.confidence:.2f} and no reviewer"


@rule(
    "V-T6",
    "Relationship dates are plausible",
    Severity.WARN,
    "An edge cannot take effect before the document that establishes it was promulgated; re-read the date.",
)
def _relationship_dates(session: Session) -> Iterable[tuple[str, str, str]]:
    r, d = m.LegalRelationship, m.LegalDocument
    rows = session.execute(
        sa.select(r.id, r.relationship_type, r.effective_date, d.promulgation_date)
        .join(d, d.id == r.source_document_id)
        .where(r.effective_date < d.promulgation_date)
    ).all()
    for edge_id, kind, when, promulgated in rows:
        yield "relationship", str(edge_id), f"{kind.value} takes effect {when}, before promulgation {promulgated}"


@rule(
    "V-T7",
    "Contradictory date metadata is flagged",
    Severity.WARN,
    "The source page and the text disagree on a date. The text wins; confirm and record the decision.",
)
def _contradictory_dates(session: Session) -> Iterable[tuple[str, str, str]]:
    for doc in session.scalars(sa.select(m.LegalDocument).where(m.LegalDocument.extra["issues"].is_not(None))):
        for issue in (doc.extra or {}).get("issues", []):
            if isinstance(issue, str) and issue.startswith("source says effective"):
                yield "document", doc.id, issue


@rule(
    "V-S1",
    "Parsed versions are complete (no missing article numbers)",
    Severity.WARN,
    "A gap in article numbers usually means a lost page or a parsing error; compare with the source.",
)
def _article_gaps(session: Session) -> Iterable[tuple[str, str, str]]:
    p = m.LegalProvision
    rows = session.execute(
        sa.select(p.legal_version_id, p.provision_number).where(p.provision_type == ProvisionType.ARTICLE)
    ).all()
    numbers: dict[str, set[int]] = defaultdict(set)
    for version_id, number in rows:
        if number and number.isdigit():
            numbers[version_id].add(int(number))
    for version_id, seen in sorted(numbers.items()):
        ordered = sorted(seen)
        for low, high in itertools.pairwise(ordered):
            if high - low > 1:
                yield "version", version_id, f"Điều {low + 1}–{high - 1} missing between Điều {low} and {high}"
