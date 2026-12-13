"""Feedback loop endpoints (M7).

Anyone may send feedback and read the proposals it generated. A review decision needs the admin token, and it only
records the decision (status, reviewer, note, an audit row): it never changes the legal store.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from vietlaw.api.deps import AdminActor, DbSession
from vietlaw.db import models as m
from vietlaw.db.enums import FeedbackKind, ProposalKind, ProposalStatus
from vietlaw.feedback import service

router = APIRouter(prefix="/feedback", tags=["feedback"])

ANONYMOUS = "anonymous"


class FeedbackIn(BaseModel):
    kind: FeedbackKind
    run_id: uuid.UUID | None = None
    question: str | None = Field(default=None, max_length=service.MAX_TEXT_CHARS)
    as_of: dt.date | None = None
    provision_id: str | None = Field(default=None, max_length=255)
    version_id: str | None = Field(default=None, max_length=255)
    document_number: str | None = Field(default=None, max_length=255)
    expected: str | None = Field(default=None, max_length=service.MAX_TEXT_CHARS)
    comment: str | None = Field(default=None, max_length=service.MAX_TEXT_CHARS)
    details: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = Field(default=None, max_length=255, description="free-form name; not authenticated")


class ProposalOut(BaseModel):
    id: uuid.UUID
    feedback_id: uuid.UUID
    kind: ProposalKind
    status: ProposalStatus
    title: str
    payload: dict[str, Any]
    created_at: dt.datetime
    reviewed_by: str | None
    reviewed_at: dt.datetime | None
    review_note: str | None


class FeedbackOut(BaseModel):
    id: uuid.UUID
    kind: FeedbackKind
    run_id: uuid.UUID | None
    proposals: list[ProposalOut]


class ReviewIn(BaseModel):
    decision: ProposalStatus = Field(description="approved or rejected")
    note: str | None = Field(default=None, max_length=service.MAX_TEXT_CHARS)


class SummaryOut(BaseModel):
    feedback_by_kind: dict[str, int]
    proposals_by_kind: dict[str, int]
    proposals_by_status: dict[str, int]


def _proposal(p: m.ImprovementProposal) -> ProposalOut:
    return ProposalOut(
        id=p.id,
        feedback_id=p.feedback_id,
        kind=p.kind,
        status=p.status,
        title=p.title,
        payload=p.payload,
        created_at=p.created_at,
        reviewed_by=p.reviewed_by,
        reviewed_at=p.reviewed_at,
        review_note=p.review_note,
    )


@router.post("", response_model=FeedbackOut, status_code=status.HTTP_201_CREATED)
def post_feedback(body: FeedbackIn, session: DbSession) -> FeedbackOut:
    """Record feedback on an answer and return the proposals generated from it. Nothing else is changed."""
    try:
        feedback, proposals = service.record_feedback(
            session,
            kind=body.kind,
            actor=body.actor or ANONYMOUS,
            run_id=body.run_id,
            question=body.question,
            as_of=body.as_of,
            provision_id=body.provision_id,
            version_id=body.version_id,
            document_number=body.document_number,
            expected=body.expected,
            comment=body.comment,
            details=body.details,
        )
    except service.FeedbackError as exc:
        session.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    session.commit()
    return FeedbackOut(
        id=feedback.id, kind=feedback.kind, run_id=feedback.run_id, proposals=[_proposal(p) for p in proposals]
    )


@router.get("/proposals", response_model=list[ProposalOut])
def get_proposals(
    session: DbSession,
    proposal_status: Annotated[ProposalStatus | None, Query(alias="status")] = None,
    kind: ProposalKind | None = None,
    feedback_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ProposalOut]:
    """Improvement proposals, newest first, filtered by status, kind or originating feedback."""
    rows = service.list_proposals(session, status=proposal_status, kind=kind, feedback_id=feedback_id, limit=limit)
    return [_proposal(p) for p in rows]


@router.get("/summary", response_model=SummaryOut)
def get_summary(session: DbSession) -> SummaryOut:
    """Counts by feedback kind, proposal kind and proposal status."""
    return SummaryOut(**service.summary(session))


@router.post("/proposals/{proposal_id}/review", response_model=ProposalOut)
def post_review(proposal_id: uuid.UUID, body: ReviewIn, session: DbSession, actor: AdminActor) -> ProposalOut:
    """Approve or reject a proposal (admin). Records the decision and an audit row; applies nothing."""
    if session.get(m.ImprovementProposal, proposal_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no proposal {proposal_id}")
    try:
        proposal = service.review_proposal(session, proposal_id, body.decision, actor, body.note)
    except service.FeedbackError as exc:
        session.rollback()
        code = status.HTTP_409_CONFLICT if "already" in str(exc) else status.HTTP_422_UNPROCESSABLE_CONTENT
        raise HTTPException(code, str(exc)) from exc
    session.commit()
    return _proposal(proposal)
