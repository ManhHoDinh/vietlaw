"""The trace export of an agent run (M7): all sections from a real stored run, redaction, old runs, CLI and API.

Runs are produced by the real research workflow with a scripted model (no network), on the two synthetic laws
used by test_research_agent.
"""

from __future__ import annotations

import argparse
import json
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW, TODAY, raw_input
from tests.integration.test_research_agent import (
    NEW_ARTICLE,
    NEW_CLAUSE,
    QUESTION,
    answer,
    call,
    final,
    run,
    scripted,
    search,
)
from vietlaw.agent.research import ResearchOutcome
from vietlaw.api.deps import get_db
from vietlaw.api.traces import router
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.index import build_index, release_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.retrieval.search import Retriever
from vietlaw.sources.registry import ensure_default_sources
from vietlaw.traces import COVERAGE_ITEMS, SECTIONS, build_trace, render_markdown, section_titles, stage_coverage
from vietlaw.traces_cli import add_trace_parser, trace_command

pytestmark = pytest.mark.integration

EMAIL = "nguyen.van.a@example.com"
API_KEY = "sk-abcdefghijklmnopqrstuvwx123456"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        qdrant_collection_prefix="trace_chunks",
        qdrant_production_alias="trace_prod",
        agent_timeout_seconds=30,
        agent_planner="rules",
    )


@pytest.fixture
def retriever(db_session: Session, tmp_path: Path, settings: Settings) -> Iterator[Retriever]:
    """The two synthetic laws of test_ingestion, indexed in an in-memory Qdrant (as in test_research_agent)."""
    ensure_default_sources(db_session)
    service = IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY)
    service.ingest(raw_input(OLD_LAW), actor="test")
    service.ingest(raw_input(NEW_LAW), actor="test")
    db_session.commit()
    clear_stats_cache()
    qdrant = QdrantClient(":memory:")
    report = build_index(db_session, qdrant, HashingEmbedder(), settings, actor="test")
    release_index(db_session, qdrant, settings, report.index_version_id, actor="test")
    db_session.commit()
    yield Retriever(db_session, qdrant=qdrant, embedder=HashingEmbedder(), today=TODAY)
    qdrant.close()


def researched(session: Session, retriever: Retriever, settings: Settings, question: str = QUESTION) -> ResearchOutcome:
    """One run that searches, opens a provision, repeats the search (a recorded repeat) and answers."""
    model = scripted(search(), call("get_provision", provision_id=NEW_CLAUSE), search(), final(answer()))
    outcome = run(session, retriever, settings, model, question)
    assert outcome.status == "answered"
    return outcome


def test_trace_has_every_section_and_full_coverage(
    db_session: Session, retriever: Retriever, settings: Settings
) -> None:
    outcome = researched(db_session, retriever, settings)
    trace = build_trace(db_session, outcome.run_id)

    assert tuple(trace) == SECTIONS and len(SECTIONS) == 11
    coverage = stage_coverage(trace)
    assert tuple(coverage) == COVERAGE_ITEMS and len(COVERAGE_ITEMS) == 14
    assert all(coverage.values()), coverage
    json.dumps(trace)  # JSON-able as it is

    assert trace["request"]["run_id"] == str(outcome.run_id)
    assert trace["request"]["question"] == QUESTION and trace["request"]["model"] == "scripted"
    assert trace["classification"]["recorded"] and trace["classification"]["intent"] == outcome.plan.intent.value  # pyright: ignore[reportOptionalMemberAccess]
    assert trace["classification"]["temporal"]["basis"] == "today"
    assert trace["plan"]["recorded"] and trace["plan"]["source"] == "rules"
    assert "hybrid_search_legal" in trace["plan"]["tools_offered"]

    calls = trace["tool_calls"]
    assert [(c["seq"], c["tool"], c["kind"]) for c in calls] == [
        (1, "hybrid_search_legal", "retrieval"),
        (2, "get_provision", "ontology_lookup"),
        (3, "hybrid_search_legal", "retrieval"),
    ]
    assert calls[0]["args"]["query"] == "thời gian nghỉ ngày" and calls[1]["args"] == {"provision_id": NEW_CLAUSE}
    assert all(c["duration_ms"] >= 0 and c["error"] is None for c in calls)

    # Candidates: exactly what the step stored, in the order the tool returned them.
    stored = db_session.query(m.AgentStep).filter_by(run_id=outcome.run_id, seq=1).one().summary["hits"]
    first = trace["retrieval"][0]
    assert len(stored) >= 2 and NEW_ARTICLE in stored
    assert [c["provision_id"] for c in first["candidates"]] == stored
    assert [c["rank"] for c in first["candidates"]] == list(range(1, len(stored) + 1))
    assert first["query"] == "thời gian nghỉ ngày" and first["searched_as_of"] and first["scores_recorded"] is False

    assert [(entry["tool"], entry["target"]) for entry in trace["ontology_lookups"]] == [
        ("get_provision", {"provision_id": NEW_CLAUSE})
    ]
    assert trace["citation_verification"]["citations_checked"] == 1 and trace["citation_verification"]["issues"] == []
    assert trace["answer_generation"]["model_requests"] == outcome.usage["requests"]
    assert trace["answer_generation"]["input_tokens"] == outcome.usage["input_tokens"]
    assert trace["answer_generation"]["rounds"] == 1
    assert trace["validation"]["sufficiency_rounds"][0]["sufficient"] is True
    assert trace["validation"]["criteria"] and trace["validation"]["removed_points"] == []
    assert [r["seq"] for r in trace["retries"]["repeated_calls"]] == [3]
    assert trace["retries"]["argument_errors"] == [] and trace["retries"]["extra_sufficiency_rounds"] == []
    assert trace["outcome"]["status"] == "answered" and trace["outcome"]["cited_provision_ids"] == [NEW_CLAUSE]
    assert trace["outcome"]["evidence_grade"] == outcome.evidence.status.value
    assert trace["outcome"]["duration_ms"] == outcome.duration_ms


