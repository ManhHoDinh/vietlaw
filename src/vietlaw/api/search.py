"""Search and citation endpoints (FR-24)."""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from vietlaw.api.deps import DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.legal.citations import ResolvedCitation, resolve_citations
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.retrieval.search import NoIndexError, Retriever, SearchMode, SearchRequest

router = APIRouter(tags=["search"])


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    as_of: dt.date | None = Field(default=None, description="Law applicable on this date; default today")
    include_history: bool = Field(default=False, description="Search every version, ignoring dates")
    top_k: int = Field(default=10, ge=1, le=50)
    mode: SearchMode = SearchMode.HYBRID
    document_types: list[str] | None = None
    work_ids: list[str] | None = None
    index_version_id: str | None = Field(default=None, pattern=r"^idx-\d+$")


class LateOut(BaseModel):
    path: str
    effective_from: dt.date


class HitOut(BaseModel):
    rank: int
    label: str
    text: str
    provision_id: str
    provision_paths: list[str]
    work_id: str
    work_title: str
    document_number: str | None
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None
    score: float
    sources: dict[str, dict[str, float]]
    early_from: dt.date | None = Field(
        default=None, description="Some provisions apply from this date, before the version starts"
    )
    not_yet_in_force: list[LateOut] = Field(
        default_factory=list[LateOut], description="Provisions that take effect only after the search date"
    )


class CandidateOut(BaseModel):
    label: str
    work_id: str
    document_number: str | None
    version_id: str | None
    valid_from: dt.date | None
    valid_to: dt.date | None
    provision_id: str | None
    reason: str


class CitationOut(BaseModel):
    raw: str
    path: str
    status: str
    candidates: list[CandidateOut]


class SearchOut(BaseModel):
    query: str
    mode: SearchMode
    as_of: dt.date | None
    index_version_id: str
    degraded: list[str]
    citations: list[CitationOut]
    hits: list[HitOut]


def _citation_out(citation: ResolvedCitation) -> CitationOut:
    return CitationOut(
        raw=citation.raw,
        path=citation.path,
        status=citation.status.value,
        candidates=[
            CandidateOut(
                label=c.label, work_id=c.work_id, document_number=c.document_number, version_id=c.version_id,
                valid_from=c.valid_from, valid_to=c.valid_to, provision_id=c.provision_id, reason=c.reason,
            )
            for c in citation.candidates
        ],
    )  # fmt: skip


@router.post("/search", response_model=SearchOut)
def search(body: SearchBody, session: DbSession, settings: Annotated[Settings, Depends(get_app_settings)]) -> SearchOut:
    """Hybrid search. Without ``as_of`` it answers for today: replaced or not-yet-effective law is excluded."""
    retriever = Retriever(
        session, qdrant=get_qdrant(settings), embedder=get_embedder(settings), rrf_k=settings.rrf_k,
        candidates=settings.retrieval_candidates,
    )  # fmt: skip
    try:
        response = retriever.search(
            SearchRequest(
                body.query, as_of=body.as_of, include_history=body.include_history, top_k=body.top_k, mode=body.mode,
                document_types=body.document_types, work_ids=body.work_ids, index_version_id=body.index_version_id,
            )
        )  # fmt: skip
    except NoIndexError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return SearchOut(
        query=response.query,
        mode=response.mode,
        as_of=response.as_of,
        index_version_id=response.index_version_id,
        degraded=response.degraded,
        citations=[_citation_out(c) for c in response.citations],
        hits=[
            HitOut(
                rank=h.rank, label=h.label, text=h.text, provision_id=h.provision_id, provision_paths=h.provision_paths,
                work_id=h.work_id, work_title=h.work_title, document_number=h.document_number, version_id=h.version_id,
                valid_from=h.valid_from, valid_to=h.valid_to, score=h.score, sources=h.sources,
                early_from=h.early_from,
                not_yet_in_force=[LateOut(path=p.path, effective_from=p.effective_from) for p in h.not_yet_in_force],
            )
            for h in response.hits
        ],
    )  # fmt: skip


@router.get("/citations/resolve", response_model=list[CitationOut])
def resolve(
    session: DbSession,
    text: Annotated[str, Query(min_length=1, max_length=1000)],
    as_of: dt.date | None = None,
) -> list[CitationOut]:
    """Resolve references like 'điểm a khoản 1 Điều 113 Bộ luật Lao động'. Ambiguity returns all candidates."""
    return [_citation_out(c) for c in resolve_citations(session, text, as_of=as_of)]
