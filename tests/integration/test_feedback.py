"""Feedback loop (M7): feedback produces reviewable proposals and never changes the legal store by itself."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from vietlaw.api.deps import get_db
from vietlaw.api.feedback import router
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import FeedbackKind, ProposalKind, ProposalStatus
from vietlaw.feedback import service
from vietlaw.feedback.service import FeedbackError

pytestmark = pytest.mark.integration

TOKEN = "feedback-admin-token"
ADMIN = {"Authorization": f"Bearer {TOKEN}"}
QUESTION = "Người lao động được nghỉ hằng năm bao nhiêu ngày?"
PROVISION = "ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1"
LEGAL_TABLES = (
    "legal_sources",
    "legal_works",
    "legal_documents",
    "legal_versions",
    "legal_provisions",
    "legal_relationships",
    "citations",
    "citation_mentions",
    "citation_resolutions",
    "legal_chunks",
    "index_versions",
    "index_version_chunks",
    "update_jobs",
)

EXPECTED: dict[FeedbackKind, list[ProposalKind]] = {
    FeedbackKind.CORRECT_ANSWER: [ProposalKind.BENCHMARK_ADDITION],
    FeedbackKind.INCORRECT_ANSWER: [ProposalKind.BENCHMARK_ADDITION],
    FeedbackKind.MISSING_CITATION: [ProposalKind.CITATION_CORRECTION, ProposalKind.BENCHMARK_ADDITION],
    FeedbackKind.WRONG_LEGAL_VERSION: [ProposalKind.VERSION_CORRECTION, ProposalKind.BENCHMARK_ADDITION],
    FeedbackKind.WRONG_PROVISION: [ProposalKind.CITATION_CORRECTION, ProposalKind.RETRIEVAL_TUNING],
    FeedbackKind.MISSING_DOCUMENT: [ProposalKind.RETRIEVAL_TUNING],
    FeedbackKind.OUTDATED_SOURCE: [ProposalKind.VERSION_CORRECTION],
    FeedbackKind.RETRIEVAL_FAILURE: [ProposalKind.RETRIEVAL_TUNING, ProposalKind.BENCHMARK_ADDITION],
    FeedbackKind.PARSING_ERROR: [ProposalKind.PARSER_FIX],
    FeedbackKind.ONTOLOGY_ISSUE: [ProposalKind.RELATIONSHIP_CORRECTION],
}


def _run(session: Session) -> m.AgentRun:
    run = m.AgentRun(
        actor="tester",
        question=QUESTION,
        as_of=dt.date(2024, 6, 1),
        status="answered",
        model="test-model",
        prompt_version="v-test",
        index_version_id="idx-1",
        answer={
            "conclusion": "12 ngày",
            "claims": [{"statement": "x", "citations": [{"provision_id": PROVISION, "evidence_text": "..."}]}],
            "evidence": {"items": [{"provision_id": PROVISION}, {"provision_id": PROVISION + "/diem-a"}]},
        },
    )
    session.add(run)
    session.flush()
    return run


def _seed_legal(session: Session) -> None:
    """A little legal data, so 'nothing changed' is asserted against non-empty tables."""
    session.execute(
        sa.text(
            "INSERT INTO legal_works (id, canonical_title, document_type) VALUES ('w1', 'Bộ luật Lao động', 'bo_luat');"
            "INSERT INTO legal_versions (id, legal_work_id, valid_from) VALUES ('v1', 'w1', '2021-01-01');"
            "INSERT INTO legal_relationships (id, source_entity_type, source_entity_id, relationship_type, "
            "target_entity_type, target_entity_id) VALUES (gen_random_uuid(), 'work', 'w1', 'has_version', "
            "'version', 'v1')"
        )
    )
    session.commit()


def _legal_state(session: Session) -> dict[str, tuple[int, str | None]]:
    """Row count and a content hash per legal table: catches edits as well as inserts and deletes."""
    state: dict[str, tuple[int, str | None]] = {}
    for table in LEGAL_TABLES:
        count, digest = session.execute(
            sa.text(f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text)) FROM {table} t")  # noqa: S608
        ).one()
        state[table] = (int(count), digest)
    return state


def test_mapping_table_covers_exactly_the_ten_kinds_and_eight_proposals() -> None:
    assert len(FeedbackKind) == 10 and len(ProposalKind) == 8
    assert {k: list(v) for k, v in service.PROPOSALS_BY_FEEDBACK.items()} == EXPECTED
    assert [s.value for s in ProposalStatus] == ["proposed", "approved", "rejected"]
    reachable = {p for kinds in service.PROPOSALS_BY_FEEDBACK.values() for p in kinds}
    assert reachable | set(service.ONTOLOGY_ASPECTS.values()) == set(ProposalKind)
    assert set(service.SUGGESTED_ACTIONS) == set(ProposalKind)


@pytest.mark.parametrize("kind", list(FeedbackKind))
def test_each_feedback_kind_generates_its_proposals(db_session: Session, kind: FeedbackKind) -> None:
    feedback, proposals = service.record_feedback(
        db_session, kind=kind, actor="user-1", question=QUESTION, provision_id=PROVISION, expected="Điều 113"
    )
    db_session.commit()
    assert [p.kind for p in proposals] == EXPECTED[kind]
    stored = service.list_proposals(db_session, feedback_id=feedback.id)
    assert {p.kind for p in stored} == set(EXPECTED[kind])
    for proposal in stored:
        assert proposal.status is ProposalStatus.PROPOSED and proposal.reviewed_by is None
        assert proposal.title
        assert proposal.payload["suggested_action"] == (
            service.MISSING_DOCUMENT_ACTION
            if kind is FeedbackKind.MISSING_DOCUMENT
            else service.SUGGESTED_ACTIONS[proposal.kind]
        )
        assert proposal.payload["evidence"]["feedback_id"] == str(feedback.id)
        assert proposal.payload["evidence"]["feedback_kind"] == kind.value
        assert proposal.payload["change"]


def test_suggested_actions_name_only_real_cli_commands() -> None:
    """Every `vietlaw <command>` named in a suggested action must be a registered top-level command."""
    import re
    from pathlib import Path

    cli_source = (Path(__file__).resolve().parents[2] / "src" / "vietlaw" / "cli.py").read_text(encoding="utf-8")
    cli_source += (Path(__file__).resolve().parents[2] / "src" / "vietlaw" / "retrieval" / "commands.py").read_text(
        encoding="utf-8"
    )
    known = set(re.findall(r'add_parser\(\s*"([a-z\-]+)"', cli_source))
    actions = [*service.SUGGESTED_ACTIONS.values(), service.MISSING_DOCUMENT_ACTION]
    named = {name for action in actions for name in re.findall(r"`vietlaw ([a-z\-]+)", action)}
    assert named and named <= known, named - known
    assert "vietlaw review" in service.SUGGESTED_ACTIONS[ProposalKind.CITATION_CORRECTION]


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ({}, ProposalKind.RELATIONSHIP_CORRECTION),
        ({"aspect": "alias"}, ProposalKind.ALIAS_CORRECTION),
        ({"aspect": "entity"}, ProposalKind.ENTITY_RESOLUTION_CORRECTION),
        ({"aspect": "relationship"}, ProposalKind.RELATIONSHIP_CORRECTION),
        ({"aspect": "something-else"}, ProposalKind.RELATIONSHIP_CORRECTION),
        ({"aspect": 3}, ProposalKind.RELATIONSHIP_CORRECTION),
    ],
)
def test_ontology_issue_aspects(db_session: Session, details: dict[str, object], expected: ProposalKind) -> None:
    assert service.proposals_for(FeedbackKind.ONTOLOGY_ISSUE, details) == (expected,)
    _, proposals = service.record_feedback(
        db_session, kind=FeedbackKind.ONTOLOGY_ISSUE, actor="user-1", details=details
    )
    assert [p.kind for p in proposals] == [expected]
    # The aspect key means nothing for other kinds.
    assert service.proposals_for(FeedbackKind.PARSING_ERROR, {"aspect": "alias"}) == (ProposalKind.PARSER_FIX,)


def test_run_linkage_copies_question_and_cited_provisions(db_session: Session) -> None:
    run = _run(db_session)
    feedback, proposals = service.record_feedback(
        db_session, kind=FeedbackKind.CORRECT_ANSWER, actor="user-1", run_id=run.id
    )
    db_session.commit()
    assert feedback.run_id == run.id and feedback.question == QUESTION and feedback.as_of == dt.date(2024, 6, 1)
    example = proposals[0].payload["example"]
    assert example == {
        "question": QUESTION,
        "as_of": "2024-06-01",
        "cited_provision_ids": [PROVISION, PROVISION + "/diem-a"],
        "run_id": str(run.id),
        "expected_answer": None,
        "expected_provision_id": None,
        "label": "pass",
    }
    assert proposals[0].payload["evidence"]["run"]["index_version_id"] == "idx-1"

    # A question supplied by the caller wins over the run's; the expected answer travels with a failing example.
    other, failing = service.record_feedback(
        db_session,
        kind=FeedbackKind.INCORRECT_ANSWER,
        actor="user-1",
        run_id=run.id,
        question="Câu hỏi khác?",
        as_of=dt.date(2020, 1, 1),
        expected="14 ngày theo khoản 1 Điều 113",
    )
    assert other.question == "Câu hỏi khác?" and other.as_of == dt.date(2020, 1, 1)
    assert failing[0].payload["example"]["expected_answer"] == "14 ngày theo khoản 1 Điều 113"
    assert failing[0].payload["example"]["label"] == "fail"

    # Deleting the run keeps the feedback (ON DELETE SET NULL).
    db_session.commit()
    db_session.execute(sa.delete(m.AgentRun).where(m.AgentRun.id == run.id))
    db_session.commit()
    db_session.refresh(feedback)
    assert feedback.run_id is None and feedback.question == QUESTION


def test_missing_document_is_a_candidate_and_is_not_ingested(db_session: Session) -> None:
    before = _legal_state(db_session)
    _, proposals = service.record_feedback(
        db_session, kind=FeedbackKind.MISSING_DOCUMENT, actor="user-1", document_number="12/2022/NĐ-CP"
    )
    db_session.commit()
    payload = proposals[0].payload
    assert payload["document_number"] == "12/2022/NĐ-CP" and payload["auto_ingested"] is False
    assert "absent from corpus" in payload["change"] and "NOT ingested automatically" in payload["suggested_action"]
    assert "12/2022/NĐ-CP" in proposals[0].title
    assert _legal_state(db_session) == before


def test_unknown_run_and_overlong_text_are_errors(db_session: Session) -> None:
    with pytest.raises(FeedbackError, match="no agent run"):
        service.record_feedback(db_session, kind=FeedbackKind.CORRECT_ANSWER, actor="u", run_id=uuid.uuid4())
    assert issubclass(FeedbackError, ValueError)
    with pytest.raises(FeedbackError, match="comment"):
        service.record_feedback(db_session, kind=FeedbackKind.PARSING_ERROR, actor="u", comment="x" * 4001)
    with pytest.raises(FeedbackError, match="expected"):
        service.record_feedback(db_session, kind=FeedbackKind.PARSING_ERROR, actor="u", expected="x" * 4001)
    feedback, _ = service.record_feedback(
        db_session, kind=FeedbackKind.PARSING_ERROR, actor="u", comment="x" * 4000, expected="   "
    )
    assert feedback.comment == "x" * 4000 and feedback.expected is None
    db_session.rollback()
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.Feedback)) == 0


def test_free_text_is_redacted_before_it_is_stored(db_session: Session) -> None:
    email, key, phone = "nguyen.van.a@example.com", "sk-abcdefghijklmnopqrstuvwxyz0123456789", "0912345678"
    feedback, proposals = service.record_feedback(
        db_session,
        kind=FeedbackKind.INCORRECT_ANSWER,
        actor="user-1",
        question=f"Tôi ({email}) hỏi về Điều 113?",
        comment=f"Liên hệ {email} hoặc {phone}, khóa của tôi là {key}",
        expected=f"Điều 113 Bộ luật Lao động 45/2019/QH14, gửi về {email}",
        details={"note": f"gọi {phone}", "nested": [{"mail": email}]},
    )
    db_session.commit()
    db_session.expire_all()
    stored = db_session.execute(
        sa.text(
            "SELECT concat_ws(' ', f.question, f.comment, f.expected, f.details::text, "
            "(SELECT string_agg(p.payload::text || p.title, ' ') FROM improvement_proposals p "
            "WHERE p.feedback_id = f.id)) FROM feedback f WHERE f.id = :id"
        ),
        {"id": feedback.id},
    ).scalar_one()
    for secret in (email, key, phone):
        assert secret not in stored
    assert stored.count("[redacted") >= 5
    # Legal references survive redaction.
    assert "Điều 113 Bộ luật Lao động 45/2019/QH14" in (feedback.expected or "")
    assert key not in str(proposals[0].payload)


def test_review_approve_reject_and_refusals(db_session: Session) -> None:
    _, proposals = service.record_feedback(
        db_session, kind=FeedbackKind.MISSING_CITATION, actor="user-1", provision_id=PROVISION
    )
    db_session.commit()
    first, second = proposals

    approved = service.review_proposal(db_session, first.id, ProposalStatus.APPROVED, "reviewer-1", None)
    assert approved.status is ProposalStatus.APPROVED and approved.reviewed_by == "reviewer-1"
    assert approved.reviewed_at is not None and approved.review_note is None

    with pytest.raises(FeedbackError, match="note is required"):
        service.review_proposal(db_session, second.id, "rejected", "reviewer-1", None)
    with pytest.raises(FeedbackError, match="note is required"):
        service.review_proposal(db_session, second.id, "reject", "reviewer-1", "   ")
    assert second.status is ProposalStatus.PROPOSED
    rejected = service.review_proposal(db_session, second.id, "reject", "reviewer-2", "duplicate of an existing case")
    assert rejected.status is ProposalStatus.REJECTED and rejected.review_note == "duplicate of an existing case"
    db_session.commit()

    for proposal_id, decision in ((first.id, "rejected"), (first.id, "approved"), (second.id, "approved")):
        with pytest.raises(FeedbackError, match="already"):
            service.review_proposal(db_session, proposal_id, decision, "reviewer-3", "second thoughts")
    with pytest.raises(FeedbackError, match="unknown decision"):
        service.review_proposal(db_session, first.id, "proposed", "reviewer-3", "x")
    with pytest.raises(FeedbackError, match="no proposal"):
        service.review_proposal(db_session, uuid.uuid4(), "approved", "reviewer-3", None)

    db_session.refresh(first)
    assert first.status is ProposalStatus.APPROVED and first.reviewed_by == "reviewer-1"
    assert [p.id for p in service.list_proposals(db_session, status=ProposalStatus.APPROVED)] == [first.id]
    assert [p.id for p in service.list_proposals(db_session, kind=ProposalKind.BENCHMARK_ADDITION)] == [second.id]
    assert service.list_proposals(db_session, status=ProposalStatus.PROPOSED) == []
    audit = db_session.scalars(sa.select(m.AuditLog).order_by(m.AuditLog.id)).all()
    assert [(a.action, a.actor, a.entity_id) for a in audit] == [
        ("feedback.proposal_approved", "reviewer-1", str(first.id)),
        ("feedback.proposal_rejected", "reviewer-2", str(second.id)),
    ]
    assert all(a.entity_type == "improvement_proposal" and a.details["applied"] is False for a in audit)


def test_approving_every_proposal_leaves_the_legal_store_untouched(db_session: Session) -> None:
    """The point of the feature: approval records a decision and an audit row, and changes nothing else."""
    _seed_legal(db_session)
    run = _run(db_session)
    db_session.commit()
    before = _legal_state(db_session)
    assert before["legal_works"][0] == 1 and before["legal_versions"][0] == 1
    assert before["legal_relationships"][0] == 1

    for kind in FeedbackKind:
        for details in [{"aspect": a} for a in ("alias", "entity")] if kind is FeedbackKind.ONTOLOGY_ISSUE else [{}]:
            service.record_feedback(
                db_session,
                kind=kind,
                actor="user-1",
                run_id=run.id,
                provision_id="v1#dieu-1",
                version_id="v1",
                document_number="45/2019/QH14",
                expected="Điều 1",
                details=details,
            )
    service.record_feedback(db_session, kind=FeedbackKind.ONTOLOGY_ISSUE, actor="user-1")
    db_session.commit()
    assert _legal_state(db_session) == before  # recording feedback changed nothing either

    proposals = service.list_proposals(db_session, limit=500)
    assert {p.kind for p in proposals} == set(ProposalKind)
    assert len(proposals) == sum(len(v) for v in EXPECTED.values()) + 2
    for proposal in proposals:
        service.review_proposal(db_session, proposal.id, ProposalStatus.APPROVED, "reviewer-1", "ok")
    db_session.commit()

    assert _legal_state(db_session) == before
    assert service.summary(db_session)["proposals_by_status"] == {
        "proposed": 0,
        "approved": len(proposals),
        "rejected": 0,
    }
    audit = db_session.scalars(sa.select(m.AuditLog)).all()
    assert len(audit) == len(proposals)
    assert {a.entity_id for a in audit} == {str(p.id) for p in proposals}
    assert {a.action for a in audit} == {"feedback.proposal_approved"}
    # The run the feedback points at is not modified either.
    db_session.refresh(run)
    assert run.status == "answered" and run.question == QUESTION


# --- API ------------------------------------------------------------------------------------------------------


def _client(session: Session, token: str | None) -> Iterator[TestClient]:
    app = FastAPI()
    app.state.settings = Settings(_env_file=None, admin_api_token=token)  # pyright: ignore[reportCallIssue]
    app.include_router(router)

    def override_db() -> Iterator[Session]:
        yield session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    yield from _client(db_session, TOKEN)


def test_api_feedback_proposals_review_and_summary(client: TestClient, db_session: Session) -> None:
    run = _run(db_session)
    db_session.commit()

    created = client.post(
        "/feedback",
        json={
            "kind": "wrong_provision",
            "run_id": str(run.id),
            "provision_id": PROVISION,
            "expected": "khoản 2 Điều 113",
            "comment": "viết cho tôi: someone@example.org",
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["kind"] == "wrong_provision" and body["run_id"] == str(run.id)
    assert [p["kind"] for p in body["proposals"]] == ["citation_correction", "retrieval_tuning"]
    assert all(p["status"] == "proposed" for p in body["proposals"])
    assert body["proposals"][0]["payload"]["evidence"]["question"] == QUESTION
    assert "someone@example.org" not in created.text
    feedback = db_session.get(m.Feedback, uuid.UUID(body["id"]))
    assert (
        feedback is not None and feedback.actor == "anonymous" and "someone@example.org" not in (feedback.comment or "")
    )

    assert client.post("/feedback", json={"kind": "not_a_kind"}).status_code == 422
    assert client.post("/feedback", json={"kind": "correct_answer", "run_id": str(uuid.uuid4())}).status_code == 422
    assert client.post("/feedback", json={"kind": "parsing_error", "comment": "x" * 4001}).status_code == 422
    alias = client.post("/feedback", json={"kind": "ontology_issue", "details": {"aspect": "alias"}}).json()
    assert [p["kind"] for p in alias["proposals"]] == ["alias_correction"]

    listed = client.get("/feedback/proposals").json()
    assert len(listed) == 3
    assert [p["kind"] for p in client.get("/feedback/proposals", params={"kind": "retrieval_tuning"}).json()] == [
        "retrieval_tuning"
    ]
    assert len(client.get("/feedback/proposals", params={"feedback_id": body["id"]}).json()) == 2
    assert client.get("/feedback/proposals", params={"status": "approved"}).json() == []
    assert client.get("/feedback/proposals", params={"status": "bogus"}).status_code == 422

    citation_id, tuning_id = (p["id"] for p in body["proposals"])
    url = f"/feedback/proposals/{citation_id}/review"
    assert client.post(url, json={"decision": "approved"}).status_code == 401
    assert client.post(url, json={"decision": "approved"}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/feedback/proposals", params={"status": "approved"}).json() == []

    approved = client.post(url, json={"decision": "approved", "note": "confirmed"}, headers=ADMIN)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved" and approved.json()["reviewed_by"] == "admin-api"
    assert approved.json()["reviewed_at"] and approved.json()["review_note"] == "confirmed"
    assert client.post(url, json={"decision": "rejected", "note": "no"}, headers=ADMIN).status_code == 409

    reject_url = f"/feedback/proposals/{tuning_id}/review"
    assert client.post(reject_url, json={"decision": "rejected"}, headers=ADMIN).status_code == 422
    assert client.post(reject_url, json={"decision": "proposed"}, headers=ADMIN).status_code == 422
    assert client.post(reject_url, json={"decision": "rejected", "note": "not a bug"}, headers=ADMIN).status_code == 200
    missing = client.post(f"/feedback/proposals/{uuid.uuid4()}/review", json={"decision": "approved"}, headers=ADMIN)
    assert missing.status_code == 404

    summary = client.get("/feedback/summary").json()
    assert summary["feedback_by_kind"]["wrong_provision"] == 1 and summary["feedback_by_kind"]["ontology_issue"] == 1
    assert summary["feedback_by_kind"]["correct_answer"] == 0 and len(summary["feedback_by_kind"]) == 10
    assert summary["proposals_by_kind"]["citation_correction"] == 1 and len(summary["proposals_by_kind"]) == 8
    assert summary["proposals_by_status"] == {"proposed": 1, "approved": 1, "rejected": 1}
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.AuditLog)) == 2


def test_api_review_is_disabled_without_an_admin_token(db_session: Session) -> None:
    for client in _client(db_session, None):
        created = client.post("/feedback", json={"kind": "parsing_error", "provision_id": PROVISION}).json()
        url = f"/feedback/proposals/{created['proposals'][0]['id']}/review"
        response = client.post(url, json={"decision": "approved"}, headers=ADMIN)
        assert response.status_code == 503
        assert client.get("/feedback/proposals").json()[0]["status"] == "proposed"
