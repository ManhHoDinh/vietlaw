"""The M4 retrieval pipeline: ontology-grounded hybrid retrieval with a trace of every stage.

    query
    → 1 analysis          dates, intent (applicable / change / original), numbers, cues      (retrieval/query.py)
    → 2 temporal scope    which date(s) decide applicability, and why
    → 3 entities          works, authorities, defined terms named in the question             (retrieval/entities.py)
    → 4 citations         exact references pinned; bare "Điều N" gives every candidate
    → 5 retrieval runs    dense (Qdrant) and lexical (PG FTS + BM25), per date and per ontology scope
    → 6 fusion            RRF or calibrated score fusion                                     (retrieval/fusion.py)
    → 7 temporal check    provisions that start after the date are dropped or flagged
    → 8 graph expansion   bounded, reasoned neighbours                                       (retrieval/graph.py)
    → 9 reranking         optional cross-encoder                                             (retrieval/rerank.py)
    → 10 evidence         structured items with passages, status, provenance                 (retrieval/evidence.py)

Every stage is switched by ``PipelineConfig`` so it can be measured on its own (``PRESETS`` holds the R0–R5
ablation ladder). The embedding model is used only through ``Embedder`` with its own query prompt; nothing here
changes how documents were encoded.
"""

from __future__ import annotations

import datetime as dt
import time
from collections import defaultdict
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import sqlalchemy as sa
from opentelemetry import trace
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import VersionStatus
from vietlaw.legal.citations import CitationStatus, ResolvedCitation, resolve_citations
from vietlaw.logs import get_logger
from vietlaw.retrieval.early import early_from_by_chunk, late_by_chunk
from vietlaw.retrieval.embedding import Embedder
from vietlaw.retrieval.entities import EntityIndex, EntityResolution, entity_index, is_definition_subject, normalize
from vietlaw.retrieval.evidence import Candidate, Evidence, build_evidence, idf_table, paths_overlap
from vietlaw.retrieval.fusion import FusionMethod, Ranking, fuse
from vietlaw.retrieval.graph import GraphConfig, GraphExpander, article_of, version_of
from vietlaw.retrieval.index import released_index
from vietlaw.retrieval.lexical import _stats, lexical_search  # pyright: ignore[reportPrivateUsage]
from vietlaw.retrieval.query import QueryAnalysis, TemporalIntent, analyze_query
from vietlaw.retrieval.rerank import DEFAULT_RERANKER, Reranker, get_reranker
from vietlaw.retrieval.thesaurus import expansion_terms
from vietlaw.retrieval.vector import encode_query, vector_search

log = get_logger(__name__)
tracer = trace.get_tracer("vietlaw.retrieval")

OntologyMode = Literal["off", "soft", "hard"]
_TYPE_PRIORITY = {"hien_phap": 0, "bo_luat": 1, "luat": 2, "nghi_quyet": 3, "phap_lenh": 4, "nghi_dinh": 5}


class NoIndexError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    name: str = "default"
    dense: bool = True
    lexical: bool = True
    bigram_weight: float = 0.0
    fusion: FusionMethod = FusionMethod.RRF
    rrf_k: int = 60
    lexical_weight: float = 1.0
    vector_weight: float = 1.0
    ontology_weight: float = 1.0
    temporal_filter: bool = True  # off only for the "plain RAG" ablation
    query_dates: bool = True  # use dates written in the question
    entities: bool = True  # resolve named works; an explicitly named old law is searched despite the date
    citations: bool = True  # pin exact citations, list every candidate of a bare "Điều N"
    ontology: OntologyMode = "soft"  # scope runs to named works / types: off, soft (extra lists), hard (filter)
    concept_expansion: bool = True
    definitions: bool = True
    graph: bool = False
    graph_config: GraphConfig = field(default_factory=GraphConfig)
    rerank: bool = False
    rerank_model: str = DEFAULT_RERANKER
    rerank_depth: int = 20
    rerank_alpha: float = 1.0  # 1 = reranker order only; lower blends in the fused score
    candidates: int = 100
    passages_per_item: int = 2
    passage_scoring: Literal["bm25", "coverage"] = "coverage"  # dev: provision recall@5 0.88 -> 0.95

    def with_(self, **changes: Any) -> PipelineConfig:
        return replace(self, **changes)


