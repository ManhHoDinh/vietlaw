"""Agent demo/eval runner: each question is answered by the real agent and checked deterministically.

Checks per question: run status; no verification issues; expected provisions cited (path prefix); nothing from
a forbidden version cited as applicable; expected strings present in the conclusion. Truthfulness beyond these
checks needs human review, so every answer is stored in full for reading.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.agent.deps import OfficialSearch
from vietlaw.agent.research import run_research
from vietlaw.agent.schemas import BasisRole
from vietlaw.config import Settings
from vietlaw.retrieval.search import Retriever


@dataclass(frozen=True, slots=True)
class AgentCase:
    id: str
    use_case: str
    question: str
    expect_status: list[str]
    expect_cited: list[str]
    expect_in_conclusion: list[str]
    expect_not_cited_as_applicable: list[str] = field(default_factory=list[str])
    as_of: dt.date | None = None


def load_cases(path: Path) -> list[AgentCase]:
    cases: list[AgentCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            cases.append(
                AgentCase(
                    id=row["id"],
                    use_case=row.get("use_case") or row.get("category", "unknown"),
                    question=row.get("question") or row["query"],
                    expect_status=list(row["expect_status"]),
                    expect_cited=list(row.get("expect_cited") or []),
                    expect_in_conclusion=list(row.get("expect_in_conclusion") or []),
                    expect_not_cited_as_applicable=list(row.get("expect_not_cited_as_applicable") or []),
                    as_of=dt.date.fromisoformat(row["as_of"]) if row.get("as_of") else None,
                )
            )
    return cases


def run_cases(
    session: Session,
    cases: list[AgentCase],
    *,
    settings: Settings,
    retriever: Retriever,
    official_search: OfficialSearch | None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for case in cases:
        outcome = run_research(
            session, case.question, settings=settings, retriever=retriever, actor="eval", as_of=case.as_of,
            official_search=official_search,
        )  # fmt: skip
        session.commit()
        answer = outcome.answer
        cited = [basis.provision_id for basis in answer.legal_basis]
        applicable = [b.provision_id for b in answer.legal_basis if b.role is BasisRole.APPLICABLE]
        checks = {
            "status": outcome.status in case.expect_status,
            "verified": not outcome.issues,
            "cited_expected": all(any(c.startswith(e) for c in cited) for e in case.expect_cited),
            "no_forbidden_applicable": not any(
                a.startswith(f) for a in applicable for f in case.expect_not_cited_as_applicable
            ),
            "conclusion_contains": all(s in answer.conclusion for s in case.expect_in_conclusion),
        }
        results.append({
            "id": case.id, "use_case": case.use_case, "run_id": str(outcome.run_id), "status": outcome.status,
            "evidence_status": outcome.evidence.status.value,
            "passed": all(checks.values()), "checks": checks, "cited": cited, "conclusion": answer.conclusion,
            "duration_ms": outcome.duration_ms, "usage": outcome.usage, "error": outcome.error,
        })  # fmt: skip
    return results
