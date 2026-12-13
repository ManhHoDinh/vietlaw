"""Feedback loop (M7): store user feedback and turn each row into reviewable improvement proposals.

The rule of this module: feedback never changes the legal store. Recording feedback writes a ``feedback`` row and
its ``improvement_proposals``; reviewing a proposal records who decided what and writes an ``audit_log`` row.
Nothing here edits ontology tables, citations, versions, relationships, aliases, the index or an eval file, and
nothing is retrained. An approved proposal is a work order: ``payload.suggested_action`` names the existing human
workflow a maintainer uses to carry it out.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import FeedbackKind, ProposalKind, ProposalStatus
from vietlaw.redaction import redact_text

MAX_TEXT_CHARS = 4000
ASPECT_KEY = "aspect"


class FeedbackError(ValueError):
    """Invalid feedback or review request."""


# Feedback kind -> the proposals it generates, in order. ``ontology_issue`` is refined by ONTOLOGY_ASPECTS.
PROPOSALS_BY_FEEDBACK: dict[FeedbackKind, tuple[ProposalKind, ...]] = {
    FeedbackKind.CORRECT_ANSWER: (ProposalKind.BENCHMARK_ADDITION,),
    FeedbackKind.INCORRECT_ANSWER: (ProposalKind.BENCHMARK_ADDITION,),
    FeedbackKind.MISSING_CITATION: (ProposalKind.CITATION_CORRECTION, ProposalKind.BENCHMARK_ADDITION),
    FeedbackKind.WRONG_LEGAL_VERSION: (ProposalKind.VERSION_CORRECTION, ProposalKind.BENCHMARK_ADDITION),
    FeedbackKind.WRONG_PROVISION: (ProposalKind.CITATION_CORRECTION, ProposalKind.RETRIEVAL_TUNING),
    FeedbackKind.MISSING_DOCUMENT: (ProposalKind.RETRIEVAL_TUNING,),
    FeedbackKind.OUTDATED_SOURCE: (ProposalKind.VERSION_CORRECTION,),
    FeedbackKind.RETRIEVAL_FAILURE: (ProposalKind.RETRIEVAL_TUNING, ProposalKind.BENCHMARK_ADDITION),
    FeedbackKind.PARSING_ERROR: (ProposalKind.PARSER_FIX,),
    FeedbackKind.ONTOLOGY_ISSUE: (ProposalKind.RELATIONSHIP_CORRECTION,),
}

# details["aspect"] of an ontology_issue -> the proposal kind; anything else falls back to the default above.
ONTOLOGY_ASPECTS: dict[str, ProposalKind] = {
    "alias": ProposalKind.ALIAS_CORRECTION,
    "entity": ProposalKind.ENTITY_RESOLUTION_CORRECTION,
    "relationship": ProposalKind.RELATIONSHIP_CORRECTION,
}

MANUAL = "manual change by a maintainer"

# The existing human workflow for each proposal kind. Only commands that exist in ``vietlaw.cli`` are named.
SUGGESTED_ACTIONS: dict[ProposalKind, str] = {
    ProposalKind.ALIAS_CORRECTION: (
        f"{MANUAL}: there is no alias-editing command; correct the alias data by hand, then run `vietlaw validate`."
    ),
    ProposalKind.ENTITY_RESOLUTION_CORRECTION: (
        f'{MANUAL}: there is no entity-resolution editing command; reproduce with `vietlaw retrieve "<question>" '
        "--trace` to see how the mention was resolved, fix the data by hand, then run `vietlaw validate`."
    ),
    ProposalKind.CITATION_CORRECTION: (
        "review with `vietlaw review list`, then `vietlaw review correct <mention_id> --target <provision_id> "
        "--note ...` (or `vietlaw review approve|reject <resolution_id>`); every decision is audited there."
    ),
    ProposalKind.VERSION_CORRECTION: (
        "check which version applies with `vietlaw resolve <work> --as-of <date>`; if a newer official text exists, "
        "bring it in with `vietlaw update propose <file-or-gazette-url>` and approve it through `vietlaw update "
        f"approve`. Correcting an existing version's dates is a {MANUAL}."
    ),
    ProposalKind.RELATIONSHIP_CORRECTION: (
        f"{MANUAL}: there is no relationship-editing command; correct the edge by hand, then run `vietlaw validate`."
    ),
    ProposalKind.PARSER_FIX: (
        f"{MANUAL} (code change in the parser): reproduce with `vietlaw ground <file>` (a dry run), fix, add a test."
    ),
    ProposalKind.RETRIEVAL_TUNING: (
        f'{MANUAL}: reproduce with `vietlaw retrieve "<question>" --trace`, change the retrieval configuration, '
        "and measure with `vietlaw eval ablation` before and after."
    ),
    ProposalKind.BENCHMARK_ADDITION: (
        f"{MANUAL}: after checking the example against the official text, add it to an evaluation file under "
        "eval/ by hand. Nothing is written to an eval file automatically."
    ),
}

MISSING_DOCUMENT_ACTION = (
    "the document is absent from the corpus and is a candidate for ingestion; it is NOT ingested automatically. "
    "A maintainer obtains the official text and runs `vietlaw update propose <file-or-gazette-url>`, which goes "
    "through the update gates and human approval."
)

_TITLES: dict[ProposalKind, str] = {
    ProposalKind.ALIAS_CORRECTION: "Correct an alias",
    ProposalKind.ENTITY_RESOLUTION_CORRECTION: "Correct an entity resolution",
    ProposalKind.CITATION_CORRECTION: "Correct a citation",
    ProposalKind.VERSION_CORRECTION: "Correct a legal version",
    ProposalKind.RELATIONSHIP_CORRECTION: "Correct a relationship",
    ProposalKind.PARSER_FIX: "Fix a parsing error",
    ProposalKind.RETRIEVAL_TUNING: "Tune retrieval",
    ProposalKind.BENCHMARK_ADDITION: "Add a benchmark example",
}

_CHANGES: dict[tuple[FeedbackKind, ProposalKind], str] = {
    (FeedbackKind.CORRECT_ANSWER, ProposalKind.BENCHMARK_ADDITION): (
        "confirmed-good answer: candidate regression example (question, date and the provisions it cited)"
    ),
    (FeedbackKind.INCORRECT_ANSWER, ProposalKind.BENCHMARK_ADDITION): (
        "answer reported wrong: candidate failing example, with the user's expected answer when given"
    ),
    (FeedbackKind.MISSING_CITATION, ProposalKind.CITATION_CORRECTION): (
        "the answer lacks a citation the user expected; check whether that citation is resolved to the provision"
    ),
    (FeedbackKind.MISSING_CITATION, ProposalKind.BENCHMARK_ADDITION): (
        "candidate example whose expected citations include the one reported missing"
    ),
    (FeedbackKind.WRONG_LEGAL_VERSION, ProposalKind.VERSION_CORRECTION): (
        "the answer used a version that did not apply on the date; check the version's validity range"
    ),
    (FeedbackKind.WRONG_LEGAL_VERSION, ProposalKind.BENCHMARK_ADDITION): (
        "candidate temporal example: this question on this date must use the version the user names"
    ),
    (FeedbackKind.WRONG_PROVISION, ProposalKind.CITATION_CORRECTION): (
        "the cited provision is not the one that answers the question; check the citation's target"
    ),
    (FeedbackKind.WRONG_PROVISION, ProposalKind.RETRIEVAL_TUNING): (
        "retrieval ranked the wrong provision above the expected one for this question"
    ),
    (FeedbackKind.MISSING_DOCUMENT, ProposalKind.RETRIEVAL_TUNING): (
        "document absent from corpus, candidate for ingestion (not auto-ingested)"
    ),
    (FeedbackKind.OUTDATED_SOURCE, ProposalKind.VERSION_CORRECTION): (
        "the source used is reported outdated; check for a newer official text or a missed amendment"
    ),
    (FeedbackKind.RETRIEVAL_FAILURE, ProposalKind.RETRIEVAL_TUNING): (
        "retrieval did not return the relevant provision for this question"
    ),
    (FeedbackKind.RETRIEVAL_FAILURE, ProposalKind.BENCHMARK_ADDITION): (
        "candidate retrieval example: this question must retrieve the expected provision"
    ),
    (FeedbackKind.PARSING_ERROR, ProposalKind.PARSER_FIX): (
        "the stored text or structure of the provision differs from the official document"
    ),
    (FeedbackKind.ONTOLOGY_ISSUE, ProposalKind.ALIAS_CORRECTION): "an alias of an instrument is wrong or missing",
    (FeedbackKind.ONTOLOGY_ISSUE, ProposalKind.ENTITY_RESOLUTION_CORRECTION): (
        "a mention was resolved to the wrong instrument"
    ),
    (FeedbackKind.ONTOLOGY_ISSUE, ProposalKind.RELATIONSHIP_CORRECTION): (
        "a relationship between instruments or provisions is wrong or missing"
    ),
}

_DECISIONS: dict[str, ProposalStatus] = {
    "approve": ProposalStatus.APPROVED,
    "approved": ProposalStatus.APPROVED,
    "reject": ProposalStatus.REJECTED,
    "rejected": ProposalStatus.REJECTED,
}


def proposals_for(kind: FeedbackKind, details: dict[str, Any] | None = None) -> tuple[ProposalKind, ...]:
    """The proposal kinds one feedback row generates. Deterministic: same input, same proposals."""
    if kind is FeedbackKind.ONTOLOGY_ISSUE:
        aspect = (details or {}).get(ASPECT_KEY)
        if isinstance(aspect, str) and aspect in ONTOLOGY_ASPECTS:
            return (ONTOLOGY_ASPECTS[aspect],)
    return PROPOSALS_BY_FEEDBACK[kind]


def _clean(value: str | None, field: str) -> str | None:
    """Trim, enforce the length cap, and redact secrets and personal data before anything is stored."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_TEXT_CHARS:
        raise FeedbackError(f"{field} is longer than {MAX_TEXT_CHARS} characters")
    return redact_text(value)


