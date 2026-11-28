"""Hybrid legal search: lexical + vector, fused by Reciprocal Rank Fusion, filtered by date (FR-10).

Defaults matter here: with no date given, search answers "what applies today", so a law that is promulgated but
not yet in force, or one that has been replaced, does not show up as current law. Pass ``include_history`` to
search every version, or ``as_of`` for a past (or future) date.

If the embedding model or Qdrant is unavailable, search degrades to lexical-only and says so (NFR-1).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum

import sqlalchemy as sa
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.legal.citations import CitationStatus, ResolvedCitation, path_label, resolve_citations
from vietlaw.logs import get_logger
from vietlaw.retrieval.early import LateProvision, early_from_by_chunk, late_by_chunk
from vietlaw.retrieval.embedding import Embedder
from vietlaw.retrieval.index import released_index
from vietlaw.retrieval.lexical import lexical_search
from vietlaw.retrieval.vector import vector_search

log = get_logger(__name__)


class SearchMode(StrEnum):
    HYBRID = "hybrid"
    LEXICAL = "lexical"
    VECTOR = "vector"


class NoIndexError(RuntimeError):
    pass


@dataclass(slots=True)
class SearchRequest:
    query: str
    as_of: dt.date | None = None  # None + include_history=False means "today"
    include_history: bool = False
    top_k: int = 10
    mode: SearchMode = SearchMode.HYBRID
    document_types: list[str] | None = None
    work_ids: list[str] | None = None
    index_version_id: str | None = None  # default: the released index
    use_citations: bool = True  # pin exactly cited provisions at rank 1 (off for ablations)


@dataclass(slots=True)
class SearchHit:
    rank: int
    chunk_id: str
    provision_id: str
    provision_paths: list[str]
    label: str
    work_id: str
    work_title: str
    document_number: str | None
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None
    text: str
    score: float
    # Set when the chunk holds provisions in force before valid_from; only those apply before that date.
    early_from: dt.date | None = None
    # Provisions in the chunk that take effect only after the search date although the version is in force.
    not_yet_in_force: list[LateProvision] = field(default_factory=list[LateProvision])
    sources: dict[str, dict[str, float]] = field(default_factory=dict[str, dict[str, float]])


@dataclass(slots=True)
class SearchResponse:
    query: str
    mode: SearchMode
    as_of: dt.date | None
    index_version_id: str
    hits: list[SearchHit]
    citations: list[ResolvedCitation]
    degraded: list[str]


def paths_overlap(a: str, b: str) -> bool:
    """Segment-aware containment: 'dieu-113/khoan-1' overlaps 'dieu-113' and 'dieu-113/khoan-1/diem-a', but not
    'dieu-113/khoan-10'."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _in_force(valid_from: dt.date | None, valid_to: dt.date | None, day: dt.date) -> bool:
    return valid_from is not None and valid_from <= day and (valid_to is None or valid_to > day)


def rrf(rankings: dict[str, list[str]], k: int) -> dict[str, float]:
    """Reciprocal Rank Fusion: score(d) = sum over rankings of 1 / (k + rank)."""
    scores: dict[str, float] = {}
    for ranking in rankings.values():
        for position, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + position)
    return scores


