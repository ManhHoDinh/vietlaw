"""The M7 suites end to end on the small synthetic corpus (two versions of one law), with scripted models.

This is also the regression suite for the evaluators themselves: every number here is fixed by the corpus and the
script, so an evaluator that starts scoring differently fails a test instead of shifting a report.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW, TODAY, raw_input
from tests.integration.test_research_agent import (
    NEW_ARTICLE,
    NEW_CLAUSE,
    OLD_ARTICLE,
    abstain,
    answer,
    call,
    final,
    scripted,
    search,
)
from vietlaw.config import Settings
from vietlaw.eval import benchmark, suites
from vietlaw.eval.benchmark import Example
from vietlaw.eval.faults import FAULTS, verifier_faults
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.index import build_index, release_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.retrieval.pipeline import PRESETS, RetrievalPipeline
from vietlaw.retrieval.search import Retriever
from vietlaw.sources.registry import ensure_default_sources

pytestmark = pytest.mark.integration

NEW_VERSION, OLD_VERSION = NEW_ARTICLE.split("#")[0], OLD_ARTICLE.split("#")[0]
QUOTE = "Người lao động được nghỉ 14 ngày"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        qdrant_collection_prefix="m7_chunks",
        qdrant_production_alias="m7_prod",
        agent_timeout_seconds=30,
        agent_planner="rules",
    )


@pytest.fixture
def store(db_session: Session, tmp_path: Path, settings: Settings) -> Iterator[QdrantClient]:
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
    yield qdrant
    qdrant.close()


def example(id_: str, category: str, query: str, **fields: Any) -> Example:
    return Example.model_validate({"id": id_, "split": "dev", "category": category, "query": query, **fields})


def lookup() -> Example:
    return example(
        "ok-1", "semantic_search", "Người lao động được nghỉ bao nhiêu ngày?",
        expected_provisions={NEW_ARTICLE: 2}, expected_clauses=[NEW_CLAUSE],
        expected_evidence=[{"provision_id": NEW_CLAUSE, "quote": QUOTE}],
        expected_answer_facts=[["14 ngày"]],
        citation_requirements={"must_cite": [NEW_ARTICLE], "must_not_cite_as_applicable": [OLD_VERSION]},
        expect_status=["answered", "partial"],
    )  # fmt: skip


def test_data_quality_and_temporal_suites_on_a_known_store(db_session: Session, store: QdrantClient) -> None:
    data = suites.data_quality(db_session)
    assert data.metrics["provisions_with_text"].value == 1.0
    assert data.metrics["articles_in_released_index"].value == 1.0
    assert data.metrics["versions_with_source_document"].value == 1.0
    work = "work:1-2010-qh12"
    cases = [
        {"id": "t1", "work_id": work, "date": "2015-06-01", "expected_status": "in_force",
         "expected_version": OLD_VERSION},
        {"id": "t2", "work_id": work, "date": "2010-06-01", "expected_status": "not_yet_effective",
         "expected_version": None},
        {"id": "t3", "work_id": work, "date": "2015-06-01", "expected_status": "no_longer_in_force",
         "expected_version": None},  # a wrong label: the suite must report it, not absorb it
    ]  # fmt: skip
    temporal = suites.temporal_reasoning(db_session, cases)
    assert temporal.metrics["status_accuracy"].value == pytest.approx(2 / 3)
    assert [failure["id"] for failure in temporal.failures] == ["t3"]


def test_ontology_suite_scores_relationships_against_gold(db_session: Session, store: QdrantClient) -> None:
    gold = [
        {"id": "r1", "source": "doc:manual:2-2020-qh14", "type": "replaces", "target": "work:1-2010-qh12",
         "present": True, "where": "Điều 2"},
        {"id": "r2", "source": "doc:manual:1-2010-qh12", "type": "replaces", "target": "work:2-2020-qh14",
         "present": False, "where": "reverse"},
        {"id": "r3", "source": "doc:manual:2-2020-qh14", "type": "amends", "target": "work:9-1999-qh10",
         "present": True, "where": "not in the text"},
    ]  # fmt: skip
    stored = suites.ontology_quality(db_session, relationships_gold=gold, entity_rows=[("q", True, False)])
    assert stored.metrics["provision_hierarchy_consistency"].value == 1.0
    assert stored.metrics["relationship_traps_avoided"].value == 1.0
    assert stored.metrics["relationship_recall"].n == 2
    assert stored.metrics["relationship_recall"].value in (0.0, 0.5)  # r3 is never found
    assert "relationship_missing" in {failure["kind"] for failure in stored.failures}
    assert stored.metrics["works"].better == "info"  # a count is context, never a quality score
    assert stored.metrics["entity_resolution_accuracy"].value == 1.0


def test_retrieval_suite_scores_and_classifies_failures(db_session: Session, store: QdrantClient) -> None:
    pipeline = RetrievalPipeline(db_session, qdrant=store, embedder=HashingEmbedder(), config=PRESETS["R4"],
                                 today=TODAY)  # fmt: skip
    missing = example("miss-1", "semantic_search", "thời gian nghỉ ngày",
                      expected_provisions={f"{NEW_VERSION}#dieu-99": 2})  # fmt: skip
    result = suites.retrieval_quality(db_session, [lookup(), missing], pipeline)
    rows = {row["id"]: row for row in result.details["rows"]}
    assert rows["ok-1"]["failure"] is None and rows["ok-1"]["metrics"]["recall@5"] == 1.0
    assert rows["miss-1"]["failure"] == "not_retrieved"
    assert result.metrics["recall@5"].value == 0.5 and result.metrics["recall@5"].n == 2
    assert result.metrics["leakage@5"].value == 0.0  # the 2010 version never surfaces for a current question
    assert result.details["failure_kinds"] == {"not_retrieved": 1}


def test_verifier_detects_every_injected_fault(db_session: Session, store: QdrantClient) -> None:
    result = verifier_faults(db_session, [lookup()])
    assert result.metrics["clean_answers_accepted"].value == 1.0
    injected = result.details["injected"]
    assert injected["fabricated_quote"] == 1 and injected["cited_before_in_force"] == 1
    for name in FAULTS:
        if injected[name]:
            assert result.metrics[f"detected_{name}"].value == 1.0, name
    # The ablation: with a check ignored its faults are returned; with it on, none are.
    assert result.metrics["faulty_answers_returned_temporal_off"].value == 1.0
    assert result.metrics["faulty_answers_returned_temporal_on"].value == 0.0
    assert result.metrics["faulty_answers_returned_citation_off"].value == 1.0
    assert result.metrics["faulty_answers_returned_citation_on"].value == 0.0


def test_agent_and_end_to_end_suites_with_a_scripted_model(
    db_session: Session, store: QdrantClient, settings: Settings
) -> None:
    retriever = Retriever(db_session, qdrant=store, embedder=HashingEmbedder(), today=TODAY)
    unanswerable = example("abs-1", "out_of_scope", "Giá vàng tuần tới thế nào?", expected_abstention=True,
                           expect_status=["abstained"])  # fmt: skip
    good = scripted(search(), final(answer()))
    out = suites.agent_quality(db_session, [lookup()], settings=settings, retriever=retriever, today=TODAY, model=good)
    agent, e2e = out["agent"], out["end_to_end"]
    assert e2e.metrics["pass_rate"].value == 1.0 and e2e.failures == []
    assert agent.metrics["citation_precision"].value == 1.0 and agent.metrics["citation_recall"].value == 1.0
    assert agent.metrics["answer_correctness"].value == 1.0
    assert agent.metrics["research_completeness"].value == 1.0  # the search returned the answering article
    assert agent.metrics["hallucinated_citation_rate"].value == 0.0
    assert agent.metrics["tool_calls_per_case"].value == 1.0

    # The same script on an unanswerable question: it answers where it should abstain.
    out = suites.agent_quality(db_session, [unanswerable], settings=settings, retriever=retriever, today=TODAY,
                               model=scripted(search(), final(answer())))  # fmt: skip
    assert out["end_to_end"].metrics["pass_rate"].value == 0.0
    assert out["end_to_end"].failures[0]["kind"] == "answered_unanswerable"
    assert out["agent"].metrics["answered_unanswerable_rate"].value == 1.0
    assert out["agent"].metrics["abstention_recall"].value == 0.0

    # Abstaining on an answerable question fails end to end and counts against abstention precision.
    out = suites.agent_quality(db_session, [lookup()], settings=settings, retriever=retriever, today=TODAY,
                               model=scripted(search(), final(abstain())))  # fmt: skip
    assert out["end_to_end"].metrics["pass_rate"].value == 0.0
    assert out["end_to_end"].failures[0]["kind"].startswith("abstained_wrongly")
    assert out["agent"].metrics["abstention_precision"].value == 0.0
    assert (
        out["agent"].metrics["citation_recall"].value == 0.0 and out["agent"].metrics["answer_correctness"].value == 0.0
    )


def test_a_missing_fact_fails_end_to_end_even_with_the_right_citation(
    db_session: Session, store: QdrantClient, settings: Settings
) -> None:
    retriever = Retriever(db_session, qdrant=store, embedder=HashingEmbedder(), today=TODAY)
    case = lookup().model_copy(update={"expected_answer_facts": [["14 ngày"], ["hưởng nguyên lương"]]})
    out = suites.agent_quality(db_session, [case], settings=settings, retriever=retriever, today=TODAY,
                               model=scripted(call("get_provision", provision_id=NEW_CLAUSE), final(answer())))  # fmt: skip  # noqa: E501
    assert out["agent"].metrics["answer_correctness"].value == 0.5
    assert out["end_to_end"].failures[0]["kind"] == "missing_fact"


def test_gold_validation_catches_bad_ids_and_inexact_quotes(db_session: Session, store: QdrantClient) -> None:
    assert benchmark.validate_against_store(db_session, [lookup()]) == []
    broken = lookup().model_copy(update={
        "expected_provisions": {f"{NEW_VERSION}#dieu-77": 2},
        "expected_evidence": [benchmark.EvidenceExpectation(provision_id=NEW_CLAUSE, quote="được nghỉ 15 ngày")],
    })  # fmt: skip
    problems = benchmark.validate_against_store(db_session, [broken])
    assert any("no provision" in problem for problem in problems)
    assert any("quote not verbatim" in problem for problem in problems)


def test_reference_date_is_fixed() -> None:
    assert dt.date(2026, 11, 29) == benchmark.REFERENCE_DATE
