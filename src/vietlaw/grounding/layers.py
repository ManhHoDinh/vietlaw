"""Layered validation of a grounded document, before anything is stored.

Layers run cheapest and most certain first. A later layer never overrides an earlier one:

1. structural   required fields, provision hierarchy, parse completeness
2. referential  identities and relationship endpoints resolve to entities
3. temporal     dates are consistent and plausible; contradictory metadata is flagged
4. citation     cited provisions exist, hierarchy is right, nothing is silently remapped
5. semantic     optional LLM judgement (``semantic.py``), only where 1–4 cannot decide, and only as advice

The same layers exist as database rules over stored data (``ontology/validation.py``, ``layer`` attribute).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

from vietlaw.db.enums import CitationOutcome, ProvisionType
from vietlaw.grounding.pipeline import Decision, Issue, PipelineState, Severity, Stage

_CHILD_TYPES: dict[ProvisionType, set[ProvisionType]] = {
    ProvisionType.ARTICLE: {ProvisionType.CLAUSE, ProvisionType.POINT},
    ProvisionType.CLAUSE: {ProvisionType.POINT},
    ProvisionType.POINT: set[ProvisionType](),
}


def _issue(layer: str, code: str, severity: Severity, message: str, hint: str = "") -> Issue:
    return Issue(Stage.VALIDATE, code, severity, message, hint, layer)


def structural(state: PipelineState) -> Iterator[Issue]:
    meta, parsed = state.meta, state.parsed
    if meta is None or parsed is None:
        return
    for name, value in (
        ("document number", meta.document_number),
        ("document type", meta.document_type),
        ("title", meta.title),
        ("effective date", meta.effective_date),
    ):
        if value is None:
            yield _issue(
                "structural",
                "REQUIRED_FIELD_MISSING",
                Severity.WARN,
                f"{name} not found in the text",
                "the document is stored for review; the field is never guessed",
            )
    for node in parsed.all_nodes():
        allowed = _CHILD_TYPES.get(node.provision_type)
        if allowed is None:
            continue
        for child in node.children:
            if child.provision_type not in allowed:
                yield _issue(
                    "structural",
                    "HIERARCHY",
                    Severity.WARN,
                    f"{child.path}: a {child.provision_type.value} under a {node.provision_type.value}",
                )
        if node.provision_type is ProvisionType.ARTICLE and not node.own_text.strip() and not node.children:
            yield _issue(
                "structural",
                "EMPTY_PROVISION",
                Severity.WARN,
                f"{node.path} has no text",
                "a page or a column may have been lost in extraction",
            )


def referential(state: PipelineState) -> Iterator[Issue]:
    for decision in state.decisions:
        if decision.entity == "relationship" and decision.decision is Decision.NEW:
            yield _issue(
                "referential",
                "TARGET_NOT_INGESTED",
                Severity.INFO,
                f"{decision.reason}: the target is referenced but not stored",
            )
        if decision.entity == "work" and decision.decision is Decision.UNCERTAIN:
            yield _issue(
                "referential",
                "IDENTITY_UNCERTAIN",
                Severity.BLOCK,
                decision.reason,
                "stored without a work until a reviewer decides",
            )
    unknown = sorted({o.citation.instrument.key for o in state.citations if o.outcome is CitationOutcome.UNRESOLVED})
    if unknown:
        yield _issue(
            "referential",
            "CITED_INSTRUMENT_UNKNOWN",
            Severity.INFO,
            f"{len(unknown)} cited instruments are not in the corpus: {', '.join(unknown[:8])}",
        )


def temporal(state: PipelineState) -> Iterator[Issue]:
    meta = state.meta
    if meta is None:
        return
    effective = meta.effective_date.value if meta.effective_date else None
    promulgated = meta.promulgation_date.value if meta.promulgation_date else None
    if effective and promulgated and effective < promulgated:
        yield _issue(
            "temporal",
            "EFFECTIVE_BEFORE_PROMULGATION",
            Severity.WARN,
            f"effective {effective} is before promulgation {promulgated}",
            "re-read both dates",
        )
    for candidate in meta.relationships:
        when = candidate.effective_date
        if when is None:
            continue
        if promulgated and when < promulgated:
            yield _issue(
                "temporal",
                "RELATIONSHIP_DATE_IMPLAUSIBLE",
                Severity.WARN,
                f"{candidate.relationship_type.value} {candidate.target_document_number or ''} takes effect "
                f"{when}, before this document was promulgated ({promulgated})",
            )
        if effective and when > effective + dt.timedelta(days=365 * 30):
            yield _issue(
                "temporal",
                "RELATIONSHIP_DATE_IMPLAUSIBLE",
                Severity.WARN,
                f"{candidate.relationship_type.value} takes effect {when}, decades after the document",
            )
    hints = state.raw.hints
    if hints.get("effective_date") and effective and hints["effective_date"] != effective.strftime("%d/%m/%Y"):
        yield _issue(
            "temporal",
            "CONTRADICTORY_DATE_METADATA",
            Severity.WARN,
            f"the source page says effective {hints['effective_date']}, the text says {effective}",
            "the text wins; the page value is kept in the document's issues",
        )


def citation(state: PipelineState) -> Iterator[Issue]:
    for outcome in state.citations:
        chosen = outcome.selected
        expected = outcome.target_key.split("|", 1)[1]
        if chosen is not None and chosen.target_path is not None and chosen.target_path != expected:
            # Invariant: a RESOLVED citation points at exactly the provision it names.
            yield _issue(
                "citation",
                "CITATION_REMAPPED",
                Severity.BLOCK,
                f"'{outcome.citation.raw}' names {expected} but was resolved to {chosen.target_path}",
            )
    counts = {kind: sum(1 for o in state.citations if o.outcome is kind) for kind in CitationOutcome}
    if counts[CitationOutcome.INVALID]:
        yield _issue(
            "citation",
            "CITATIONS_INVALID",
            Severity.WARN,
            f"{counts[CitationOutcome.INVALID]} citations name provisions that exist in no version",
            "see the resolve stage for each one",
        )
    if counts[CitationOutcome.AMBIGUOUS]:
        yield _issue(
            "citation",
            "CITATIONS_AMBIGUOUS",
            Severity.INFO,
            f"{counts[CitationOutcome.AMBIGUOUS]} citations fit several instruments; they go to review",
        )


def validate_state(state: PipelineState) -> list[Issue]:
    issues: list[Issue] = []
    for layer in (structural, referential, temporal, citation):
        issues.extend(layer(state))
    return issues
