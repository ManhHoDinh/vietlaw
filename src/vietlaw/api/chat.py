"""Research agent endpoints: ask a question, inspect a run's trace (FR-22, FR-24)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from vietlaw.agent.evidence import EvidenceAssessment
from vietlaw.agent.official import congbao_official_search
from vietlaw.agent.research import run_research
from vietlaw.agent.schemas import LegalAnswer
from vietlaw.api.deps import DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.retrieval.search import Retriever
from vietlaw.sources.congbao import CongBaoClient

router = APIRouter(tags=["agent"])


class ChatBody(BaseModel):
    question: str = Field(min_length=3, max_length=4000)
    as_of: dt.date | None = Field(default=None, description="Answer under the law applicable on this date")


class ChatOut(BaseModel):
    run_id: uuid.UUID
    status: str
    answer: LegalAnswer
    evidence: EvidenceAssessment
    verification_issues: list[dict[str, Any]]
    usage: dict[str, Any]
    duration_ms: float
    disclaimer: str = (
        "Thông tin tham khảo, không phải tư vấn pháp lý. Hãy kiểm tra văn bản gốc và tham khảo luật sư cho "
        "các quyết định quan trọng."
    )


class StepOut(BaseModel):
    seq: int
    tool: str
    args: dict[str, Any]
    summary: dict[str, Any]
    duration_ms: float
    error: str | None


class RunOut(BaseModel):
    id: uuid.UUID
    created_at: dt.datetime
    question: str
    as_of: dt.date | None
    status: str
    model: str
    prompt_version: str
    index_version_id: str | None
    answer: dict[str, Any] | None
    verification: list[Any]
    usage: dict[str, Any]
    duration_ms: float | None
    error: str | None
    steps: list[StepOut]


@router.post("/chat", response_model=ChatOut)
def chat(body: ChatBody, session: DbSession, settings: Annotated[Settings, Depends(get_app_settings)]) -> ChatOut:
    """Ask a legal question. Every citation in the answer has been checked against retrieved provision text."""
    retriever = Retriever(
        session, qdrant=get_qdrant(settings), embedder=get_embedder(settings), rrf_k=settings.rrf_k,
        candidates=settings.retrieval_candidates,
    )  # fmt: skip
    with CongBaoClient() as gazette:
        outcome = run_research(
            session, body.question, settings=settings, retriever=retriever, actor="api", as_of=body.as_of,
            official_search=congbao_official_search(session, gazette),
        )  # fmt: skip
    session.commit()
    return ChatOut(
        run_id=outcome.run_id,
        status=outcome.status,
        answer=outcome.answer,
        evidence=outcome.evidence,
        verification_issues=[issue.as_dict() for issue in outcome.issues],
        usage=outcome.usage,
        duration_ms=outcome.duration_ms,
    )


class RunSummary(BaseModel):
    id: uuid.UUID
    created_at: dt.datetime
    question: str
    as_of: dt.date | None
    status: str
    model: str
    duration_ms: float | None


@router.get("/runs", response_model=list[RunSummary])
def list_runs(session: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[RunSummary]:
    """Most recent agent runs first."""
    runs = session.scalars(sa.select(m.AgentRun).order_by(m.AgentRun.created_at.desc()).limit(limit)).all()
    return [
        RunSummary(
            id=r.id,
            created_at=r.created_at,
            question=r.question,
            as_of=r.as_of,
            status=r.status,
            model=r.model,
            duration_ms=r.duration_ms,
        )
        for r in runs
    ]


class RunStats(BaseModel):
    runs: int
    by_status: dict[str, int]
    by_evidence: dict[str, int]
    duration_ms_mean: float | None
    duration_ms_p50: float | None
    duration_ms_p95: float | None
    tool_calls_mean: float | None
    input_tokens_total: int
    output_tokens_total: int
    cost_usd_total: float | None = Field(description="Only runs with configured prices count; None if none do")


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 1)


@router.get("/runs/stats", response_model=RunStats)
def run_stats(session: DbSession, limit: Annotated[int, Query(ge=1, le=5000)] = 500) -> RunStats:
    """Aggregates over the most recent runs: outcomes, evidence grades, latency, tool calls, tokens and cost."""
    runs = session.scalars(sa.select(m.AgentRun).order_by(m.AgentRun.created_at.desc()).limit(limit)).all()
    by_status: dict[str, int] = {}
    by_evidence: dict[str, int] = {}
    durations: list[float] = []
    tool_calls: list[int] = []
    tokens_in = tokens_out = 0
    costs: list[float] = []
    for run in runs:
        by_status[run.status] = by_status.get(run.status, 0) + 1
        evidence: dict[str, Any] = (run.answer or {}).get("evidence") or {}
        grade = str(evidence.get("status", "not_recorded"))  # runs before D-012 have no grade
        by_evidence[grade] = by_evidence.get(grade, 0) + 1
        if run.duration_ms is not None:
            durations.append(run.duration_ms)
        usage = run.usage or {}
        if isinstance(usage.get("tool_calls"), int):
            tool_calls.append(usage["tool_calls"])
        tokens_in += int(usage.get("input_tokens") or 0)
        tokens_out += int(usage.get("output_tokens") or 0)
        if isinstance(usage.get("cost_usd"), int | float):
            costs.append(float(usage["cost_usd"]))
    return RunStats(
        runs=len(runs),
        by_status=by_status,
        by_evidence=by_evidence,
        duration_ms_mean=round(sum(durations) / len(durations), 1) if durations else None,
        duration_ms_p50=_percentile(durations, 0.5),
        duration_ms_p95=_percentile(durations, 0.95),
        tool_calls_mean=round(sum(tool_calls) / len(tool_calls), 2) if tool_calls else None,
        input_tokens_total=tokens_in,
        output_tokens_total=tokens_out,
        cost_usd_total=round(sum(costs), 4) if costs else None,
    )


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, session: DbSession) -> RunOut:
    """The full trace of one agent run: tool calls in order, verification result, usage, timing."""
    run = session.get(m.AgentRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")
    steps = session.scalars(sa.select(m.AgentStep).where(m.AgentStep.run_id == run_id).order_by(m.AgentStep.seq)).all()
    return RunOut(
        id=run.id, created_at=run.created_at, question=run.question, as_of=run.as_of, status=run.status,
        model=run.model, prompt_version=run.prompt_version, index_version_id=run.index_version_id, answer=run.answer,
        verification=run.verification, usage=run.usage, duration_ms=run.duration_ms, error=run.error,
        steps=[
            StepOut(seq=s.seq, tool=s.tool, args=s.args, summary=s.summary, duration_ms=s.duration_ms, error=s.error)
            for s in steps
        ],
    )  # fmt: skip
