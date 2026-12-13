"""Evaluate the research agent, and compare it with the non-agentic RAG baseline on the same questions.

Every metric here is computed by code from the run's answer, issues, tool calls and usage. None is a model's
opinion. That makes them cheap and repeatable, and it limits what they can claim: "answer correctness" is a
proxy (right status, expected provisions cited, expected strings in the conclusion), not a lawyer's reading.
Each answer is stored in the result file so a person can read it.

Metric definitions (per system, over the cases where the metric applies):

- answer_correct         status is one the case accepts, the expected provisions are cited, the conclusion
                         contains the expected strings
- citation_accuracy      citations in the returned answer that pass every check / citations returned
- provision_accuracy     expected provisions that were cited / expected provisions
- version_accuracy       no provision of a forbidden version is cited as applicable, and every 'applicable'
                         citation is in force on the answer's date
- temporal_accuracy      the answer's date is the date the case is about (its as_of, else today)
- evidence_sufficiency   answers (full or partial) returned with zero open issues / answers returned
- unsupported_claims     key points in the returned answer that fail a check (mean per case)
- abstention             on unanswerable cases: abstained (good). On answerable cases: abstained (bad)
- tool_selection         the tools the case's category needs were used and none it rules out (agent only)
- tool_argument_ok       tool calls that did not come back as an argument error / tool calls (agent only)
- tool_calls, repeated   mean tool calls per case, and identical calls that were refused (agent only)
- latency, tokens, cost  wall time, tokens in and out, and cost when prices are configured
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai.models import Model
from sqlalchemy.orm import Session

from vietlaw.agent.baseline import BASELINE_VERSION, run_baseline
from vietlaw.agent.research import PROMPT_VERSION, run_research
from vietlaw.agent.schemas import AnswerStatus, BasisRole, LegalAnswer
from vietlaw.agent.verifier import IssueCode, VerificationIssue
from vietlaw.config import Settings
from vietlaw.retrieval.search import Retriever

UNANSWERABLE = {"insufficient_evidence"}
# Runs that broke rather than finished. They are counted on their own line and left out of every quality metric.
FAILED = {"error", "timeout", "limit_exceeded", "refused"}
# Tools a category cannot be answered well without (any one of the set), and tools that have no place in it.
NEEDS_ANY: dict[str, set[str]] = {
    "comparison": {"compare_provisions"},
    "exact_citation": {"resolve_citation", "get_provision"},
    "historical": {"hybrid_search_legal", "get_version_as_of_date"},
    "repeal_detection": {"get_replacement_chain", "get_legal_status", "get_version_as_of_date", "hybrid_search_legal"},
}
RULED_OUT: dict[str, set[str]] = {
    "simple_lookup": {"compare_provisions", "get_update_impact", "search_latest_documents"},
    "exact_citation": {"compare_provisions", "get_update_impact", "search_latest_documents"},
    "insufficient_evidence": {"compare_provisions", "get_update_impact"},
}
_CLAIM_CODES = {IssueCode.POINT_WITHOUT_BASIS, IssueCode.BAD_BASIS_INDEX, IssueCode.UNSUPPORTED_FIGURE}


@dataclass(frozen=True, slots=True)
class ResearchCase:
    id: str
    category: str
    question: str
    expect_status: list[str]
    expect_cited: list[str] = field(default_factory=list[str])
    expect_not_cited_as_applicable: list[str] = field(default_factory=list[str])
    expect_in_conclusion: list[str] = field(default_factory=list[str])
    as_of: dt.date | None = None


def load_cases(path: Path) -> list[ResearchCase]:
    cases: list[ResearchCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cases.append(
            ResearchCase(
                id=row["id"],
                category=row.get("category") or row.get("use_case", "unknown"),
                question=row.get("question") or row["query"],
                expect_status=list(row["expect_status"]),
                expect_cited=list(row.get("expect_cited") or []),
                expect_not_cited_as_applicable=list(row.get("expect_not_cited_as_applicable") or []),
                expect_in_conclusion=list(row.get("expect_in_conclusion") or []),
                as_of=dt.date.fromisoformat(row["as_of"]) if row.get("as_of") else None,
            )
        )
    return cases


@dataclass(slots=True)
class Observation:
    """One system's run on one case, reduced to what the metrics need."""

    system: str
    status: str
    answer: LegalAnswer
    open_issues: list[VerificationIssue]  # problems in the answer as returned
    caught: list[str]  # issue codes found in a draft and repaired or removed before returning (agent only)
    tools: list[str]
    argument_errors: int
    repeated_calls: int
    usage: dict[str, Any]
    duration_ms: float
    error: str | None
    extra: dict[str, Any] = field(default_factory=dict[str, Any])


