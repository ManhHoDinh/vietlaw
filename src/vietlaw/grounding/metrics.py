"""Resolution metrics: what the resolver did over the corpus, and how often it was right on a labelled gold set.

Two different questions:

- **Coverage** (``corpus_metrics``): outcome, method and certification counts over stored mentions. Says how much
  was resolved, not whether it was right.
- **Correctness** (``gold_metrics``): each gold item names a citing provision, the citation's surface text and
  target, and the expected outcome and target provision (labelled by a person, before looking at resolver output).
  Reports accuracy, precision of RESOLVED, and accuracy per confidence bucket: the check that confidence is
  meaningful, not just a number.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, FactStatus
from vietlaw.grounding.citation_parser import parse_citations
from vietlaw.grounding.citation_resolver import CitationResolver, CitingContext, context_text, own_text

GOLD_PATH = Path(__file__).resolve().parents[3] / "eval" / "citations" / "gold.jsonl"


def corpus_metrics(session: Session) -> dict[str, Any]:
    mention, resolution = m.CitationMention, m.CitationResolution
    by_outcome = dict(session.execute(sa.select(mention.outcome, sa.func.count()).group_by(mention.outcome)).all())
    by_kind = session.execute(
        sa.select(mention.context_kind, mention.outcome, sa.func.count()).group_by(
            mention.context_kind, mention.outcome
        )
    ).all()
    selected = session.execute(
        sa.select(resolution.method, resolution.status, sa.func.count())
        .where(resolution.selected)
        .group_by(resolution.method, resolution.status)
    ).all()
    total = sum(by_outcome.values())
    certified = sum(n for _, status, n in selected if status is FactStatus.VALIDATED)
    reviewed = session.scalar(
        sa.select(sa.func.count()).select_from(resolution).where(resolution.reviewed_by.is_not(None))
    )
    return {
        "mentions": total,
        "by_outcome": {(k.value if k else "none"): v for k, v in by_outcome.items()},
        "resolved_share": round(by_outcome.get(CitationOutcome.RESOLVED, 0) / total, 4) if total else 0.0,
        "certified": certified,
        "reviewed": reviewed,
        "by_context": {f"{kind.value}/{(outcome.value if outcome else 'none')}": n for kind, outcome, n in by_kind},
        "selected_by_method": {f"{method.value}/{status.value}": n for method, status, n in selected},
    }


@dataclass(slots=True)
class GoldResult:
    items: int = 0
    found: int = 0  # the gold citation was parsed at all
    outcome_correct: int = 0
    target_correct: int = 0  # among items with an expected target
    with_target: int = 0
    resolved: int = 0  # resolver said RESOLVED
    resolved_correct: int = 0
    by_bucket: dict[str, list[int]] = field(default_factory=lambda: defaultdict(lambda: [0, 0]))
    misses: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def summary(self) -> dict[str, Any]:
        def ratio(a: int, b: int) -> float | None:
            return round(a / b, 4) if b else None

        return {
            "items": self.items,
            "parsed": ratio(self.found, self.items),
            "outcome_accuracy": ratio(self.outcome_correct, self.items),
            "target_accuracy": ratio(self.target_correct, self.with_target),
            "resolved_precision": ratio(self.resolved_correct, self.resolved),
            "confidence_buckets": {
                k: {"n": v[1], "accuracy": ratio(v[0], v[1])} for k, v in sorted(self.by_bucket.items())
            },
            "misses": self.misses,
        }


def _bucket(confidence: float) -> str:
    for low in (0.9, 0.75, 0.5):
        if confidence >= low:
            return f">={low}"
    return "<0.5"


def gold_metrics(session: Session, path: Path = GOLD_PATH) -> GoldResult:
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    resolver = CitationResolver(session)
    result = GoldResult()
    for item in items:
        result.items += 1
        provision = session.get(m.LegalProvision, item["provision_id"])
        if provision is None:
            result.misses.append({**item, "error": "citing provision not in this database"})
            continue
        version = session.get(m.LegalVersion, provision.legal_version_id)
        if version is None:
            continue
        siblings = list(
            session.scalars(sa.select(m.LegalProvision).where(m.LegalProvision.legal_version_id == version.id))
        )
        by_id = {p.id: p for p in siblings}
        children: dict[str | None, list[m.LegalProvision]] = {}
        for p in siblings:
            children.setdefault(p.parent_provision_id, []).append(p)
        own = {p.id: own_text(p, children.get(p.id, [])) for p in siblings}
        text = own[provision.id][0]
        context = CitingContext(
            provision.id,
            provision.path,
            version.id,
            version.legal_work_id,
            version.valid_from,
            text,
            context_text(provision, by_id, own),
        )
        matches = [c for c in parse_citations(text) if item["raw"] in c.raw]
        if item.get("target_path"):
            matches = [c for c in matches if c.target_key(provision.path).endswith("|" + item["target_path"])]
        if not matches:
            result.misses.append({**item, "error": "citation not parsed"})
            continue
        result.found += 1
        outcome = resolver.resolve(matches[0], context)
        chosen = outcome.selected
        got_target = chosen.target_id if chosen else None
        ok_outcome = outcome.outcome.value == item["expected_outcome"]
        expected_target = item.get("expected_target")
        ok_target = got_target == expected_target
        result.outcome_correct += ok_outcome
        if expected_target is not None:
            result.with_target += 1
            result.target_correct += ok_target
        if outcome.outcome is CitationOutcome.RESOLVED:
            result.resolved += 1
            result.resolved_correct += ok_target
        confidence = outcome.candidates[0].confidence if outcome.candidates else 0.0
        bucket = result.by_bucket[_bucket(confidence)]
        bucket[0] += int(ok_outcome and ok_target)
        bucket[1] += 1
        if not (ok_outcome and ok_target):
            result.misses.append(
                {
                    **item,
                    "got_outcome": outcome.outcome.value,
                    "got_target": got_target,
                    "reasons": outcome.reasons + (chosen.reasons if chosen else []),
                }
            )
    return result