def _redact_json(value: Any) -> Any:
    """Redact every string inside a JSON value (the free-form ``details`` may carry pasted text too)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): _redact_json(v) for k, v in cast(dict[Any, Any], value).items()}
    if isinstance(value, list):
        return [_redact_json(v) for v in cast(list[Any], value)]
    return value


def _cited_provision_ids(value: Any) -> list[str]:
    """Every ``provision_id`` in a stored agent answer, in first-seen order."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, item in cast(dict[Any, Any], node).items():
                if key == "provision_id" and isinstance(item, str):
                    if item not in found:
                        found.append(item)
                else:
                    walk(item)
        elif isinstance(node, list):
            for item in cast(list[Any], node):
                walk(item)

    walk(value)
    return found


def _short(text: str | None, limit: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _title(kind: ProposalKind, feedback: m.Feedback) -> str:
    subject = feedback.provision_id or feedback.version_id or feedback.document_number or _short(feedback.question)
    if feedback.kind is FeedbackKind.MISSING_DOCUMENT:
        return f"Document missing from the corpus: {subject or 'unspecified'}"[:255]
    title = _TITLES[kind]
    return (f"{title}: {subject}" if subject else f"{title} ({feedback.kind.value})")[:255]


def _payload(kind: ProposalKind, feedback: m.Feedback, run: m.AgentRun | None) -> dict[str, Any]:
    as_of = feedback.as_of.isoformat() if feedback.as_of else None
    run_id = str(feedback.run_id) if feedback.run_id else None
    evidence: dict[str, Any] = {
        "feedback_id": str(feedback.id),
        "feedback_kind": feedback.kind.value,
        "actor": feedback.actor,
        "run_id": run_id,
        "question": feedback.question,
        "as_of": as_of,
        "provision_id": feedback.provision_id,
        "version_id": feedback.version_id,
        "document_number": feedback.document_number,
        "expected": feedback.expected,
        "comment": feedback.comment,
        "details": feedback.details,
    }
    cited = _cited_provision_ids(run.answer) if run is not None else []
    if run is not None:
        evidence["run"] = {
            "status": run.status,
            "index_version_id": run.index_version_id,
            "cited_provision_ids": cited,
        }
    payload: dict[str, Any] = {
        "change": _CHANGES.get((feedback.kind, kind), _TITLES[kind]),
        "evidence": evidence,
        "suggested_action": SUGGESTED_ACTIONS[kind],
    }
    if kind is ProposalKind.BENCHMARK_ADDITION:
        payload["example"] = {
            "question": feedback.question,
            "as_of": as_of,
            "cited_provision_ids": cited,
            "run_id": run_id,
            "expected_answer": feedback.expected,
            "expected_provision_id": feedback.provision_id,
            "label": "pass" if feedback.kind is FeedbackKind.CORRECT_ANSWER else "fail",
        }
    if feedback.kind is FeedbackKind.MISSING_DOCUMENT:
        payload["document_number"] = feedback.document_number
        payload["auto_ingested"] = False
        payload["suggested_action"] = MISSING_DOCUMENT_ACTION
    return payload


def record_feedback(
    session: Session,
    *,
    kind: FeedbackKind,
    actor: str,
    run_id: uuid.UUID | None = None,
    question: str | None = None,
    as_of: dt.date | None = None,
    provision_id: str | None = None,
    version_id: str | None = None,
    document_number: str | None = None,
    expected: str | None = None,
    comment: str | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[m.Feedback, list[m.ImprovementProposal]]:
    """Store one feedback row and the proposals it generates. Writes only ``feedback`` and
    ``improvement_proposals``; the caller commits."""
    run: m.AgentRun | None = None
    if run_id is not None:
        run = session.get(m.AgentRun, run_id)
        if run is None:
            raise FeedbackError(f"no agent run {run_id}")
    question = _clean(question, "question")
    if question is None and run is not None:
        question = run.question  # the run's own text, copied as stored
    if as_of is None and run is not None:
        as_of = run.as_of
    feedback = m.Feedback(
        id=uuid.uuid4(),
        actor=actor[:255],
        kind=kind,
        run_id=run_id,
        question=question,
        as_of=as_of,
        provision_id=provision_id or None,
        version_id=version_id or None,
        document_number=document_number or None,
        expected=_clean(expected, "expected"),
        comment=_clean(comment, "comment"),
        details=_redact_json(details or {}),
    )
    session.add(feedback)
    session.flush()
    proposals = [
        m.ImprovementProposal(
            id=uuid.uuid4(),
            feedback_id=feedback.id,
            kind=proposal_kind,
            status=ProposalStatus.PROPOSED,
            title=_title(proposal_kind, feedback),
            payload=_payload(proposal_kind, feedback, run),
        )
        for proposal_kind in proposals_for(kind, feedback.details)
    ]
    session.add_all(proposals)
    session.flush()
    return feedback, proposals


def list_feedback(session: Session, *, kind: FeedbackKind | None = None, limit: int = 50) -> list[m.Feedback]:
    """Most recent feedback first."""
    query = sa.select(m.Feedback).order_by(m.Feedback.created_at.desc(), m.Feedback.id).limit(limit)
    if kind is not None:
        query = query.where(m.Feedback.kind == kind)
    return list(session.scalars(query))


def list_proposals(
    session: Session,
    *,
    status: ProposalStatus | None = None,
    kind: ProposalKind | None = None,
    feedback_id: uuid.UUID | None = None,
    limit: int = 50,
) -> list[m.ImprovementProposal]:
    """Most recent proposals first, optionally filtered by status, kind or originating feedback."""
    query = (
        sa.select(m.ImprovementProposal)
        .order_by(m.ImprovementProposal.created_at.desc(), m.ImprovementProposal.id)
        .limit(limit)
    )
    if status is not None:
        query = query.where(m.ImprovementProposal.status == status)
    if kind is not None:
        query = query.where(m.ImprovementProposal.kind == kind)
    if feedback_id is not None:
        query = query.where(m.ImprovementProposal.feedback_id == feedback_id)
    return list(session.scalars(query))


def review_proposal(
    session: Session,
    proposal_id: uuid.UUID,
    decision: ProposalStatus | str,
    actor: str,
    note: str | None = None,
) -> m.ImprovementProposal:
    """Record a reviewer's decision: ``approved`` or ``rejected`` ("approve"/"reject" are accepted too).

    This is the whole effect of a review: the proposal's status, reviewer, time and note, plus one audit_log row.
    It deliberately applies nothing; a maintainer carries out an approved proposal through
    ``payload["suggested_action"]``. The caller commits.
    """
    outcome = _DECISIONS.get(str(decision))
    if outcome is None:
        raise FeedbackError(f"unknown decision {str(decision)!r}: use approved or rejected")
    note = _clean(note, "note")
    if outcome is ProposalStatus.REJECTED and note is None:
        raise FeedbackError("a note is required when rejecting a proposal")
    proposal = session.get(m.ImprovementProposal, proposal_id, with_for_update=True)
    if proposal is None:
        raise FeedbackError(f"no proposal {proposal_id}")
    if proposal.status is not ProposalStatus.PROPOSED:
        raise FeedbackError(f"proposal {proposal_id} was already {proposal.status.value} by {proposal.reviewed_by}")
    proposal.status = outcome
    proposal.reviewed_by = actor[:255]
    proposal.reviewed_at = dt.datetime.now(dt.UTC)
    proposal.review_note = note
    session.add(
        m.AuditLog(
            actor=actor[:255],
            action=f"feedback.proposal_{outcome.value}",
            entity_type="improvement_proposal",
            entity_id=str(proposal.id),
            details={
                "kind": proposal.kind.value,
                "feedback_id": str(proposal.feedback_id),
                "note": note,
                "applied": False,  # a review records a decision; it never changes the legal store
            },
        )
    )
    session.flush()
    return proposal


def _counts(
    session: Session, column: Any, members: type[FeedbackKind | ProposalKind | ProposalStatus]
) -> dict[str, int]:
    found = {
        str(key): int(count) for key, count in session.execute(sa.select(column, sa.func.count()).group_by(column))
    }
    return {member.value: found.get(member.value, 0) for member in members}


def summary(session: Session) -> dict[str, dict[str, int]]:
    """Counts by feedback kind, proposal kind and proposal status (zero-filled, so every key is present)."""
    return {
        "feedback_by_kind": _counts(session, m.Feedback.kind, FeedbackKind),
        "proposals_by_kind": _counts(session, m.ImprovementProposal.kind, ProposalKind),
        "proposals_by_status": _counts(session, m.ImprovementProposal.status, ProposalStatus),
    }
