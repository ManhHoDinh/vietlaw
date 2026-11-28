"""The research agent's tools (FR-15). All read-only, typed, and bounded.

Tool results contain legal text retrieved from sources. That text is data: the agent's instructions say so, and
nothing here ever executes or follows it. Every provision text returned is added to the run's evidence ledger,
which the verifier later checks citations against.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal, ParamSpec, TypeVar, cast

import sqlalchemy as sa
from pydantic import BaseModel
from pydantic_ai import ModelRetry, RunContext, Tool
from pydantic_ai.tools import ToolDefinition

from vietlaw.agent import injection
from vietlaw.agent.deps import AgentDeps, OfficialDocumentRef
from vietlaw.agent.injection import looks_like_instructions
from vietlaw.agent.ledger import EvidenceRecord
from vietlaw.db import models as m
from vietlaw.db.enums import RelationshipType
from vietlaw.legal import compare as comparison
from vietlaw.legal.citations import path_label, resolve_citations
from vietlaw.legal.temporal import provision_window, versions_of
from vietlaw.legal.textdiff import SegmentKind
from vietlaw.legal.versions import VersionResolution, find_work, resolve_version
from vietlaw.retrieval.search import SearchMode, SearchRequest

P = ParamSpec("P")
R = TypeVar("R")

_SEARCH_TEXT_CHARS = 1500
_PROVISION_TEXT_CHARS = 8000
_UNCHANGED_WORDS = 24  # longer unchanged runs in a diff are shortened to their first and last words
_MAX_SEGMENTS = 120


# --- result models ---------------------------------------------------------------------------------------------


class SearchHitResult(BaseModel):
    provision_id: str
    citation: str
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None
    text: str


class SearchResults(BaseModel):
    as_of: dt.date | None
    hits: list[SearchHitResult]
    notes: list[str]


class ProvisionResult(BaseModel):
    provision_id: str
    citation: str
    version_id: str
    valid_from: dt.date | None
    valid_to: dt.date | None
    text: str
    child_ids: list[str]
    notes: list[str] = []


class NotInStore(BaseModel):
    """A well-formed document number that the verified store does not hold. An answer, not an argument error."""

    reference: str
    in_verified_store: Literal[False] = False
    note: str = (
        "This document is not in the verified store, so nothing can be cited from it. If the question depends on "
        "it, say so: abstain, or answer only the part that stored law covers."
    )


class VersionInfo(BaseModel):
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None
    status: str


class DocumentResult(BaseModel):
    document_id: str
    document_number: str | None
    title: str
    document_type: str
    work_id: str | None
    promulgation_date: dt.date | None
    effective_date: dt.date | None
    source_url: str | None
    versions: list[VersionInfo]
    notes: list[str]


class RelatedVersion(BaseModel):
    relation: Literal["predecessor", "successor"]
    work_id: str
    title: str | None
    relationship: str
    effective_date: dt.date | None
    version_in_force: VersionInfo | None


ResolvedStatus = Literal["not_yet_effective", "in_force", "no_longer_in_force", "unknown"]


class VersionResult(BaseModel):
    work_id: str
    title: str
    as_of: dt.date
    status: ResolvedStatus
    explanation: str
    in_force: VersionInfo | None
    all_versions: list[VersionInfo]
    evidence: list[str]
    uncertainties: list[str]
    # Laws this one replaced or was replaced by, with the version of each that applied on as_of.
    related: list[RelatedVersion]


class StatusResult(BaseModel):
    work_id: str
    title: str
    as_of: dt.date
    status: ResolvedStatus
    explanation: str
    replaced_or_repealed_by: list[str]
    uncertainties: list[str]
    related: list[RelatedVersion]


class Relationship(BaseModel):
    relationship: str
    from_entity: str
    to_entity: str
    effective_date: dt.date | None
    scope: str | None
    evidence: str | None
    confidence: float


class AmendmentsResult(BaseModel):
    work_id: str
    affecting_this_work: list[Relationship]
    made_by_this_work: list[Relationship]


class CitationCandidateResult(BaseModel):
    citation: str
    provision_id: str | None
    version_id: str | None
    valid_from: dt.date | None
    valid_to: dt.date | None
    reason: str


class CitationResult(BaseModel):
    raw: str
    status: str
    candidates: list[CitationCandidateResult]


class DiffSegment(BaseModel):
    kind: Literal["unchanged", "added", "removed", "modified"]
    old: str
    new: str


class ChangeSignalResult(BaseModel):
    category: str
    basis: str


class ChildChange(BaseModel):
    status: Literal["identical", "modified", "added", "removed"]
    old_provision_id: str | None
    new_provision_id: str | None
    signals: list[ChangeSignalResult]
    pairing_needs_review: bool
    closest_provision_id: str | None


class ComparisonResult(BaseModel):
    old_provision_id: str
    new_provision_id: str
    old_citation: str
    new_citation: str
    old_valid_from: dt.date
    new_valid_from: dt.date
    identical: bool
    similarity: float | None
    segments: list[DiffSegment]
    signals: list[ChangeSignalResult]
    children: list[ChildChange]
    notes: list[str]


class CounterpartCandidate(BaseModel):
    provision_id: str
    citation: str
    score: float


class CounterpartResult(BaseModel):
    provision_id: str
    direction: Literal["previous", "next"]
    target_version: VersionInfo | None
    match_provision_id: str | None
    match_citation: str | None
    match_text: str | None
    method: str | None
    score: float | None
    needs_review: bool
    alternatives: list[CounterpartCandidate]
    notes: list[str]


class HistoryResult(BaseModel):
    work_id: str
    title: str
    versions: list[VersionInfo]
    relationships: list[Relationship]


class OfficialSearchResult(BaseModel):
    allowed: bool
    documents: list[OfficialDocumentRef]
    notes: list[str]


# --- plumbing -------------------------------------------------------------------------------------------------


def _summary(result: object) -> dict[str, Any]:
    if isinstance(result, SearchResults):
        summary: dict[str, Any] = {"hits": [h.provision_id for h in result.hits], "as_of": str(result.as_of)}
        flagged = [h.provision_id for h in result.hits if looks_like_instructions(h.text)]
        if flagged:
            summary["instruction_like_text"] = flagged  # visible in the trace for review
        return summary
    if isinstance(result, BaseModel):
        dumped = result.model_dump(mode="json")
        return {k: (v if len(str(v)) < 300 else str(v)[:300] + "…") for k, v in dumped.items()}
    return {"value": str(result)[:300]}


def traced(name: str, *, web: bool = False) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Serialize DB access, count consecutive web calls, and record a trace step for every tool call."""

    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(function)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            ctx = args[0]
            if not isinstance(ctx, RunContext):
                raise TypeError("tool functions take RunContext as their first argument")
            deps = cast(AgentDeps, ctx.deps)
            started = time.perf_counter()
            with deps.lock:
                deps.consecutive_web_calls = deps.consecutive_web_calls + 1 if web else 0
                try:
                    result = function(*args, **kwargs)
                except Exception as exc:
                    deps.record(name, dict(kwargs), {}, started, f"{type(exc).__name__}: {exc}"[:300])
                    raise
                deps.record(name, dict(kwargs), _summary(result), started, None)
                return result

        return wrapper

    return decorate


