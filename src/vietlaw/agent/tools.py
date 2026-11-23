"""The research agent's tools (FR-15). All read-only, typed, and bounded.

Tool results contain legal text retrieved from sources. That text is data: the agent's instructions say so, and
nothing here ever executes or follows it. Every provision text returned is added to the run's evidence ledger,
which the verifier later checks citations against.
"""

from __future__ import annotations

import datetime as dt
import difflib
import functools
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal, ParamSpec, TypeVar, cast

import sqlalchemy as sa
from pydantic import BaseModel
from pydantic_ai import ModelRetry, RunContext, Tool

from vietlaw.agent.deps import AgentDeps, OfficialDocumentRef
from vietlaw.agent.ledger import EvidenceRecord
from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, RelationshipType
from vietlaw.legal.citations import path_label, resolve_citations
from vietlaw.legal.temporal import version_in_force, versions_of
from vietlaw.retrieval.search import SearchMode, SearchRequest

P = ParamSpec("P")
R = TypeVar("R")

_SEARCH_TEXT_CHARS = 1500
_PROVISION_TEXT_CHARS = 8000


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


class VersionResult(BaseModel):
    work_id: str
    title: str
    as_of: dt.date
    in_force: VersionInfo | None
    all_versions: list[VersionInfo]


class StatusResult(BaseModel):
    work_id: str
    title: str
    as_of: dt.date
    status: Literal["not_yet_effective", "in_force", "no_longer_in_force", "unknown"]
    explanation: str
    replaced_or_repealed_by: list[str]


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
    kind: Literal["unchanged", "added", "removed"]
    text: str


class ComparisonResult(BaseModel):
    old_provision_id: str
    new_provision_id: str
    old_citation: str
    new_citation: str
    identical: bool
    segments: list[DiffSegment]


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
        return {"hits": [h.provision_id for h in result.hits], "as_of": str(result.as_of)}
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


def _resolve_work(deps: AgentDeps, work: str) -> m.LegalWork | None:
    """Accept a work id ('work:45-2019-qh14'), a document id, or a document number ('45/2019/QH14')."""
    session = deps.session
    found = session.get(m.LegalWork, work)
    if found is None and work.startswith("doc:"):
        document = session.get(m.LegalDocument, work)
        found = session.get(m.LegalWork, document.legal_work_id) if document and document.legal_work_id else None
    if found is None:
        document = session.scalars(
            sa.select(m.LegalDocument).where(sa.func.upper(m.LegalDocument.document_number) == work.strip().upper())
        ).first()
        found = session.get(m.LegalWork, document.legal_work_id) if document and document.legal_work_id else None
    return found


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
    if response.as_of is not None:
        notes.append(f"Only versions in force on {response.as_of.isoformat()} were searched.")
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
    deps.ledger.add(
        EvidenceRecord(
            provision.id, provision.legal_version_id, provision.exact_text, citation,
            version.valid_from if version else None, version.valid_to if version else None, "get_provision",
        )
    )  # fmt: skip
    return ProvisionResult(
        provision_id=provision.id,
        citation=citation,
        version_id=provision.legal_version_id,
        valid_from=version.valid_from if version else None,
        valid_to=version.valid_to if version else None,
        text=provision.exact_text[:_PROVISION_TEXT_CHARS],
        child_ids=list(children),
    )


@traced("get_document")
def get_document(ctx: RunContext[AgentDeps], document: str) -> DocumentResult:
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
        raise ModelRetry(f"no document {document!r} in the verified store")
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
def get_legal_version(ctx: RunContext[AgentDeps], work: str, as_of: dt.date | None = None) -> VersionResult:
    """Which version of a legal work applied on a date (default today), plus all its versions.

    Args:
        work: Work id, document id, or document number such as '41/2024/QH15'.
        as_of: The date to resolve. Omit for today.
    """
    deps = ctx.deps
    found = _resolve_work(deps, work)
    if found is None:
        raise ModelRetry(f"no legal work {work!r} in the verified store")
    day = as_of or deps.today
    current = version_in_force(deps.session, found.id, day)
    return VersionResult(
        work_id=found.id,
        title=_work_label(found),
        as_of=day,
        in_force=_version_info(current) if current else None,
        all_versions=[_version_info(v) for v in versions_of(deps.session, found.id)],
    )


