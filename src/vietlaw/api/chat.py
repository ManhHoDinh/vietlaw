"""Research agent endpoints: ask a question, inspect a run's trace (FR-22, FR-24)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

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