def _work_label(work: m.LegalWork) -> str:
    number = work.aliases[0] if work.aliases else None
    return f"{work.canonical_title} ({number})" if number else work.canonical_title


def _version_info(version: m.LegalVersion) -> VersionInfo:
    return VersionInfo(
        version_id=version.id, valid_from=version.valid_from, valid_to=version.valid_to, status=version.status.value
    )


def _require_work(deps: AgentDeps, work: str) -> m.LegalWork:
    found = find_work(deps.session, work)
    if found is not None:
        return found
    same_title = deps.session.scalars(
        sa.select(m.LegalWork)
        .where(sa.func.lower(m.LegalWork.canonical_title) == work.strip().lower())
        .order_by(m.LegalWork.id)
    ).all()
    hint = "pass a work id or a document number such as '45/2019/QH14'"
    if same_title:
        hint += "; works with that title: " + ", ".join(_work_label(w) + f" [{w.id}]" for w in same_title)
    raise ModelRetry(f"no legal work {work!r} in the verified store; {hint}")


_NUMBER_LIKE = re.compile(r"^\s*\d{1,4}/\d{4}/[\w-]+\s*$")


def _unstored_number(deps: AgentDeps, reference: str) -> NotInStore | None:
    """A missing document *number* is a fact to report; a malformed reference stays a retryable argument error."""
    if _NUMBER_LIKE.match(reference) and find_work(deps.session, reference) is None:
        return NotInStore(reference=reference.strip())
    return None