_R0 = PipelineConfig(
    name="R0 dense",
    lexical=False,
    query_dates=False,
    entities=False,
    citations=False,
    ontology="off",
    concept_expansion=False,
    definitions=False,
)
# Syllable-bigram bonus 0.5: chosen on dev (MRR +0.017, CI [+0.001, +0.046]); checked again on test.
_R1 = _R0.with_(name="R1 +lexical (hybrid)", lexical=True, bigram_weight=0.5)
_R2 = _R1.with_(name="R2 +entities/citations", query_dates=True, entities=True, citations=True)
_R3 = _R2.with_(name="R3 +ontology filter/expansion", ontology="soft", concept_expansion=True, definitions=True)
_R4 = _R3.with_(name="R4 +graph expansion", graph=True)
_R5 = _R4.with_(name="R5 +reranking", rerank=True)
PRESETS: dict[str, PipelineConfig] = {"R0": _R0, "R1": _R1, "R2": _R2, "R3": _R3, "R4": _R4, "R5": _R5}
# The configuration served by POST /retrieve when no preset is named (chosen on the dev split; see the M4 report).
DEFAULT_PRESET = "R4"


@dataclass(slots=True)
class RetrievalRequest:
    query: str
    as_of: dt.date | None = None
    fact_date: dt.date | None = None  # when the legal fact happened; decides applicability if given (O-6)
    include_history: bool = False
    top_k: int = 10
    document_types: list[str] | None = None
    work_ids: list[str] | None = None
    index_version_id: str | None = None


@dataclass(slots=True)
class TemporalScope:
    mode: Literal["applicable", "change", "original", "history"]
    date: dt.date | None  # the date statuses are checked against
    dates: list[dt.date]  # every date retrieval runs on
    basis: str  # fact_date | request | question | today | none
    note: str


@dataclass(slots=True)
class StageTrace:
    stage: str
    enabled: bool
    duration_ms: float
    details: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(slots=True)
class RetrievalResult:
    query: str
    config: str
    index_version_id: str
    scope: TemporalScope
    analysis: QueryAnalysis
    entities: EntityResolution
    citations: list[ResolvedCitation]
    evidence: list[Evidence]
    trace: list[StageTrace]
    degraded: list[str]

    @property
    def ranking(self) -> list[str]:
        return [e.provision_id for e in self.evidence]


@dataclass(slots=True)
class _Run:
    """One filtered retrieval: lexical and dense lists over the same scope."""

    name: str
    as_of: dt.date | None
    work_ids: list[str] | None = None
    version_ids: list[str] | None = None
    document_types: list[str] | None = None
    scoped: bool = False