class Retriever:
    def __init__(
        self,
        session: Session,
        *,
        qdrant: QdrantClient | None,
        embedder: Embedder | None,
        rrf_k: int = 60,
        candidates: int = 100,
        today: dt.date | None = None,
    ) -> None:
        self.session = session
        self.qdrant = qdrant
        self.embedder = embedder
        self.rrf_k = rrf_k
        self.candidates = candidates
        self.today = today or dt.date.today()

    def resolve_index(self, index_version_id: str | None) -> m.IndexVersion:
        index = self.session.get(m.IndexVersion, index_version_id) if index_version_id else released_index(self.session)
        if index is None:
            raise NoIndexError("no released index; build and release one first (vietlaw index build/release)")
        return index

    def search(self, request: SearchRequest) -> SearchResponse:
        index = self.resolve_index(request.index_version_id)
        as_of = None if request.include_history else (request.as_of or self.today)
        degraded: list[str] = []
        rankings: dict[str, list[str]] = {}
        raw_scores: dict[str, dict[str, float]] = {}

        if request.mode in {SearchMode.HYBRID, SearchMode.LEXICAL}:
            lexical = lexical_search(
                self.session, request.query, index_version_id=index.id, as_of=as_of, limit=self.candidates,
                document_types=request.document_types, work_ids=request.work_ids,
            )  # fmt: skip
            rankings["lexical"] = [hit.chunk_id for hit in lexical]
            raw_scores["lexical"] = {hit.chunk_id: hit.score for hit in lexical}

        if request.mode in {SearchMode.HYBRID, SearchMode.VECTOR}:
            if self.qdrant is None or self.embedder is None:
                degraded.append("vector search unavailable: no embedding model or vector store configured")
            else:
                try:
                    vector = vector_search(
                        self.qdrant, self.embedder, request.query, collection=index.collection_name, as_of=as_of,
                        limit=self.candidates, document_types=request.document_types, work_ids=request.work_ids,
                    )  # fmt: skip
                    rankings["vector"] = [hit.chunk_id for hit in vector]
                    raw_scores["vector"] = {hit.chunk_id: hit.score for hit in vector}
                except Exception as exc:  # degrade, never fail the whole search because one backend is down
                    log.warning("vector_search_failed", error=str(exc)[:300])
                    degraded.append(f"vector search failed: {type(exc).__name__}")

        fused = rrf(rankings, self.rrf_k)
        ordered = sorted(fused, key=lambda chunk_id: (-fused[chunk_id], chunk_id))

        citations = resolve_citations(self.session, request.query, as_of=as_of or self.today)
        pinned = self._citation_chunks(citations, index.id, request, as_of) if request.use_citations else []
        ordered = pinned + [chunk_id for chunk_id in ordered if chunk_id not in pinned]

        late = late_by_chunk(self.session, ordered, as_of) if as_of is not None else {}
        ordered = [chunk_id for chunk_id in ordered if not (chunk_id in late and late[chunk_id].whole)]

        hits = self._hydrate(ordered[: request.top_k], fused, raw_scores, rankings, set(pinned))
        for hit in hits:
            if hit.chunk_id in late:
                hit.not_yet_in_force = late[hit.chunk_id].provisions
        return SearchResponse(request.query, request.mode, as_of, index.id, hits, citations, degraded)

    def _citation_chunks(
        self, citations: list[ResolvedCitation], index_version_id: str, request: SearchRequest, as_of: dt.date | None
    ) -> list[str]:
        """Exact citations ("Điều 113 Bộ luật Lao động") are answered by the cited provision, at rank 1.

        Pinning obeys the same filters as ranking: a provision that is not in force on the search date (or outside
        the requested works or document types) is never pinned. The citation is still reported in the response,
        with its version dates, so the caller can see it and fetch it deliberately.
        """
        chunk_ids: list[str] = []
        for citation in citations:
            if citation.status is not CitationStatus.RESOLVED:
                continue
            candidate = citation.candidates[0]
            if candidate.provision_id is None:
                continue
            if as_of is not None and not _in_force(candidate.valid_from, candidate.valid_to, as_of):
                continue
            if request.work_ids and candidate.work_id not in request.work_ids:
                continue
            if request.document_types and candidate.document_type not in request.document_types:
                continue
            article_id = candidate.provision_id.split("#")[0] + "#dieu-" + citation.article.lower()
            rows = self.session.execute(
                sa.select(m.LegalChunk.id, m.LegalChunk.provision_paths)
                .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
                .where(
                    m.IndexVersionChunk.index_version_id == index_version_id, m.LegalChunk.provision_id == article_id
                )
                .order_by(m.LegalChunk.chunk_index)
            ).all()
            target = citation.path
            covering = [cid for cid, paths in rows if any(paths_overlap(p, target) for p in paths)]
            for chunk_id in covering or [cid for cid, _ in rows]:
                if chunk_id not in chunk_ids:
                    chunk_ids.append(chunk_id)
        return chunk_ids

    def _hydrate(
        self,
        chunk_ids: list[str],
        fused: dict[str, float],
        raw_scores: dict[str, dict[str, float]],
        rankings: dict[str, list[str]],
        pinned: set[str],
    ) -> list[SearchHit]:
        if not chunk_ids:
            return []
        rows = self.session.execute(
            sa.select(m.LegalChunk, m.LegalVersion, m.LegalWork)
            .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
            .join(m.LegalWork, m.LegalWork.id == m.LegalVersion.legal_work_id)
            .where(m.LegalChunk.id.in_(chunk_ids))
        ).all()
        by_id = {chunk.id: (chunk, version, work) for chunk, version, work in rows}
        early = early_from_by_chunk(self.session, [(chunk, version) for chunk, version, _ in rows])
        hits: list[SearchHit] = []
        for rank, chunk_id in enumerate(chunk_ids, start=1):
            if chunk_id not in by_id:
                continue
            chunk, version, work = by_id[chunk_id]
            number = work.aliases[0] if work.aliases else None
            paths = list(chunk.provision_paths)
            label_path = paths[0] if len(paths) == 1 else paths[0].split("/")[0]
            sources = {
                name: {"rank": float(ranking.index(chunk_id) + 1), "score": raw_scores[name][chunk_id]}
                for name, ranking in rankings.items()
                if chunk_id in raw_scores.get(name, {})
            }
            if chunk_id in pinned:
                sources["citation"] = {"rank": 1.0, "score": 1.0}
            hits.append(
                SearchHit(
                    rank=rank,
                    chunk_id=chunk_id,
                    provision_id=chunk.provision_id,
                    provision_paths=paths,
                    label=f"{path_label(label_path)} {work.canonical_title}" + (f" ({number})" if number else ""),
                    work_id=work.id,
                    work_title=work.canonical_title,
                    document_number=number,
                    version_id=version.id,
                    valid_from=version.valid_from,
                    valid_to=version.valid_to,
                    text=chunk.chunk_text,
                    early_from=early.get(chunk_id),
                    score=fused.get(chunk_id, 0.0),
                    sources=sources,
                )
            )
        return hits