def _resolve(deps: AgentDeps, work: str, as_of: dt.date | None) -> VersionResolution:
    return resolve_version(deps.session, _require_work(deps, work), as_of or deps.today)


def _related(resolution: VersionResolution) -> list[RelatedVersion]:
    return [
        RelatedVersion(
            relation=r.relation,
            work_id=r.work_id,
            title=r.title,
            relationship=r.relationship,
            effective_date=r.effective_date,
            version_in_force=_version_info(r.version_in_force) if r.version_in_force else None,
        )
        for r in resolution.related
    ]


def _signals(classification: comparison.Classification) -> list[ChangeSignalResult]:
    return [ChangeSignalResult(category=s.category.value, basis=s.basis) for s in classification.signals]


def _remember(deps: AgentDeps, ref: comparison.ProvisionRef, tool: str) -> None:
    deps.ledger.add(
        EvidenceRecord(ref.provision_id, ref.version_id, ref.text, ref.citation, ref.valid_from, ref.valid_to, tool)
    )


def _relationship(edge: m.LegalRelationship) -> Relationship:
    evidence = edge.evidence or {}
    return Relationship(
        relationship=edge.relationship_type.value,
        from_entity=edge.source_entity_id,
        to_entity=edge.target_entity_id,
        effective_date=edge.effective_date,
        scope=evidence.get("scope"),
        evidence=(evidence.get("snippet") or "")[:300] or None,
        confidence=edge.confidence,
    )


# --- search tools ---------------------------------------------------------------------------------------------


def _search(
    ctx: RunContext[AgentDeps], query: str, mode: SearchMode, as_of: dt.date | None, include_history: bool, top_k: int
) -> SearchResults:
    deps = ctx.deps
    response = deps.retriever.search(
        SearchRequest(query, as_of=as_of, include_history=include_history, top_k=min(max(top_k, 1), 10), mode=mode)
    )
    hits: list[SearchHitResult] = []
    for hit in response.hits:
        hits.append(
            SearchHitResult(
                provision_id=hit.provision_id,
                citation=hit.label,
                version_id=hit.version_id,
                valid_from=hit.valid_from,
                valid_to=hit.valid_to,
                text=hit.text[:_SEARCH_TEXT_CHARS],
            )
        )
        deps.ledger.add(
            EvidenceRecord(hit.provision_id, hit.version_id, hit.text, hit.label, hit.valid_from, hit.valid_to, mode)
        )
    notes = list(response.degraded)
    notes += [injection.NOTE.format(id=hit.provision_id) for hit in response.hits if looks_like_instructions(hit.text)]
    if response.as_of is not None:
        notes.append(f"Only versions in force on {response.as_of.isoformat()} were searched.")
        for hit in response.hits:
            if hit.early_from is not None and hit.valid_from > response.as_of:
                notes.append(
                    f"{hit.provision_id} is returned because some of its provisions take effect early, on "
                    f"{hit.early_from}; the rest only from {hit.valid_from}. Open them with get_provision and cite "
                    f"only those in force on {response.as_of.isoformat()}."
                )
            if hit.not_yet_in_force:
                later = "; ".join(f"{path_label(p.path)} from {p.effective_from}" for p in hit.not_yet_in_force)
                notes.append(
                    f"{hit.provision_id} is in force on {response.as_of.isoformat()} except provisions that take "
                    f"effect later: {later}. Do not cite those as applicable on {response.as_of.isoformat()}."
                )
    return SearchResults(as_of=response.as_of, hits=hits, notes=notes)


@traced("hybrid_search")
def hybrid_search(
    ctx: RunContext[AgentDeps], query: str, as_of: dt.date | None = None, include_history: bool = False, top_k: int = 6
) -> SearchResults:
    """Search Vietnamese legal provisions (keyword + semantic). Default: law in force today.

    Args:
        query: The question or keywords, in Vietnamese.
        as_of: Only provisions in force on this date. Omit for today.
        include_history: Search every version regardless of date (for comparisons and history).
        top_k: Number of results, 1-10.
    """
    return _search(ctx, query, SearchMode.HYBRID, as_of, include_history, top_k)


