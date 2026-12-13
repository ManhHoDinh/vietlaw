"""Grounding pipeline, citation resolution, validation layers and review, against PostgreSQL.

Test corpus: small synthetic laws (invented, not real Vietnamese law) shaped like the real gazette texts, plus the
fixtures shared with the ingestion and consolidation tests.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.orm import Session

from tests.integration.test_consolidation import AMENDING_LAW, BASE_LAW
from tests.integration.test_ingestion import NEW_LAW, OLD_LAW
from vietlaw.api.deps import get_db
from vietlaw.api.main import create_app
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, EntityType, FactStatus
from vietlaw.grounding import review
from vietlaw.grounding.citation_parser import parse_citations
from vietlaw.grounding.citation_resolver import CitationResolver, resolve_version
from vietlaw.grounding.metrics import corpus_metrics
from vietlaw.grounding.pipeline import Decision, GroundingPipeline, Stage
from vietlaw.grounding.semantic import LLMSemanticJudge, advise_sync
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.ontology.validation import run_validation
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

pytestmark = pytest.mark.integration
TODAY = dt.date(2026, 11, 28)
BASE_V1 = "ver:3-2015-qh13:2016-01-01"
DECREE_V = "ver:7-2016-nd-cp:2016-03-01"

# A decree that cites the base law in every way the resolver distinguishes (synthetic).
CITING_DECREE = """\
CHÍNH PHỦ
Số: 7/2016/NĐ-CP
NGHỊ ĐỊNH
QUY ĐỊNH CHI TIẾT LUẬT THỬ NGHIỆM HỢP NHẤT
Căn cứ Luật Thử nghiệm hợp nhất số 3/2015/QH13;
Chính phủ ban hành Nghị định quy định chi tiết Luật Thử nghiệm hợp nhất.
Điều 1. Phạm vi điều chỉnh
Nghị định này quy định chi tiết một số điều của Luật Thử nghiệm hợp nhất về:
1. Thời gian nghỉ theo khoản 1 Điều 2.
2. Nghề nặng nhọc theo điểm b khoản 2 Điều 2.
Điều 2. Áp dụng
1. Thời gian nghỉ quy định tại khoản 1 Điều 2 của Luật Thử nghiệm hợp nhất.
2. Người lao động quy định tại điểm b khoản 2 Điều 2 của Luật số 3/2015/QH13.
3. Trường hợp quy định tại khoản 9 Điều 2 của Luật số 3/2015/QH13.
4. Trường hợp quy định tại Điều 99 của Luật số 3/2015/QH13.
5. Trường hợp quy định tại Điều 5 của Luật số 999/2015/QH13.
6. Người sử dụng lao động thực hiện theo khoản 1 Điều này.
Điều 3. Hiệu lực thi hành
Nghị định này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2016.
Nghị định này được ban hành ngày 15 tháng 01 năm 2016.
"""

LOCAL_NO_ISSUER = """\
Số: 01/2024/QĐ-UBND
QUYẾT ĐỊNH
VỀ GIỜ LÀM VIỆC MÙA HÈ
Điều 1. Giờ làm việc
Áp dụng giờ làm việc mùa hè.
Điều 2. Hiệu lực thi hành
Quyết định này có hiệu lực thi hành từ ngày 01 tháng 5 năm 2024.
"""


def _raw(text: str, name: str = "law.txt", url: str | None = "https://example.test/law") -> RawInput:
    return RawInput(MANUAL_SOURCE_ID, [RawPart(text.encode(), MediaType.TEXT, name, url)], source_url=url)


@pytest.fixture
def pipeline(db_session: Session, tmp_path: Path) -> GroundingPipeline:
    ensure_default_sources(db_session)
    return GroundingPipeline(db_session, RawStore(tmp_path / "raw"), today=TODAY)


@pytest.fixture
def corpus(db_session: Session, pipeline: GroundingPipeline) -> Session:
    for text in (BASE_LAW, CITING_DECREE):
        report = pipeline.run(_raw(text), actor="test")
        assert report.stored is not None
    db_session.commit()
    return db_session


def _mention(session: Session, provision_path: str, raw_contains: str) -> m.CitationMention:
    rows = session.scalars(sa.select(m.CitationMention).where(
        m.CitationMention.from_provision_id == f"{DECREE_V}#{provision_path}")).all()  # fmt: skip
    matches = [r for r in rows if raw_contains in r.raw_text]
    assert matches, [r.raw_text for r in rows]
    return matches[0]


def _selected(session: Session, mention_id: str) -> m.CitationResolution | None:
    return session.scalar(sa.select(m.CitationResolution).where(
        m.CitationResolution.mention_id == mention_id, m.CitationResolution.selected))  # fmt: skip


# --- Pipeline ----------------------------------------------------------------------------------------------
def test_dry_run_runs_every_stage_and_writes_nothing(db_session: Session, pipeline: GroundingPipeline) -> None:
    report = pipeline.run(_raw(CITING_DECREE), actor="test", dry_run=True)
    db_session.rollback()
    assert [s.stage for s in report.stages] == list(Stage)
    assert report.stages[-1].status == "skipped"
    assert {(d.entity, d.decision) for d in report.decisions} >= {("work", Decision.NEW), ("document", Decision.NEW)}
    assert report.citation_outcomes.get("resolved", 0) >= 1  # self-citations resolve against the unsaved document
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalDocument)) == 0
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.SourceObservation)) == 0


def test_store_records_provenance_observation_and_citations(corpus: Session) -> None:
    document = corpus.get(m.LegalDocument, "doc:manual:7-2016-nd-cp")
    assert document is not None and document.source_url == "https://example.test/law" and document.raw_hash
    assert document.extra["grounding"]["pipeline_version"] == "grounding-v1"
    observation = corpus.scalar(sa.select(m.SourceObservation).where(
        m.SourceObservation.legal_document_id == document.id))  # fmt: skip
    assert observation is not None and observation.fetched_at is not None and observation.raw_hash
    mention = _mention(corpus, "dieu-2/khoan-2", "điểm b khoản 2 Điều 2")
    assert mention.parser_version == "citation-parser-v1" and mention.resolver_version == "citation-resolver-v1"
    assert mention.raw_text == "điểm b khoản 2 Điều 2 của Luật số 3/2015/QH13"  # the raw string is kept


def test_missing_source_identifier_is_reported(pipeline: GroundingPipeline, db_session: Session) -> None:
    report = pipeline.run(_raw(BASE_LAW, url=None), actor="test", dry_run=True)
    db_session.rollback()
    assert "MISSING_SOURCE_ID" in {i.code for i in report.issues}


def test_uncertain_identity_is_never_merged(pipeline: GroundingPipeline, db_session: Session) -> None:
    report = pipeline.run(_raw(LOCAL_NO_ISSUER), actor="test")
    db_session.commit()
    assert any(d.entity == "work" and d.decision is Decision.UNCERTAIN for d in report.decisions)
    assert report.blocked and report.stored is not None
    document = db_session.get(m.LegalDocument, report.stored.document_id)
    assert document is not None and document.legal_work_id is None and document.needs_review
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalWork)) == 0


def test_duplicate_source_and_shared_titles(pipeline: GroundingPipeline, db_session: Session) -> None:
    pipeline.run(_raw(OLD_LAW), actor="test")
    again = pipeline.run(_raw(OLD_LAW), actor="test", dry_run=True)
    assert ("document", Decision.DUPLICATE) in {(d.entity, d.decision) for d in again.decisions}
    newer = pipeline.run(_raw(NEW_LAW), actor="test", dry_run=True)  # same title "Luật Thử nghiệm", new number
    assert ("work", Decision.NEW) in {(d.entity, d.decision) for d in newer.decisions}
    assert "TITLE_SHARED" in {i.code for i in newer.issues}
    db_session.rollback()


def test_parse_failure_stops_before_store(pipeline: GroundingPipeline, db_session: Session) -> None:
    report = pipeline.run(_raw("   \n  "), actor="test")
    assert report.stages[-1].status == "skipped" and report.stored is None
    assert any(i.code == "STAGE_FAILED" for i in report.issues)
    db_session.rollback()


# --- Resolution outcomes on the stored corpus --------------------------------------------------------------
@pytest.mark.parametrize(
    ("path", "raw", "outcome", "target"),
    [
        ("dieu-2/khoan-1", "khoản 1 Điều 2 của Luật Thử nghiệm", CitationOutcome.RESOLVED, f"{BASE_V1}#dieu-2/khoan-1"),
        ("dieu-2/khoan-2", "điểm b khoản 2 Điều 2", CitationOutcome.RESOLVED, f"{BASE_V1}#dieu-2/khoan-2/diem-b"),
        ("dieu-2/khoan-3", "khoản 9 Điều 2", CitationOutcome.PARTIALLY_RESOLVED, None),
        ("dieu-2/khoan-4", "Điều 99", CitationOutcome.INVALID, None),
        ("dieu-2/khoan-5", "Điều 5 của Luật số 999/2015/QH13", CitationOutcome.UNRESOLVED, None),
        ("dieu-2/khoan-6", "khoản 1 Điều này", CitationOutcome.RESOLVED, f"{DECREE_V}#dieu-2/khoan-1"),
        # Bare references under "... quy định chi tiết ... Luật Thử nghiệm hợp nhất về:". Khoản 2 Điều 2 has no
        # point b in the decree, so it belongs to the named law; khoản 1 Điều 2 exists in both: ambiguous.
        ("dieu-1/khoan-2", "điểm b khoản 2 Điều 2", CitationOutcome.RESOLVED, f"{BASE_V1}#dieu-2/khoan-2/diem-b"),
        ("dieu-1/khoan-1", "khoản 1 Điều 2", CitationOutcome.AMBIGUOUS, None),
    ],
)  # fmt: skip
def test_resolution_outcomes(
    corpus: Session, path: str, raw: str, outcome: CitationOutcome, target: str | None
) -> None:
    mention = _mention(corpus, path, raw)
    assert mention.outcome is outcome, mention.normalized["reasons"]
    chosen = _selected(corpus, mention.id)
    assert (chosen.target_entity_id if chosen else None) == target


def test_missing_clause_is_never_silently_mapped(corpus: Session) -> None:
    mention = _mention(corpus, "dieu-2/khoan-3", "khoản 9 Điều 2")
    candidates = corpus.scalars(sa.select(m.CitationResolution).where(
        m.CitationResolution.mention_id == mention.id)).all()  # fmt: skip
    assert [c.target_path for c in candidates] == ["dieu-2"]  # nearest existing provision offered for review...
    assert not candidates[0].selected and candidates[0].status is FactStatus.CANDIDATE  # ...but not selected
    assert any("nearest existing provision is dieu-2" in r for r in candidates[0].reasons)


def test_confidence_and_certification(corpus: Session) -> None:
    by_number = _selected(corpus, _mention(corpus, "dieu-2/khoan-2", "điểm b khoản 2 Điều 2").id)
    by_context = _selected(corpus, _mention(corpus, "dieu-1/khoan-2", "điểm b khoản 2 Điều 2").id)
    assert by_number is not None and by_number.status is FactStatus.VALIDATED and by_number.confidence >= 0.9
    # Inferred from context: right answer, but not certified without review.
    assert by_context is not None and by_context.status is FactStatus.CANDIDATE and by_context.confidence < 0.9


def test_historical_amended_and_repealed_citations(corpus: Session, pipeline: GroundingPipeline) -> None:
    pipeline.run(_raw(AMENDING_LAW), actor="test")  # consolidates the base law from 2027-07-01
    corpus.commit()
    resolver = CitationResolver(corpus)

    def resolve(text: str, day: dt.date):  # type: ignore[no-untyped-def]
        return resolver.resolve(parse_citations(text)[0], None, as_of=day)

    historical = resolve("khoản 1 Điều 2 của Luật số 3/2015/QH13", dt.date(2020, 1, 1))
    assert historical.selected is not None and historical.selected.target_id == f"{BASE_V1}#dieu-2/khoan-1"
    current = resolve("khoản 1 Điều 2 của Luật số 3/2015/QH13", dt.date(2028, 1, 1))
    assert current.selected is not None and current.selected.target_id.startswith("ver:3-2015-qh13:2027-07-01#")
    # Repealed by the amendment: on a later date the clause is gone; the old text is offered, not selected.
    repealed = resolve("khoản 3 Điều 2 của Luật số 3/2015/QH13", dt.date(2028, 1, 1))
    assert repealed.outcome is CitationOutcome.PARTIALLY_RESOLVED and repealed.selected is None
    assert any(c.target_id == f"{BASE_V1}#dieu-2/khoan-3" for c in repealed.candidates)
    # Inserted by the amendment: before it takes effect, khoản 2a must not resolve to the future text.
    early = resolve("khoản 2a Điều 2 của Luật số 3/2015/QH13", dt.date(2020, 1, 1))
    assert early.outcome is CitationOutcome.PARTIALLY_RESOLVED and early.selected is None


def test_shared_titles_resolve_by_date_or_stay_ambiguous(pipeline: GroundingPipeline, db_session: Session) -> None:
    pipeline.run(_raw(OLD_LAW), actor="test")
    pipeline.run(_raw(NEW_LAW), actor="test")  # same title; replaces the old law on 2021-01-01
    resolver = CitationResolver(db_session)
    citation = parse_citations("Điều 1 của Luật Thử nghiệm")[0]
    old = resolver.resolve(citation, None, as_of=dt.date(2015, 1, 1))
    new = resolver.resolve(citation, None, as_of=dt.date(2022, 1, 1))
    assert old.selected is not None and old.selected.target_id == "ver:1-2010-qh12:2011-01-01#dieu-1"
    assert new.selected is not None and new.selected.target_id == "ver:2-2020-qh14:2021-01-01#dieu-1"
    assert not new.certified  # chosen by date among same-titled works: a candidate for review
    before_both = resolver.resolve(citation, None, as_of=dt.date(2009, 1, 1))
    assert before_both.outcome is CitationOutcome.AMBIGUOUS and before_both.selected is None
    db_session.rollback()


# --- Review workflow ---------------------------------------------------------------------------------------
def test_review_approve_reject_correct_with_audit(corpus: Session) -> None:
    queue = review.queue(corpus)
    assert queue and all(item.outcome != "" for item in queue)
    partial = _mention(corpus, "dieu-2/khoan-3", "khoản 9 Điều 2")
    candidate = corpus.scalars(sa.select(m.CitationResolution).where(
        m.CitationResolution.mention_id == partial.id)).one()  # fmt: skip
    review.reject(corpus, candidate.id, actor="reviewer", note="khoản 9 does not exist; not Điều 2 as a whole")
    assert candidate.status is FactStatus.REJECTED and candidate.reviewed_by == "reviewer"

    with pytest.raises(review.ReviewError, match="needs a note"):
        review.correct(corpus, partial.id, target_type=EntityType.PROVISION, target_id=f"{BASE_V1}#dieu-2/khoan-2",
                       target_path="dieu-2/khoan-2", actor="reviewer", note=" ")  # fmt: skip
    corrected = review.correct(corpus, partial.id, target_type=EntityType.PROVISION,
                               target_id=f"{BASE_V1}#dieu-2/khoan-2", target_path="dieu-2/khoan-2",
                               actor="reviewer", note="typo in the decree: khoản 2 is meant")  # fmt: skip
    assert corrected.selected and corrected.status is FactStatus.VALIDATED and corrected.method.value == "manual"

    ambiguous = _mention(corpus, "dieu-1/khoan-1", "khoản 1 Điều 2")
    assert _selected(corpus, ambiguous.id) is None
    base_candidate = corpus.scalars(sa.select(m.CitationResolution).where(
        m.CitationResolution.mention_id == ambiguous.id,
        m.CitationResolution.target_entity_id == f"{BASE_V1}#dieu-2/khoan-1")).one()  # fmt: skip
    review.approve(corpus, base_candidate.id, actor="reviewer", note="Điều 1 names the base law")
    assert base_candidate.status is FactStatus.VALIDATED and base_candidate.selected
    actions = corpus.scalars(sa.select(m.AuditLog.action).where(m.AuditLog.actor == "reviewer")).all()
    assert sorted(actions) == ["citation.approved", "citation.corrected", "citation.rejected"]

    # Re-running the resolver keeps reviewed decisions.
    stats = resolve_version(corpus, DECREE_V)
    assert stats.skipped_reviewed >= 2
    assert _selected(corpus, partial.id) is not None and _selected(corpus, partial.id).method.value == "manual"  # type: ignore[union-attr]


# --- Validation layers -------------------------------------------------------------------------------------
def test_citation_rules_pass_on_the_corpus_and_catch_tampering(corpus: Session) -> None:
    report = run_validation(corpus, layer="citation")
    assert {r.rule_id for r in report.rules} >= {"V-C2", "V-C3", "V-C4", "V-C5"}
    assert report.ok, [v.message for r in report.rules for v in r.violations]
    resolved = _selected(corpus, _mention(corpus, "dieu-2/khoan-2", "điểm b khoản 2 Điều 2").id)
    assert resolved is not None
    resolved.target_path = "dieu-2/khoan-1"  # silently pointing the citation elsewhere
    resolved.confidence = 0.5  # and certified with low confidence
    corpus.flush()
    found = {r.rule_id: r.count for r in run_validation(corpus, ["V-C2", "V-C5"]).rules}
    assert found == {"V-C2": 1, "V-C5": 1}


def test_layers_are_ordered_and_named(corpus: Session) -> None:
    layers = [r.layer for r in run_validation(corpus).rules]
    order = ["structural", "referential", "temporal", "citation", "provenance"]
    assert [layer for layer in order if layer in layers] == sorted(set(layers), key=order.index)


# --- Semantic (LLM) validation is advisory only ------------------------------------------------------------
def test_semantic_advice_never_changes_a_decision(corpus: Session) -> None:
    def verdict(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name,
                                                 {"verdict": "supports", "rationale": "same subject"})])  # fmt: skip

    before = {r.id: (r.status, r.selected) for r in corpus.scalars(sa.select(m.CitationResolution))}
    done = advise_sync(corpus, LLMSemanticJudge(FunctionModel(verdict)), limit=5, model_name="test")
    assert done >= 1
    after = {r.id: (r.status, r.selected) for r in corpus.scalars(sa.select(m.CitationResolution))}
    assert after == before
    advised = corpus.scalars(sa.select(m.CitationResolution)).all()
    assert any(any(x.startswith("semantic (advisory, test): supports") for x in r.reasons) for r in advised)


# --- Metrics and API ---------------------------------------------------------------------------------------
def test_corpus_metrics(corpus: Session) -> None:
    metrics = corpus_metrics(corpus)
    assert metrics["mentions"] > 0 and metrics["certified"] > 0
    assert set(metrics["by_outcome"]) >= {"resolved", "partially_resolved", "invalid", "unresolved"}


@pytest.fixture
def client(corpus: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, admin_api_token="t", raw_store_dir=tmp_path / "raw")  # pyright: ignore[reportCallIssue]
    app = create_app(settings, health_checks=[])

    def override_db() -> Iterator[Session]:
        yield corpus

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


def test_api(client: TestClient) -> None:
    mentions = client.get("/citations/mentions", params={"provision_id": f"{DECREE_V}#dieu-2/khoan-3"}).json()
    assert mentions[0]["outcome"] == "partially_resolved" and mentions[0]["resolutions"][0]["reasons"]
    assert client.get("/review/citations").status_code == 200
    resolution_id = mentions[0]["resolutions"][0]["id"]
    body = {"resolution_id": resolution_id, "note": "wrong"}
    assert client.post("/admin/review/reject", json=body).status_code == 401
    rejected = client.post("/admin/review/reject", json=body, headers={"Authorization": "Bearer t"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    dry = client.post(
        "/admin/ground",
        headers={"Authorization": "Bearer t"},
        files={"file": ("law.txt", OLD_LAW.encode(), "text/plain")},
        data={"dry_run": "true"},
    )
    assert dry.status_code == 200 and dry.json()["stored"] is None
    assert [s for s in dry.json()["stages"]] == [s.value for s in Stage]
