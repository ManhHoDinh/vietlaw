"""Update pipeline benchmark (FR-21, M6): deterministic scenarios for change detection, idempotency, retries,
resume, incremental indexing, approval binding and rollback, plus efficiency figures.

Runs on a throwaway database (``update/sandbox.py``) with an in-memory Qdrant and the deterministic hashing
embedder, so it never touches the configured corpus and gives the same result on every run. The embedder here
only counts work; retrieval quality is measured by ``vietlaw eval retrieval``, not by this benchmark.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ChangeKind, UpdateJobStatus, VersionStatus
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, RawInput, RawPart
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.sources.adapters import DirectoryAdapter, register_directory_source
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources
from vietlaw.update import monitor
from vietlaw.update.retry import RetryPolicy
from vietlaw.update.sandbox import scratch_session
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
from vietlaw.update.workflow import UpdateWorkflow, job_trace

TODAY = dt.date(2026, 11, 23)
OLD_VERSION = "ver:1-2010-qh12:2011-01-01"


@dataclass(frozen=True, slots=True)
class UpdateCaseResult:
    name: str
    passed: bool
    detail: str


def _raw(text: str, name: str = "law.txt", hints: dict[str, str] | None = None) -> RawInput:
    return RawInput(MANUAL_SOURCE_ID, [RawPart(text.encode("utf-8"), MediaType.TEXT, name)], hints=hints or {})


class _Bench:
    """One fresh store per case: Luật 1/2010 ingested and released."""

    def __init__(self, session: Session, root: Path) -> None:
        self.session, self.root = session, root
        self.settings = Settings(  # pyright: ignore[reportCallIssue]
            _env_file=None,  # pyright: ignore[reportCallIssue]
            qdrant_collection_prefix="bench_chunks", qdrant_production_alias="bench_prod",
            update_impact_eval_files=[], update_regression_queries=root / "none.jsonl",
            update_agent_regression_cases=root / "none.jsonl",
        )  # fmt: skip

    def reset(self, *, max_attempts: int = 3) -> tuple[UpdateWorkflow, FlakyEmbedder, FlakyQdrant]:
        self.session.rollback()
        self.session.expunge_all()  # rows are about to be truncated: forget every object loaded so far
        tables = self.session.execute(
            sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")
        ).scalars()
        self.session.execute(sa.text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        self.session.commit()
        clear_stats_cache()
        store = RawStore(self.root / "raw")
        embedder, qdrant = FlakyEmbedder(), FlakyQdrant()
        ensure_default_sources(self.session)
        IngestionService(self.session, store, today=TODAY).ingest(_raw(LAW_OLD), actor="bench")
        report = build_index(self.session, qdrant, embedder, self.settings, actor="bench")
        release_index(self.session, qdrant, self.settings, report.index_version_id, actor="bench")
        self.session.commit()
        embedder.encoded_texts = 0
        flow = UpdateWorkflow(
            self.session, store, qdrant, embedder, self.settings, today=TODAY, regression_queries=[], agent_cases=[],
            retry=RetryPolicy(max_attempts=max_attempts, base_delay=0.0), sleep=lambda _s: None,
        )  # fmt: skip
        return flow, embedder, qdrant


def _events(session: Session, job: m.UpdateJob) -> list[tuple[str, str]]:
    return [(e["stage"], e["event"]) for e in job_trace(session, job.id)]


def _case(name: str, check: Callable[[], tuple[bool, str]]) -> UpdateCaseResult:
    try:
        passed, detail = check()
    except Exception as exc:  # a crash is a failed case, reported with its error
        return UpdateCaseResult(name, False, f"{type(exc).__name__}: {exc}"[:300])
    return UpdateCaseResult(name, passed, detail)


def _scenarios(bench: _Bench, efficiency: dict[str, Any]) -> list[UpdateCaseResult]:
    session = bench.session
    results: list[UpdateCaseResult] = []

    def new_document() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        job = flow.propose(_raw(LAW_UNRELATED), actor="bench")
        staged = job.status is UpdateJobStatus.AWAITING_APPROVAL
        job = flow.approve(job.id, actor="bench")
        return staged and job.status is UpdateJobStatus.RELEASED and embedder.encoded_texts == 3, (
            f"status={job.status.value}, encoded={embedder.encoded_texts} (3 new articles)"
        )

    def duplicate_event() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        first = flow.propose(_raw(LAW_REPLACING), actor="bench")
        before = embedder.encoded_texts
        again = flow.propose(_raw(LAW_REPLACING), actor="bench")
        jobs = session.scalar(sa.select(sa.func.count()).select_from(m.UpdateJob))
        ok = again.id == first.id and jobs == 1 and embedder.encoded_texts == before
        return ok, f"same_job={again.id == first.id}, jobs={jobs}, new_embeddings={embedder.encoded_texts - before}"

    def duplicate_source() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        job = flow.propose(_raw(LAW_OLD, name="mirror.txt"), actor="bench")
        ok = job.change_kind is ChangeKind.DUPLICATE_DOCUMENT and embedder.encoded_texts == 0
        return ok, f"change_kind={job.change_kind}, status={job.status.value}, embeddings={embedder.encoded_texts}"

    def metadata_only() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        job = flow.propose(_raw(LAW_OLD, hints={"title": "Tên mới trên cổng"}), actor="bench")
        ok = job.change_kind is ChangeKind.METADATA_ONLY and embedder.encoded_texts == 0
        return ok, f"change_kind={job.change_kind}, embeddings={embedder.encoded_texts}"

    def changed_provision() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        job = flow.propose(_raw(LAW_OLD_CHANGED), actor="bench")
        items = (job.diff or {}).get("provision_changes", [{}])[0].get("items", [])
        changed = [(i["path"], i["class"]) for i in items]
        ok = job.status is UpdateJobStatus.PROPOSED and changed == [("dieu-1", "modified")]
        return ok, f"status={job.status.value}, changed={changed}"

    def replacement() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        job = flow.propose(_raw(LAW_REPLACING), actor="bench")
        index = (job.impact_report or {}).get("index", {})
        classes = {v["version_id"]: v["class"] for v in (job.diff or {}).get("versions", [])}
        efficiency["replacement"] = {
            "chunks_in_index": index.get("chunks_total"), "embeddings_generated": index.get("embeddings_generated"),
            "vectors_copied_from_parent": index.get("vectors_copied_from_parent"),
            "changes": index.get("changes"), "full_rebuild_would_encode_without_cache": index.get("chunks_total"),
        }  # fmt: skip
        ok = classes.get(OLD_VERSION) == "replaced" and index.get("changes", {}).get("payload_updated") == 2
        ok = ok and embedder.encoded_texts == 2
        return ok, f"old={classes.get(OLD_VERSION)}, index={index.get('changes')}, encoded={embedder.encoded_texts}"

    def amendment() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        job = flow.propose(_raw(LAW_AMENDING), actor="bench")
        classes = {v["version_id"]: v["class"] for v in (job.diff or {}).get("versions", [])}
        items = (job.diff or {}).get("provision_changes", [{}])[0].get("items", [])
        ok = classes.get(OLD_VERSION) == "amended" and [(i["path"], i["class"]) for i in items] == [
            ("dieu-1", "modified")
        ]
        return ok, f"old={classes.get(OLD_VERSION)}, provisions={[(i['path'], i['class']) for i in items]}"

    def repeal() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        job = flow.propose(_raw(LAW_REPEALING), actor="bench")
        level = (job.diff or {}).get("levels", {}).get("version")
        return level == "repealed" and job.status is UpdateJobStatus.AWAITING_APPROVAL, f"version level={level}"

    def parse_failure() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        job = flow.propose(_raw(NOT_A_LAW), actor="bench")
        code = (job.checkpoint or {}).get("artifacts", {}).get("failure", {}).get("code")
        return job.status is UpdateJobStatus.FAILED and code == "parse_failed" and job.attempts == 1, (
            f"status={job.status.value}, code={code}, attempts={job.attempts}"
        )

    def grounding_failure() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        job = flow.propose(_raw(LOCAL_WITHOUT_ISSUER), actor="bench")
        code = (job.checkpoint or {}).get("artifacts", {}).get("failure", {}).get("code")
        return job.status is UpdateJobStatus.FAILED and code == "grounding_failed", f"code={code}"

    def embedding_retry() -> tuple[bool, str]:
        flow, embedder, _ = bench.reset()
        embedder.fail_times = 1
        job = flow.propose(_raw(LAW_REPLACING), actor="bench")
        trace = _events(session, job)
        cache = session.scalar(sa.select(sa.func.count()).select_from(m.EmbeddingCache))
        ok = job.status is UpdateJobStatus.AWAITING_APPROVAL and ("stage", "retry_scheduled") in trace and cache == 4
        return ok, f"status={job.status.value}, retries={trace.count(('stage', 'retry_scheduled'))}, cache_rows={cache}"

    def index_failure_resume() -> tuple[bool, str]:
        flow, embedder, qdrant = bench.reset(max_attempts=2)
        qdrant.fail_upserts = 2
        job = flow.propose(_raw(LAW_REPLACING), actor="bench")
        dead = job.status is UpdateJobStatus.DEAD_LETTER
        job = flow.resume(job.id, actor="bench")
        trace = _events(session, job)
        ok = dead and job.status is UpdateJobStatus.AWAITING_APPROVAL and embedder.encoded_texts == 2
        ok = ok and trace.count(("parse", "started")) == 1
        return ok, (
            f"dead_lettered={dead}, resumed={job.status.value}, encoded_total={embedder.encoded_texts}, "
            f"parse_runs={trace.count(('parse', 'started'))}"
        )

    def stale_plan() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        pending = flow.propose(_raw(LAW_REPLACING), actor="bench")
        other = flow.propose(_raw(LAW_UNRELATED), actor="bench")
        flow.approve(other.id, actor="bench")
        clear_stats_cache()
        job = flow.approve(pending.id, actor="bench")
        restaged = job.status is UpdateJobStatus.AWAITING_APPROVAL and job.approved_by is None
        job = flow.approve(pending.id, actor="bench")
        return restaged and job.status is UpdateJobStatus.RELEASED, f"restaged={restaged}, final={job.status.value}"

    def rollback() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        original = released_index(session)
        job = flow.approve(flow.propose(_raw(LAW_REPLACING), actor="bench").id, actor="bench")
        flow.rollback(job.id, actor="bench")
        restored = released_index(session)
        old = session.get_one(m.LegalVersion, OLD_VERSION)
        new = session.get_one(m.LegalVersion, str(job.proposed_version_id))
        ok = restored is not None and original is not None and restored.id == original.id
        ok = ok and old.valid_to is None and new.status is VersionStatus.DRAFT
        return ok, f"index_restored={ok}, old_valid_to={old.valid_to}, new_status={new.status.value}"

    def removed_from_source() -> tuple[bool, str]:
        flow, _, _ = bench.reset()
        inbox = bench.root / f"inbox-{dt.datetime.now(dt.UTC):%H%M%S%f}"
        inbox.mkdir()
        (inbox / "a.txt").write_text(LAW_UNRELATED, encoding="utf-8")
        register_directory_source(session, "bench-inbox", inbox)
        adapter = DirectoryAdapter("bench-inbox", inbox)
        monitor.run_source(session, adapter, flow, actor="bench", limit=5)
        (inbox / "a.txt").unlink()
        report = monitor.run_source(session, adapter, flow, actor="bench", limit=5)
        old = session.get_one(m.LegalVersion, OLD_VERSION)
        ok = report.removed_from_source == ["a.txt"] and old.valid_to is None
        return ok, f"removed={report.removed_from_source}, versions_untouched={old.valid_to is None}"

    for name, check in [
        ("new_document_staged_and_published", new_document),
        ("duplicate_event_same_job", duplicate_event),
        ("duplicate_source_unchanged_text", duplicate_source),
        ("metadata_only_zero_reembed", metadata_only),
        ("changed_provision_detected", changed_provision),
        ("replacement_incremental_index", replacement),
        ("partial_amendment_amended", amendment),
        ("repeal_repealed", repeal),
        ("parsing_failure_permanent", parse_failure),
        ("grounding_failure_held", grounding_failure),
        ("embedding_failure_retried", embedding_retry),
        ("index_failure_dead_letter_and_resume", index_failure_resume),
        ("stale_plan_restaged_before_publish", stale_plan),
        ("rollback_restores_state", rollback),
        ("removed_from_source_not_repeal", removed_from_source),
    ]:
        results.append(_case(name, check))
    return results


def run_update_benchmark(settings: Settings) -> dict[str, Any]:
    """Run the M6 update scenarios on a throwaway database."""
    efficiency: dict[str, Any] = {}
    with (
        tempfile.TemporaryDirectory() as tmp,
        scratch_session(settings.database_url, prefix="vietlaw_bench") as session,
    ):
        results = _scenarios(_Bench(session, Path(tmp)), efficiency)
    passed = sum(1 for r in results if r.passed)
    return {
        "summary": {"total": len(results), "passed": passed, "pass_rate": round(passed / len(results), 3)},
        "cases": [{"name": r.name, "passed": r.passed, "detail": r.detail} for r in results],
        "efficiency": efficiency,
    }
