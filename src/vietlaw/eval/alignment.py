"""Provision-alignment evaluation: gold old-article -> new-article pairs checked against ``align_versions``.

A gold row names an article of the old version and the article it became in the new one, or ``null`` when it
has no single counterpart (dropped, moved to another law, or merged into a larger article). The gold pairs were
checked by hand against the stored texts; the set is small, so treat the numbers as a smoke test.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.legal.compare import VersionAlignment, align_versions


@dataclass(frozen=True, slots=True)
class GoldPair:
    id: str
    category: str
    old_version: str
    new_version: str
    old: str
    new: str | None
    note: str | None = None


def load_gold(path: Path) -> list[GoldPair]:
    return [GoldPair(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def evaluate(session: Session, gold: list[GoldPair]) -> dict[str, Any]:
    alignments: dict[tuple[str, str], VersionAlignment] = {}
    rows: list[dict[str, Any]] = []
    for item in gold:
        key = (item.old_version, item.new_version)
        if key not in alignments:
            alignments[key] = align_versions(session, *key)
        pair = next((p for p in alignments[key].pairs if p.old is not None and p.old.path == item.old), None)
        if pair is None:
            rows.append({"id": item.id, "category": item.category, "correct": False, "error": "old article not stored"})
            continue
        predicted = pair.new.path if pair.new else None
        rows.append(
            {
                "id": item.id,
                "category": item.category,
                "old": item.old,
                "expected": item.new,
                "predicted": predicted,
                "correct": predicted == item.new,
                "score": pair.pairing.score if pair.pairing else None,
                "needs_review": bool(pair.pairing and pair.pairing.needs_review),
            }
        )
    by_category: dict[str, list[bool]] = defaultdict(list)
    for row in rows:
        by_category[row["category"]].append(bool(row["correct"]))
    wrong = [row for row in rows if not row["correct"]]
    return {
        "total": len(rows),
        "correct": sum(1 for row in rows if row["correct"]),
        "by_category": {name: {"correct": sum(hits), "total": len(hits)} for name, hits in sorted(by_category.items())},
        # A wrong pairing that is flagged for review is a caught error; an unflagged one is silent.
        "wrong_flagged": sum(1 for row in wrong if row.get("needs_review")),
        "wrong_silent": sum(1 for row in wrong if not row.get("needs_review")),
        "version_pairs": [
            {"old_version": old, "new_version": new, "counts": alignment.counts()}
            for (old, new), alignment in alignments.items()
        ],
        "rows": rows,
    }
