"""The Legal Research Agent over HTTP: ask, get a structured answer with its evidence and its trace.

`POST /research` is the M5 endpoint. `POST /chat` (the earlier endpoint) runs the same agent and returns the
bare answer; it stays for the web UI. Runs are stored either way and can be read back with `GET /runs/{id}`.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from pydantic_ai.models import Model

from vietlaw.agent.evidence import EvidenceAssessment
from vietlaw.agent.official import congbao_official_search
from vietlaw.agent.plan import ResearchPlan
from vietlaw.agent.report import ResearchReport
from vietlaw.agent.research import ResearchOutcome, run_research
from vietlaw.agent.schemas import LegalAnswer
from vietlaw.agent.tools import SPECS, tool_catalogue
from vietlaw.api.deps import DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.retrieval.search import Retriever
from vietlaw.sources.congbao import CongBaoClient

router = APIRouter(prefix="/research", tags=["research"])

DISCLAIMER = (
    "Thông tin tham khảo, không phải tư vấn pháp lý. Hãy kiểm tra văn bản gốc và tham khảo luật sư cho các quyết "
    "định quan trọng."
)


class ResearchBody(BaseModel):
    question: str = Field(min_length=3, max_length=4000)
    as_of: dt.date | None = Field(default=None, description="Answer under the law applicable on this date")
    include_trace: bool = Field(default=True, description="Return the workflow stages and tool calls")
    use_official_listing: bool = Field(
        default=False, description="Allow the agent to read the official gazette's latest listing (leads only)"
    )


class StageOut(BaseModel):
    name: str
    status: str
    duration_ms: float
    detail: dict[str, Any]


class ToolCallOut(BaseModel):
    seq: int
    tool: str
    args: dict[str, Any]
    summary: dict[str, Any]
    duration_ms: float
    error: str | None


class TraceOut(BaseModel):
    stages: list[StageOut]
    tool_calls: list[ToolCallOut]
    stop_reason: str | None


class Abstention(BaseModel):
    reason: str
    missing: list[str]


class ResearchOut(BaseModel):
    run_id: uuid.UUID
    # answered | partial | abstained | abstained_unverified | needs_clarification | refused | timeout |
    # limit_exceeded | error
    status: str
    report: ResearchReport | None
    answer: LegalAnswer
    plan: ResearchPlan | None
    evidence: EvidenceAssessment
    abstention: Abstention | None = Field(description="Set when the run did not produce an answer")
    verification_issues: list[dict[str, Any]]
    trace: TraceOut | None
    usage: dict[str, Any]
    duration_ms: float
    error: str | None
    disclaimer: str = DISCLAIMER


class ToolInfo(BaseModel):
    name: str
    group: str
    permission: str
    summary: str


def to_response(outcome: ResearchOutcome, *, include_trace: bool = True) -> ResearchOut:
    answer = outcome.answer
    abstained = outcome.status not in {"answered", "partial"}
    trace = None
    if include_trace:
        trace = TraceOut(
            stages=[StageOut(**stage.as_dict()) for stage in outcome.stages],
            tool_calls=[
                ToolCallOut(seq=s.seq, tool=s.tool, args=_plain(s.args), summary=_plain(s.summary),
                            duration_ms=s.duration_ms, error=s.error)
                for s in outcome.steps
            ],
            stop_reason=outcome.stop_reason,
        )  # fmt: skip
    return ResearchOut(
        run_id=outcome.run_id,
        status=outcome.status,
        report=outcome.report,
        answer=answer,
        plan=outcome.plan,
        evidence=outcome.evidence,
        abstention=Abstention(reason=answer.conclusion, missing=answer.missing_evidence) if abstained else None,
        verification_issues=[issue.as_dict() for issue in outcome.issues],
        trace=trace,
        usage=outcome.usage,
        duration_ms=outcome.duration_ms,
        # Provider messages can carry internals (endpoints, request ids); the full text stays in the stored run.
        error=outcome.error.split(":", 1)[0][:120] if outcome.error else None,
    )


def _plain(value: dict[str, Any]) -> dict[str, Any]:
    return {key: (item if isinstance(item, str | int | float | bool | list | dict) or item is None else str(item))
            for key, item in value.items()}  # fmt: skip


def get_research_retriever(session: DbSession, settings: Annotated[Settings, Depends(get_app_settings)]) -> Retriever:
    return Retriever(
        session, qdrant=get_qdrant(settings), embedder=get_embedder(settings), rrf_k=settings.rrf_k,
        candidates=settings.retrieval_candidates,
    )  # fmt: skip


def get_research_model() -> Model | None:
    """The model to run with; None means the configured one. Tests override this with a scripted model."""
    return None


@router.post("", response_model=ResearchOut)
def research(
    body: ResearchBody,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_app_settings)],
    retriever: Annotated[Retriever, Depends(get_research_retriever)],
    model: Annotated[Model | None, Depends(get_research_model)],
) -> ResearchOut:
    """Research a legal question. Always returns 200 with a status: an abstention or an error is a result, not
    an HTTP failure, so a client can show what was missing."""
    if body.use_official_listing:
        with CongBaoClient() as gazette:
            outcome = run_research(
                session, body.question, settings=settings, retriever=retriever, actor="api", as_of=body.as_of,
                model=model, official_search=congbao_official_search(session, gazette),
            )  # fmt: skip
    else:
        outcome = run_research(
            session, body.question, settings=settings, retriever=retriever, actor="api", as_of=body.as_of, model=model
        )
    session.commit()
    return to_response(outcome, include_trace=body.include_trace)


@router.get("/tools", response_model=list[ToolInfo])
def tools() -> list[ToolInfo]:
    """The agent's tools: what each is for and what it is allowed to read."""
    listed: list[ToolInfo] = []
    for line in tool_catalogue():
        name, _, summary = line.partition(": ")
        spec = SPECS[name]
        listed.append(ToolInfo(name=name, group=spec.group, permission=spec.permission, summary=summary))
    return listed