def score(case: ResearchCase, seen: Observation, today: dt.date) -> dict[str, Any]:
    """The per-case metric values. None means the metric does not apply to this case."""
    answer = seen.answer
    cited = [basis.provision_id for basis in answer.legal_basis]
    applicable = [b.provision_id for b in answer.legal_basis if b.role is BasisRole.APPLICABLE]
    answered = answer.status in {AnswerStatus.ANSWERED, AnswerStatus.PARTIAL} and seen.status in {"answered", "partial"}
    bad_citations = {i.basis_index for i in seen.open_issues if i.basis_index is not None}
    expected_hit = [any(c.startswith(e) for c in cited) for e in case.expect_cited]
    forbidden = any(a.startswith(f) or f in a for a in applicable for f in case.expect_not_cited_as_applicable)
    out_of_force = any(i.code is IssueCode.NOT_IN_FORCE for i in seen.open_issues)
    unanswerable = case.category in UNANSWERABLE
    status_ok = seen.status in case.expect_status
    needs, ruled_out = NEEDS_ANY.get(case.category), RULED_OUT.get(case.category, set())
    used = set(seen.tools)
    tool_selection: bool | None = None
    if seen.system == "agent" and (needs or ruled_out) and seen.tools:
        tool_selection = (not needs or bool(needs & used)) and not (ruled_out & used)
    failed = seen.status in FAILED
    if failed:  # the run broke (provider error, timeout): that is not an answer and not an abstention
        quality = [
            "answer_correct", "citation_accuracy", "provision_accuracy", "version_accuracy", "temporal_accuracy",
            "evidence_sufficiency", "unsupported_claims", "unsupported_caught", "abstained_correctly",
            "abstained_wrongly", "tool_selection", "tool_argument_ok", "tool_calls", "repeated_calls",
            "input_tokens", "output_tokens", "cost_usd",
        ]  # fmt: skip
        return {**dict.fromkeys(quality), "latency_ms": seen.duration_ms, "failed_run": True}
    return {
        "answer_correct": status_ok
        and all(expected_hit)
        and all(text in answer.conclusion for text in case.expect_in_conclusion),
        "citation_accuracy": (len(cited) - len(bad_citations)) / len(cited) if cited else None,
        "provision_accuracy": sum(expected_hit) / len(expected_hit) if expected_hit else None,
        "version_accuracy": (not forbidden and not out_of_force) if answered else None,
        "temporal_accuracy": (answer.applicable_date == (case.as_of or today)) if answered else None,
        "evidence_sufficiency": (not seen.open_issues) if answered else None,
        "unsupported_claims": sum(i.code in _CLAIM_CODES for i in seen.open_issues)
        + len({i.point_index for i in seen.open_issues if i.point_index is not None and i.code not in _CLAIM_CODES}),
        "unsupported_caught": len(seen.caught),
        "abstained_correctly": (not answered) if unanswerable else None,
        "abstained_wrongly": (not answered) if not unanswerable and "abstained" not in case.expect_status else None,
        "tool_selection": tool_selection,
        "tool_argument_ok": (1 - seen.argument_errors / len(seen.tools)) if seen.tools else None,
        "tool_calls": len(seen.tools) if seen.system == "agent" else None,
        "repeated_calls": seen.repeated_calls if seen.system == "agent" else None,
        "latency_ms": seen.duration_ms,
        "input_tokens": seen.usage.get("input_tokens"),
        "output_tokens": seen.usage.get("output_tokens"),
        "cost_usd": seen.usage.get("cost_usd"),
        "failed_run": False,
    }


