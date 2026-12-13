"""The update workflow end to end on the synthetic laws: Luật 1/2010 is in production, then Luật 2/2020
(which replaces it from 2021-01-01) is discovered, proposed, approved, and rolled back."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW, TODAY, raw_input
from vietlaw.api.deps import get_db
from vietlaw.api.main import create_app
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import (
    ChangeKind,
    IndexStatus,
    MonitoringStatus,
    UpdateJobStatus,
    VersionStatus,
    WorkflowStage,
)
from vietlaw.eval.retrieval import EvalQuery
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, RawInput, RawPart
from vietlaw.legal.temporal import version_in_force
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest
from vietlaw.sources import congbao
from vietlaw.sources.registry import ensure_default_sources
from vietlaw.update import monitor
from vietlaw.update.gates import GateResult, ValidationReport
from vietlaw.update.service import UpdateError, UpdateService

pytestmark = pytest.mark.integration

OLD_VERSION = "ver:1-2010-qh12:2011-01-01"
NEW_VERSION = "ver:2-2020-qh14:2021-01-01"
QUERIES = [
    # No date: answered by the old law today, so the update makes this expectation outdated.
    EvalQuery("current", "lookup", "người lao động được nghỉ bao nhiêu ngày", {f"{OLD_VERSION}#dieu-1": 2}),
    # Pinned to 2015: still answered by the old law after the update.
    EvalQuery("history", "historical", "thời gian nghỉ", {f"{OLD_VERSION}#dieu-1": 2}, dt.date(2015, 6, 1)),
]


@pytest.fixture
def qdrant() -> Iterator[QdrantClient]:
    client = QdrantClient(":memory:")
    yield client
    client.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        qdrant_collection_prefix="update_chunks",
        qdrant_production_alias="update_prod",
        update_impact_eval_files=[],
        update_regression_queries=tmp_path / "none.jsonl",
    )


@pytest.fixture
def service(db_session: Session, qdrant: QdrantClient, settings: Settings, tmp_path: Path) -> UpdateService:
    """Luật 1/2010 ingested and released; an update service ready to process what comes next."""
    ensure_default_sources(db_session)
    store = RawStore(tmp_path / "raw")
    IngestionService(db_session, store, today=TODAY).ingest(raw_input(OLD_LAW), actor="test")
    report = build_index(db_session, qdrant, HashingEmbedder(), settings, actor="test")
    release_index(db_session, qdrant, settings, report.index_version_id, actor="test")
    db_session.commit()
    clear_stats_cache()
    return UpdateService(
        db_session, store, qdrant, HashingEmbedder(), settings, today=TODAY, regression_queries=QUERIES
    )


def _top_text(session: Session, qdrant: QdrantClient, query: str = "người lao động được nghỉ") -> str:
    retriever = Retriever(session, qdrant=qdrant, embedder=HashingEmbedder(), today=TODAY)
    hits = retriever.search(SearchRequest(query, top_k=3, mode=SearchMode.HYBRID)).hits
    return hits[0].text if hits else ""


def _collections(qdrant: QdrantClient) -> int:
    return len(qdrant.get_collections().collections)


def _gate(job: m.UpdateJob, name: str) -> dict[str, Any]:
    assert job.validation_report is not None
    return next(g for g in job.validation_report["gates"] if g["name"] == name)


def test_new_document_is_proposed_without_touching_production(
    service: UpdateService, db_session: Session, qdrant: QdrantClient
) -> None:
    before = released_index(db_session)
    assert before is not None
    job = service.propose(raw_input(NEW_LAW), actor="monitor", discovered_url="https://example.test/new")
    db_session.commit()

    assert job.status is UpdateJobStatus.AWAITING_APPROVAL and job.change_kind is ChangeKind.NEW_DOCUMENT
    assert job.new_hash is not None and job.input is not None and job.discovered_url == "https://example.test/new"
    # Nothing was applied: no new document or version, the old version still open, the same index in production.
    assert db_session.get(m.LegalDocument, "doc:manual:2-2020-qh14") is None
    assert db_session.get(m.LegalVersion, NEW_VERSION) is None
    old = db_session.get(m.LegalVersion, OLD_VERSION)
    assert old is not None and old.valid_to is None
    assert db_session.scalars(sa.select(m.IndexVersion.id)).all() == [before.id]
    assert _collections(qdrant) == 1
    assert "12 ngày" in _top_text(db_session, qdrant)

    impact = job.impact_report
    assert impact is not None and impact["version_id"] == NEW_VERSION
    # Incremental: only the new law's text is encoded; the old law's chunks keep their vectors and only get a
    # new payload (their version now ends on 2021-01-01).
    index = impact["index"]
    assert index["changes"] == {"unchanged": 0, "payload_updated": 2, "added_reused": 0, "added_encoded": 2}
    assert (index["embeddings_generated"], index["vectors_copied_from_parent"]) == (2, 2)
    assert (index["chunks_of_new_version"], index["chunks_leaving_current_law"]) == (2, 2)
    assert [c["version_id"] for c in impact["closed_versions"]] == [OLD_VERSION]
    assert impact["closed_versions"][0]["valid_to"] == "2021-01-01"
    assert impact["provision_diff"][0]["counts"]["modified"] == 2
    assert impact["predicted"]["versions"] == [OLD_VERSION]  # known before staging, from the text alone
    assert job.diff is not None and job.diff["levels"]["version"] == "replaced"
    assert {v["version_id"]: v["class"] for v in job.diff["versions"]} == {NEW_VERSION: "new", OLD_VERSION: "replaced"}
    assert job.plan_fingerprint is not None and job.stage is WorkflowStage.APPROVAL

    assert job.validation_report is not None and job.validation_report["passed"] is True
    statuses = {g["name"]: g["status"] for g in job.validation_report["gates"]}
    assert statuses == {
        "parsing": "passed", "ontology_validation": "passed", "grounding": "passed", "citation_validation": "passed",
        "citation_lookup": "passed", "temporal": "passed", "change_review": "passed", "consistency": "passed",
        "smoke_retrieval": "passed", "retrieval_regression": "passed", "agent_regression": "skipped",
    }  # fmt: skip
    regression = _gate(job, "retrieval_regression")["data"]
    assert regression["excluded"] == ["current"] and regression["queries"] == 1
    audit = db_session.scalars(sa.select(m.AuditLog.action).where(m.AuditLog.update_job_id == job.id)).all()
    assert audit == ["update.proposed"]


def test_approve_releases_and_rollback_restores(
    service: UpdateService, db_session: Session, qdrant: QdrantClient
) -> None:
    original = released_index(db_session)
    assert original is not None
    job = service.propose(raw_input(NEW_LAW), actor="monitor")
    db_session.commit()

    service.approve(job.id, actor="reviewer", note="checked against the gazette")
    db_session.commit()
    clear_stats_cache()
    assert job.status is UpdateJobStatus.RELEASED
    assert (job.approved_by, job.approval_note) == ("reviewer", "checked against the gazette")
    assert job.proposed_version_id == NEW_VERSION and job.previous_version_id == OLD_VERSION
    assert job.discovered_document_id == "doc:manual:2-2020-qh14"
    current = released_index(db_session)
    assert current is not None and current.id == job.staged_index_version_id != original.id
    assert current.parent_index_version_id == original.id and current.evaluation_report is not None
    db_session.refresh(original)
    assert original.status is IndexStatus.RETIRED
    old = db_session.get(m.LegalVersion, OLD_VERSION)
    assert old is not None and old.valid_to == dt.date(2021, 1, 1)
    assert "14 ngày" in _top_text(db_session, qdrant)
    with pytest.raises(UpdateError, match="only proposals awaiting approval"):
        service.approve(job.id, actor="reviewer")

    service.rollback(job.id, actor="reviewer", note="wrong effective date")
    db_session.commit()
    clear_stats_cache()
    assert job.status is UpdateJobStatus.ROLLED_BACK
    restored = released_index(db_session)
    assert restored is not None and restored.id == original.id
    db_session.refresh(current)
    assert current.status is IndexStatus.ROLLED_BACK
    assert old.valid_to is None  # the replaced law is current again
    new = db_session.get(m.LegalVersion, NEW_VERSION)
    assert new is not None and new.status is VersionStatus.DRAFT  # kept, not deleted
    assert version_in_force(db_session, new.legal_work_id, TODAY) is None
    assert "12 ngày" in _top_text(db_session, qdrant)
    actions = db_session.scalars(
        sa.select(m.AuditLog.action).where(m.AuditLog.update_job_id == job.id).order_by(m.AuditLog.id)
    ).all()
    assert actions == ["update.proposed", "update.released", "update.rolled_back"]
    with pytest.raises(UpdateError, match="only a released update"):
        service.rollback(job.id, actor="reviewer")


def test_duplicate_and_metadata_only_changes_are_skipped(service: UpdateService, db_session: Session) -> None:
    duplicate = service.propose(raw_input(OLD_LAW), actor="monitor")
    assert duplicate.status is UpdateJobStatus.SKIPPED_DUPLICATE
    assert duplicate.change_kind is ChangeKind.DUPLICATE_DOCUMENT and duplicate.diff is None
    assert duplicate.previous_document_id == "doc:manual:1-2010-qh12"

    hinted = service.propose(raw_input(OLD_LAW, hints={"effective_date": "01/02/2011"}), actor="monitor")
    assert hinted.status is UpdateJobStatus.SKIPPED_DUPLICATE and hinted.change_kind is ChangeKind.METADATA_ONLY
    assert hinted.diff is not None and hinted.diff["metadata"] == {
        "class": "modified", "fields": {"effective_date": {"stored": None, "source": "01/02/2011"}}
    }  # fmt: skip
    assert hinted.diff["document"]["class"] == "unchanged"
    assert hinted.impact_report is not None and hinted.impact_report["index"]["embeddings_generated"] == 0
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.IndexVersion)) == 1


def test_changed_text_under_a_known_number_is_reported_not_applied(service: UpdateService, db_session: Session) -> None:
    job = service.propose(raw_input(OLD_LAW.replace("nghỉ 12 ngày", "nghỉ 13 ngày")), actor="monitor")
    db_session.commit()

    assert job.status is UpdateJobStatus.PROPOSED and job.change_kind is ChangeKind.CHANGED_DOCUMENT
    assert job.previous_document_id == "doc:manual:1-2010-qh12" and job.previous_version_id == OLD_VERSION
    assert job.previous_hash != job.new_hash
    assert job.diff is not None and job.diff["document"]["class"] == "modified"
    [provisions] = job.diff["provision_changes"]
    assert [item["path"] for item in provisions["items"]] == ["dieu-1"]
    assert provisions["items"][0]["class"] == "modified" and provisions["items"][0]["text"]["words_added"] == 1
    assert provisions["counts"] == {"modified": 1, "unchanged": 2}  # chapter I and Điều 2
    assert job.impact_report is not None and job.impact_report["chunks_needing_new_embeddings"] == 1
    stored = db_session.get(m.LegalProvision, f"{OLD_VERSION}#dieu-1")
    assert stored is not None and "12 ngày" in stored.exact_text  # history is not overwritten

    with pytest.raises(UpdateError):
        service.approve(job.id, actor="reviewer")
    service.reject(job.id, actor="reviewer", note="source file was a draft")
    assert job.status is UpdateJobStatus.REJECTED and job.approval_note == "source file was a draft"


def test_unreadable_document_fails_with_a_reason(service: UpdateService) -> None:
    part = RawPart(b"Xin chao, day khong phai van ban phap luat.", MediaType.TEXT, "note.txt")
    job = service.propose(RawInput("manual", [part]), actor="monitor")
    # Not a law at all: it fails at the parse stage (no article), with the parse report kept on the job.
    assert job.status is UpdateJobStatus.FAILED and job.error is not None and "no article" in job.error
    assert job.checkpoint["artifacts"]["failure"]["code"] == "parse_failed"
    with pytest.raises(UpdateError, match="unknown source"):
        service.propose(RawInput("nowhere", [part]), actor="monitor")


def _failing_gates(*_args: object, **_kwargs: object) -> ValidationReport:
    return ValidationReport([GateResult("retrieval_regression", "failed", "hit@5 0.900 → 0.500")])


def test_failed_gates_reject_the_proposal_and_leave_no_trace(
    service: UpdateService, db_session: Session, qdrant: QdrantClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("vietlaw.update.workflow.run_gates", _failing_gates)
    job = service.propose(raw_input(NEW_LAW), actor="monitor")
    db_session.commit()

    assert job.status is UpdateJobStatus.REJECTED and job.completed_at is not None
    assert job.validation_report is not None and job.validation_report["passed"] is False
    assert db_session.get(m.LegalVersion, NEW_VERSION) is None
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.IndexVersion)) == 1
    assert _collections(qdrant) == 1


def test_gates_run_again_at_approval(
    service: UpdateService, db_session: Session, qdrant: QdrantClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = released_index(db_session)
    assert original is not None
    job = service.propose(raw_input(NEW_LAW), actor="monitor")
    db_session.commit()
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL

    monkeypatch.setattr("vietlaw.update.workflow.run_gates", _failing_gates)
    service.approve(job.id, actor="reviewer")
    db_session.commit()
    assert job.status is UpdateJobStatus.REJECTED and job.error is not None and "nothing was released" in job.error
    current = released_index(db_session)
    assert current is not None and current.id == original.id
    assert db_session.get(m.LegalVersion, NEW_VERSION) is None and _collections(qdrant) == 1


class _FakeGazette:
    def __init__(self, urls: list[str], *, fail: bool = False) -> None:
        self.urls, self.fail, self.calls = urls, fail, 0

    def latest(self, _listing: str) -> list[str]:
        self.calls += 1
        if self.fail:
            raise ConnectionError("gazette unreachable")
        return self.urls


def test_monitor_proposes_new_documents_once(
    service: UpdateService, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_fetch(url: str, _client: object) -> RawInput:
        text = NEW_LAW if url.endswith("/new") else NEW_LAW.replace("2/2020/QH14", f"{url[-1]}/2021/QH15")
        return RawInput(congbao.SOURCE_ID, [RawPart(text.encode(), MediaType.TEXT, "law.txt")], source_url=url)

    monkeypatch.setattr(monitor, "fetch_congbao", fake_fetch)
    urls = ["https://congbao.chinhphu.vn/new", "https://congbao.chinhphu.vn/3", "https://congbao.chinhphu.vn/4"]
    client: Any = _FakeGazette(urls)

    first = monitor.check_source(db_session, congbao.SOURCE_ID, client, service, actor="monitor", limit=1)
    db_session.commit()
    assert (first.listed, first.already_known, first.left_for_next_check) == (3, 0, 2)
    assert len(first.proposed) == 1 and first.errors == [] and client.calls == 2  # both configured listings
    job = db_session.scalars(sa.select(m.UpdateJob)).one()
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL and job.discovered_url == urls[0]
    source = db_session.get(m.LegalSource, congbao.SOURCE_ID)
    assert source is not None and source.last_success_at is not None and source.consecutive_failures == 0

    second = monitor.check_source(db_session, congbao.SOURCE_ID, client, service, actor="monitor", limit=1)
    assert second.already_known == 1 and len(second.proposed) == 1  # the next unseen document, not the first again

    broken: Any = _FakeGazette(urls, fail=True)
    for _ in range(monitor.FAILURES_BEFORE_FAILING):
        failed = monitor.check_source(db_session, congbao.SOURCE_ID, broken, service, actor="monitor", limit=1)
        assert failed.proposed == [] and "gazette unreachable" in failed.errors[0]
    assert source.monitoring_status is MonitoringStatus.FAILING and source.consecutive_failures == 3
    assert source.last_error is not None and "ConnectionError" in source.last_error

    with pytest.raises(monitor.MonitorError, match="no supported monitoring strategy"):
        monitor.check_source(db_session, "manual", client, service, actor="monitor", limit=1)


TOKEN = "update-admin-token"


@pytest.fixture
def client(service: UpdateService, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    app = create_app(Settings(_env_file=None, admin_api_token=TOKEN), health_checks=[])  # pyright: ignore[reportCallIssue]

    def override_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_db

    def fixed_service(_session: Session, _settings: Settings) -> UpdateService:
        return service

    monkeypatch.setattr("vietlaw.api.updates._service", fixed_service)
    with TestClient(app) as test_client:
        yield test_client


def test_update_endpoints(client: TestClient, db_session: Session) -> None:
    admin = {"Authorization": f"Bearer {TOKEN}"}
    upload = {"file": ("law.txt", NEW_LAW.encode(), "text/plain")}
    assert client.post("/admin/updates", files=upload).status_code == 401
    created = client.post("/admin/updates", files=upload, headers=admin)
    assert created.status_code == 201
    job = created.json()
    assert job["status"] == "awaiting_approval" and job["change_kind"] == "new_document"
    assert job["validation_report"]["passed"] is True and job["audit"][0]["action"] == "update.proposed"

    listed = client.get("/updates", params={"status": "awaiting_approval"}).json()
    assert [item["id"] for item in listed] == [job["id"]]
    assert client.get(f"/updates/{job['id']}").json()["impact_report"]["version_id"] == NEW_VERSION
    assert client.get(f"/updates/{uuid.uuid4()}").status_code == 404
    assert client.get("/updates", params={"status": "nonsense"}).status_code == 422

    assert client.post(f"/admin/updates/{job['id']}/approve", json={}).status_code == 401
    assert client.post(f"/admin/updates/{job['id']}/rollback", json={}, headers=admin).status_code == 409
    approved = client.post(f"/admin/updates/{job['id']}/approve", json={"note": "ok"}, headers=admin).json()
    assert approved["status"] == "released" and approved["approved_by"] == "admin-api"
    versions = client.get("/index/versions").json()
    assert [v["status"] for v in versions] == ["released", "retired"]
    assert versions[0]["parent_index_version_id"] == versions[1]["id"]

    rolled = client.post(f"/admin/updates/{job['id']}/rollback", json={"note": "test"}, headers=admin).json()
    assert rolled["status"] == "rolled_back"
    assert [a["action"] for a in rolled["audit"]] == ["update.proposed", "update.released", "update.rolled_back"]
    assert [s["id"] for s in client.get("/sources").json()] == ["congbao", "manual"]
    assert client.post("/admin/sources/manual/check", headers=admin).status_code == 422


AMENDING_LAW = """\
QUỐC HỘI
Luật số: 3/2025/QH15
LUẬT
SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA LUẬT THỬ NGHIỆM
Căn cứ Hiến pháp;
Quốc hội ban hành Luật sửa đổi, bổ sung một số điều của Luật Thử nghiệm số 1/2010/QH12.
Điều 1. Sửa đổi, bổ sung một số điều của Luật Thử nghiệm
1. Thay thế cụm từ “12 ngày” bằng cụm từ “13 ngày” tại Điều 1.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2026.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2025.
"""
CONSOLIDATED = "ver:1-2010-qh12:2026-01-01"


def test_amendment_is_consolidated_staged_approved_and_rolled_back(
    service: UpdateService, db_session: Session, qdrant: QdrantClient
) -> None:
    job = service.propose(raw_input(AMENDING_LAW), actor="monitor")
    db_session.commit()
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL, job.error
    [planned] = (job.impact_report or {})["consolidated_versions"]
    assert planned["version_id"] == CONSOLIDATED and planned["base_version_id"] == OLD_VERSION
    assert db_session.get(m.LegalVersion, CONSOLIDATED) is None  # a proposal changes nothing
    assert "12 ngày" in _top_text(db_session, qdrant)

    service.approve(job.id, actor="reviewer")
    db_session.commit()
    clear_stats_cache()
    assert job.status is UpdateJobStatus.RELEASED, job.error
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to == dt.date(2026, 1, 1)
    assert "13 ngày" in _top_text(db_session, qdrant)

    service.rollback(job.id, actor="reviewer")
    db_session.commit()
    clear_stats_cache()
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to is None
    assert db_session.get_one(m.LegalVersion, CONSOLIDATED).status is VersionStatus.DRAFT
    assert "12 ngày" in _top_text(db_session, qdrant)