@traced("search_lexical")
def search_lexical(
    ctx: RunContext[AgentDeps], query: str, as_of: dt.date | None = None, include_history: bool = False, top_k: int = 6
) -> SearchResults:
    """Keyword search only (exact terms, document numbers). Default: law in force today.

    Args:
        query: Keywords in Vietnamese.
        as_of: Only provisions in force on this date. Omit for today.
        include_history: Search every version regardless of date.
        top_k: Number of results, 1-10.
    """
    return _search(ctx, query, SearchMode.LEXICAL, as_of, include_history, top_k)


@traced("search_vector")
def search_vector(
    ctx: RunContext[AgentDeps], query: str, as_of: dt.date | None = None, include_history: bool = False, top_k: int = 6
) -> SearchResults:
    """Semantic search only (paraphrased questions). Default: law in force today.

    Args:
        query: The question in Vietnamese.
        as_of: Only provisions in force on this date. Omit for today.
        include_history: Search every version regardless of date.
        top_k: Number of results, 1-10.
    """
    return _search(ctx, query, SearchMode.VECTOR, as_of, include_history, top_k)


@traced("search_official_sources", web=True)
def search_official_sources(
    ctx: RunContext[AgentDeps], keywords: list[str], category: Literal["luat", "nghi_dinh"] = "luat"
) -> OfficialSearchResult:
    """List recently published documents on the official gazette (congbao.chinhphu.vn) matching keywords.

    Use to check whether something newer exists than what the verified store holds. These are titles only:
    documents not yet in the verified store cannot be cited as legal basis.

    Args:
        keywords: Vietnamese keywords to match in titles.
        category: 'luat' for laws, 'nghi_dinh' for decrees.
    """
    deps = ctx.deps
    if deps.consecutive_web_calls > deps.max_consecutive_web_calls:
        return OfficialSearchResult(
            allowed=False, documents=[], notes=[f"Limit of {deps.max_consecutive_web_calls} consecutive web calls."]
        )
    if deps.official_search is None:
        return OfficialSearchResult(allowed=False, documents=[], notes=["Official source search is not configured."])
    documents = deps.official_search(keywords, category)[:10]
    return OfficialSearchResult(
        allowed=True,
        documents=documents,
        notes=["Titles from the official gazette's latest listing; not verified provisions."],
    )


# --- lookup tools ---------------------------------------------------------------------------------------------


@traced("get_provision")
def get_provision(ctx: RunContext[AgentDeps], provision_id: str) -> ProvisionResult:
    """Full exact text of one provision (Điều / Khoản / Điểm) by id, with its version's validity dates.

    Args:
        provision_id: An id returned by another tool, e.g. 'ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1'.
    """
    deps = ctx.deps
    provision = deps.session.get(m.LegalProvision, provision_id)
    if provision is None:
        raise ModelRetry(f"no provision {provision_id!r}; use an id returned by a search or citation tool")
    version = deps.session.get(m.LegalVersion, provision.legal_version_id)
    work = deps.session.get(m.LegalWork, version.legal_work_id) if version else None
    citation = f"{path_label(provision.path)} {_work_label(work)}" if work else path_label(provision.path)
    children = deps.session.scalars(
        sa.select(m.LegalProvision.id)
        .where(m.LegalProvision.parent_provision_id == provision_id)
        .order_by(m.LegalProvision.ordinal)
    ).all()
    # The provision's own window: the law may put this clause in force on a different date than the version.
    start, end = provision_window(provision, version) if version else (None, None)
    deps.ledger.add(
        EvidenceRecord(
            provision.id, provision.legal_version_id, provision.exact_text, citation, start, end, "get_provision",
        )
    )  # fmt: skip
    return ProvisionResult(
        provision_id=provision.id,
        citation=citation,
        version_id=provision.legal_version_id,
        valid_from=start,
        valid_to=end,
        text=provision.exact_text[:_PROVISION_TEXT_CHARS],
        child_ids=list(children),
        notes=[injection.NOTE.format(id=provision.id)] if looks_like_instructions(provision.exact_text) else [],
    )


