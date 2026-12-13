"""M6 update workflow: state machine, idempotency, retry, resume, change classes, incremental indexing,
approval binding, rollback and source adapters, on synthetic laws (``vietlaw.update.scenarios``)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import (
    ChangeKind,
    ObservationStatus,
    ReviewDecision,
    UpdateJobStatus,
    VersionStatus,
    WorkflowStage,
)
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, RawInput, RawPart
from vietlaw.legal.temporal import version_in_force
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.sources.adapters import DirectoryAdapter, register_directory_source
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources
from vietlaw.update import monitor
from vietlaw.update.retry import RetryPolicy
from vietlaw.update.scenarios import (
    LAW_AMENDING,
    LAW_OLD,
    LAW_OLD_CHANGED,
    LAW_REPEALING,
    LAW_REPLACING,
    LAW_UNRELATED,
    LOCAL_WITHOUT_ISSUER,
    NOT_A_LAW,
    FlakyEmbedder,
    FlakyQdrant,
)
from vietlaw.update.workflow import (
    SourceEvent,
    UpdateError,
    UpdateWorkflow,
    WorkflowBusyError,
    job_preview,
    job_trace,
    publication_history,
)

pytestmark = pytest.mark.integration

TODAY = dt.date(2026, 11, 23)
OLD_VERSION = "ver:1-2010-qh12:2011-01-01"
NEW_VERSION = "ver:2-2020-qh14:2021-01-01"


def raw(text: str, *, name: str = "law.txt", hints: dict[str, str] | None = None, url: str | None = None) -> RawInput:
    return RawInput(MANUAL_SOURCE_ID, [RawPart(text.encode(), MediaType.TEXT, name)], source_url=url, hints=hints or {})


@pytest.fixture
def qdrant() -> Iterator[FlakyQdrant]:
    client = FlakyQdrant()
    yield client
    client.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        qdrant_collection_prefix="wf_chunks",
        qdrant_production_alias="wf_prod",
        update_impact_eval_files=[],
        update_regression_queries=tmp_path / "none.jsonl",
        update_agent_regression_cases=tmp_path / "none.jsonl",
    )


@pytest.fixture
def embedder() -> FlakyEmbedder:
    return FlakyEmbedder()


@pytest.fixture
def store(tmp_path: Path) -> RawStore:
    return RawStore(tmp_path / "raw")


@pytest.fixture
def workflow(
    db_session: Session, qdrant: FlakyQdrant, settings: Settings, embedder: FlakyEmbedder, store: RawStore
) -> UpdateWorkflow:
    """Luật 1/2010 ingested and released (index built the old, full way); a workflow ready for what comes next."""
    ensure_default_sources(db_session)
    IngestionService(db_session, store, today=TODAY).ingest(raw(LAW_OLD), actor="test")
    report = build_index(db_session, qdrant, embedder, settings, actor="test")
    release_index(db_session, qdrant, settings, report.index_version_id, actor="test")
    db_session.commit()
    clear_stats_cache()
    embedder.encoded_texts = 0
    return make_workflow(db_session, store, qdrant, embedder, settings)


def make_workflow(
    session: Session, store: RawStore, qdrant: FlakyQdrant, embedder: FlakyEmbedder, settings: Settings,
    **kwargs: object,
) -> UpdateWorkflow:  # fmt: skip
    retry = kwargs.pop("retry", RetryPolicy(max_attempts=3, base_delay=0.0))
    return UpdateWorkflow(
        session, store, qdrant, embedder, settings, today=TODAY, regression_queries=[], agent_cases=[],
        retry=retry, sleep=lambda _s: None, **kwargs,  # pyright: ignore[reportArgumentType]
    )  # fmt: skip


def events(session: Session, job: m.UpdateJob) -> list[tuple[str, str]]:
    return [(e["stage"], e["event"]) for e in job_trace(session, job.id)]


def count(session: Session, model: type[object]) -> int:
    return session.scalar(sa.select(sa.func.count()).select_from(model)) or 0


# -- state machine, checkpoints and trace -------------------------------------------------------------------


def test_new_document_runs_every_stage_in_order_and_waits_for_a_human(
    workflow: UpdateWorkflow, db_session: Session
) -> None:
    job = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL and job.stage is WorkflowStage.APPROVAL
    completed = [stage for stage, event in events(db_session, job) if event == "completed"]
    assert completed == [
        "discover", "fetch", "parse", "ground", "validate", "detect_changes", "analyze_impact", "stage", "index",
        "evaluate",
    ]  # fmt: skip
    assert job.checkpoint["completed"] == completed
    parse = job.checkpoint["artifacts"]["parse"]
    assert parse["ok"] and parse["coverage"] >= 0.98 and parse["structure"]["articles"] == 2
    assert parse["structure"]["clauses"] == 4 and parse["parser_version"]
    # Raw source preserved: observation with identifier, raw URI and hash, content hash; bytes in the raw store.
    observation = db_session.get_one(m.SourceObservation, job.source_observation_id)
    assert observation.status is ObservationStatus.FETCHED and observation.raw_uri and observation.raw_hash
    assert observation.content_hash == job.new_hash and observation.source_identifier == "upload:law.txt"
    assert workflow.raw_store.get(observation.raw_uri.split(";")[0]) == LAW_REPLACING.encode()
    # Staging changed nothing in production.
    assert db_session.get(m.LegalVersion, NEW_VERSION) is None
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to is None
    assert count(db_session, m.IndexVersion) == 1


def test_duplicate_event_returns_the_same_job(workflow: UpdateWorkflow, db_session: Session) -> None:
    first = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    again = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    assert again.id == first.id and count(db_session, m.UpdateJob) == 1
    assert ("approval", "duplicate_event") in events(db_session, first)
    result = workflow.submit(SourceEvent.from_raw(raw(LAW_REPLACING)), actor="monitor")
    assert result.duplicate and result.job.id == first.id


def test_duplicate_source_and_unchanged_text_are_not_staged(
    workflow: UpdateWorkflow, db_session: Session, embedder: FlakyEmbedder
) -> None:
    # The stored law again, from another file name: a new event, but the text is unchanged.
    job = workflow.propose(raw(LAW_OLD, name="copy-of-law.txt"), actor="monitor")
    assert job.status is UpdateJobStatus.SKIPPED_DUPLICATE and job.change_kind is ChangeKind.DUPLICATE_DOCUMENT
    assert job.stage is WorkflowStage.DONE and embedder.encoded_texts == 0
    assert count(db_session, m.IndexVersion) == 1


def test_metadata_only_update_never_reembeds(workflow: UpdateWorkflow, embedder: FlakyEmbedder) -> None:
    job = workflow.propose(raw(LAW_OLD, hints={"effective_date": "01/02/2011"}), actor="monitor")
    assert job.change_kind is ChangeKind.METADATA_ONLY and job.status is UpdateJobStatus.SKIPPED_DUPLICATE
    assert job.diff is not None and job.diff["levels"]["metadata"] == "modified"
    assert job.diff["levels"]["document"] == "unchanged"
    assert job.impact_report == {
        "index": {"embeddings_generated": 0, "chunks_reindexed": 0},
        "note": "text unchanged; nothing to stage or re-index; the source's metadata differs and is kept for the "
        "reviewer",
    }
    assert embedder.encoded_texts == 0


def test_changed_provision_is_classified_and_left_for_a_reviewer(workflow: UpdateWorkflow, db_session: Session) -> None:
    job = workflow.propose(raw(LAW_OLD_CHANGED), actor="monitor")
    assert job.status is UpdateJobStatus.PROPOSED and job.change_kind is ChangeKind.CHANGED_DOCUMENT
    assert job.diff is not None
    levels = job.diff["levels"]
    assert (levels["document"], levels["provision"], levels["version"]) == ("modified", "modified", "unknown")
    [diff] = job.diff["provision_changes"]
    [item] = diff["items"]
    assert (item["path"], item["class"]) == ("dieu-1", "modified")
    assert item["text"]["words_added"] == 1 and item["text"]["words_removed"] == 1
    assert job.impact_report is not None and job.impact_report["chunks_needing_new_embeddings"] == 1
    with pytest.raises(UpdateError, match="only proposals awaiting approval"):
        workflow.approve(job.id, actor="reviewer")


# -- version-level change classes -------------------------------------------------------------------------


def test_replacement_is_incremental_and_publishes(
    workflow: UpdateWorkflow, db_session: Session, embedder: FlakyEmbedder
) -> None:
    job = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    assert job.diff is not None
    assert {v["version_id"]: v["class"] for v in job.diff["versions"]} == {NEW_VERSION: "new", OLD_VERSION: "replaced"}
    index = (job.impact_report or {})["index"]
    # Only the new law's 2 chunks are encoded; the old law's 2 chunks keep their vectors and get a new payload.
    assert index["changes"] == {"unchanged": 0, "payload_updated": 2, "added_reused": 0, "added_encoded": 2}
    assert embedder.encoded_texts == 2

    released = workflow.approve(job.id, actor="reviewer", note="checked")
    assert released.status is UpdateJobStatus.RELEASED and released.stage is WorkflowStage.DONE
    assert embedder.encoded_texts == 2, "publishing re-applies the plan without encoding again"
    current = released_index(db_session)
    assert current is not None and current.id == released.staged_index_version_id
    changes = dict(
        db_session.execute(
            sa.select(m.IndexVersionChunk.change, sa.func.count())
            .where(m.IndexVersionChunk.index_version_id == current.id)
            .group_by(m.IndexVersionChunk.change)
        ).all()
    )
    assert {k.value: v for k, v in changes.items() if k} == {"payload_updated": 2, "added_reused": 2}
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to == dt.date(2021, 1, 1)
    [publication] = publication_history(db_session)
    assert publication["kind"] == "publish" and publication["index_version_id"] == current.id
    assert publication["dataset"]["closed_versions"] == [OLD_VERSION]


def test_partial_amendment_is_amended_with_provision_diff(workflow: UpdateWorkflow) -> None:
    job = workflow.propose(raw(LAW_AMENDING), actor="monitor")
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL, job.error
    assert job.diff is not None
    classes = {v["version_id"]: v["class"] for v in job.diff["versions"]}
    assert classes[OLD_VERSION] == "amended" and classes["ver:1-2010-qh12:2026-01-01"] == "new"
    [diff] = job.diff["provision_changes"]
    assert diff["kind"] == "amendment" and diff["new_version"] == "ver:1-2010-qh12:2026-01-01"
    assert [(i["path"], i["class"]) for i in diff["items"]] == [("dieu-1", "modified")]
    assert "13" in str(diff["items"][0]["text"]) or diff["items"][0]["text"]["words_added"] == 1


def test_repeal_is_classified_repealed(workflow: UpdateWorkflow, db_session: Session) -> None:
    job = workflow.propose(raw(LAW_REPEALING), actor="monitor")
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL, job.error
    assert job.diff is not None and job.diff["levels"]["version"] == "repealed"
    workflow.approve(job.id, actor="reviewer")
    old = db_session.get_one(m.LegalVersion, OLD_VERSION)
    assert old.valid_to == dt.date(2025, 7, 1)
    assert version_in_force(db_session, old.legal_work_id, TODAY) is None


# -- failures: permanent and transient ---------------------------------------------------------------------


def test_parsing_failure_is_permanent_and_reported(workflow: UpdateWorkflow, db_session: Session) -> None:
    job = workflow.propose(raw(NOT_A_LAW), actor="monitor")
    assert job.status is UpdateJobStatus.FAILED and job.attempts == 1  # never retried
    failure = job.checkpoint["artifacts"]["failure"]
    assert failure["stage"] == "parse" and failure["code"] == "parse_failed"
    assert failure["report"]["structure"]["articles"] == 0
    assert events(db_session, job)[-1] == ("parse", "failed_permanently")


def test_grounding_failure_holds_an_uncertain_identity(workflow: UpdateWorkflow, db_session: Session) -> None:
    job = workflow.propose(raw(LOCAL_WITHOUT_ISSUER), actor="monitor")
    assert job.status is UpdateJobStatus.FAILED and job.error is not None and "local number" in job.error
    assert job.checkpoint["artifacts"]["failure"]["code"] == "grounding_failed"
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalDocument)) == 1  # nothing merged


def test_transient_embedding_failure_is_retried_without_duplicates(
    workflow: UpdateWorkflow, db_session: Session, embedder: FlakyEmbedder
) -> None:
    embedder.fail_times = 1
    job = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL
    trace = events(db_session, job)
    assert ("stage", "failed") in trace and ("stage", "retry_scheduled") in trace
    assert [e for e in trace if e == ("parse", "started")] == [("parse", "started")]  # checkpoints: no re-parse
    assert embedder.encoded_texts == 2
    assert count(db_session, m.EmbeddingCache) == 4  # one row per distinct text, nothing doubled


def test_index_failure_dead_letters_then_resumes_from_the_checkpoint(
    db_session: Session, qdrant: FlakyQdrant, settings: Settings, embedder: FlakyEmbedder, store: RawStore,
    workflow: UpdateWorkflow,
) -> None:  # fmt: skip
    flow = make_workflow(db_session, store, qdrant, embedder, settings, retry=RetryPolicy(max_attempts=2, base_delay=0))
    qdrant.fail_upserts = 2
    job = flow.propose(raw(LAW_REPLACING), actor="monitor")
    assert job.status is UpdateJobStatus.DEAD_LETTER and job.stage is WorkflowStage.STAGE
    assert job.error is not None and "retries exhausted" in job.error
    assert len(qdrant.get_collections().collections) == 1, "the half-built staged collection was dropped"
    assert embedder.encoded_texts == 2  # the vectors computed before the failure were kept ...

    resumed = flow.resume(job.id, actor="operator", note="qdrant is back")
    assert resumed.status is UpdateJobStatus.AWAITING_APPROVAL
    assert embedder.encoded_texts == 2  # ... so resuming encodes nothing again
    index = (resumed.impact_report or {})["index"]
    assert index["changes"]["added_reused"] == 2 and index["embeddings_generated"] == 0
    trace = events(db_session, job)
    assert trace.count(("fetch", "started")) == 1 and trace.count(("parse", "started")) == 1
    assert ("stage", "dead_lettered") in trace and ("stage", "resumed") in trace
    decisions = db_session.scalars(sa.select(m.UpdateReview.decision).where(m.UpdateReview.update_job_id == job.id))
    assert list(decisions) == [ReviewDecision.RESUME]


def test_deferred_retry_parks_the_job_and_a_worker_resumes_it(
    db_session: Session, qdrant: FlakyQdrant, settings: Settings, embedder: FlakyEmbedder, store: RawStore,
    workflow: UpdateWorkflow,
) -> None:  # fmt: skip
    policy = RetryPolicy(max_attempts=3, base_delay=5.0, in_process=False)
    flow = make_workflow(db_session, store, qdrant, embedder, settings, retry=policy)
    embedder.fail_times = 1
    job = flow.propose(raw(LAW_REPLACING), actor="monitor")
    assert job.status is UpdateJobStatus.RETRY_WAIT and job.next_attempt_at is not None
    assert flow.process_due(actor="worker", now=dt.datetime.now(dt.UTC)) == []  # not due yet
    [done] = flow.process_due(actor="worker", now=dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1))
    assert done.id == job.id and done.status is UpdateJobStatus.AWAITING_APPROVAL


def test_a_leased_job_is_not_run_twice(
    db_session: Session, qdrant: FlakyQdrant, settings: Settings, embedder: FlakyEmbedder, store: RawStore,
    workflow: UpdateWorkflow,
) -> None:  # fmt: skip
    result = workflow.submit(SourceEvent.from_raw(raw(LAW_REPLACING)), actor="monitor")
    job = result.job
    job.lease_owner, job.lease_until = "other-worker", dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)
    db_session.commit()
    with pytest.raises(WorkflowBusyError):
        workflow.run(job.id, actor="monitor")
    assert job.status is UpdateJobStatus.QUEUED


# -- approval, staleness and rollback ----------------------------------------------------------------------


def test_approval_publishes_only_the_reviewed_plan(workflow: UpdateWorkflow, db_session: Session) -> None:
    pending = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    reviewed = pending.plan_fingerprint
    # Meanwhile another update is published: the released index moves on, so the reviewed plan is stale.
    other = workflow.propose(raw(LAW_UNRELATED), actor="monitor")
    workflow.approve(other.id, actor="reviewer")
    clear_stats_cache()

    job = workflow.approve(pending.id, actor="reviewer")
    assert job.status is UpdateJobStatus.AWAITING_APPROVAL and job.approved_by is None
    assert job.plan_fingerprint != reviewed and job.error is not None and "new approval" in job.error
    assert ("publish", "stale_plan") in events(db_session, job)

    job = workflow.approve(pending.id, actor="reviewer", note="re-checked")
    assert job.status is UpdateJobStatus.RELEASED
    preview = job_preview(db_session, job)
    assert [(a["decision"], a["outcome"]) for a in preview["approvals"]] == [
        ("approve", "superseded"), ("approve", "released"),
    ]  # fmt: skip
    assert [p["kind"] for p in preview["publications"]] == ["publish"]


def test_rollback_restores_the_previous_dataset_and_index(workflow: UpdateWorkflow, db_session: Session) -> None:
    original = released_index(db_session)
    assert original is not None
    job = workflow.approve(workflow.propose(raw(LAW_REPLACING), actor="monitor").id, actor="reviewer")
    workflow.rollback(job.id, actor="reviewer", note="wrong date")
    current = released_index(db_session)
    assert current is not None and current.id == original.id
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to is None
    assert db_session.get_one(m.LegalVersion, NEW_VERSION).status is VersionStatus.DRAFT  # kept, not deleted
    assert [p["kind"] for p in publication_history(db_session)] == ["rollback", "publish"]
    with pytest.raises(UpdateError, match="only a released update"):
        workflow.rollback(job.id, actor="reviewer")


def test_reject_records_the_decision(workflow: UpdateWorkflow, db_session: Session) -> None:
    job = workflow.reject(workflow.propose(raw(LAW_REPLACING), actor="monitor").id, actor="reviewer", note="draft")
    assert job.status is UpdateJobStatus.REJECTED and job.stage is WorkflowStage.DONE
    with pytest.raises(UpdateError):
        workflow.approve(job.id, actor="reviewer")
    with pytest.raises(UpdateError, match="can be resumed"):
        workflow.resume(job.id, actor="operator")


# -- source adapters ---------------------------------------------------------------------------------------


def test_directory_source_detects_new_unchanged_and_removed_records(
    workflow: UpdateWorkflow, db_session: Session, tmp_path: Path
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "luat-2-2020.txt").write_text(LAW_REPLACING, encoding="utf-8")
    (inbox / "luat-7-2022.txt").write_text(LAW_UNRELATED, encoding="utf-8")
    register_directory_source(db_session, "inbox", inbox)
    adapter = DirectoryAdapter("inbox", inbox)

    first = monitor.run_source(db_session, adapter, workflow, actor="cli", limit=10)
    assert first.listed == 2 and len(first.submitted) == 2
    assert set(first.outcomes.values()) == {"awaiting_approval"}

    again = monitor.run_source(db_session, adapter, workflow, actor="cli", limit=10)
    assert (again.already_known, again.submitted, again.removed_from_source) == (2, [], [])

    (inbox / "luat-7-2022.txt").unlink()
    after = monitor.run_source(db_session, adapter, workflow, actor="cli", limit=10)
    assert after.removed_from_source == ["luat-7-2022.txt"] and after.submitted == []
    removed = db_session.scalars(
        sa.select(m.SourceObservation).where(m.SourceObservation.status == ObservationStatus.REMOVED_FROM_SOURCE)
    ).one()
    assert "not evidence of a repeal" in removed.listing_payload["note"]
    assert db_session.get_one(m.LegalVersion, OLD_VERSION).valid_to is None  # nothing about the law changed
    assert monitor.run_source(db_session, adapter, workflow, actor="cli", limit=10).removed_from_source == []

    (inbox / "luat-2-2020.txt").write_text(LAW_REPLACING + "\n", encoding="utf-8")  # new bytes, same text
    modified = monitor.run_source(db_session, adapter, workflow, actor="cli", limit=10)
    [job_id] = modified.submitted
    job = db_session.get_one(m.UpdateJob, uuid.UUID(job_id))
    assert job.checkpoint["source_class"] == "modified"


# -- API ---------------------------------------------------------------------------------------------------

TOKEN = "wf-admin-token"


def test_trace_preview_resume_and_publication_endpoints(
    workflow: UpdateWorkflow, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from vietlaw.api.deps import get_db
    from vietlaw.api.main import create_app

    app = create_app(Settings(_env_file=None, admin_api_token=TOKEN), health_checks=[])  # pyright: ignore[reportCallIssue]

    def override_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_db

    def fixed_service(_session: Session, _settings: Settings) -> UpdateWorkflow:
        return workflow

    monkeypatch.setattr("vietlaw.api.updates._service", fixed_service)
    admin = {"Authorization": f"Bearer {TOKEN}"}
    job = workflow.propose(raw(LAW_REPLACING), actor="monitor")
    with TestClient(app) as client:
        detail = client.get(f"/updates/{job.id}").json()
        assert detail["stage"] == "approval" and detail["plan_fingerprint"] == job.plan_fingerprint
        trace = client.get(f"/updates/{job.id}/trace").json()
        assert trace[0]["event"] == "submitted" and trace[-1]["stage"] == "evaluate"
        preview = client.get(f"/updates/{job.id}/preview").json()
        assert preview["levels"]["version"] == "replaced" and preview["parse"]["ok"] is True
        assert client.post(f"/admin/updates/{job.id}/resume", json={}, headers=admin).status_code == 409
        assert client.post(f"/admin/updates/{job.id}/resume", json={}).status_code == 401
        assert client.post(f"/admin/updates/{job.id}/approve", json={}, headers=admin).json()["status"] == "released"
        [publication] = client.get("/publications").json()
        assert publication["kind"] == "publish" and publication["update_job_id"] == str(job.id)
        assert client.get(f"/updates/{uuid.uuid4()}/trace").status_code == 404
        assert client.post("/admin/sources/manual/run", headers=admin).status_code == 422  # no adapter for uploads
        assert client.post("/admin/updates/process", headers=admin).json() == []
