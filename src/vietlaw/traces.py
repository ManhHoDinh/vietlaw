"""A readable export of one research-agent run: what was asked, what the agent decided, what it did, how it ended.

Everything here is read from what ``run_research`` already stores: the ``agent_runs`` row (question, outcome,
verification issues, usage, and the ``research`` object inside ``answer`` with the plan and the workflow stages)
and its ``agent_steps`` rows (one per tool call). Nothing is recomputed and nothing is read from settings or the
environment, so a trace can only contain what the run itself recorded.

Limits of the stored data, which the export states rather than hides:

- Retrieval candidates are stored as provision ids in rank order. Scores, per-method ranks and the candidate
  text are not stored.
- Tool outputs are stored as a summary: each field of the result cut to 300 characters.
- Tool calls whose arguments were rejected by the tool's schema never reach the tool and are not stored.
- The model's messages (prompts, drafts that failed a check) are not stored; only the final answer is.
- Runs from before prompt version research-v5 have no ``research`` object: their classification, plan and stage
  sections say ``"recorded": false``.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.redaction import redact

SECTIONS: tuple[str, ...] = (
    "request",
    "classification",
    "plan",
    "tool_calls",
    "retrieval",
    "ontology_lookups",
    "citation_verification",
    "answer_generation",
    "validation",
    "retries",
    "outcome",
)

# Tool name → kind, from the tools registered in vietlaw.agent.tools (and the prefetch step of run_research).
# search_latest_documents is "update" unless it was asked to read the official gazette listing, then "web".
TOOL_KINDS: dict[str, str] = {
    "hybrid_search_legal": "retrieval",
    "search_legal_terms": "retrieval",
    "prefetch_provision": "ontology_lookup",
    "get_provision": "ontology_lookup",
    "get_legal_work": "ontology_lookup",
    "resolve_citation": "ontology_lookup",
    "get_version_as_of_date": "ontology_lookup",
    "get_legal_status": "ontology_lookup",
    "get_document_versions": "ontology_lookup",
    "get_amendment_history": "ontology_lookup",
    "get_replacement_chain": "ontology_lookup",
    "compare_provisions": "comparison",
    "search_latest_documents": "update",
    "get_update_impact": "update",
    "verify_claim_against_provision": "other",
}

COVERAGE_ITEMS: tuple[str, ...] = (
    "user_request",
    "query_classification",
    "research_plan",
    "tool_calls",
    "tool_arguments",
    "tool_outputs",
    "retrieval_candidates",
    "ranking",
    "ontology_lookups",
    "citation_verification",
    "answer_generation",
    "validation",
    "retries",
    "final_outcome",
)

_TITLES: dict[str, str] = {
    "request": "1. Request",
    "classification": "2. Query classification",
    "plan": "3. Research plan",
    "tool_calls": "4. Tool calls",
    "retrieval": "5. Retrieval candidates and ranking",
    "ontology_lookups": "6. Ontology lookups",
    "citation_verification": "7. Citation verification",
    "answer_generation": "8. Answer generation",
    "validation": "9. Validation",
    "retries": "10. Retries and stopping",
    "outcome": "11. Outcome",
}
_MAX_TEXT = 300
_TRUNCATED = " …[truncated]"
_FILTER_ARGS = ("as_of", "include_history", "top_k", "work")


def _dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return cast(list[Any], value) if isinstance(value, list) else []


def tool_kind(tool: str, args: dict[str, Any] | None = None) -> str:
    """The kind label of one tool call: retrieval, ontology_lookup, comparison, web, update or other."""
    if tool == "search_latest_documents" and (args or {}).get("include_official_listing"):
        return "web"
    return TOOL_KINDS.get(tool, "other")


def _stages(research: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(_dict(s).get("name")): _dict(s) for s in _list(research.get("stages"))}


def _stage_meta(stage: dict[str, Any]) -> dict[str, Any]:
    return {"status": stage.get("status"), "duration_ms": stage.get("duration_ms")}


def _retrieval_entry(step: dict[str, Any]) -> dict[str, Any]:
    args, summary = _dict(step["args"]), _dict(step["summary"])
    ranked: list[dict[str, Any]] | None = None
    unparsed: str | None = None
    if step["tool"] == "search_legal_terms":
        terms = summary.get("terms")
        if isinstance(terms, list):
            ranked = [
                {"rank": i, "provision_id": _dict(t).get("defining_provision_id"), "label": _dict(t).get("label")}
                for i, t in enumerate(cast(list[Any], terms), start=1)
            ]
        elif isinstance(terms, str):  # the stored summary cut the list to 300 characters
            unparsed = terms
    elif isinstance(summary.get("hits"), list):
        ranked = [{"rank": i, "provision_id": hit} for i, hit in enumerate(_list(summary["hits"]), start=1)]
    return {
        "seq": step["seq"],
        "tool": step["tool"],
        "query": args.get("query", args.get("term")),
        "filters": {name: args[name] for name in _FILTER_ARGS if name in args},
        "searched_as_of": summary.get("as_of"),
        "candidates": ranked,
        "candidates_unparsed": unparsed,
        "new_evidence": summary.get("new_evidence"),
        "instruction_like_text": _list(summary.get("instruction_like_text")),
        "scores_recorded": False,  # the step summary keeps ids in rank order only
        "error": step["error"],
    }


def build_trace(session: Session, run_id: uuid.UUID, *, redact_content: bool = True) -> dict[str, Any]:
    """The stored trace of one agent run as one JSON-able document with the sections in ``SECTIONS``, in order.

    Raises ``LookupError`` when no run has this id. With ``redact_content`` the whole document goes through
    ``vietlaw.redaction.redact``. Runs stored before the ``research`` object existed still export: the sections
    that depend on it carry ``"recorded": false`` and empty values.
    """
    run = session.get(m.AgentRun, run_id)
    if run is None:
        raise LookupError(f"run {run_id} not found")
    rows = session.scalars(sa.select(m.AgentStep).where(m.AgentStep.run_id == run_id).order_by(m.AgentStep.seq)).all()

    answer = _dict(run.answer)
    research = _dict(answer.get("research"))
    recorded = bool(research)
    plan = _dict(research.get("plan"))
    stages = _stages(research)
    usage = _dict(run.usage)

    steps: list[dict[str, Any]] = [
        {
            "seq": row.seq,
            "tool": row.tool,
            "kind": tool_kind(row.tool, _dict(row.args)),
            "args": _dict(row.args),
            "summary": _dict(row.summary),
            "duration_ms": row.duration_ms,
            "error": row.error,
        }
        for row in rows
    ]

    analysis_stage = stages.get("analyze_question", {})
    analysis = _dict(analysis_stage.get("detail"))
    temporal = _dict(plan.get("temporal")) or _dict(analysis.get("temporal"))
    entities = _list(plan.get("entities")) or _list(analysis.get("entities"))
    classification: dict[str, Any] = {
        "recorded": bool(analysis_stage) or bool(plan),
        "intent": plan.get("intent"),
        "intent_hint": analysis.get("intent_hint"),
        "temporal": {"date": temporal.get("date"), "basis": temporal.get("basis"), "note": temporal.get("note")},
        "entities": [
            {
                "mention": _dict(e).get("mention"),
                "kind": _dict(e).get("kind"),
                "status": _dict(e).get("status"),
                "work_id": _dict(e).get("work_id"),
                "provision_id": _dict(e).get("provision_id"),
                "label": _dict(e).get("label"),
                "candidates": _list(_dict(e).get("candidates")),
            }
            for e in entities
        ],
        "cues": _list(analysis.get("cues")),
        "instruction_like": analysis.get("instruction_like"),
        **_stage_meta(analysis_stage),
    }

    plan_stage = stages.get("plan", {})
    plan_detail = _dict(plan_stage.get("detail"))
    plan_section: dict[str, Any] = {
        "recorded": bool(plan),
        "source": plan.get("source"),  # "model" (an LLM call wrote it) or "rules" (code did)
        "sub_questions": _list(plan.get("questions")),
        "evidence_needed": _list(plan.get("evidence_needed")),
        "tools_planned": _list(plan.get("tools")),
        "tools_offered": _list(plan_detail.get("tools_offered")),
        "completion": _list(plan.get("completion")),
        "clarification_needed": plan.get("clarification_needed"),
        "error": plan_detail.get("error"),
        **_stage_meta(plan_stage),
    }

    retrieval = [_retrieval_entry(step) for step in steps if step["kind"] == "retrieval"]
    lookups = [
        {
            "seq": step["seq"],
            "tool": step["tool"],
            "target": step["args"],
            "result": step["summary"],
            "duration_ms": step["duration_ms"],
            "error": step["error"],
        }
        for step in steps
        if step["kind"] == "ontology_lookup"
    ]

    verify_stage = stages.get("verify_citations", {})
    verify_detail = _dict(verify_stage.get("detail"))
    issues = _list(run.verification)
    citation_verification: dict[str, Any] = {
        "recorded": bool(verify_stage) or bool(issues),
        "citations_checked": verify_detail.get("citations"),
        "stage_issues": _list(verify_detail.get("issues")),
        "issues": issues,
        "claim_checks": [
            {"seq": s["seq"], "args": s["args"], "result": s["summary"], "error": s["error"]}
            for s in steps
            if s["tool"] == "verify_claim_against_provision"
        ],
        **_stage_meta(verify_stage),
    }

    research_stage = stages.get("research", {})
    sufficiency_stage = stages.get("sufficiency", {})
    sufficiency = _dict(sufficiency_stage.get("detail"))
    rounds = _list(sufficiency.get("rounds"))
    answer_generation: dict[str, Any] = {
        "recorded": bool(research_stage) or bool(usage),
        "detail": _dict(research_stage.get("detail")),
        "model_requests": usage.get("requests"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "plan_tokens": usage.get("plan_tokens"),
        "tool_calls": usage.get("tool_calls"),
        "rounds": len(rounds) if sufficiency_stage else None,
        **_stage_meta(research_stage),
    }

    claims_stage = stages.get("validate_claims", {})
    claims_detail = _dict(claims_stage.get("detail"))
    validation: dict[str, Any] = {
        "recorded": bool(sufficiency_stage) or bool(claims_stage),
        "sufficiency_rounds": rounds,
        "max_rounds": sufficiency.get("max_rounds"),
        "claims": _dict(claims_detail.get("claims")),
        "criteria": research.get("criteria"),
        "removed_points": _list(research.get("removed_points")),
        **_stage_meta(claims_stage),
    }

    seen: set[str] = set()
    repeats: list[dict[str, Any]] = []
    for s in steps:  # a call is a repeat when the tool said so, or the same tool and arguments ran earlier
        key = f"{s['tool']} {sorted(s['args'].items(), key=str)}"
        if s["summary"].get("repeated") or key in seen:
            repeats.append({"seq": s["seq"], "tool": s["tool"], "args": s["args"]})
        seen.add(key)
    retries: dict[str, Any] = {
        "recorded": recorded,
        "argument_errors": [
            {"seq": s["seq"], "tool": s["tool"], "args": s["args"], "error": s["error"]}
            for s in steps
            if str(s["error"] or "").startswith("ModelRetry")
        ],
        "failed_calls": [
            {"seq": s["seq"], "tool": s["tool"], "args": s["args"], "error": s["error"]}
            for s in steps
            if s["error"] and not str(s["error"]).startswith("ModelRetry")
        ],
        "repeated_calls": repeats,
        "extra_sufficiency_rounds": rounds[1:],
        "stop_reason": research.get("stop_reason"),
    }

    evidence = _dict(answer.get("evidence"))
    outcome: dict[str, Any] = {
        "status": run.status,
        "evidence_grade": evidence.get("status"),
        "evidence_reason": evidence.get("reason"),
        "conclusion": answer.get("conclusion"),
        "cited_provision_ids": [_dict(b).get("provision_id") for b in _list(answer.get("legal_basis"))],
        "missing_evidence": _list(answer.get("missing_evidence")),
        "duration_ms": run.duration_ms,
        "cost_usd": usage.get("cost_usd"),
        "error": run.error,
    }

    trace: dict[str, Any] = {
        "request": {
            "run_id": str(run.id),
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "actor": run.actor,
            "question": run.question,
            "as_of": run.as_of.isoformat() if run.as_of else None,
            "model": run.model,
            "prompt_version": run.prompt_version,
            "index_version_id": run.index_version_id,
        },
        "classification": classification,
        "plan": plan_section,
        "tool_calls": steps,
        "retrieval": retrieval,
        "ontology_lookups": lookups,
        "citation_verification": citation_verification,
        "answer_generation": answer_generation,
        "validation": validation,
        "retries": retries,
        "outcome": outcome,
    }
    return cast(dict[str, Any], redact(trace)) if redact_content else trace


def stage_coverage(trace: dict[str, Any]) -> dict[str, bool]:
    """For each of the 14 things a trace must capture, whether this trace holds recorded data for it.

    Most items are true only when the run produced that data (a run stopped for clarification has no tool
    calls, so ``tool_calls``, ``tool_arguments``, ``tool_outputs``, ``retrieval_candidates`` and ``ranking`` are
    false for it). Two items are about a mechanism rather than an event: ``retries`` and ``ontology_lookups``
    count as covered when the run has the ``research`` object and its steps were read from the steps table,
    even if this run happened to make no retry and no lookup; an empty list then means "none happened", not
    "not recorded". ``ranking`` means the candidates' order: scores are not stored.
    """
    steps = _list(trace.get("tool_calls"))
    retrieval = [_dict(r) for r in _list(trace.get("retrieval"))]
    retries = _dict(trace.get("retries"))
    mechanism = bool(retries.get("recorded"))
    ranked = any(isinstance(r.get("candidates"), list) for r in retrieval)
    retried = any(retries.get(k) for k in ("argument_errors", "failed_calls", "repeated_calls"))
    return {
        "user_request": bool(_dict(trace.get("request")).get("question")),
        "query_classification": bool(_dict(trace.get("classification")).get("recorded")),
        "research_plan": bool(_dict(trace.get("plan")).get("recorded")),
        "tool_calls": bool(steps),
        "tool_arguments": any(_dict(s).get("args") for s in steps),
        "tool_outputs": any(_dict(s).get("summary") for s in steps),
        "retrieval_candidates": ranked,
        "ranking": ranked,
        "ontology_lookups": mechanism or bool(_list(trace.get("ontology_lookups"))),
        "citation_verification": bool(_dict(trace.get("citation_verification")).get("recorded")),
        "answer_generation": bool(_dict(trace.get("answer_generation")).get("recorded")),
        "validation": bool(_dict(trace.get("validation")).get("recorded")),
        "retries": mechanism or retried,
        "final_outcome": bool(_dict(trace.get("outcome")).get("status")),
    }


# --- Markdown -------------------------------------------------------------------------------------------------


def _short(value: object, limit: int = _MAX_TEXT) -> str:
    if value is None:
        return "–"
    if isinstance(value, str):
        text = value
    elif isinstance(value, dict | list):
        text = _compact(cast(object, value))
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + _TRUNCATED


def _compact(value: object) -> str:
    if isinstance(value, dict):
        return ", ".join(f"{k}={_compact(v)}" for k, v in cast(dict[object, object], value).items())
    if isinstance(value, list):
        return "[" + ", ".join(_compact(v) for v in cast(list[object], value)) + "]"
    return str(value)


def _cell(value: object, limit: int = _MAX_TEXT) -> str:
    return _short(value, limit).replace("|", "\\|")


def _table(header: list[str], rows: list[list[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    lines += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]
    return lines


def _bullets(pairs: list[tuple[str, object]]) -> list[str]:
    return [f"- **{label}:** {_short(value)}" for label, value in pairs]


def _not_recorded(section: dict[str, Any]) -> list[str]:
    return [] if section.get("recorded") else ["_Not recorded for this run._", ""]


def render_markdown(trace: dict[str, Any]) -> str:
    """The trace as a Markdown document: one ``##`` section per entry of ``SECTIONS``, in order.

    Deterministic: the same trace always renders to the same text. Text longer than 300 characters is cut and
    marked ``…[truncated]``; the JSON export has it in full.
    """
    request = _dict(trace.get("request"))
    lines: list[str] = [f"# Agent run trace {request.get('run_id', '')}".rstrip(), ""]

    lines += [f"## {_TITLES['request']}", ""]
    lines += _bullets(
        [
            ("Run", request.get("run_id")),
            ("Created", request.get("created_at")),
            ("Actor", request.get("actor")),
            ("Question", request.get("question")),
            ("As of", request.get("as_of")),
            ("Model", request.get("model")),
            ("Prompt version", request.get("prompt_version")),
            ("Index version", request.get("index_version_id")),
        ]
    )

    section = _dict(trace.get("classification"))
    temporal = _dict(section.get("temporal"))
    lines += ["", f"## {_TITLES['classification']}", "", *_not_recorded(section)]
    lines += _bullets(
        [
            ("Intent", section.get("intent")),
            ("Intent read by code", section.get("intent_hint")),
            ("Date the answer is about", temporal.get("date")),
            ("Date basis", temporal.get("basis")),
            ("Date note", temporal.get("note") or None),
            ("Cues", section.get("cues") or None),
            ("Question reads like instructions", section.get("instruction_like")),
        ]
    )
    entities = [_dict(e) for e in _list(section.get("entities"))]
    if entities:
        lines.append("")
        lines += _table(
            ["Mention", "Kind", "Resolution", "Resolved to"],
            [
                [e.get("mention"), e.get("kind"), e.get("status"),
                 e.get("provision_id") or e.get("work_id") or e.get("candidates") or None]
                for e in entities
            ],
        )  # fmt: skip
    else:
        lines += ["- **Entities:** none"]

    section = _dict(trace.get("plan"))
    lines += ["", f"## {_TITLES['plan']}", "", *_not_recorded(section)]
    lines += _bullets(
        [
            ("Plan written by", section.get("source")),
            ("Tools planned", section.get("tools_planned") or None),
            ("Tools offered", section.get("tools_offered") or None),
            ("Clarification needed", section.get("clarification_needed")),
            ("Planner error", section.get("error")),
        ]
    )
    for label, key in (("Sub-questions", "sub_questions"), ("Evidence needed", "evidence_needed"),
                       ("Done when", "completion")):  # fmt: skip
        items = _list(section.get(key))
        if items:
            lines += [f"- **{label}:**"] + [f"  - {_short(item)}" for item in items]

    steps = [_dict(s) for s in _list(trace.get("tool_calls"))]
    lines += ["", f"## {_TITLES['tool_calls']}", ""]
    if steps:
        lines += _table(
            ["#", "Tool", "Kind", "Arguments", "Output summary", "ms", "Error"],
            [
                [s.get("seq"), s.get("tool"), s.get("kind"), s.get("args"), s.get("summary") or None,
                 s.get("duration_ms"), s.get("error")]
                for s in steps
            ],
        )  # fmt: skip
    else:
        lines += ["_No tool calls._"]

    lines += ["", f"## {_TITLES['retrieval']}", ""]
    searches = [_dict(r) for r in _list(trace.get("retrieval"))]
    if not searches:
        lines += ["_No retrieval calls._"]
    for entry in searches:
        lines += [
            f"**Step {entry.get('seq')} · {entry.get('tool')}** — query: {_short(entry.get('query'))}",
            "",
            f"- **Filters:** {_short(entry.get('filters') or None)}",
            f"- **Searched as of:** {_short(entry.get('searched_as_of'))}",
            f"- **New evidence added:** {_short(entry.get('new_evidence'))}",
        ]
        if entry.get("error"):
            lines += [f"- **Error:** {_short(entry.get('error'))}"]
        candidates = entry.get("candidates")
        if isinstance(candidates, list):
            ranked = [_dict(c) for c in cast(list[Any], candidates)]
            if ranked:
                lines.append("")
                lines += _table(
                    ["Rank", "Provision", "Label"],
                    [[c.get("rank"), c.get("provision_id"), c.get("label")] for c in ranked],
                )
            else:
                lines += ["- **Candidates:** none returned"]
        else:
            lines += [f"- **Candidates:** not recorded as a list ({_short(entry.get('candidates_unparsed'))})"]
        lines += ["", "Scores are not stored; the order above is the order the tool returned.", ""]
    if lines[-1] == "":
        lines.pop()

    lines += ["", f"## {_TITLES['ontology_lookups']}", ""]
    lookups = [_dict(entry) for entry in _list(trace.get("ontology_lookups"))]
    if lookups:
        lines += _table(
            ["#", "Tool", "Target", "Result", "Error"],
            [[e.get("seq"), e.get("tool"), e.get("target"), e.get("result") or None, e.get("error")] for e in lookups],
        )
    else:
        lines += ["_No ontology lookups._"]

    section = _dict(trace.get("citation_verification"))
    lines += ["", f"## {_TITLES['citation_verification']}", "", *_not_recorded(section)]
    lines += _bullets(
        [("Citations checked", section.get("citations_checked")), ("Stage status", section.get("status"))]
    )
    issues = [_dict(i) for i in (_list(section.get("issues")) or _list(section.get("stage_issues")))]
    if issues:
        lines.append("")
        lines += _table(
            ["Code", "Message", "Basis #", "Point #"],
            [[i.get("code"), i.get("message"), i.get("basis_index"), i.get("point_index")] for i in issues],
        )
    else:
        lines += ["- **Issues:** none"]
    for check in (_dict(c) for c in _list(section.get("claim_checks"))):
        lines += [f"- **Claim check (step {check.get('seq')}):** {_short(check.get('result') or check.get('error'))}"]

    section = _dict(trace.get("answer_generation"))
    lines += ["", f"## {_TITLES['answer_generation']}", "", *_not_recorded(section)]
    lines += _bullets(
        [
            ("Model requests", section.get("model_requests")),
            ("Input tokens", section.get("input_tokens")),
            ("Output tokens", section.get("output_tokens")),
            ("Of which planning tokens", section.get("plan_tokens")),
            ("Tool calls", section.get("tool_calls")),
            ("Answer rounds", section.get("rounds")),
            ("Research stage", section.get("detail") or None),
            ("Stage status", section.get("status")),
            ("Stage ms", section.get("duration_ms")),
        ]
    )

    section = _dict(trace.get("validation"))
    lines += ["", f"## {_TITLES['validation']}", "", *_not_recorded(section)]
    rounds = [_dict(r) for r in _list(section.get("sufficiency_rounds"))]
    if rounds:
        lines += _table(
            ["Round", "Draft status", "Tool calls so far", "Sufficient", "Issue codes"],
            [
                [r.get("round"), r.get("answer_status"), r.get("tool_calls_so_far"), r.get("sufficient"),
                 ", ".join(str(code) for code in _list(r.get("issues"))) or None]
                for r in rounds
            ],
        )  # fmt: skip
        lines.append("")
    lines += _bullets(
        [
            ("Sufficiency rounds", len(rounds)),
            ("Repair rounds allowed", section.get("max_rounds")),
            ("Claims by status", section.get("claims") or None),
            ("Criteria", section.get("criteria")),
            ("Removed points", section.get("removed_points") or None),
        ]
    )

    section = _dict(trace.get("retries"))
    lines += ["", f"## {_TITLES['retries']}", "", *_not_recorded(section)]
    lines += _bullets(
        [
            ("Stop reason", section.get("stop_reason")),
            ("Argument errors (ModelRetry)", section.get("argument_errors") or None),
            ("Failed calls", section.get("failed_calls") or None),
            ("Repeated calls", section.get("repeated_calls") or None),
            ("Sufficiency rounds after the first", len(_list(section.get("extra_sufficiency_rounds")))),
        ]
    )

    section = _dict(trace.get("outcome"))
    lines += ["", f"## {_TITLES['outcome']}", ""]
    lines += _bullets(
        [
            ("Status", section.get("status")),
            ("Evidence grade", section.get("evidence_grade")),
            ("Evidence reason", section.get("evidence_reason")),
            ("Conclusion", section.get("conclusion")),
            ("Cited provisions", section.get("cited_provision_ids") or None),
            ("Missing evidence", section.get("missing_evidence") or None),
            ("Duration ms", section.get("duration_ms")),
            ("Cost USD", section.get("cost_usd")),
            ("Error", section.get("error")),
        ]
    )
    return "\n".join(lines) + "\n"


def section_titles() -> list[str]:
    """The ``##`` headings ``render_markdown`` writes, in order."""
    return [f"## {_TITLES[name]}" for name in SECTIONS]


def recent_runs(session: Session, limit: int = 10) -> list[dict[str, Any]]:
    """The most recent runs, newest first: id, time, status and the (redacted, shortened) question."""
    runs = session.scalars(sa.select(m.AgentRun).order_by(m.AgentRun.created_at.desc()).limit(limit)).all()
    return [
        {
            "run_id": str(run.id),
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "status": run.status,
            "question": _short(redact(run.question), 100),
        }
        for run in runs
    ]