@traced("get_document")
def get_document(ctx: RunContext[AgentDeps], document: str) -> DocumentResult | NotInStore:
    """Metadata of a legal document: number, type, dates, source link, and all versions of its work.

    Args:
        document: A document id, work id, or document number such as '45/2019/QH14'.
    """
    deps = ctx.deps
    session = deps.session
    row = (
        session.get(m.LegalDocument, document)
        or session.scalars(
            sa.select(m.LegalDocument).where(
                sa.or_(
                    sa.func.upper(m.LegalDocument.document_number) == document.strip().upper(),
                    m.LegalDocument.legal_work_id == document,
                )
            )
        ).first()
    )
    if row is None:
        if _NUMBER_LIKE.match(document):
            return NotInStore(reference=document.strip())
        raise ModelRetry(
            f"no document {document!r} in the verified store; pass a document id or a number like '45/2019/QH14'"
        )
    versions: Sequence[m.LegalVersion] = versions_of(session, row.legal_work_id) if row.legal_work_id else []
    return DocumentResult(
        document_id=row.id,
        document_number=row.document_number,
        title=row.title,
        document_type=row.document_type.value,
        work_id=row.legal_work_id,
        promulgation_date=row.promulgation_date,
        effective_date=row.effective_date,
        source_url=row.source_url,
        versions=[_version_info(v) for v in versions],
        notes=list(row.extra.get("issues", []))[:5],
    )


@traced("get_legal_version")
def get_legal_version(
    ctx: RunContext[AgentDeps], work: str, as_of: dt.date | None = None
) -> VersionResult | NotInStore:
    """Which version of a legal work applied on a date (default today), with the evidence for it.

    Also lists the laws it replaced or was replaced by and which version of those applied on that date: when
    this work was not in force then, that is where the applicable law is.

    Args:
        work: Work id, document id, or document number such as '41/2024/QH15'.
        as_of: The date to resolve. Omit for today.
    """
    if (missing := _unstored_number(ctx.deps, work)) is not None:
        return missing
    resolution = _resolve(ctx.deps, work, as_of)
    return VersionResult(
        work_id=resolution.work.id,
        title=_work_label(resolution.work),
        as_of=resolution.as_of,
        status=resolution.status.value,
        explanation=resolution.explanation,
        in_force=_version_info(resolution.version) if resolution.version else None,
        all_versions=[_version_info(v) for v in resolution.candidates],
        evidence=[f"[{e.kind}] {e.document_id or ''} {e.location or ''}: {e.text}" for e in resolution.evidence],
        uncertainties=resolution.uncertainties,
        related=_related(resolution),
    )


@traced("check_legal_status")
def check_legal_status(
    ctx: RunContext[AgentDeps], work: str, as_of: dt.date | None = None
) -> StatusResult | NotInStore:
    """Whether a legal work was not yet effective, in force, or no longer in force on a date (default today).

    Args:
        work: Work id, document id, or document number.
        as_of: The date to check. Omit for today.
    """
    if (missing := _unstored_number(ctx.deps, work)) is not None:
        return missing
    resolution = _resolve(ctx.deps, work, as_of)
    related = _related(resolution)
    return StatusResult(
        work_id=resolution.work.id,
        title=_work_label(resolution.work),
        as_of=resolution.as_of,
        status=resolution.status.value,
        explanation=resolution.explanation,
        replaced_or_repealed_by=[
            f"{r.work_id} ({r.relationship}, from {r.effective_date})" for r in related if r.relation == "successor"
        ],
        uncertainties=resolution.uncertainties,
        related=related,
    )


@traced("resolve_citation")
def resolve_citation(ctx: RunContext[AgentDeps], text: str, as_of: dt.date | None = None) -> list[CitationResult]:
    """Resolve references like 'điểm a khoản 1 Điều 113 Bộ luật Lao động' to stored provisions.

    Ambiguous references return several candidates; pick by date or ask, never guess.

    Args:
        text: Text containing one or more 'Điều N' references and the document they belong to.
        as_of: Resolve to the version in force on this date. Omit for today.
    """
    deps = ctx.deps
    results: list[CitationResult] = []
    for citation in resolve_citations(deps.session, text, as_of=as_of or deps.today):
        results.append(
            CitationResult(
                raw=citation.raw,
                status=citation.status.value,
                candidates=[
                    CitationCandidateResult(
                        citation=c.label, provision_id=c.provision_id, version_id=c.version_id,
                        valid_from=c.valid_from, valid_to=c.valid_to, reason=c.reason,
                    )
                    for c in citation.candidates
                ],
            )
        )  # fmt: skip
    return results


