"""Provision alignment (M5): which provision in one version corresponds to which in another.

Within one legal work, numbering is stable, so provisions pair by number. A replacing law renumbers everything
(Điều 111 of the 2012 Labour Code is Điều 113 of the 2019 one), so across works provisions pair by text:
TF-IDF cosine over accent-free words plus heading overlap, matched one-to-one from the best score down.

Pure functions, no database. Splits and merges are not modelled: a provision folded into another one comes out
unmatched, with its closest candidate listed for a human to check.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from vietlaw.ingest.text import strip_accents, word_tokens
from vietlaw.legal.textdiff import strip_marker

MATCH_THRESHOLD = 0.35
REVIEW_SCORE = 0.5  # matches scoring below this are flagged
REVIEW_MARGIN = 0.05  # ...as are matches barely ahead of the next candidate
_HEADING_WEIGHT = 0.25


class MatchMethod(StrEnum):
    SAME_NUMBER = "same_number"
    IDENTICAL_TEXT = "identical_text"
    SIMILAR_TEXT = "similar_text"


@dataclass(frozen=True, slots=True)
class Unit:
    key: str  # provision id
    number: str | None
    heading: str | None
    text: str


@dataclass(frozen=True, slots=True)
class Match:
    old: Unit
    new: Unit
    method: MatchMethod
    score: float
    # Lead over the strongest rival candidate of either side. Negative: a rival scored higher but was itself
    # matched elsewhere, so this pairing is second choice. 1.0 for pairs made by number or identical text.
    margin: float

    @property
    def needs_review(self) -> bool:
        if self.method is not MatchMethod.SIMILAR_TEXT:
            return False
        return self.score < REVIEW_SCORE or self.margin < REVIEW_MARGIN


@dataclass(frozen=True, slots=True)
class Candidate:
    unit: Unit
    score: float


@dataclass(slots=True)
class Alignment:
    matches: list[Match] = field(default_factory=list[Match])
    unmatched_old: list[Unit] = field(default_factory=list[Unit])
    unmatched_new: list[Unit] = field(default_factory=list[Unit])
    # Closest counterpart of each unmatched unit, when one scores above zero. Keyed by unit key.
    closest: dict[str, Candidate] = field(default_factory=dict[str, Candidate])


def _tokens(text: str) -> list[str]:
    return word_tokens(strip_accents(text))


class Scorer:
    """Similarity between units, with IDF weights taken from all the units being aligned."""

    def __init__(self, units: Sequence[Unit]) -> None:
        self._body: dict[str, list[str]] = {}
        self._heading: dict[str, frozenset[str]] = {}
        document_frequency: Counter[str] = Counter()
        for unit in units:
            body = _tokens(strip_marker(unit.text))
            self._body[unit.key] = body
            self._heading[unit.key] = frozenset(_tokens(unit.heading or ""))
            document_frequency.update(set(body))
        total = len(units)
        self._vectors: dict[str, dict[str, float]] = {}
        for key, body in self._body.items():
            weights = {
                token: count * (math.log((total + 1) / (document_frequency[token] + 1)) + 1.0)
                for token, count in Counter(body).items()
            }
            norm = math.sqrt(sum(w * w for w in weights.values())) or 1.0
            self._vectors[key] = {token: w / norm for token, w in weights.items()}

    def identical(self, a: Unit, b: Unit) -> bool:
        return self._body[a.key] == self._body[b.key] and self._heading[a.key] == self._heading[b.key]

    def score(self, a: Unit, b: Unit) -> float:
        va, vb = self._vectors[a.key], self._vectors[b.key]
        if len(va) > len(vb):
            va, vb = vb, va
        cosine = sum(weight * vb.get(token, 0.0) for token, weight in va.items())
        ha, hb = self._heading[a.key], self._heading[b.key]
        if not ha or not hb:
            return round(cosine, 4)
        heading = len(ha & hb) / len(ha | hb)
        return round((1 - _HEADING_WEIGHT) * cosine + _HEADING_WEIGHT * heading, 4)


def align(old: Sequence[Unit], new: Sequence[Unit], *, by_number: bool) -> Alignment:
    """Pair old and new units one-to-one. ``by_number`` pairs equal numbers first (same legal work)."""
    scorer = Scorer([*old, *new])
    result = Alignment()
    old_left, new_left = list(old), list(new)

    if by_number:
        old_numbers, new_numbers = Counter(u.number for u in old), Counter(u.number for u in new)
        new_by_number = {u.number: u for u in new}
        for unit in old:
            number = unit.number
            if number is None or old_numbers[number] != 1 or new_numbers[number] != 1:
                continue
            partner = new_by_number[number]
            method = MatchMethod.IDENTICAL_TEXT if scorer.identical(unit, partner) else MatchMethod.SAME_NUMBER
            result.matches.append(Match(unit, partner, method, scorer.score(unit, partner), 1.0))
            old_left.remove(unit)
            new_left.remove(partner)

    scores: dict[tuple[int, int], float] = {}
    for i, a in enumerate(old_left):
        for j, b in enumerate(new_left):
            value = scorer.score(a, b)
            if value > 0:
                scores[i, j] = value
    by_old: dict[int, list[tuple[float, int]]] = defaultdict(list)
    by_new: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for (i, j), value in scores.items():
        by_old[i].append((value, j))
        by_new[j].append((value, i))

    used_old: set[int] = set()
    used_new: set[int] = set()

    def best_rival(candidates: list[tuple[float, int]], partner: int, taken: set[int], own: float) -> float:
        """The strongest other candidate: one still free, or one that scored higher but was matched elsewhere."""
        rivals = [v for v, other in candidates if other != partner and (other not in taken or v > own)]
        return max(rivals, default=0.0)

    # Best score first; ties go to the pair closest in document order, so the outcome is deterministic.
    for (i, j), value in sorted(scores.items(), key=lambda item: (-item[1], abs(item[0][0] - item[0][1]), item[0])):
        if value < MATCH_THRESHOLD:
            break
        if i in used_old or j in used_new:
            continue
        a, b = old_left[i], new_left[j]
        rival = max(best_rival(by_old[i], j, used_new, value), best_rival(by_new[j], i, used_old, value))
        used_old.add(i)
        used_new.add(j)
        if scorer.identical(a, b):
            result.matches.append(Match(a, b, MatchMethod.IDENTICAL_TEXT, value, 1.0))
        else:
            result.matches.append(Match(a, b, MatchMethod.SIMILAR_TEXT, value, round(value - rival, 4)))

    def leftovers(
        units: list[Unit], used: set[int], rivals: dict[int, list[tuple[float, int]]], pool: list[Unit]
    ) -> list[Unit]:
        """Unmatched units, each recorded with its best-scoring candidate on the other side."""
        left: list[Unit] = []
        for index, unit in enumerate(units):
            if index in used:
                continue
            left.append(unit)
            if rivals[index]:
                value, other = max(rivals[index])
                result.closest[unit.key] = Candidate(pool[other], value)
        return left

    result.unmatched_old = leftovers(old_left, used_old, by_old, new_left)
    result.unmatched_new = leftovers(new_left, used_new, by_new, old_left)

    order = {unit.key: position for position, unit in enumerate(old)}
    result.matches.sort(key=lambda match: order[match.old.key])
    return result