def test_markdown_has_every_section_and_is_deterministic(
    db_session: Session, retriever: Retriever, settings: Settings
) -> None:
    outcome = researched(db_session, retriever, settings)
    trace = build_trace(db_session, outcome.run_id)
    markdown = render_markdown(trace)

    headings = [line for line in markdown.splitlines() if line.startswith("## ")]
    assert headings == section_titles() and len(headings) == 11
    assert markdown == render_markdown(build_trace(db_session, outcome.run_id))
    assert "| 1 | hybrid_search_legal | retrieval |" in markdown
    assert f"| 1 | {trace['retrieval'][0]['candidates'][0]['provision_id']} |" in markdown
    assert NEW_CLAUSE in markdown and QUESTION in markdown

    long_text = "x" * 1000
    trace["outcome"]["conclusion"] = long_text
    assert long_text not in render_markdown(trace) and "…[truncated]" in render_markdown(trace)


def test_argument_errors_and_extra_rounds_are_reported_as_retries(
    db_session: Session, retriever: Retriever, settings: Settings
) -> None:
    missing = "ver:2-2020-qh14:2021-01-01#dieu-99"
    unsupported = answer(key_points=[{"statement": "Thời gian nghỉ là 30 ngày.", "basis": [0]}])
    model = scripted(call("get_provision", provision_id=missing), search(), final(unsupported), final(answer()))
    outcome = run(db_session, retriever, settings, model)
    trace = build_trace(db_session, outcome.run_id)

    [error] = trace["retries"]["argument_errors"]
    assert error["tool"] == "get_provision" and error["error"].startswith("ModelRetry")
    assert len(trace["validation"]["sufficiency_rounds"]) == 2
    assert trace["validation"]["sufficiency_rounds"][0]["issues"]
    assert len(trace["retries"]["extra_sufficiency_rounds"]) == 1
    assert trace["answer_generation"]["rounds"] == 2
    assert "ModelRetry" in render_markdown(trace)


def test_secrets_and_personal_data_do_not_appear_in_exports(
    db_session: Session, retriever: Retriever, settings: Settings
) -> None:
    question = f"{QUESTION} Trả lời về {EMAIL}, khoá của tôi là {API_KEY}."
    model = scripted(
        search(f"thời gian nghỉ ngày {EMAIL}"), call("get_provision", provision_id=NEW_CLAUSE), final(answer())
    )
    outcome = run(db_session, retriever, settings, model, question)

    trace = build_trace(db_session, outcome.run_id)
    as_json = json.dumps(trace, ensure_ascii=False)
    markdown = render_markdown(trace)
    for text in (as_json, markdown):
        assert EMAIL not in text and API_KEY not in text and "example.com" not in text
        assert "[redacted:email]" in text and "[redacted:api_key]" in text
    assert trace["request"]["run_id"] == str(outcome.run_id)  # ids, dates and provision ids are untouched
    assert trace["outcome"]["cited_provision_ids"] == [NEW_CLAUSE]
    assert trace["answer_generation"]["input_tokens"] == outcome.usage["input_tokens"]

    raw = build_trace(db_session, outcome.run_id, redact_content=False)
    assert EMAIL in raw["request"]["question"] and API_KEY in raw["request"]["question"]


