"""Combining ranked lists from different retrievers.

Raw scores from BM25 (unbounded, grows with query length) and cosine similarity (roughly 0.3-0.8 here) are not on
one scale, so they are never added as they are. Three methods are offered and compared in the M4 ablation:

- ``rrf``: Reciprocal Rank Fusion, score = Σ w / (k + rank). Uses ranks only, so no calibration is needed.
- ``minmax``: each list's scores rescaled to [0, 1] over its own candidates, then a weighted sum (CombSUM).
- ``zscore``: each list's scores standardised (mean 0, sd 1), then a weighted sum; missing = the list's minimum.

Lists without meaningful scores (citations, definitions) use 1 / rank in the score methods.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum


class FusionMethod(StrEnum):
    RRF = "rrf"
    MINMAX = "minmax"
    ZSCORE = "zscore"


@dataclass(slots=True)
class Ranking:
    """One retriever's ranked candidates. ``kind`` groups lists for weighting (lexical, vector, ontology)."""

    name: str
    kind: str
    ids: list[str]
    scores: list[float] | None = None
    weight: float = 1.0
    meta: dict[str, str] = field(default_factory=dict[str, str])

    def __post_init__(self) -> None:
        if self.scores is not None and len(self.scores) != len(self.ids):
            raise ValueError("scores and ids must align")


def rrf(rankings: Sequence[Ranking], k: int = 60) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for position, item in enumerate(ranking.ids, start=1):
            scores[item] = scores.get(item, 0.0) + ranking.weight / (k + position)
    return scores


def _scores(ranking: Ranking) -> list[float]:
    return ranking.scores if ranking.scores is not None else [1.0 / p for p in range(1, len(ranking.ids) + 1)]


def minmax(rankings: Sequence[Ranking]) -> dict[str, float]:
    fused: dict[str, float] = {}
    for ranking in rankings:
        values = _scores(ranking)
        if not values:
            continue
        low, high = min(values), max(values)
        for item, value in zip(ranking.ids, values, strict=True):
            normalized = 1.0 if high == low else (value - low) / (high - low)
            fused[item] = fused.get(item, 0.0) + ranking.weight * normalized
    return fused


def zscore(rankings: Sequence[Ranking]) -> dict[str, float]:
    per_list: list[tuple[float, dict[str, float]]] = []
    every: set[str] = set()
    for ranking in rankings:
        values = _scores(ranking)
        if not values:
            continue
        mean = statistics.fmean(values)
        sd = statistics.pstdev(values) or 1.0
        standardized = {item: (v - mean) / sd for item, v in zip(ranking.ids, values, strict=True)}
        per_list.append((ranking.weight, standardized))
        every.update(standardized)
    fused: dict[str, float] = dict.fromkeys(every, 0.0)
    for weight, standardized in per_list:
        floor = min(standardized.values())
        for item in every:
            fused[item] += weight * standardized.get(item, floor)
    return fused


def fuse(rankings: Sequence[Ranking], method: FusionMethod, *, k: int = 60) -> list[tuple[str, float]]:
    """Fused candidates, best first; ties broken by id so results are deterministic."""
    live = [r for r in rankings if r.ids]
    if method is FusionMethod.RRF:
        scores = rrf(live, k)
    elif method is FusionMethod.MINMAX:
        scores = minmax(live)
    else:
        scores = zscore(live)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