class RetrievalPipeline:
    def __init__(
        self,
        session: Session,
        *,
        qdrant: QdrantClient | None,
        embedder: Embedder | None,
        config: PipelineConfig | None = None,
        today: dt.date | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.session = session
        self.qdrant = qdrant
        self.embedder = embedder
        self.config = config or PRESETS[DEFAULT_PRESET]
        self.today = today or dt.date.today()
        self._reranker = reranker

    # -- helpers -------------------------------------------------------------------------------------------------
    def resolve_index(self, index_version_id: str | None) -> m.IndexVersion:
        index = self.session.get(m.IndexVersion, index_version_id) if index_version_id else released_index(self.session)
        if index is None:
            raise NoIndexError("no released index; build and release one first (vietlaw index build/release)")
        return index

    @contextmanager
    def _stage(self, traces: list[StageTrace], name: str, enabled: bool = True) -> Generator[dict[str, Any]]:
        details: dict[str, Any] = {}
        started = time.perf_counter()
        with tracer.start_as_current_span(f"retrieval.{name}") as span:
            span.set_attribute("retrieval.enabled", enabled)
            yield details
        traces.append(StageTrace(name, enabled, round((time.perf_counter() - started) * 1000, 2), details))

    # -- the pipeline --------------------------------------------------------------------------------------------
    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        cfg = self.config
        traces: list[StageTrace] = []
        degraded: list[str] = []
        index = self.resolve_index(request.index_version_id)

        with self._stage(traces, "analysis") as d:
            analysis = analyze_query(request.query)
            d.update(
                intent=analysis.intent.value,
                dates=[x.day.isoformat() for x in analysis.dates],
                cues=analysis.cues,
                numbers=analysis.document_numbers,
            )

        with self._stage(traces, "temporal_scope") as d:
            scope = self._scope(request, analysis)
            d.update(
                mode=scope.mode,
                date=scope.date.isoformat() if scope.date else None,
                dates=[x.isoformat() for x in scope.dates],
                basis=scope.basis,
                note=scope.note,
            )

        index_entities: EntityIndex | None = None
        entities = EntityResolution()
        with self._stage(traces, "entities", cfg.entities or cfg.definitions) as d:
            if cfg.entities or cfg.definitions:
                index_entities = entity_index(self.session, index.id)
                entities = index_entities.resolve(analysis, scope.dates or [self.today])
                if not cfg.entities:  # definitions only: keep the terms, ignore works
                    entities = EntityResolution(terms=entities.terms)
                d.update(
                    works=[
                        {
                            "mention": mn.text,
                            "ambiguous": mn.ambiguous,
                            "in_corpus": mn.in_corpus,
                            "candidates": [
                                {
                                    "work_id": c.work_id,
                                    "method": c.method.value,
                                    "confidence": c.confidence,
                                    "reason": c.reason,
                                }
                                for c in mn.candidates
                            ],
                        }
                        for mn in entities.mentions
                    ],
                    authorities=entities.authorities,
                    terms=[{"term": t.term, "provision_id": t.provision_id} for t in entities.terms],
                )

        citations: list[ResolvedCitation] = []
        with self._stage(traces, "citations", cfg.citations) as d:
            if cfg.citations and analysis.mentions_article:
                citations = resolve_citations(self.session, request.query, as_of=scope.date or self.today)
                d["citations"] = [
                    {
                        "raw": c.raw,
                        "path": c.path,
                        "status": c.status.value,
                        "candidates": [c2.provision_id or c2.work_id for c2 in c.candidates],
                    }
                    for c in citations
                ]

        applicable_versions, named_versions = self._allowed_versions(scope, entities, index_entities)

        def allowed(version_id: str) -> bool:
            return (
                not cfg.temporal_filter
                or scope.mode == "history"
                or version_id in applicable_versions
                or version_id in named_versions
            )

        with self._stage(traces, "retrieval") as d:
            rankings, run_notes = self._retrieve_lists(
                request,
                analysis,
                scope,
                entities,
                index_entities,
                index,
                named_versions,
                applicable_versions,
                degraded,
            )
            d.update(runs=run_notes)

        with self._stage(traces, "ontology_lists", cfg.citations or cfg.definitions) as d:
            ontology_lists, ontology_notes = self._ontology_lists(analysis, citations, entities, index, allowed, scope)
            rankings.extend(ontology_lists)
            d.update(ontology_notes)

        with self._stage(traces, "fusion") as d:
            fused = fuse(rankings, cfg.fusion, k=cfg.rrf_k)
            d.update(method=cfg.fusion.value, lists={r.name: len(r.ids) for r in rankings}, candidates=len(fused))

        pinned: list[tuple[str, str]] = []  # (chunk id, provision id)
        with self._stage(traces, "citation_pins", cfg.citations) as d:
            if cfg.citations:
                pinned, pin_notes = self._pins(citations, index, request, allowed)
                d.update(pinned=[p for _, p in pinned], notes=pin_notes)

        with self._stage(traces, "temporal_check", cfg.temporal_filter and scope.mode != "history") as d:
            order = [cid for cid, _ in pinned] + [cid for cid, _ in fused if cid not in {c for c, _ in pinned}]
            late = late_by_chunk(self.session, order, scope.date) if (scope.date and cfg.temporal_filter) else {}
            # Drop chunks with nothing in force yet, unless the question named that version on purpose.
            dropped = [cid for cid in order if cid in late and late[cid].whole]
            chunk_versions = self._chunk_versions(dropped)
            dropped = [cid for cid in dropped if chunk_versions.get(cid) not in named_versions]
            order = [cid for cid in order if cid not in set(dropped)]
            d.update(dropped_not_yet_in_force=len(dropped), flagged_partly_late=len(late) - len(dropped))

        candidates = self._articles(order, dict(fused), rankings, pinned, late)
        definition_targets: list[str] = list(ontology_notes.get("definitions", [])) if cfg.definitions else []
        for candidate in candidates:  # the defining clause is the passage to show for a "X là gì" question
            for target in definition_targets:
                if article_of(target) == candidate.article_id:
                    candidate.pinned_provisions.append((target, "definition"))

        with self._stage(traces, "graph_expansion", cfg.graph) as d:
            if cfg.graph and candidates:
                candidates, graph_notes = self._expand(candidates, entities, allowed, scope.mode == "change")
                d.update(graph_notes)

        with self._stage(traces, "rerank", cfg.rerank) as d:
            if cfg.rerank and candidates:
                candidates, rerank_notes = self._rerank(request.query, candidates, {p for _, p in pinned}, degraded)
                d.update(rerank_notes)

        with self._stage(traces, "evidence") as d:
            top = candidates[: request.top_k]
            chunk_rows = self.session.execute(
                sa.select(m.LegalChunk, m.LegalVersion)
                .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
                .where(m.LegalChunk.id.in_([cid for c in top for cid in c.chunk_ids]))
            ).all()
            early = early_from_by_chunk(self.session, [(chunk, version) for chunk, version in chunk_rows])
            stats = _stats(self.session, index.id)
            evidence = build_evidence(
                self.session,
                request.query,
                top,
                checked_on=scope.date if scope.mode != "history" else None,
                dates=scope.dates,
                index=index,
                idf=idf_table(stats.document_frequency, stats.documents),
                passages_per_item=cfg.passages_per_item,
                passage_scoring=cfg.passage_scoring,
                early_by_chunk=early,
            )
            d.update(items=len(evidence), statuses=[e.temporal.status.value for e in evidence])

        return RetrievalResult(
            request.query, cfg.name, index.id, scope, analysis, entities, citations, evidence, traces, degraded
        )

    # -- stage 2: which dates -------------------------------------------------------------------------------------
    def _scope(self, request: RetrievalRequest, analysis: QueryAnalysis) -> TemporalScope:
        cfg = self.config
        if request.include_history or not cfg.temporal_filter:
            note = "history requested" if request.include_history else "temporal filter disabled (ablation)"
            return TemporalScope("history", None, [], "none", note)
        written = [x.day for x in analysis.dates] if cfg.query_dates else []
        if request.fact_date is not None:
            main, basis, note = request.fact_date, "fact_date", "the date of the legal fact decides (O-6)"
        elif request.as_of is not None:
            main, basis, note = request.as_of, "request", "as_of passed with the request"
        elif written:
            main, basis = written[0], "question"
            note = "date written in the question: " + ", ".join(f"'{x.text}' ({x.how})" for x in analysis.dates)
        else:
            main, basis, note = self.today, "today", "no date given: the law applicable today"
        intent = analysis.intent if cfg.query_dates else TemporalIntent.APPLICABLE
        if intent is TemporalIntent.CHANGE:
            dates = list(dict.fromkeys([main, *written]))
            if len(dates) < 2 and (analysis.current_cue or basis != "today"):
                dates.append(self.today)
            dates = sorted(dict.fromkeys(dates))
            if len(dates) >= 2:
                return TemporalScope(
                    "change", max(dates), dates, basis, f"{note}; comparing {', '.join(x.isoformat() for x in dates)}"
                )
        if intent is TemporalIntent.ORIGINAL:
            return TemporalScope("original", main, [main], basis, f"{note}; original text of the named law")
        return TemporalScope("applicable", main, [main], basis, note)

    def _allowed_versions(
        self, scope: TemporalScope, entities: EntityResolution, index_entities: EntityIndex | None
    ) -> tuple[set[str], set[str]]:
        """Versions applicable on a scope date, and versions the question named explicitly though not applicable."""
        applicable: set[str] = set()
        for version_id, valid_from, valid_to in self.session.execute(
            sa.select(m.LegalVersion.id, m.LegalVersion.valid_from, m.LegalVersion.valid_to).where(
                m.LegalVersion.status != VersionStatus.DRAFT
            )
        ):
            if any(valid_from <= day and (valid_to is None or valid_to > day) for day in scope.dates):
                applicable.add(version_id)
        named: set[str] = set()
        if index_entities is None or not self.config.entities:
            return applicable, named
        for work_id in entities.works:
            work = index_entities.works.get(work_id)
            if work is None or not work.versions:
                continue
            ordered = sorted(work.versions, key=lambda v: v.valid_from)
            if scope.mode == "original":
                named.add(ordered[0].id)
                continue
            if any(v.id in applicable for v in ordered):
                continue
            main = scope.date or self.today
            before = [v for v in ordered if v.valid_from <= main]
            named.add((before[-1] if before else ordered[0]).id)  # last version that started, else the first one
        return applicable, named

    # -- stage 5: retrieval runs ----------------------------------------------------------------------------------
    @staticmethod
    def _base_runs(
        request: RetrievalRequest, scope: TemporalScope, applicable_versions: set[str]
    ) -> tuple[list[_Run], list[dt.date | None], list[str] | None]:
        """Unscoped runs: one per date. A change question searches once over every version applicable on any of
        its dates: one run per date would give law in force on both dates two votes in fusion and push out the
        versions being compared."""
        union = sorted(applicable_versions) if scope.mode == "change" else None
        dates: list[dt.date | None] = [None] if scope.mode in ("history", "change") else list(scope.dates)
        label = "@change" if scope.mode == "change" else None
        runs = [
            _Run(label or f"@{d.isoformat() if d else 'all'}", d, request.work_ids, union, request.document_types)
            for d in dates
        ]
        return runs, dates, union

    def _plan_runs(
        self,
        request: RetrievalRequest,
        analysis: QueryAnalysis,
        scope: TemporalScope,
        entities: EntityResolution,
        index_entities: EntityIndex | None,
        named_versions: set[str],
        applicable_versions: set[str],
    ) -> list[_Run]:
        cfg = self.config
        base, dates, union = self._base_runs(request, scope, applicable_versions)
        if not cfg.entities:
            return base
        named_runs: list[_Run] = []
        if named_versions:
            named_runs.append(_Run("@named-version", None, None, sorted(named_versions), None, scoped=True))
        if cfg.ontology == "off" or index_entities is None:
            return base + named_runs
        scoped: list[_Run] = list(named_runs)
        in_force_named = [
            w for w in entities.works if not any(v.id in named_versions for v in index_entities.works[w].versions)
        ]
        if scope.mode == "original":
            in_force_named = []
        if in_force_named and named_versions:
            # Some named works are applicable and some are named in a version that is not ("Bộ luật Lao động 2012
            # và 2019"). One scoped list must cover all of them: a list for the applicable ones alone gave them an
            # extra vote over the old version, which then fell out of the top 5 (found on test, fixed against the
            # fresh change set eval/retrieval_v2/change_v2.jsonl).
            versions = sorted(set(union or applicable_versions) | named_versions)
            scoped.append(_Run("@works@named", None, list(entities.works), versions, None, True))
            in_force_named = []
        for d in dates:
            suffix = f"@{d.isoformat()}" if d else ""
            if in_force_named:
                scoped.append(_Run(f"@works{suffix}", d, in_force_named, union, None, True))
            # "nghị định nào quy định …" asks for a decree; "… và nghị định hướng dẫn" asks for the law *and* its
            # decree, so a decree-only scope would crowd the law out (dev-multi-01).
            generic = [t for t in analysis.document_types if not entities.works and not analysis.implementing_cue]
            if generic:
                scoped.append(_Run(f"@types{suffix}", d, None, union, generic, True))
            if entities.authorities and not entities.works:
                works = index_entities.works_of_authorities(entities.authorities)
                if works:
                    scoped.append(_Run(f"@authority{suffix}", d, works, union, None, True))
        if cfg.ontology == "hard" and entities.confident_works and scoped:
            # Base runs are dropped (_retrieve_lists falls back to them if the scope finds nothing). The combined
            # named-works list already covers a named version, so its own list would be a second vote for it.
            if any(run.name == "@works@named" for run in scoped):
                scoped = [run for run in scoped if run.name != "@named-version"]
            return scoped
        return base + scoped

    def _retrieve_lists(
        self,
        request: RetrievalRequest,
        analysis: QueryAnalysis,
        scope: TemporalScope,
        entities: EntityResolution,
        index_entities: EntityIndex | None,
        index: m.IndexVersion,
        named_versions: set[str],
        applicable_versions: set[str],
        degraded: list[str],
    ) -> tuple[list[Ranking], list[dict[str, Any]]]:
        cfg = self.config
        runs = self._plan_runs(request, analysis, scope, entities, index_entities, named_versions, applicable_versions)
        extra, fired = expansion_terms(request.query) if cfg.concept_expansion and cfg.lexical else ([], [])
        vector: list[float] | None = None
        if cfg.dense:
            if self.qdrant is None or self.embedder is None:
                degraded.append("vector search unavailable: no embedding model or vector store configured")
            else:
                try:
                    vector = encode_query(self.embedder, request.query)
                except Exception as exc:  # degrade, never fail the whole search because one backend is down
                    log.warning("query_encoding_failed", error=str(exc)[:300])
                    degraded.append(f"query encoding failed: {type(exc).__name__}")
        rankings, notes = self._execute(runs, request, index, extra, vector, degraded)
        if cfg.ontology == "hard" and not any(r.ids for r in rankings):
            base, _, _ = self._base_runs(request, scope, applicable_versions)
            more, more_notes = self._execute(base, request, index, extra, vector, degraded)
            rankings += more
            notes += [{**n, "fallback": "hard filter found nothing"} for n in more_notes]
        if fired:
            notes.append({"expansion": [{"trigger": e.trigger, "terms": list(e.terms)} for e in fired]})
        return rankings, notes

    def _execute(
        self,
        runs: list[_Run],
        request: RetrievalRequest,
        index: m.IndexVersion,
        extra: list[Any],
        vector: list[float] | None,
        degraded: list[str],
    ) -> tuple[list[Ranking], list[dict[str, Any]]]:
        cfg = self.config
        rankings: list[Ranking] = []
        notes: list[dict[str, Any]] = []
        for run in runs:
            note: dict[str, Any] = {
                "run": run.name,
                "as_of": run.as_of.isoformat() if run.as_of else None,
                "work_ids": run.work_ids,
                "version_ids": run.version_ids,
                "document_types": run.document_types,
            }
            if cfg.lexical:
                hits = lexical_search(
                    self.session,
                    request.query,
                    index_version_id=index.id,
                    as_of=run.as_of,
                    limit=cfg.candidates,
                    document_types=run.document_types,
                    work_ids=run.work_ids,
                    version_ids=run.version_ids,
                    extra_terms=extra,
                    bigram_weight=cfg.bigram_weight,
                )
                rankings.append(
                    Ranking(
                        f"lexical{run.name}",
                        "lexical",
                        [h.chunk_id for h in hits],
                        [h.score for h in hits],
                        cfg.lexical_weight,
                    )
                )
                note["lexical"] = len(hits)
            if cfg.dense and vector is not None and self.qdrant is not None and self.embedder is not None:
                try:
                    hits_v = vector_search(
                        self.qdrant,
                        self.embedder,
                        request.query,
                        collection=index.collection_name,
                        as_of=run.as_of,
                        limit=cfg.candidates,
                        document_types=run.document_types,
                        work_ids=run.work_ids,
                        version_ids=run.version_ids,
                        query_vector=vector,
                    )
                    rankings.append(
                        Ranking(
                            f"vector{run.name}",
                            "vector",
                            [h.chunk_id for h in hits_v],
                            [h.score for h in hits_v],
                            cfg.vector_weight,
                        )
                    )
                    note["vector"] = len(hits_v)
                except Exception as exc:
                    log.warning("vector_search_failed", error=str(exc)[:300])
                    degraded.append(f"vector search failed: {type(exc).__name__}")
            notes.append(note)
        return rankings, notes

    # -- ontology-derived lists ----------------------------------------------------------------------------------
    def _ontology_lists(
        self,
        analysis: QueryAnalysis,
        citations: list[ResolvedCitation],
        entities: EntityResolution,
        index: m.IndexVersion,
        allowed: Any,
        scope: TemporalScope,
    ) -> tuple[list[Ranking], dict[str, Any]]:
        cfg = self.config
        lists: list[Ranking] = []
        notes: dict[str, Any] = {}
        if cfg.citations:
            # A bare "Điều N" names no instrument: every allowed version that has that article is a candidate.
            bare = [c for c in citations if c.status is CitationStatus.DOCUMENT_UNKNOWN]
            if bare:
                rows = self.session.execute(
                    sa.select(m.LegalChunk.id, m.LegalChunk.provision_id, m.LegalWork.document_type)
                    .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
                    .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
                    .join(m.LegalWork, m.LegalWork.id == m.LegalVersion.legal_work_id)
                    .where(
                        m.IndexVersionChunk.index_version_id == index.id,
                        sa.or_(*[m.LegalChunk.provision_id.like(f"%#dieu-{c.article.lower()}") for c in bare]),
                    )
                    .order_by(m.LegalChunk.chunk_index)
                ).all()
                eligible = [(cid, pid, dtype) for cid, pid, dtype in rows if allowed(version_of(pid))]
                eligible.sort(key=lambda r: (_TYPE_PRIORITY.get(r[2].value, 9), r[1]))
                if eligible:
                    lists.append(
                        Ranking(
                            "bare_article",
                            "ontology",
                            list(dict.fromkeys(c for c, _, _ in eligible)),
                            None,
                            cfg.ontology_weight,
                        )
                    )
                notes["bare_article"] = sorted({p for _, p, _ in eligible})
        if cfg.definitions and analysis.asks_definition and entities.terms:
            asked = normalize(analysis.text)
            targets = [t for t in entities.terms if allowed(t.version_id) and is_definition_subject(asked, t.term)]
            chunk_ids: list[str] = []
            for term in targets:
                chunk_ids += self._chunks_covering(index.id, term.provision_id)
            if chunk_ids:
                lists.append(
                    Ranking("definitions", "ontology", list(dict.fromkeys(chunk_ids)), None, cfg.ontology_weight * 2)
                )
            notes["definitions"] = [t.provision_id for t in targets]
        return lists, notes

    def _chunks_covering(self, index_id: str, provision_id: str) -> list[str]:
        article = article_of(provision_id)
        target = provision_id.partition("#")[2]
        rows = self.session.execute(
            sa.select(m.LegalChunk.id, m.LegalChunk.provision_paths)
            .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
            .where(m.IndexVersionChunk.index_version_id == index_id, m.LegalChunk.provision_id == article)
            .order_by(m.LegalChunk.chunk_index)
        ).all()
        covering = [cid for cid, paths in rows if any(paths_overlap(p, target) for p in paths)]
        return covering or [cid for cid, _ in rows]

    # -- stage 4b: citation pins ---------------------------------------------------------------------------------
    def _pins(
        self, citations: list[ResolvedCitation], index: m.IndexVersion, request: RetrievalRequest, allowed: Any
    ) -> tuple[list[tuple[str, str]], list[str]]:
        """Exactly cited provisions, in order, as (chunk id, cited provision id)."""
        pins: list[tuple[str, str]] = []
        notes: list[str] = []
        for citation in citations:
            if citation.status is not CitationStatus.RESOLVED:
                notes.append(f"{citation.raw}: {citation.status.value}")
                continue
            candidate = citation.candidates[0]
            if candidate.provision_id is None or candidate.version_id is None:
                continue
            if not allowed(candidate.version_id):
                notes.append(f"{citation.raw}: {candidate.version_id} not applicable on the date and not named")
                continue
            if request.work_ids and candidate.work_id not in request.work_ids:
                continue
            if request.document_types and candidate.document_type not in request.document_types:
                continue
            for chunk_id in self._chunks_covering(index.id, candidate.provision_id):
                if all(chunk_id != c for c, _ in pins):
                    pins.append((chunk_id, candidate.provision_id))
        return pins, notes

    def _chunk_versions(self, chunk_ids: list[str]) -> dict[str, str]:
        if not chunk_ids:
            return {}
        return dict(
            self.session.execute(
                sa.select(m.LegalChunk.id, m.LegalChunk.legal_version_id).where(m.LegalChunk.id.in_(chunk_ids))
            ).all()
        )

    # -- article aggregation -------------------------------------------------------------------------------------
    def _articles(
        self,
        order: list[str],
        fused: dict[str, float],
        rankings: list[Ranking],
        pinned: list[tuple[str, str]],
        late: dict[str, Any],
    ) -> list[Candidate]:
        """Chunks grouped into articles (the ranking unit), in first-seen order; score = best chunk score."""
        if not order:
            return []
        provision_of = dict(
            self.session.execute(
                sa.select(m.LegalChunk.id, m.LegalChunk.provision_id).where(m.LegalChunk.id.in_(order))
            ).all()
        )
        positions: dict[str, dict[str, int]] = defaultdict(dict)
        for ranking in rankings:
            for rank, chunk_id in enumerate(ranking.ids, start=1):
                article = provision_of.get(chunk_id)
                if article is not None:
                    current = positions[article].get(ranking.kind)
                    positions[article][ranking.kind] = rank if current is None else min(current, rank)
        pinned_provisions: dict[str, list[tuple[str, str]]] = defaultdict(list)
        pinned_chunks = {c for c, _ in pinned}
        for _, provision_id in pinned:
            article = article_of(provision_id)
            if (provision_id, "cited") not in pinned_provisions[article]:
                pinned_provisions[article].append((provision_id, "cited"))
        top_score = max(fused.values(), default=0.0)
        candidates: dict[str, Candidate] = {}
        for chunk_id in order:
            article = provision_of.get(chunk_id)
            if article is None:
                continue
            score = fused.get(chunk_id, 0.0)
            if chunk_id in pinned_chunks:
                score = max(score, top_score) + 1.0  # pinned: above everything ranked
            if article not in candidates:
                methods = sorted(positions[article])
                if article in pinned_provisions:
                    methods = ["citation", *methods]
                candidates[article] = Candidate(
                    article,
                    score,
                    [chunk_id],
                    methods,
                    dict(positions[article]),
                    pinned_provisions=pinned_provisions.get(article, []),
                )
            else:
                candidates[article].chunk_ids.append(chunk_id)
                candidates[article].score = max(candidates[article].score, score)
            if chunk_id in late:
                candidates[article].late.extend(late[chunk_id].provisions)
        return sorted(candidates.values(), key=lambda c: -c.score)

    # -- stage 8: graph ------------------------------------------------------------------------------------------
    def _expand(
        self, candidates: list[Candidate], entities: EntityResolution, allowed: Any, change: bool
    ) -> tuple[list[Candidate], dict[str, Any]]:
        expander = GraphExpander(self.session, self.config.graph_config)
        seeds = [(c.article_id, c.score) for c in candidates]
        top = {c.article_id for c in candidates[: self.config.graph_config.seeds]}
        # For a change question the counterpart of an article in the other version is core evidence: rank it next
        # to its seed instead of half a seed's score below.
        decay = {"lineage": 0.99} if change else None
        report = expander.expand(seeds, applicable=allowed, terms=entities.terms, existing=top, decay_by_reason=decay)
        by_id = {c.article_id: c for c in candidates}
        for neighbour in report.neighbours:
            existing = by_id.get(neighbour.article_id)
            reason = f"graph:{neighbour.reason} from {neighbour.seed_article_id} ({neighbour.edge_status})"
            if existing is not None:
                existing.score = max(existing.score, neighbour.score)
                existing.methods = list(dict.fromkeys([*existing.methods, f"graph:{neighbour.reason}"]))
                existing.reasons.append(reason)
                continue
            chunk_ids = self.session.scalars(
                sa.select(m.LegalChunk.id)
                .where(m.LegalChunk.provision_id == neighbour.article_id)
                .order_by(m.LegalChunk.chunk_index)
            ).all()
            if not chunk_ids:
                continue
            candidate = Candidate(
                neighbour.article_id, neighbour.score, list(chunk_ids)[:1], [f"graph:{neighbour.reason}"], {}, [reason]
            )
            by_id[neighbour.article_id] = candidate
        ordered = sorted(by_id.values(), key=lambda c: -c.score)
        notes = {
            "added": [
                {
                    "article": n.article_id,
                    "reason": n.reason,
                    "seed": n.seed_article_id,
                    "edge": n.edge,
                    "status": n.edge_status,
                }
                for n in report.neighbours
            ],
            "considered": report.considered,
            "dropped_not_applicable": report.dropped_not_applicable,
            "dropped_budget": report.dropped_budget,
            "budget": self.config.graph_config.budget,
        }
        return ordered, notes

    # -- stage 9: rerank -----------------------------------------------------------------------------------------
    def _rerank(
        self, query: str, candidates: list[Candidate], pinned: set[str], degraded: list[str]
    ) -> tuple[list[Candidate], dict[str, Any]]:
        cfg = self.config
        fixed = [c for c in candidates if any(p in pinned for p, _ in c.pinned_provisions)]
        fixed_ids = {c.article_id for c in fixed}
        movable = [c for c in candidates if c.article_id not in fixed_ids]
        head, tail = movable[: cfg.rerank_depth], movable[cfg.rerank_depth :]
        if not head:
            return candidates, {}
        texts = dict(
            self.session.execute(
                sa.select(m.LegalChunk.id, m.LegalChunk.embedding_text).where(
                    m.LegalChunk.id.in_([c.chunk_ids[0] for c in head])
                )
            ).all()
        )
        reranker = self._reranker or get_reranker(cfg.rerank_model)
        started = time.perf_counter()
        try:
            scores = reranker.score(query, [texts.get(c.chunk_ids[0], "")[:2000] for c in head])
        except Exception as exc:
            log.warning("rerank_failed", error=str(exc)[:300])
            degraded.append(f"reranking failed: {type(exc).__name__}")
            return candidates, {"error": type(exc).__name__}
        before = [c.article_id for c in head]

        def scaled(values: list[float]) -> list[float]:
            low, high = min(values), max(values)
            return [1.0 if high == low else (v - low) / (high - low) for v in values]

        blended = scaled(scores)
        if cfg.rerank_alpha < 1.0:
            fused = scaled([c.score for c in head])
            blended = [cfg.rerank_alpha * r + (1 - cfg.rerank_alpha) * f for r, f in zip(blended, fused, strict=True)]
        for candidate, raw, value in zip(head, scores, blended, strict=True):
            candidate.rerank_score = round(raw, 4)
            candidate.methods = list(dict.fromkeys([*candidate.methods, "rerank"]))
            candidate.score = value
        head.sort(key=lambda c: -c.score)
        moved = sum(1 for a, b in zip(before, [c.article_id for c in head], strict=True) if a != b)
        # Keep reranked scores below the pinned ones and above the unreranked tail.
        return fixed + head + tail, {
            "model": reranker.name,
            "depth": len(head),
            "moved": moved,
            "ms": round((time.perf_counter() - started) * 1000, 1),
        }


def preset(name: str) -> PipelineConfig:
    try:
        return PRESETS[name.upper()]
    except KeyError as exc:
        raise ValueError(f"unknown preset {name!r}; choose one of {', '.join(PRESETS)}") from exc