def test_old_run_without_research_object_or_steps_still_exports(db_session: Session) -> None:
    old = m.AgentRun(
        actor="api", question="Thời gian thử việc tối đa?", status="answered", model="anthropic:old-model",
        prompt_version="agent-v2", index_version_id=None,
        answer={"status": "answered", "conclusion": "Không quá 180 ngày.",
                "legal_basis": [{"provision_id": "ver:45-2019-qh14:2021-01-01#dieu-25", "citation": "Điều 25"}]},
        usage={"requests": 3, "input_tokens": 900, "output_tokens": 120}, duration_ms=1234.5,
    )  # fmt: skip
    bare = m.AgentRun(actor="cli", question="?", status="error", model="x", prompt_version="agent-v1", error="boom")
    db_session.add_all([old, bare])
    db_session.commit()

    trace = build_trace(db_session, old.id)
    assert tuple(trace) == SECTIONS
    for name in ("classification", "plan", "validation", "retries", "citation_verification"):
        assert trace[name]["recorded"] is False
    assert trace["tool_calls"] == [] and trace["retrieval"] == [] and trace["ontology_lookups"] == []
    assert trace["answer_generation"]["recorded"] is True and trace["answer_generation"]["model_requests"] == 3
    assert trace["outcome"]["cited_provision_ids"] == ["ver:45-2019-qh14:2021-01-01#dieu-25"]
    assert trace["outcome"]["evidence_grade"] is None
    coverage = stage_coverage(trace)
    assert coverage["user_request"] and coverage["final_outcome"] and coverage["answer_generation"]
    assert not any(coverage[k] for k in ("query_classification", "research_plan", "tool_calls", "ranking", "retries"))
    markdown = render_markdown(trace)
    assert [line for line in markdown.splitlines() if line.startswith("## ")] == section_titles()
    assert "_Not recorded for this run._" in markdown

    empty = build_trace(db_session, bare.id)
    assert empty["outcome"]["error"] == "boom" and empty["answer_generation"]["recorded"] is False
    assert section_titles()[-1] in render_markdown(empty)


def test_unknown_run_raises_lookup_error(db_session: Session) -> None:
    with pytest.raises(LookupError):
        build_trace(db_session, uuid.uuid4())


def test_api_returns_json_and_markdown_and_404(db_session: Session, retriever: Retriever, settings: Settings) -> None:
    question = f"{QUESTION} ({EMAIL})"
    outcome = researched(db_session, retriever, settings, question)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    response = client.get(f"/runs/{outcome.run_id}/trace")
    assert response.status_code == 200 and response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert list(body) == list(SECTIONS) and body["outcome"]["status"] == "answered"
    assert EMAIL not in response.text and "[redacted:email]" in body["request"]["question"]
    assert client.get(f"/runs/{outcome.run_id}/trace", params={"format": "json"}).json() == body

    response = client.get(f"/runs/{outcome.run_id}/trace", params={"format": "markdown"})
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/markdown")
    assert response.text == render_markdown(build_trace(db_session, outcome.run_id))
    assert EMAIL not in response.text and all(title in response.text for title in section_titles())

    assert client.get(f"/runs/{uuid.uuid4()}/trace").status_code == 404
    assert client.get("/runs/not-a-uuid/trace").status_code == 422
    assert client.get(f"/runs/{outcome.run_id}/trace", params={"format": "pdf"}).status_code == 422


def test_cli_exports_and_lists(
    db_session: Session, retriever: Retriever, settings: Settings, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    outcome = researched(db_session, retriever, settings, f"{QUESTION} ({EMAIL})")

    @contextmanager
    def scope() -> Generator[Session]:
        yield db_session

    monkeypatch.setattr("vietlaw.db.session.session_scope", scope)
    parser = argparse.ArgumentParser()
    add_trace_parser(parser.add_subparsers(dest="command"))

    out = tmp_path / "exports" / "trace.md"
    assert trace_command(parser.parse_args(["trace", str(outcome.run_id), "--out", str(out)]), settings) == 0
    assert out.read_text(encoding="utf-8") == render_markdown(build_trace(db_session, outcome.run_id))
    capsys.readouterr()

    assert trace_command(parser.parse_args(["trace", str(outcome.run_id), "--format", "json"]), settings) == 0
    printed = json.loads(capsys.readouterr().out)
    assert list(printed) == list(SECTIONS) and EMAIL not in json.dumps(printed)

    args = parser.parse_args(["trace", str(outcome.run_id), "--format", "json", "--no-redact"])
    assert trace_command(args, settings) == 0
    assert EMAIL in json.loads(capsys.readouterr().out)["request"]["question"]

    assert trace_command(parser.parse_args(["trace", "--last", "5"]), settings) == 0
    listing = capsys.readouterr().out
    assert str(outcome.run_id) in listing and "answered" in listing and EMAIL not in listing

    assert trace_command(parser.parse_args(["trace", str(uuid.uuid4())]), settings) == 1
    assert trace_command(parser.parse_args(["trace", "nonsense"]), settings) == 2
    assert trace_command(parser.parse_args(["trace"]), settings) == 2