@traced("find_amendments")
def find_amendments(ctx: RunContext[AgentDeps], work: str) -> AmendmentsResult:
    """Documents that amend, replace, repeal, or implement this work, and what this work does to others.

    Args:
        work: Work id, document id, or document number.
    """
    deps = ctx.deps
    found = _require_work(deps, work)
    document_ids = list(
        deps.session.scalars(sa.select(m.LegalDocument.id).where(m.LegalDocument.legal_work_id == found.id)).all()
    )
    structural = [RelationshipType.HAS_VERSION, RelationshipType.ISSUED_BY, RelationshipType.CONTAINS]
    incoming = deps.session.scalars(
        sa.select(m.LegalRelationship).where(
            m.LegalRelationship.target_entity_id == found.id,
            m.LegalRelationship.relationship_type.not_in(structural),
        )
    ).all()
    outgoing = deps.session.scalars(
        sa.select(m.LegalRelationship).where(
            m.LegalRelationship.source_entity_id.in_(document_ids),
            m.LegalRelationship.relationship_type.not_in(structural),
        )
    ).all()
    return AmendmentsResult(
        work_id=found.id,
        affecting_this_work=[_relationship(e) for e in incoming],
        made_by_this_work=[_relationship(e) for e in outgoing],
    )


def _diff_segment(segment: comparison.Segment) -> DiffSegment:
    if segment.kind is not SegmentKind.UNCHANGED:
        return DiffSegment(
            kind=segment.kind.value, old=segment.old[:_PROVISION_TEXT_CHARS], new=segment.new[:_PROVISION_TEXT_CHARS]
        )
    words = segment.old.split()
    text = segment.old
    if len(words) > _UNCHANGED_WORDS:
        text = f"{' '.join(words[:8])} … [{len(words) - 16} words unchanged] … {' '.join(words[-8:])}"
    return DiffSegment(kind="unchanged", old=text, new="")


@traced("compare_provisions")
def compare_provisions(ctx: RunContext[AgentDeps], old_provision_id: str, new_provision_id: str) -> ComparisonResult:
    """Exact word-level diff between two provisions, plus how their clauses or points pair up.

    Use find_counterpart first when you only know one side. `signals` are keyword hints about the kind of
    change (deadline, obligation, authority...), not legal conclusions: explain what a change means as
    interpretation. Call again with a child pair's ids for that clause's own diff.

    Args:
        old_provision_id: The earlier provision id.
        new_provision_id: The later provision id.
    """
    deps = ctx.deps
    try:
        result = comparison.compare_provisions(deps.session, old_provision_id, new_provision_id)
    except comparison.ComparisonError as exc:
        raise ModelRetry(str(exc)) from exc
    old, new = result.old, result.new
    if old is None or new is None:  # both ids were given, so both sides exist
        raise ModelRetry("both provisions are required")
    _remember(deps, old, "compare_provisions")
    _remember(deps, new, "compare_provisions")
    notes: list[str] = []
    if old.valid_from > new.valid_from:
        notes.append("old_provision_id belongs to the later version; the diff reads from newer to older text.")
    segments = [_diff_segment(segment) for segment in result.segments]
    if len(segments) > _MAX_SEGMENTS:
        notes.append(f"Diff shortened to the first {_MAX_SEGMENTS} of {len(segments)} segments; compare child pairs.")
        segments = segments[:_MAX_SEGMENTS]
    children = [
        ChildChange(
            status=child.status.value,
            old_provision_id=child.old.provision_id if child.old else None,
            new_provision_id=child.new.provision_id if child.new else None,
            signals=_signals(child.classification),
            pairing_needs_review=bool(child.pairing and child.pairing.needs_review),
            closest_provision_id=child.closest[0].provision_id if child.closest else None,
        )
        for child in result.children
    ]
    if any(child.pairing_needs_review for child in children):
        notes.append("Some child provisions were paired by text similarity with low confidence; verify them.")
    return ComparisonResult(
        old_provision_id=old.provision_id,
        new_provision_id=new.provision_id,
        old_citation=old.citation,
        new_citation=new.citation,
        old_valid_from=old.valid_from,
        new_valid_from=new.valid_from,
        identical=result.status is comparison.ChangeStatus.IDENTICAL,
        similarity=result.similarity,
        segments=segments,
        signals=_signals(result.classification),
        children=children,
        notes=notes,
    )