def _mean(values: Sequence[Any]) -> float | None:
    numbers = [float(v) for v in values if v is not None]
    return round(sum(numbers) / len(numbers), 3) if numbers else None


def aggregate(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Means over the cases where each metric applies, plus how many cases that was."""
    summary: dict[str, Any] = {"cases": len(rows)}
    keys: list[str] = list(rows[0]["metrics"]) if rows else []
    for key in keys:
        values = [row["metrics"][key] for row in rows]
        applicable = [v for v in values if v is not None]
        summary[key] = _mean(applicable)
        summary[f"{key}__n"] = len(applicable)
    latencies = sorted(row["metrics"]["latency_ms"] for row in rows)
    if latencies:
        summary["latency_ms_p50"] = round(statistics.median(latencies), 1)
        summary["latency_ms_max"] = round(latencies[-1], 1)
    return summary


def _agent_case(
    session: Session, case: ResearchCase, *, settings: Settings, retriever: Retriever, today: dt.date | None,
    model: Model | str | None,
) -> Observation:  # fmt: skip
    outcome = run_research(
        session, case.question, settings=settings, retriever=retriever, actor="eval", as_of=case.as_of, today=today,
        model=model,
    )  # fmt: skip
    session.commit()
    return Observation(
        system="agent",
        status=outcome.status,
        answer=outcome.answer,
        open_issues=[],  # the agent returns only what passed; what failed in a draft is in `caught`
        caught=[
            str(code)
            for stage in outcome.stages
            if stage.name == "sufficiency"
            for round_ in stage.detail.get("rounds", [])
            for code in round_.get("issues", [])
        ],
        tools=[step.tool for step in outcome.steps if step.tool != "prefetch_provision"],
        argument_errors=sum(1 for s in outcome.steps if s.error and s.error.startswith("ModelRetry")),
        repeated_calls=sum(1 for s in outcome.steps if s.summary.get("repeated")),
        usage=outcome.usage,
        duration_ms=outcome.duration_ms,
        error=outcome.error,
        extra={
            "run_id": str(outcome.run_id),
            "intent": outcome.plan.intent.value if outcome.plan else None,
            "plan_source": outcome.plan.source if outcome.plan else None,
            "stop_reason": outcome.stop_reason,
            "evidence": outcome.evidence.status.value,
            "rounds": sum(len(s.detail.get("rounds", [])) for s in outcome.stages if s.name == "sufficiency"),
        },
    )


def _baseline_case(
    session: Session, case: ResearchCase, *, settings: Settings, retriever: Retriever, today: dt.date | None,
    model: Model | str | None,
) -> Observation:  # fmt: skip
    outcome = run_baseline(
        session, case.question, settings=settings, retriever=retriever, as_of=case.as_of, today=today, model=model
    )
    return Observation(
        system="baseline", status=outcome.status, answer=outcome.answer, open_issues=list(outcome.issues),
        caught=[], tools=[], argument_errors=0, repeated_calls=0, usage=outcome.usage,
        duration_ms=outcome.duration_ms, error=outcome.error, extra={"retrieved": outcome.retrieved},
    )  # fmt: skip


SYSTEMS: dict[str, Callable[..., Observation]] = {"agent": _agent_case, "baseline": _baseline_case}


def run_benchmark(
    session: Session,
    cases: Sequence[ResearchCase],
    *,
    settings: Settings,
    retriever: Retriever,
    systems: Sequence[str] = ("agent", "baseline"),
    today: dt.date | None = None,
    model: Model | str | None = None,
    on_case: Callable[[str, ResearchCase, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run every case through every system. Returns per-case rows and per-system, per-category summaries."""
    day = today or dt.date.today()
    results: dict[str, list[dict[str, Any]]] = {name: [] for name in systems}
    for case in cases:
        for name in systems:
            seen = SYSTEMS[name](session, case, settings=settings, retriever=retriever, today=today, model=model)
            row = {
                "id": case.id,
                "category": case.category,
                "status": seen.status,
                "metrics": score(case, seen, day),
                "cited": [basis.provision_id for basis in seen.answer.legal_basis],
                "conclusion": seen.answer.conclusion,
                "tools": seen.tools,
                "open_issues": [issue.code.value for issue in seen.open_issues],
                "caught_issues": seen.caught,
                "error": seen.error,
                **seen.extra,
            }
            results[name].append(row)
            if on_case is not None:
                on_case(name, case, row)
    summary = {name: aggregate(rows) for name, rows in results.items()}
    by_category: dict[str, dict[str, Any]] = {}
    for name, rows in results.items():
        for category in dict.fromkeys(row["category"] for row in rows):
            subset = [row for row in rows if row["category"] == category]
            by_category.setdefault(category, {})[name] = {
                "cases": len(subset),
                "answer_correct": _mean([row["metrics"]["answer_correct"] for row in subset]),
                "failed_runs": sum(bool(row["metrics"]["failed_run"]) for row in subset),
                "tool_calls": _mean([row["metrics"]["tool_calls"] for row in subset]),
            }
    return {
        "meta": {
            "model": settings.llm_model if model is None else str(getattr(model, "model_name", model)),
            "agent_prompt": PROMPT_VERSION,
            "baseline": BASELINE_VERSION,
            "planner": settings.agent_planner,
            "max_tool_calls": settings.agent_max_tool_calls,
            "cases": len(cases),
            "today": day.isoformat(),
        },
        "summary": summary,
        "by_category": by_category,
        "results": results,
    }


_REPORT_ROWS = [
    ("Answer correctness (proxy)", "answer_correct", "pct"),
    ("Citation accuracy", "citation_accuracy", "pct"),
    ("Provision accuracy", "provision_accuracy", "pct"),
    ("Version accuracy", "version_accuracy", "pct"),
    ("Temporal accuracy", "temporal_accuracy", "pct"),
    ("Evidence sufficiency", "evidence_sufficiency", "pct"),
    ("Unsupported claims returned (mean per case)", "unsupported_claims", "num"),
    ("Problems caught before returning (mean per case)", "unsupported_caught", "num"),
    ("Abstained on unanswerable cases", "abstained_correctly", "pct"),
    ("Abstained on answerable cases (lower is better)", "abstained_wrongly", "pct"),
    ("Tool selection", "tool_selection", "pct"),
    ("Tool arguments accepted", "tool_argument_ok", "pct"),
    ("Tool calls (mean per case)", "tool_calls", "num"),
    ("Repeated calls refused (mean per case)", "repeated_calls", "num"),
    ("Failed runs (error, timeout, limit)", "failed_run", "pct"),
    ("Latency, mean (s)", "latency_ms", "sec"),
    ("Input tokens (mean per case)", "input_tokens", "int"),
    ("Output tokens (mean per case)", "output_tokens", "int"),
    ("Cost per case (USD)", "cost_usd", "usd"),
]


def _cell(value: Any, kind: str, count: int | None) -> str:
    if value is None:
        return "n/a"
    if kind == "pct":
        text = f"{value * 100:.0f}%"
    elif kind == "sec":
        text = f"{value / 1000:.1f}"
    elif kind == "int":
        text = f"{value:,.0f}"
    elif kind == "usd":
        text = f"{value:.4f}"
    else:
        text = f"{value:.2f}"
    return f"{text} (n={count})" if count is not None and kind == "pct" else text


def markdown_table(report: dict[str, Any]) -> str:
    """The summary as a Markdown table, one column per system."""
    systems = list(report["summary"])
    lines = ["| Metric | " + " | ".join(systems) + " |", "| --- | " + " | ".join("---:" for _ in systems) + " |"]
    for label, key, kind in _REPORT_ROWS:
        cells = [
            _cell(report["summary"][name].get(key), kind, report["summary"][name].get(f"{key}__n")) for name in systems
        ]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)
