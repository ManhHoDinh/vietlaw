"""Retrieval evaluation over a versioned query set (FR-21): ranking metrics per mode, per category.

Results are ranked at article level: several chunks of the same article count once, at their best rank. Each
query lists relevant article ids with graded relevance (2 = answers the question, 1 = useful context).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest

CUTOFFS = (1, 3, 5, 10)


@dataclass(frozen=True, slots=True)
class EvalQuery:
    id: str
    category: str
    query: str
    relevant: dict[str, int]
    as_of: dt.date | None = None


def load_queries(path: Path) -> list[EvalQuery]:
    queries: list[EvalQuery] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        relevant = dict(row.get("relevant") or {})
        if not relevant:
            continue
        as_of = dt.date.fromisoformat(row["as_of"]) if row.get("as_of") else None
        queries.append(EvalQuery(row["id"], row["category"], row["query"], relevant, as_of))
    return queries


def _dcg(gains: list[int]) -> float:
    return sum((2**g - 1) / math.log2(position + 2) for position, g in enumerate(gains))


def score_ranking(ranking: list[str], relevant: dict[str, int]) -> dict[str, float]:
    graded = {doc for doc, grade in relevant.items() if grade >= 1}
    primary = {doc for doc, grade in relevant.items() if grade >= 2}
    metrics: dict[str, float] = {}
    for k in CUTOFFS:
        top = ranking[:k]
        metrics[f"hit@{k}"] = float(any(doc in primary for doc in top))
        metrics[f"recall@{k}"] = len(graded.intersection(top)) / len(graded) if graded else 0.0
    first = next((position for position, doc in enumerate(ranking[:10], start=1) if doc in primary), None)
    metrics["mrr@10"] = 1.0 / first if first else 0.0
    ideal = _dcg(sorted(relevant.values(), reverse=True)[:10])
    metrics["ndcg@10"] = _dcg([relevant.get(doc, 0) for doc in ranking[:10]]) / ideal if ideal else 0.0
    return metrics


@dataclass(slots=True)
class ModeResult:
    name: str
    per_query: dict[str, dict[str, float]] = field(default_factory=dict[str, dict[str, float]])
    latencies_ms: list[float] = field(default_factory=list[float])
    degraded: set[str] = field(default_factory=set[str])


def run_mode(
    retriever: Retriever,
    queries: list[EvalQuery],
    *,
    name: str,
    mode: SearchMode,
    use_citations: bool,
    index_version_id: str | None,
) -> ModeResult:
    result = ModeResult(name)
    for item in queries:
        started = time.perf_counter()
        response = retriever.search(
            SearchRequest(
                item.query, as_of=item.as_of, top_k=30, mode=mode, use_citations=use_citations,
                index_version_id=index_version_id,
            )
        )  # fmt: skip
        result.latencies_ms.append((time.perf_counter() - started) * 1000)
        result.degraded.update(response.degraded)
        ranking: list[str] = []
        for hit in response.hits:
            if hit.provision_id not in ranking:
                ranking.append(hit.provision_id)
        metrics = score_ranking(ranking, item.relevant)
        expected_versions = {doc.split("#")[0] for doc, grade in item.relevant.items() if grade >= 2}
        metrics["version@1"] = float(bool(ranking) and ranking[0].split("#")[0] in expected_versions)
        result.per_query[item.id] = metrics
    return result


def summarize(result: ModeResult, queries: list[EvalQuery]) -> dict[str, Any]:
    by_category: dict[str, list[dict[str, float]]] = defaultdict(list)
    for item in queries:
        by_category[item.category].append(result.per_query[item.id])
    every = list(result.per_query.values())

    def mean(rows: list[dict[str, float]]) -> dict[str, float]:
        return {key: round(statistics.fmean(row[key] for row in rows), 3) for key in rows[0]}

    latencies = sorted(result.latencies_ms)
    p95 = latencies[min(len(latencies) - 1, math.ceil(0.95 * len(latencies)) - 1)]
    return {
        "mode": result.name,
        "overall": mean(every),
        "by_category": {category: mean(rows) for category, rows in sorted(by_category.items())},
        "latency_ms": {"mean": round(statistics.fmean(latencies), 1), "p95": round(p95, 1)},
        "degraded": sorted(result.degraded),
        "per_query": result.per_query,
    }
