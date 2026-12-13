"""M4 retrieval ablation: run pipeline configurations over a query set and compare them with paired bootstrap CIs.

Metrics (article level unless said otherwise; ranking metrics skip queries without relevant articles):

- recall@5, recall@10, MRR@10, nDCG@10, hit@1: from ``vietlaw.eval.retrieval.score_ranking`` (unchanged M3 code)
- provision_recall@5: share of gold clauses/points covered by a selected clause-level passage in the top 5
- citation_acc: exact-citation queries whose top item is the cited article *and* whose first passage is the cited
  clause or point
- temporal_acc: temporal queries whose top item is from a gold version and, when the query says so, carries the
  expected temporal status; for change questions, every gold version must appear in the top 5
- leakage@5: share of top-5 items from a version not applicable on the query's date and not a gold version
  (what plain RAG gets wrong: superseded or not-yet-effective law offered as current)
- entity_acc: queries whose resolved set of works equals the gold set (``gold_works``; [] = names none)

Differences between configurations are paired bootstrap estimates (10,000 resamples over queries, fixed seed).
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import math
import random
import statistics
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.eval.retrieval import score_ranking
from vietlaw.retrieval.evidence import paths_overlap
from vietlaw.retrieval.pipeline import PipelineConfig, RetrievalPipeline, RetrievalRequest, RetrievalResult

REFERENCE_DATE = dt.date(2026, 11, 29)  # queries without a date are evaluated as of this day (see eval/retrieval_v2)
TEMPORAL_CATEGORIES = {
    "temporal_current",
    "temporal_historical",
    "named_old_law",
    "temporal_change",
    "not_yet_effective",
    "historical",
    "latest_law",
    "latest",
}
CITATION_CATEGORIES = {"exact_citation", "citation"}
REPORTED = (
    "recall@5",
    "recall@10",
    "mrr@10",
    "ndcg@10",
    "hit@1",
    "provision_recall@5",
    "citation_acc",
    "temporal_acc",
    "leakage@5",
    "entity_acc",
)


@dataclass(frozen=True, slots=True)
class AblationQuery:
    id: str
    category: str
    query: str
    relevant: dict[str, int]
    as_of: dt.date | None = None
    text_date: dt.date | None = None
    gold_provisions: tuple[str, ...] = ()
    gold_works: tuple[str, ...] | None = None
    expect_status: str | None = None

    @property
    def truth_date(self) -> dt.date:
        return self.as_of or self.text_date or REFERENCE_DATE


def load_queries(path: Path) -> list[AblationQuery]:
    """Reads the v2 format and the older v0/v1 query files (fields they lack are simply not scored)."""
    rows: list[AblationQuery] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        rows.append(
            AblationQuery(
                id=row["id"],
                category=row["category"],
                query=row["query"],
                relevant=dict(row.get("relevant") or {}),
                as_of=dt.date.fromisoformat(row["as_of"]) if row.get("as_of") else None,
                text_date=dt.date.fromisoformat(row["text_date"]) if row.get("text_date") else None,
                gold_provisions=tuple(row.get("gold_provisions") or ()),
                gold_works=tuple(row["gold_works"]) if "gold_works" in row else None,
                expect_status=row.get("expect_temporal_status"),
            )
        )
    return rows


@dataclass(slots=True)
class ConfigRun:
    name: str
    config: dict[str, Any]
    per_query: dict[str, dict[str, float]] = field(default_factory=dict[str, dict[str, float]])
    latency_ms: dict[str, float] = field(default_factory=dict[str, float])
    top: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    degraded: set[str] = field(default_factory=set[str])


class _Versions:
    def __init__(self, session: Session) -> None:
        self.windows = {
            vid: (start, end)
            for vid, start, end in session.execute(
                sa.select(m.LegalVersion.id, m.LegalVersion.valid_from, m.LegalVersion.valid_to)
            )
        }

    def applies(self, version_id: str, day: dt.date) -> bool:
        start, end = self.windows.get(version_id, (dt.date.max, None))
        return start <= day and (end is None or end > day)


def score_query(item: AblationQuery, result: RetrievalResult, versions: _Versions) -> dict[str, float]:
    ranking = result.ranking
    metrics: dict[str, float] = {}
    if item.relevant:
        base = score_ranking(ranking, item.relevant)
        metrics.update({k: base[k] for k in ("recall@5", "recall@10", "mrr@10", "ndcg@10", "hit@1")})
    top5 = result.evidence[:5]
    if item.gold_provisions:
        # Clause- or point-level passages only: an article-level passage would cover every gold clause trivially.
        passage_ids = [f"{e.version_id}#{p.path}" for e in top5 for p in e.passages if "/" in p.path]
        covered = sum(
            1
            for gold in item.gold_provisions
            if any(
                pid.split("#")[0] == gold.split("#")[0] and paths_overlap(pid.split("#")[1], gold.split("#")[1])
                for pid in passage_ids
            )
        )
        metrics["provision_recall@5"] = covered / len(item.gold_provisions)
    gold_articles = {a for a, g in item.relevant.items() if g >= 2}
    gold_versions = {a.split("#")[0] for a in item.relevant}
    if item.category in CITATION_CATEGORIES and gold_articles:
        ok = bool(result.evidence) and result.evidence[0].provision_id in gold_articles
        if ok and item.gold_provisions:
            first = result.evidence[0].passages[:1]
            ok = bool(first) and any(
                paths_overlap(first[0].path, g.split("#")[1]) and first[0].path.count("/") >= g.split("#")[1].count("/")
                for g in item.gold_provisions
            )
        metrics["citation_acc"] = float(ok)
    if item.category in TEMPORAL_CATEGORIES and gold_articles:
        primary_versions = {a.split("#")[0] for a in gold_articles}
        if item.category == "temporal_change":
            ok = primary_versions <= {e.version_id for e in top5}
        else:
            ok = bool(result.evidence) and result.evidence[0].version_id in primary_versions
            if ok and item.expect_status:
                ok = result.evidence[0].temporal.status.value == item.expect_status
        metrics["temporal_acc"] = float(ok)
    if top5 and item.category != "temporal_change" and item.relevant:
        day = item.truth_date
        leaked = [e for e in top5 if e.version_id not in gold_versions and not versions.applies(e.version_id, day)]
        metrics["leakage@5"] = len(leaked) / len(top5)
    if item.gold_works is not None:
        metrics["entity_acc"] = float(set(result.entities.works) == set(item.gold_works))
    return metrics


def run_config(
    session: Session,
    make_pipeline: Callable[[PipelineConfig], RetrievalPipeline],
    config: PipelineConfig,
    queries: list[AblationQuery],
    *,
    index_version_id: str | None,
) -> ConfigRun:
    pipeline = make_pipeline(config)
    versions = _Versions(session)
    run = ConfigRun(config.name, _config_dict(config))
    for item in queries:
        started = time.perf_counter()
        result = pipeline.retrieve(
            RetrievalRequest(item.query, as_of=item.as_of, top_k=10, index_version_id=index_version_id)
        )
        run.latency_ms[item.id] = (time.perf_counter() - started) * 1000
        run.degraded.update(result.degraded)
        run.per_query[item.id] = score_query(item, result, versions)
        run.top[item.id] = result.ranking[:5]
    return run


def _config_dict(config: PipelineConfig) -> dict[str, Any]:
    from dataclasses import asdict

    value = asdict(config)
    value["fusion"] = config.fusion.value
    return value


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 3) if values else None


def summarize(run: ConfigRun, queries: list[AblationQuery]) -> dict[str, Any]:
    by_category: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    overall: dict[str, list[float]] = defaultdict(list)
    for item in queries:
        for key, value in run.per_query[item.id].items():
            overall[key].append(value)
            by_category[item.category][key].append(value)
    latencies = sorted(run.latency_ms.values())
    p95 = latencies[min(len(latencies) - 1, math.ceil(0.95 * len(latencies)) - 1)] if latencies else 0.0
    return {
        "name": run.name,
        "overall": {k: _mean(overall[k]) for k in REPORTED if overall.get(k)},
        "counts": {k: len(overall[k]) for k in REPORTED if overall.get(k)},
        "by_category": {
            cat: {
                "n": sum(1 for q in queries if q.category == cat),
                **{k: _mean(v) for k, v in sorted(metrics.items())},
            }
            for cat, metrics in sorted(by_category.items())
        },
        "latency_ms": {
            "mean": round(statistics.fmean(latencies), 1) if latencies else 0.0,
            "p50": round(statistics.median(latencies), 1) if latencies else 0.0,
            "p95": round(p95, 1),
        },
        "degraded": sorted(run.degraded),
        "config": run.config,
    }


def paired_bootstrap(
    a: dict[str, dict[str, float]], b: dict[str, dict[str, float]], metric: str, *, samples: int = 10_000, seed: int = 7
) -> dict[str, float] | None:
    """Mean of (b - a) over queries scored by both, with a 95% percentile interval."""
    ids = sorted(q for q in a if metric in a[q] and metric in b.get(q, {}))
    if not ids:
        return None
    diffs = [b[q][metric] - a[q][metric] for q in ids]
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(samples))
    return {
        "diff": round(statistics.fmean(diffs), 3),
        "low": round(means[int(0.025 * samples)], 3),
        "high": round(means[int(0.975 * samples) - 1], 3),
        "n": len(ids),
        "wins": sum(d > 0 for d in diffs),
        "losses": sum(d < 0 for d in diffs),
    }


def compare_runs(
    runs: list[ConfigRun], metrics: tuple[str, ...] = ("recall@10", "mrr@10", "ndcg@10")
) -> list[dict[str, Any]]:
    """Each run against the previous one (the ablation ladder)."""
    rows: list[dict[str, Any]] = []
    for previous, current in itertools.pairwise(runs):
        rows.append(
            {
                "from": previous.name,
                "to": current.name,
                **{metric: paired_bootstrap(previous.per_query, current.per_query, metric) for metric in metrics},
            }
        )
    return rows


def failures(run: ConfigRun, queries: list[AblationQuery], limit_rank: int = 5) -> list[dict[str, Any]]:
    """Queries whose best gold article is not in the top ``limit_rank``: the input to error analysis."""
    rows: list[dict[str, Any]] = []
    for item in queries:
        gold = {a for a, g in item.relevant.items() if g >= 2}
        if not gold:
            continue
        top = run.top.get(item.id, [])
        if not gold.intersection(top[:limit_rank]):
            rows.append(
                {"id": item.id, "category": item.category, "query": item.query, "gold": sorted(gold), "top": top}
            )
    return rows


def markdown_table(summaries: list[dict[str, Any]]) -> str:
    keys = [k for k in REPORTED if any(k in s["overall"] for s in summaries)]
    head = "| Config | " + " | ".join(keys) + " | p50 ms | p95 ms |"
    rule = "| --- | " + " | ".join("---:" for _ in keys) + " | ---: | ---: |"
    lines = [head, rule]
    for s in summaries:
        cells = [("" if s["overall"].get(k) is None else f"{s['overall'][k]:.3f}") for k in keys]
        lines.append(
            f"| {s['name']} | "
            + " | ".join(cells)
            + f" | {s['latency_ms']['p50']:.0f} | {s['latency_ms']['p95']:.0f} |"
        )
    return "\n".join(lines)


def variants() -> dict[str, PipelineConfig]:
    """The ladder (R0-R5) plus single-change variants used to make each design choice on dev."""
    from vietlaw.retrieval.fusion import FusionMethod
    from vietlaw.retrieval.graph import GraphConfig
    from vietlaw.retrieval.pipeline import PRESETS

    r1, r3, r4, r5 = PRESETS["R1"], PRESETS["R3"], PRESETS["R4"], PRESETS["R5"]
    candidates = ("validated", "structural", "candidate")
    extra = {
        "R0-notemporal": PRESETS["R0"].with_(name="R0 dense, no temporal filter", temporal_filter=False),
        "R1-notemporal": r1.with_(name="R1 hybrid, no temporal filter", temporal_filter=False),
        "R1-minmax": r1.with_(name="R1 minmax fusion", fusion=FusionMethod.MINMAX),
        "R1-zscore": r1.with_(name="R1 zscore fusion", fusion=FusionMethod.ZSCORE),
        "R1-vec2": r1.with_(name="R1 rrf, vector weight 2", vector_weight=2.0),
        "R1-lex2": r1.with_(name="R1 rrf, lexical weight 2", lexical_weight=2.0),
        "R1-k20": r1.with_(name="R1 rrf k=20", rrf_k=20),
        "R1-unigram": r1.with_(name="R1 without bigram bonus", bigram_weight=0.0),
        "R1-lexical": r1.with_(name="R1 lexical only", dense=False),
        "R3-hard": r3.with_(name="R3 hard ontology filter", ontology="hard"),
        "R3-noexp": r3.with_(name="R3 without concept expansion", concept_expansion=False),
        "R3-nodef": r3.with_(name="R3 without definitions", definitions=False),
        "R3-off": r3.with_(name="R3 ontology lists off", ontology="off"),
        "R4-candidates": r4.with_(name="R4 graph incl. candidate edges", graph_config=GraphConfig(statuses=candidates)),
        "R4-bm25passages": r4.with_(name="R4 passages by bm25", passage_scoring="bm25"),
        "R4-budget10": r4.with_(name="R4 graph budget 10", graph_config=GraphConfig(budget=10, per_seed=3)),
        "R5-blend": r5.with_(name="R5 rerank blended 0.5", rerank_alpha=0.5),
        "R5-depth10": r5.with_(name="R5 rerank depth 10", rerank_depth=10),
    }
    return {**PRESETS, **extra}


def run_ablation(
    *, queries_path: Path, names: list[str], index_version_id: str | None, out_dir: Path, today: dt.date | None = None
) -> tuple[Path, list[dict[str, Any]]]:
    """Run the named configurations over one query file with the real model and the released (or given) index."""
    from vietlaw.config import get_settings
    from vietlaw.db.session import session_scope
    from vietlaw.retrieval.runtime import get_embedder, get_qdrant

    settings = get_settings()
    known = variants()
    unknown = [n for n in names if n not in known]
    if unknown:
        raise ValueError(f"unknown configuration(s) {unknown}; known: {', '.join(known)}")
    queries = load_queries(queries_path)
    runs: list[ConfigRun] = []
    with session_scope() as session:
        qdrant, embedder = get_qdrant(settings), get_embedder(settings)

        def make(config: PipelineConfig) -> RetrievalPipeline:
            return RetrievalPipeline(
                session, qdrant=qdrant, embedder=embedder, config=config, today=today or REFERENCE_DATE
            )

        warm = make(known["R1"])
        index = warm.resolve_index(index_version_id)
        warm.retrieve(RetrievalRequest("khởi động", top_k=1, index_version_id=index.id))  # load the model once
        for name in names:
            runs.append(run_config(session, make, known[name], queries, index_version_id=index.id))
        meta = {
            "queries": str(queries_path),
            "query_count": len(queries),
            "index_version_id": index.id,
            "embedding_model_version": index.embedding_model_version,
            "chunking_version": index.chunking_version,
            "reference_date": (today or REFERENCE_DATE).isoformat(),
            "configs": names,
            "evaluated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
    path = write_report(out_dir, queries_path.stem, runs, queries, meta)
    return path, [summarize(r, queries) for r in runs]


def write_report(
    out_dir: Path, split: str, runs: list[ConfigRun], queries: list[AblationQuery], meta: dict[str, Any]
) -> Path:
    summaries = [summarize(r, queries) for r in runs]
    report = {
        "meta": meta,
        "summaries": summaries,
        "ladder": compare_runs(runs),
        "failures": {r.name: failures(r, queries) for r in runs},
        "per_query": {r.name: r.per_query for r in runs},
        "top": {r.name: r.top for r in runs},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    path = out_dir / f"ablation_{split}_{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path
