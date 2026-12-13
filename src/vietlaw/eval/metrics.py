"""Metric definitions shared by every evaluation suite (M7). Pure functions: no database, no model.

Each function says what it counts in one line, because the definition is the metric. Two rules hold throughout:

- A metric that does not apply returns ``None`` and is left out of the mean. A missing value is never a zero.
- Every mean is reported with the number of cases behind it, so a value on 3 cases is visibly a value on 3 cases.
"""

from __future__ import annotations

import math
import random
import re
import statistics
import unicodedata
from collections.abc import Iterable, Mapping, Sequence


def recall_at_k(ranking: Sequence[str], relevant: Iterable[str], k: int) -> float | None:
    """Share of the relevant items that appear in the top k."""
    gold = set(relevant)
    return len(gold.intersection(ranking[:k])) / len(gold) if gold else None


def reciprocal_rank(ranking: Sequence[str], relevant: Iterable[str], k: int = 10) -> float | None:
    """1 / rank of the first relevant item in the top k, 0 when there is none."""
    gold = set(relevant)
    if not gold:
        return None
    return next((1.0 / rank for rank, item in enumerate(ranking[:k], start=1) if item in gold), 0.0)


def ndcg_at_k(ranking: Sequence[str], grades: Mapping[str, int], k: int = 10) -> float | None:
    """Discounted gain of the ranking over the best possible ordering of the graded items (gain 2^grade - 1)."""

    def dcg(gains: Iterable[int]) -> float:
        return sum((2**gain - 1) / math.log2(position + 2) for position, gain in enumerate(gains))

    ideal = dcg(sorted(grades.values(), reverse=True)[:k])
    return dcg(grades.get(item, 0) for item in ranking[:k]) / ideal if ideal else None


def precision_recall(predicted: Iterable[str], gold: Iterable[str]) -> tuple[float | None, float | None]:
    """(precision, recall) of a predicted set against a gold set. Empty denominator -> None."""
    p, g = set(predicted), set(gold)
    hit = len(p & g)
    return (hit / len(p) if p else None, hit / len(g) if g else None)


def f1(precision: float | None, recall: float | None) -> float | None:
    if precision is None or recall is None:
        return None
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def binary_scores(pairs: Iterable[tuple[bool, bool]]) -> dict[str, float | int | None]:
    """Precision, recall and F1 of a yes/no decision. Each pair is (predicted, truth)."""
    tp = fp = fn = tn = 0
    for predicted, truth in pairs:
        if predicted and truth:
            tp += 1
        elif predicted:
            fp += 1
        elif truth:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {"precision": precision, "recall": recall, "f1": f1(precision, recall), "tp": tp, "fp": fp, "fn": fn,
            "tn": tn}  # fmt: skip


def mean(values: Iterable[float | bool | None]) -> tuple[float | None, int]:
    """(mean, n) over the values that are not None."""
    numbers = [float(v) for v in values if v is not None]
    return (statistics.fmean(numbers) if numbers else None, len(numbers))


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..1): the smallest value with at least q of the data at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% interval for a proportion. Unlike p ± 1.96·se it stays inside [0, 1] and is honest for small n."""
    if n <= 0:
        return None
    p = successes / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_mean_interval(
    values: Sequence[float], *, samples: int = 5000, seed: int = 7
) -> tuple[float, float] | None:
    """95% percentile interval of the mean, resampling cases with replacement (fixed seed: repeatable)."""
    if not values:
        return None
    rng = random.Random(seed)  # noqa: S311 - resampling, not security
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(samples))
    return (means[int(0.025 * samples)], means[int(0.975 * samples) - 1])


def paired_difference(
    a: Mapping[str, float | None], b: Mapping[str, float | None], *, samples: int = 5000, seed: int = 7
) -> dict[str, float | int] | None:
    """Mean of (b - a) over the cases both scored, with a 95% bootstrap interval and win/loss counts."""
    ids = sorted(k for k in a if a[k] is not None and b.get(k) is not None)
    if not ids:
        return None
    diffs = [float(b[k]) - float(a[k]) for k in ids]  # pyright: ignore[reportArgumentType]
    interval = bootstrap_mean_interval(diffs, samples=samples, seed=seed) or (0.0, 0.0)
    return {
        "diff": statistics.fmean(diffs), "low": interval[0], "high": interval[1], "n": len(ids),
        "wins": sum(d > 0 for d in diffs), "losses": sum(d < 0 for d in diffs),
    }  # fmt: skip


_SPACE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Case-folded, NFC, single-spaced: how answer text is compared with expected facts."""
    return _SPACE.sub(" ", unicodedata.normalize("NFC", text)).strip().casefold()


def facts_found(text: str, facts: Sequence[Sequence[str]]) -> list[bool]:
    """One flag per expected fact. A fact is a list of accepted wordings; any one of them counts."""
    haystack = normalize_text(text)
    return [any(normalize_text(wording) in haystack for wording in fact) for fact in facts]


def article_of(provision_id: str) -> str:
    """'ver:x#dieu-5/khoan-1' -> 'ver:x#dieu-5': citations are compared at article level."""
    version, _, path = provision_id.partition("#")
    return f"{version}#{path.split('/')[0]}" if path else provision_id


def citation_scores(
    cited: Sequence[str], acceptable: Iterable[str], required: Iterable[str]
) -> tuple[float | None, float | None]:
    """Citation precision and recall at article level.

    precision = cited articles that are gold (required or graded relevant) / cited articles
    recall    = required articles that were cited / required articles
    """
    cited_articles = {article_of(c) for c in cited}
    accepted = {article_of(x) for x in acceptable} | {article_of(x) for x in required}
    needed = {article_of(x) for x in required}
    precision = len(cited_articles & accepted) / len(cited_articles) if cited_articles and accepted else None
    recall = len(cited_articles & needed) / len(needed) if needed else None
    return precision, recall