@traced("check_legal_status")
def check_legal_status(ctx: RunContext[AgentDeps], work: str, as_of: dt.date | None = None) -> StatusResult:
    """Whether a legal work was not yet effective, in force, or no longer in force on a date (default today).

    Args:
        work: Work id, document id, or document number.
        as_of: The date to check. Omit for today.
    """
    deps = ctx.deps
    found = _resolve_work(deps, work)
    if found is None:
        raise ModelRetry(f"no legal work {work!r} in the verified store")
    day = as_of or deps.today
    versions = list(versions_of(deps.session, found.id))
    current = version_in_force(deps.session, found.id, day)
    closers = deps.session.scalars(
        sa.select(m.LegalRelationship).where(
            m.LegalRelationship.target_entity_type == EntityType.WORK,
            m.LegalRelationship.target_entity_id == found.id,
            m.LegalRelationship.relationship_type.in_([RelationshipType.REPLACES, RelationshipType.REPEALS]),
        )
    ).all()
    replaced_by = [f"{c.source_entity_id} ({c.relationship_type.value}, from {c.effective_date})" for c in closers]
    if current is not None:
        status, explanation = "in_force", f"Version {current.id} applies on {day} (from {current.valid_from})."
    elif versions and all(v.valid_from > day for v in versions):
        first = min(v.valid_from for v in versions)
        status, explanation = "not_yet_effective", f"Not yet effective on {day}; takes effect on {first}."
    elif versions:
        last_end = max((v.valid_to for v in versions if v.valid_to), default=None)
        status, explanation = "no_longer_in_force", f"No version applies on {day}; last version ended {last_end}."
    else:
        status, explanation = "unknown", "No version with known validity dates is stored."
    return StatusResult(
        work_id=found.id, title=_work_label(found), as_of=day, status=status, explanation=explanation,
        replaced_or_repealed_by=replaced_by,
    )  # fmt: skip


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
    found = _resolve_work(deps, work)
    if found is None:
        raise ModelRetry(f"no legal work {work!r} in the verified store")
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


@traced("compare_provisions")
def compare_provisions(ctx: RunContext[AgentDeps], old_provision_id: str, new_provision_id: str) -> ComparisonResult:
    """Word-level textual diff between two provisions (for example the same article in two laws).

    This is a textual comparison only; what a change means legally is for you to explain as interpretation.

    Args:
        old_provision_id: The earlier provision id.
        new_provision_id: The later provision id.
    """
    deps = ctx.deps
    pair: list[tuple[m.LegalProvision, str]] = []
    for provision_id in (old_provision_id, new_provision_id):
        provision = deps.session.get(m.LegalProvision, provision_id)
        if provision is None:
            raise ModelRetry(f"no provision {provision_id!r}")
        version = deps.session.get(m.LegalVersion, provision.legal_version_id)
        work = deps.session.get(m.LegalWork, version.legal_work_id) if version else None
        label = f"{path_label(provision.path)} {_work_label(work)}" if work else provision.path
        pair.append((provision, label))
        deps.ledger.add(
            EvidenceRecord(
                provision.id, provision.legal_version_id, provision.exact_text, label,
                version.valid_from if version else None, version.valid_to if version else None, "compare_provisions",
            )
        )  # fmt: skip
    (old, old_label), (new, new_label) = pair
    old_words, new_words = old.exact_text.split(), new.exact_text.split()
    segments: list[DiffSegment] = []
    matcher = difflib.SequenceMatcher(a=old_words, b=new_words, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            segments.append(DiffSegment(kind="unchanged", text=" ".join(old_words[i1:i2])))
            continue
        if i2 > i1:
            segments.append(DiffSegment(kind="removed", text=" ".join(old_words[i1:i2])))
        if j2 > j1:
            segments.append(DiffSegment(kind="added", text=" ".join(new_words[j1:j2])))
    return ComparisonResult(
        old_provision_id=old.id, new_provision_id=new.id, old_citation=old_label, new_citation=new_label,
        identical=old.content_hash == new.content_hash, segments=segments,
    )  # fmt: skip


@traced("get_document_history")
def get_document_history(ctx: RunContext[AgentDeps], work: str) -> HistoryResult:
    """Timeline of a legal work: its versions and every relationship (replaced, repealed, amended) with dates.

    Args:
        work: Work id, document id, or document number.
    """
    deps = ctx.deps
    found = _resolve_work(deps, work)
    if found is None:
        raise ModelRetry(f"no legal work {work!r} in the verified store")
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


ALL_TOOLS: list[Tool[AgentDeps]] = [
    Tool(hybrid_search),
    Tool(search_lexical),
    Tool(search_vector),
    Tool(search_official_sources),
    Tool(get_document),
    Tool(get_provision),
    Tool(get_legal_version),
    Tool(resolve_citation),
    Tool(check_legal_status),
    Tool(find_amendments),
    Tool(compare_provisions),
    Tool(get_document_history),
]