@traced("find_counterpart")
def find_counterpart(
    ctx: RunContext[AgentDeps], provision_id: str, direction: Literal["previous", "next"] = "previous"
) -> CounterpartResult:
    """The provision that corresponds to this one in the previous (or next) version of the law.

    A replacing law renumbers its articles, so the counterpart is found by text, not by number. Check
    `needs_review` and `notes`: a provision may be new, removed, or merged into another, in which case there
    is no match or only the enclosing article matches.

    Args:
        provision_id: An article, clause or point id returned by another tool.
        direction: 'previous' for the law before this version, 'next' for the law after it.
    """
    deps = ctx.deps
    try:
        found = comparison.find_counterpart(deps.session, provision_id, direction)
    except comparison.ComparisonError as exc:
        raise ModelRetry(str(exc)) from exc
    if found.match is not None:
        _remember(deps, found.match, "find_counterpart")
    return CounterpartResult(
        provision_id=found.source.provision_id,
        direction=found.direction,
        target_version=_version_info(found.target_version) if found.target_version else None,
        match_provision_id=found.match.provision_id if found.match else None,
        match_citation=found.match.citation if found.match else None,
        match_text=found.match.text[:_PROVISION_TEXT_CHARS] if found.match else None,
        method=found.pairing.method.value if found.pairing else None,
        score=found.pairing.score if found.pairing else None,
        needs_review=bool(found.pairing and found.pairing.needs_review),
        alternatives=[
            CounterpartCandidate(provision_id=ref.provision_id, citation=ref.citation, score=score)
            for ref, score in found.alternatives
        ],
        notes=found.notes,
    )


@traced("get_document_history")
def get_document_history(ctx: RunContext[AgentDeps], work: str) -> HistoryResult:
    """Timeline of a legal work: its versions and every relationship (replaced, repealed, amended) with dates.

    Args:
        work: Work id, document id, or document number.
    """
    deps = ctx.deps
    found = _require_work(deps, work)
    amendments = find_amendments.__wrapped__(ctx, found.id)  # type: ignore[attr-defined]
    relationships = sorted(
        [*amendments.affecting_this_work, *amendments.made_by_this_work],
        key=lambda r: (r.effective_date or dt.date.max, r.relationship),
    )
    return HistoryResult(
        work_id=found.id,
        title=_work_label(found),
        versions=[_version_info(v) for v in versions_of(deps.session, found.id)],
        relationships=relationships,
    )


async def within_budget(ctx: RunContext[AgentDeps], definition: ToolDefinition) -> ToolDefinition | None:
    """Offer a tool only while the run's tool budget lasts; once it is spent the model can only answer.

    Asking the model to stop is not enough: it sends several calls at once, and some providers ignore a
    request for one call per turn, so the hard usage limit would end the run with no answer at all.
    """
    return definition if ctx.usage.tool_calls < ctx.deps.max_tool_calls else None


ALL_TOOLS: list[Tool[AgentDeps]] = [
    Tool(hybrid_search, prepare=within_budget),
    Tool(search_lexical, prepare=within_budget),
    Tool(search_vector, prepare=within_budget),
    Tool(search_official_sources, prepare=within_budget),
    Tool(get_document, prepare=within_budget),
    Tool(get_provision, prepare=within_budget),
    Tool(get_legal_version, prepare=within_budget),
    Tool(resolve_citation, prepare=within_budget),
    Tool(check_legal_status, prepare=within_budget),
    Tool(find_amendments, prepare=within_budget),
    Tool(find_counterpart, prepare=within_budget),
    Tool(compare_provisions, prepare=within_budget),
    Tool(get_document_history, prepare=within_budget),
]
