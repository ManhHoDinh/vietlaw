"""The legal update workflow (M6): a deterministic state machine, not an autonomous agent.

    Monitor -> Discover -> Fetch -> Parse -> Ground -> Validate -> Detect changes -> Impact analysis
            -> Stage -> Incremental indexing -> Evaluate -> [human approval] -> Publish | Rollback

Every arrow is ordinary code with an explicit, checked state transition (``TRANSITIONS``). No model decides what
happens next; the only judgement call, publishing, is a person's.

Reliability, stage by stage:

- **Idempotency.** An event's key is a hash of (source, identifier, content tag, metadata). Submitting the same
  event twice returns the same job (a ``duplicate_event`` is traced). Inside, every write is idempotent too:
  raw files are content-addressed, documents are unique by (source, text hash), edges by a unique constraint,
  chunks and vector ids are derived from provision ids, embeddings are keyed by text hash + model + prompt.
- **Transactional boundaries.** Each stage runs in its own savepoint and commits as one unit: it either
  completes (and its checkpoint is saved) or leaves nothing behind. Stage + Index + Evaluate form one unit,
  because staging is a dry run of the final change that is always rolled back.
- **Checkpointing and resume.** The job records its last completed status, the next stage, and each stage's
  output. A crashed, dead-lettered or parked job resumes at the stage that failed; fetched bytes are never
  fetched again, and embeddings computed before a failure are kept (they are pure functions of the text).
- **Retry with bounded backoff.** Transient failures (network, database connection, Qdrant, embedding model)
  are retried ``max_attempts`` times with exponential delays; then the job is dead-lettered. Permanent failures
  (unparseable text, ungroundable identity, failed validation) fail at once with a report.
- **Leases.** A job is run by one worker at a time (``lease_owner`` / ``lease_until``).
- **Approval binds to what was reviewed.** Evaluation stores a fingerprint of the exact plan (versions, index
  delta, parent index). Publishing re-applies the update and refuses to release a different plan: if the
  corpus or the released index changed meanwhile, the job is staged again and needs a new approval.
- **Trace.** Every start, success, failure, retry and decision is appended to ``update_job_events`` (and,
  when tracing is on, an OpenTelemetry span ``update.<stage>``).
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from opentelemetry import trace
from qdrant_client import QdrantClient
from qdrant_client import models as qm
from sqlalchemy import exc as sa_exc
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import (
    ChangeClass,
    ChangeKind,
    IndexStatus,
    ObservationStatus,
    PublicationKind,
    ReviewDecision,
    UpdateJobStatus,
    VersionStatus,
    WorkflowStage,
)
from vietlaw.eval.retrieval import EvalQuery, load_queries
from vietlaw.grounding.pipeline import GroundingError, GroundingPipeline, GroundingReport, Issue, PipelineState
from vietlaw.grounding.pipeline import Severity as GroundingSeverity
from vietlaw.grounding.pipeline import Stage as GroundingStage
from vietlaw.grounding.pipeline import StageReport as GroundingStageReport
from vietlaw.ingest import ids
from vietlaw.ingest.extract import MediaType, extract_text
from vietlaw.ingest.parser import ParsedDocument, parse_legal_text
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import PARSER_VERSION, IngestionService, IngestOutcome, RawInput, RawPart
from vietlaw.ingest.text import content_hash, sha256_hex
from vietlaw.logs import get_logger
from vietlaw.retrieval.chunking import CHUNKING_VERSION
from vietlaw.retrieval.embedding import Embedder, Vector
from vietlaw.retrieval.incremental import build_incremental, persist_vectors, plan_fingerprint, plan_incremental
from vietlaw.retrieval.index import release_index, released_index
from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest, paths_overlap
from vietlaw.sources.adapters import AdapterError, DiscoveredItem, SourceAdapter
from vietlaw.sources.fetch import NoParseableFileError
from vietlaw.sources.http import HostNotAllowedError, RobotsDisallowedError
from vietlaw.update import changes
from vietlaw.update.gates import (
    AgentCase,
    GateInputs,
    agent_evidence,
    load_agent_cases,
    ontology_counts,
    regression_metrics,
    run_gates,
)
from vietlaw.update.impact import affected_eval_queries, build_impact, predicted_impact
from vietlaw.update.parsing import parse_report
from vietlaw.update.retry import PermanentError, RetryPolicy, is_transient

log = get_logger(__name__)
tracer = trace.get_tracer("vietlaw.update")

S = UpdateJobStatus
W = WorkflowStage

STAGE_ORDER: list[WorkflowStage] = [
    W.DISCOVER, W.FETCH, W.PARSE, W.GROUND, W.VALIDATE, W.DETECT_CHANGES, W.ANALYZE_IMPACT, W.STAGE, W.INDEX,
    W.EVALUATE,
]  # fmt: skip
STATUS_AFTER: dict[WorkflowStage, UpdateJobStatus] = {
    W.DISCOVER: S.DISCOVERED, W.FETCH: S.FETCHED, W.PARSE: S.PARSED, W.GROUND: S.GROUNDED, W.VALIDATE: S.VALIDATED,
    W.DETECT_CHANGES: S.DIFFED, W.ANALYZE_IMPACT: S.IMPACT_ANALYZED, W.STAGE: S.STAGED, W.INDEX: S.INDEXED,
    W.EVALUATE: S.EVALUATED,
}  # fmt: skip

_FAIL = frozenset({S.FAILED, S.RETRY_WAIT, S.DEAD_LETTER})
_RESUMABLE = frozenset(
    {S.QUEUED, S.DISCOVERED, S.FETCHED, S.PARSED, S.GROUNDED, S.VALIDATED, S.DIFFED, S.IMPACT_ANALYZED,
     S.AWAITING_APPROVAL}
)  # fmt: skip
# The state machine. Any other change of status raises IllegalTransition.
TRANSITIONS: dict[UpdateJobStatus, frozenset[UpdateJobStatus]] = {
    S.QUEUED: frozenset({S.DISCOVERED, S.REJECTED}) | _FAIL,
    S.DISCOVERED: frozenset({S.FETCHED}) | _FAIL,
    S.FETCHED: frozenset({S.PARSED}) | _FAIL,
    S.PARSED: frozenset({S.GROUNDED}) | _FAIL,
    S.GROUNDED: frozenset({S.VALIDATED}) | _FAIL,
    S.VALIDATED: frozenset({S.DIFFED, S.SKIPPED_DUPLICATE, S.PROPOSED}) | _FAIL,
    S.DIFFED: frozenset({S.IMPACT_ANALYZED}) | _FAIL,
    S.IMPACT_ANALYZED: frozenset({S.STAGED}) | _FAIL,
    S.STAGED: frozenset({S.INDEXED}) | _FAIL,
    S.INDEXED: frozenset({S.EVALUATED}) | _FAIL,
    S.EVALUATED: frozenset({S.AWAITING_APPROVAL, S.REJECTED}),
    # Approved: published, or refused by the gates; a stale plan goes back to staging.
    S.AWAITING_APPROVAL: frozenset({S.RELEASED, S.REJECTED, S.IMPACT_ANALYZED}) | _FAIL,
    S.RETRY_WAIT: _RESUMABLE | {S.DEAD_LETTER, S.REJECTED, S.FAILED},
    S.DEAD_LETTER: _RESUMABLE | {S.REJECTED},
    S.PROPOSED: frozenset({S.REJECTED}),  # same number, different text: a reviewer decides
    S.RELEASED: frozenset({S.ROLLED_BACK}),
    S.SKIPPED_DUPLICATE: frozenset(),
    S.REJECTED: frozenset(),
    S.ROLLED_BACK: frozenset(),
    S.FAILED: frozenset(),
}
TERMINAL = frozenset({S.SKIPPED_DUPLICATE, S.REJECTED, S.ROLLED_BACK, S.FAILED, S.RELEASED})
_LISTED = 200


class UpdateError(ValueError):
    """The requested transition is not possible for this update job."""


class IllegalTransitionError(UpdateError):
    pass


class WorkflowBusyError(UpdateError):
    """Another worker holds this job's lease."""


@dataclass(slots=True)
class SourceEvent:
    """Something a source told us: a record (by identifier), maybe with its bytes already in hand."""

    source_id: str
    identifier: str
    trigger: str = "manual"
    url: str | None = None
    raw: RawInput | None = None
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    version_tag: str | None = None
    title: str | None = None

    @classmethod
    def from_raw(
        cls, raw: RawInput, *, trigger: str = "manual", identifier: str | None = None, url: str | None = None
    ) -> SourceEvent:
        tag = sha256_hex("".join(sha256_hex(part.data) for part in raw.parts).encode())
        where = url or raw.source_url
        name = identifier or where or (f"upload:{raw.parts[0].filename}" if raw.parts else "upload")
        return cls(raw.source_id, name, trigger, where, raw, dict(raw.hints), tag)

    @classmethod
    def from_item(cls, item: DiscoveredItem, *, trigger: str) -> SourceEvent:
        return cls(item.source_id, item.identifier, trigger, item.url, None, dict(item.metadata), item.version_tag,
                   item.title)  # fmt: skip

    def idempotency_key(self) -> str:
        payload = json.dumps(
            [self.source_id, self.identifier, self.version_tag, sorted(self.metadata.items())], ensure_ascii=False
        )
        return sha256_hex(payload.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class SubmitResult:
    job: m.UpdateJob
    duplicate: bool


@dataclass(slots=True)
class _Grounded:
    raw: RawInput
    text: str
    parsed: ParsedDocument
    state: PipelineState
    reports: list[GroundingStageReport]


@dataclass(slots=True)
class _StagedOutcome:
    passed: bool
    change_set: dict[str, Any]
    impact: dict[str, Any]
    validation: dict[str, Any]
    fingerprint: str
    document_id: str
    version_id: str
    closed: list[str]
    activated: list[str]
    index_id: str
    parent_index_id: str | None
    timings: dict[str, float]
    stale: bool = False
    released: bool = False


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def _digest(data: Any) -> str:
    return sha256_hex(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))


class UpdateWorkflow:
    def __init__(
        self,
        session: Session,
        raw_store: RawStore,
        qdrant: QdrantClient,
        embedder: Embedder,
        settings: Settings,
        *,
        today: dt.date | None = None,
        regression_queries: list[EvalQuery] | None = None,
        agent_cases: list[AgentCase] | None = None,
        adapters: Mapping[str, SourceAdapter] | None = None,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        commit: bool = True,
        worker_id: str | None = None,
    ) -> None:
        self.session = session
        self.raw_store = raw_store
        self.qdrant = qdrant
        self.embedder = embedder
        self.settings = settings
        self.today = today or dt.date.today()
        if regression_queries is None:
            path = settings.update_regression_queries
            regression_queries = load_queries(path) if path.is_file() else []
        self.regression_queries = regression_queries
        self.agent_cases = (
            agent_cases if agent_cases is not None else load_agent_cases(settings.update_agent_regression_cases)
        )
        self.adapters: dict[str, SourceAdapter] = dict(adapters or {})
        self.retry = retry or RetryPolicy(
            max_attempts=settings.update_retry_attempts, base_delay=settings.update_retry_base_seconds,
            max_delay=settings.update_retry_max_seconds, in_process=settings.update_retry_in_process,
        )  # fmt: skip
        self.sleep = sleep
        self.commit_checkpoints = commit
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._events: list[dict[str, Any]] = []
        self._grounded: dict[uuid.UUID, _Grounded] = {}
        self._collections: list[str] = []
        self._alias_restore: tuple[str | None] | None = None  # (previous collection,) while a release is uncommitted

    # ======================================================================================================
    # Public API
    # ======================================================================================================

    def submit(self, event: SourceEvent, *, actor: str) -> SubmitResult:
        """Accept an event. The same event again (same idempotency key) returns the existing job."""
        if self.session.get(m.LegalSource, event.source_id) is None:
            raise UpdateError(f"unknown source {event.source_id!r}; register it first")
        if event.raw is not None and not event.raw.parts:
            raise UpdateError("nothing to process")
        key = event.idempotency_key()
        existing = self.session.scalar(sa.select(m.UpdateJob).where(m.UpdateJob.idempotency_key == key))
        if existing is not None:
            return self._duplicate(existing, event, actor)
        seen_before = self.session.scalar(
            sa.select(sa.func.count())
            .select_from(m.UpdateJob)
            .where(m.UpdateJob.source_id == event.source_id, m.UpdateJob.input["identifier"].astext == event.identifier)
        )
        job = m.UpdateJob(
            source_id=event.source_id, status=S.QUEUED, stage=W.DISCOVER, trigger=event.trigger,
            idempotency_key=key, discovered_url=event.url, attempts=0,
            input={"identifier": event.identifier, "source_url": event.url, "hints": dict(event.metadata),
                   "title": event.title, "version_tag": event.version_tag,
                   "parts": self._store_parts(event.raw) if event.raw is not None else []},
            checkpoint={"completed": [], "artifacts": {}, "source_class": (
                ChangeClass.MODIFIED if seen_before else ChangeClass.NEW).value},
        )  # fmt: skip
        savepoint = self.session.begin_nested()
        try:
            self.session.add(job)
            self.session.flush()
            savepoint.commit()
        except sa_exc.IntegrityError:  # another worker accepted the same event a moment ago
            savepoint.rollback()
            existing = self.session.scalar(sa.select(m.UpdateJob).where(m.UpdateJob.idempotency_key == key))
            if existing is None:
                raise
            return self._duplicate(existing, event, actor)
        self._note(job, W.DISCOVER, "submitted", detail={"trigger": event.trigger, "identifier": event.identifier,
                                                         "actor": actor})  # fmt: skip
        self._flush_events(job)
        self._commit()
        return SubmitResult(job, duplicate=False)

    def propose(self, raw: RawInput, *, actor: str, discovered_url: str | None = None) -> m.UpdateJob:
        """Submit a document and run the workflow up to the approval gate (the M6 manual trigger)."""
        if not raw.parts:
            raise UpdateError("nothing to process")
        result = self.submit(SourceEvent.from_raw(raw, url=discovered_url), actor=actor)
        return result.job if result.duplicate else self.run(result.job.id, actor=actor)

    def run(self, job_id: uuid.UUID, *, actor: str) -> m.UpdateJob:
        """Run stages until the job waits for a human, finishes, fails or is parked for a retry."""
        job = self._job(job_id)
        if not self._runnable(job):
            return job
        self._lease(job)
        try:
            while self._runnable(job):
                if not self._run_unit(job, actor):
                    break
        finally:
            self._unlease(job)
        return job

    def approve(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        """Publish the evaluated plan. Gates run again on the real state; a different plan is not released."""
        job = self._job(job_id)
        if job.status is not S.AWAITING_APPROVAL:
            raise UpdateError(
                f"update {job.id} is {job.status.value}; only proposals awaiting approval can be approved"
            )
        job.approved_by, job.approved_at, job.approval_note = actor, _now(), note
        job.stage = W.PUBLISH
        self.session.add(
            m.UpdateReview(
                update_job_id=job.id, decision=ReviewDecision.APPROVE, actor=actor, note=note,
                plan_fingerprint=job.plan_fingerprint, evaluation_digest=_digest(job.validation_report),
            )
        )  # fmt: skip
        self._note(job, W.APPROVAL, "approved", detail={"actor": actor, "plan_fingerprint": job.plan_fingerprint})
        self._flush_events(job)
        self._commit()
        return self.run(job.id, actor=actor)

    def reject(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        job = self._job(job_id)
        if job.status not in {S.AWAITING_APPROVAL, S.PROPOSED, S.DEAD_LETTER, S.RETRY_WAIT}:
            raise UpdateError(f"update {job.id} is {job.status.value}; only open proposals can be rejected")
        self._set_status(job, S.REJECTED)
        job.stage = W.DONE
        job.approved_by, job.approved_at, job.approval_note = actor, _now(), note
        job.completed_at = _now()
        self.session.add(m.UpdateReview(update_job_id=job.id, decision=ReviewDecision.REJECT, actor=actor, note=note,
                                        plan_fingerprint=job.plan_fingerprint, outcome="rejected"))  # fmt: skip
        self._note(job, W.APPROVAL, "rejected", detail={"actor": actor, "note": note})
        self._audit(actor, "update.rejected", job, {"reason": "reviewer", "note": note})
        self._flush_events(job)
        self._commit()
        return job

    def resume(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        """Restart a parked or dead-lettered job at the stage that failed, with a fresh retry budget."""
        job = self._job(job_id)
        if job.status not in {S.RETRY_WAIT, S.DEAD_LETTER}:
            raise UpdateError(
                f"update {job.id} is {job.status.value}; only jobs waiting to retry or dead-lettered can be resumed"
            )
        self._set_status(job, S((job.checkpoint or {}).get("resume_status", S.QUEUED.value)))
        job.attempts, job.next_attempt_at, job.error = 0, None, None
        self.session.add(m.UpdateReview(update_job_id=job.id, decision=ReviewDecision.RESUME, actor=actor, note=note))
        self._note(job, job.stage or W.DISCOVER, "resumed", detail={"actor": actor, "note": note})
        self._flush_events(job)
        self._commit()
        return self.run(job.id, actor=actor)

    def process_due(self, *, actor: str, limit: int = 10, now: dt.datetime | None = None) -> list[m.UpdateJob]:
        """Worker step: run queued jobs and parked jobs whose retry time has come."""
        moment = now or _now()
        jobs = self.session.scalars(
            sa.select(m.UpdateJob)
            .where(
                sa.or_(
                    m.UpdateJob.status == S.QUEUED,
                    sa.and_(m.UpdateJob.status == S.RETRY_WAIT, m.UpdateJob.next_attempt_at <= moment),
                ),
                sa.or_(m.UpdateJob.lease_until.is_(None), m.UpdateJob.lease_until < moment),
            )
            .order_by(m.UpdateJob.discovered_at)
            .limit(limit)
        ).all()
        done: list[m.UpdateJob] = []
        for job in jobs:
            if job.status is S.RETRY_WAIT:
                self._set_status(job, S((job.checkpoint or {}).get("resume_status", S.QUEUED.value)))
                job.next_attempt_at = None
                self._note(job, job.stage or W.DISCOVER, "retry_due", job.attempts)
                self._flush_events(job)
                self._commit()
            try:
                done.append(self.run(job.id, actor=actor))
            except WorkflowBusyError:
                continue
        return done

    def rollback(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        """Undo a released update: previous index back in production, ended versions reopened. Nothing deleted."""
        job = self._job(job_id)
        if job.status is not S.RELEASED or job.staged_index_version_id is None:
            raise UpdateError(f"update {job.id} is {job.status.value}; only a released update can be rolled back")
        current = released_index(self.session)
        if current is None or current.id != job.staged_index_version_id:
            raise UpdateError("a later index is in production; roll that update back first")
        if current.parent_index_version_id is None:
            raise UpdateError("this update's index has no previous index to return to")
        release_index(self.session, self.qdrant, self.settings, current.parent_index_version_id, actor=actor)
        current.status = IndexStatus.ROLLED_BACK

        reopened: list[str] = []
        works: set[str] = set()
        for item in (job.impact_report or {}).get("closed_versions", []):
            version = self.session.get(m.LegalVersion, item["version_id"])
            if (
                version is not None
                and version.valid_to is not None
                and version.valid_to.isoformat() == item["valid_to"]
            ):
                version.valid_to = None
                reopened.append(version.id)
                works.add(version.legal_work_id)
        drafted = [job.proposed_version_id] if job.proposed_version_id else []
        drafted += [item["version_id"] for item in (job.impact_report or {}).get("consolidated_versions", [])]
        for version_id in drafted:
            proposed = self.session.get(m.LegalVersion, version_id)
            if proposed is not None:
                proposed.status = VersionStatus.DRAFT  # kept, but ignored when resolving which law applies
                works.add(proposed.legal_work_id)
        self.session.flush()
        ingestion = IngestionService(self.session, self.raw_store, today=self.today)
        for work_id in sorted(works):
            ingestion.refresh_document_status(work_id)
        self._set_status(job, S.ROLLED_BACK)
        job.completed_at = _now()
        self.session.add(
            m.PublicationEvent(
                kind=PublicationKind.ROLLBACK, update_job_id=job.id, index_version_id=current.parent_index_version_id,
                previous_index_version_id=current.id, actor=actor, note=note, plan_fingerprint=job.plan_fingerprint,
                dataset={"reopened_versions": reopened, "drafted_versions": drafted},
            )
        )  # fmt: skip
        self.session.add(m.UpdateReview(update_job_id=job.id, decision=ReviewDecision.ROLLBACK, actor=actor, note=note,
                                        outcome="rolled_back"))  # fmt: skip
        self._note(job, W.DONE, "rolled_back", detail={"restored_index": current.parent_index_version_id,
                                                       "reopened": reopened, "drafted": drafted})  # fmt: skip
        self._audit(
            actor, "update.rolled_back", job,
            {"restored_index": current.parent_index_version_id, "reopened_versions": reopened, "note": note},
        )  # fmt: skip
        self._flush_events(job)
        self._commit()
        return job

    # ======================================================================================================
    # Engine
    # ======================================================================================================

    def _units(self) -> dict[WorkflowStage, Callable[[m.UpdateJob, str, dict[str, Vector]], None]]:
        return {
            W.DISCOVER: self._discover, W.FETCH: self._fetch, W.PARSE: self._parse, W.GROUND: self._ground,
            W.VALIDATE: self._validate, W.DETECT_CHANGES: self._detect_changes, W.ANALYZE_IMPACT: self._analyze_impact,
            W.STAGE: self._stage_index_evaluate, W.INDEX: self._stage_index_evaluate,
            W.EVALUATE: self._stage_index_evaluate, W.PUBLISH: self._publish,
        }  # fmt: skip

    def _runnable(self, job: m.UpdateJob) -> bool:
        if job.status in TERMINAL or job.status in {S.RETRY_WAIT, S.DEAD_LETTER, S.PROPOSED}:
            return False
        if job.stage is W.PUBLISH:
            return job.status is S.AWAITING_APPROVAL and job.approved_by is not None
        return job.stage in self._units() and job.status is not S.AWAITING_APPROVAL

    def _run_unit(self, job: m.UpdateJob, actor: str) -> bool:
        """One attempt at the job's next unit. True: keep going (done, or retrying in process)."""
        stage = job.stage or W.DISCOVER
        unit = self._units()[stage]
        attempt = job.attempts + 1
        job.attempts = attempt
        self._note(job, stage, "started", attempt)
        mark = len(self._events)
        started = time.perf_counter()
        fresh: dict[str, Vector] = {}
        self._collections = []
        savepoint = self.session.begin_nested()
        try:
            with tracer.start_as_current_span(f"update.{stage.value}") as span:
                span.set_attribute("update.job_id", str(job.id))
                span.set_attribute("update.attempt", attempt)
                unit(job, actor, fresh)
            savepoint.commit()
        except Exception as exc:
            if savepoint.is_active:
                savepoint.rollback()
            self._drop_collections()
            self._restore_alias()
            self._grounded.pop(job.id, None)
            for event in self._events[mark:]:
                event["detail"]["undone"] = True  # recorded inside the unit, reverted with it
            if fresh:
                persist_vectors(self.session, self.embedder, fresh)  # pure functions of the text: keep them
            job.attempts = attempt
            return self._failed(job, stage, attempt, exc, _ms(started), actor)
        job.attempts, job.next_attempt_at = 0, None
        self._flush_events(job)
        self._commit_release()
        log.info("update_unit_done", job_id=str(job.id), stage=stage.value, status=job.status.value, ms=_ms(started))
        return True

    def _failed(
        self, job: m.UpdateJob, stage: WorkflowStage, attempt: int, exc: Exception, ms: float, actor: str
    ) -> bool:
        transient = is_transient(exc)
        error = f"{type(exc).__name__}: {exc}"[:1000]
        self._note(job, stage, "failed", attempt, {"error": error, "transient": transient}, ms)
        log.warning("update_unit_failed", job_id=str(job.id), stage=stage.value, attempt=attempt, transient=transient,
                    error=error[:300])  # fmt: skip
        if stage is W.FETCH:
            self._observation_failed(job, error)
        if transient and attempt < self.retry.max_attempts:
            delay = self.retry.delay(attempt, job.idempotency_key or str(job.id))
            self._note(job, stage, "retry_scheduled", attempt, {"delay_seconds": delay, "next_attempt": attempt + 1})
            if self.retry.in_process:
                self._flush_events(job)
                self._commit()
                self.sleep(delay)
                return True
            self._remember_resume(job)
            self._set_status(job, S.RETRY_WAIT)
            job.next_attempt_at = _now() + dt.timedelta(seconds=delay)
            job.error = f"transient failure at {stage.value} (attempt {attempt}); retrying: {error}"[:2000]
            self._flush_events(job)
            self._commit()
            return False
        if transient:
            self._remember_resume(job)
            self._set_status(job, S.DEAD_LETTER)
            job.error = f"retries exhausted at {stage.value} after {attempt} attempts: {error}"[:2000]
            self._note(job, stage, "dead_lettered", attempt, {"error": error})
            self._audit(actor, "update.dead_lettered", job, {"stage": stage.value, "error": error[:300]})
            self._flush_events(job)
            self._commit()
            return False
        report = exc.report if isinstance(exc, PermanentError) else {}
        code = exc.code if isinstance(exc, PermanentError) else "error"
        self._artifact(
            job, "failure", {"stage": stage.value, "code": code, "message": str(exc)[:1000], "report": report}
        )
        self._set_status(job, S.FAILED)
        job.stage = W.DONE
        job.error = str(exc)[:2000] if isinstance(exc, PermanentError) else error[:2000]
        job.completed_at = _now()
        self._note(job, stage, "failed_permanently", attempt, {"code": code})
        self._audit(actor, "update.failed", job, {"stage": stage.value, "code": code, "error": (job.error or "")[:300]})
        self._flush_events(job)
        self._commit()
        return False

    # -- state helpers ---------------------------------------------------------------------------------

    def _set_status(self, job: m.UpdateJob, status: UpdateJobStatus) -> None:
        if status is not job.status and status not in TRANSITIONS.get(job.status, frozenset()):
            raise IllegalTransitionError(f"update {job.id}: {job.status.value} -> {status.value} is not allowed")
        job.status = status

    def _artifact(self, job: m.UpdateJob, name: str, data: Any) -> None:
        checkpoint = dict(job.checkpoint or {})
        checkpoint["artifacts"] = {**checkpoint.get("artifacts", {}), name: data}
        job.checkpoint = checkpoint

    def _advance(
        self, job: m.UpdateJob, stage: WorkflowStage, summary: dict[str, Any] | None = None,
        *, next_stage: WorkflowStage | None = None, ms: float | None = None,
    ) -> None:  # fmt: skip
        """Record a completed stage: status, checkpoint, trace event, and the next stage to run."""
        self._set_status(job, STATUS_AFTER[stage])
        checkpoint = dict(job.checkpoint or {})
        completed = [*checkpoint.get("completed", [])]
        if stage.value not in completed:
            completed.append(stage.value)
        checkpoint["completed"] = completed
        job.checkpoint = checkpoint
        if summary is not None:
            self._artifact(job, stage.value, summary)
        following = STAGE_ORDER[STAGE_ORDER.index(stage) + 1] if stage is not W.EVALUATE else W.APPROVAL
        upcoming = next_stage or following
        job.stage = upcoming
        self._note(job, stage, "completed", job.attempts, {"next": upcoming.value}, ms)

    def _remember_resume(self, job: m.UpdateJob) -> None:
        if job.status not in {S.RETRY_WAIT, S.DEAD_LETTER}:
            job.checkpoint = {**(job.checkpoint or {}), "resume_status": job.status.value}

    def _lease(self, job: m.UpdateJob) -> None:
        now = _now()
        lease_seconds = self.settings.update_lease_seconds
        claimed = self.session.execute(
            sa.update(m.UpdateJob)
            .where(
                m.UpdateJob.id == job.id,
                sa.or_(
                    m.UpdateJob.lease_until.is_(None), m.UpdateJob.lease_until < now,
                    m.UpdateJob.lease_owner == self.worker_id,
                ),
            )
            .values(lease_owner=self.worker_id, lease_until=now + dt.timedelta(seconds=lease_seconds))
            .returning(m.UpdateJob.id)
            .execution_options(synchronize_session=False)
        ).first()  # fmt: skip
        if claimed is None:
            raise WorkflowBusyError(f"update {job.id} is being processed by {job.lease_owner}")
        self.session.expire(job, ["lease_owner", "lease_until"])
        self._commit()

    def _unlease(self, job: m.UpdateJob) -> None:
        try:
            job.lease_owner, job.lease_until = None, None
            self._commit()
        except sa_exc.SQLAlchemyError:  # the session is unusable (e.g. the database went away); the lease expires
            log.warning("update_lease_not_released", job_id=str(job.id))

    def _commit(self) -> None:
        if self.commit_checkpoints:
            self.session.commit()
        else:
            self.session.flush()

    def _commit_release(self) -> None:
        """Commit; if the commit fails after a release swapped the alias, swap it back (compensation)."""
        try:
            self._commit()
        except Exception:
            self._restore_alias()
            raise
        self._alias_restore = None

    def _restore_alias(self) -> None:
        if self._alias_restore is None:
            return
        (previous,) = self._alias_restore
        self._alias_restore = None
        alias = self.settings.qdrant_production_alias
        operations: list[qm.AliasOperations] = [qm.DeleteAliasOperation(delete_alias=qm.DeleteAlias(alias_name=alias))]
        if previous is not None:
            operations.append(
                qm.CreateAliasOperation(create_alias=qm.CreateAlias(collection_name=previous, alias_name=alias))
            )
        try:
            self.qdrant.update_collection_aliases(change_aliases_operations=operations)
            log.warning("update_alias_restored", collection=previous)
        except Exception as exc:  # the operator must fix the alias by hand; say so loudly
            log.error("update_alias_restore_failed", collection=previous, error=str(exc)[:300])

    def _drop_collections(self) -> None:
        for collection in self._collections:
            try:
                self.qdrant.delete_collection(collection)
            except Exception as exc:  # report, keep going
                log.error("staged_collection_cleanup_failed", collection=collection, error=str(exc)[:300])
        self._collections = []

    # -- trace -----------------------------------------------------------------------------------------

    def _note(
        self, job: m.UpdateJob, stage: WorkflowStage, event: str, attempt: int = 0,
        detail: dict[str, Any] | None = None, ms: float | None = None,
    ) -> None:  # fmt: skip
        context = trace.get_current_span().get_span_context()
        self._events.append(
            {"job_id": job.id, "stage": stage.value, "event": event, "attempt": attempt, "status": job.status.value,
             "detail": dict(detail or {}), "duration_ms": ms,
             "trace_id": f"{context.trace_id:032x}" if context.trace_id else None}
        )  # fmt: skip

    def _flush_events(self, job: m.UpdateJob) -> None:
        mine = [e for e in self._events if e["job_id"] == job.id]
        if not mine:
            return
        seq = (
            self.session.scalar(
                sa.select(sa.func.coalesce(sa.func.max(m.UpdateJobEvent.seq), 0)).where(
                    m.UpdateJobEvent.update_job_id == job.id
                )
            )
            or 0
        )
        for event in mine:
            seq += 1
            self.session.add(
                m.UpdateJobEvent(
                    update_job_id=job.id, seq=seq, stage=event["stage"], event=event["event"],
                    attempt=event["attempt"], status=event["status"], duration_ms=event["duration_ms"],
                    detail=event["detail"], trace_id=event["trace_id"],
                )
            )  # fmt: skip
        self._events = [e for e in self._events if e["job_id"] != job.id]
        self.session.flush()

    def _audit(self, actor: str, action: str, job: m.UpdateJob, details: dict[str, Any]) -> None:
        self.session.add(
            m.AuditLog(actor=actor, action=action, entity_type="update_job", entity_id=str(job.id),
                       update_job_id=job.id, details=details)
        )  # fmt: skip

    def _duplicate(self, job: m.UpdateJob, event: SourceEvent, actor: str) -> SubmitResult:
        self._note(job, job.stage or W.DONE, "duplicate_event",
                   detail={"trigger": event.trigger, "identifier": event.identifier, "actor": actor})  # fmt: skip
        self._flush_events(job)
        self._commit()
        return SubmitResult(job, duplicate=True)

    # -- data helpers ----------------------------------------------------------------------------------

    def _job(self, job_id: uuid.UUID) -> m.UpdateJob:
        job = self.session.get(m.UpdateJob, job_id)
        if job is None:
            raise UpdateError(f"no update job {job_id}")
        return job

    def _store_parts(self, raw: RawInput) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        for part in raw.parts:
            uri, digest = self.raw_store.put(part.data, part.filename.rsplit(".", 1)[-1])
            parts.append({"uri": uri, "sha256": digest, "media_type": part.media_type.value,
                          "filename": part.filename, "url": part.url, "bytes": len(part.data)})  # fmt: skip
        return parts

    def _load_input(self, job: m.UpdateJob) -> RawInput:
        stored = job.input or {}
        parts: list[RawPart] = []
        for part in stored.get("parts", []):
            data = self.raw_store.get(part["uri"])
            if part.get("sha256") and sha256_hex(data) != part["sha256"]:
                raise PermanentError(f"raw file {part['uri']} no longer matches its hash", code="raw_corrupted")
            parts.append(RawPart(data, MediaType(part["media_type"]), part["filename"], part.get("url")))
        if not parts:
            raise UpdateError(f"update {job.id} has no stored input to apply")
        return RawInput(
            job.source_id, parts, source_url=stored.get("source_url"), hints=dict(stored.get("hints") or {})
        )

    def _observation(self, job: m.UpdateJob) -> m.SourceObservation | None:
        return self.session.get(m.SourceObservation, job.source_observation_id) if job.source_observation_id else None

    def _observation_failed(self, job: m.UpdateJob, error: str) -> None:
        observation = self._observation(job)
        if observation is not None:
            observation.status = ObservationStatus.FETCH_FAILED
            observation.error = error[:1000]

    def _grounded_state(self, job: m.UpdateJob) -> _Grounded:
        """Parse, normalise, ground, resolve and validate the job's raw input (cached per run; deterministic)."""
        cached = self._grounded.get(job.id)
        if cached is not None:
            return cached
        raw = self._load_input(job)
        pipeline = GroundingPipeline(self.session, self.raw_store, today=self.today)
        state = PipelineState(raw)
        reports: list[GroundingStageReport] = []
        steps = [
            (GroundingStage.PARSE, pipeline.parse), (GroundingStage.NORMALIZE, pipeline.normalize),
            (GroundingStage.GROUND, pipeline.ground), (GroundingStage.RESOLVE, pipeline.resolve),
            (GroundingStage.VALIDATE, pipeline.validate),
        ]  # fmt: skip
        for stage, step in steps:
            report = GroundingStageReport(stage)
            started = time.perf_counter()
            try:
                step(state, report)
            except GroundingError as exc:
                report.status = "error"
                report.issues.append(Issue(stage, "STAGE_FAILED", GroundingSeverity.BLOCK, str(exc)))
            report.duration_ms = _ms(started)
            if report.status == "ok" and any(i.severity is GroundingSeverity.BLOCK for i in report.issues):
                report.status = "blocked"
            elif report.status == "ok" and any(i.severity is GroundingSeverity.WARN for i in report.issues):
                report.status = "warn"
            reports.append(report)
            if report.status == "error":
                break
        parsed = state.parsed or parse_legal_text(state.text)
        grounded = _Grounded(raw, state.text, parsed, state, reports)
        self._grounded[job.id] = grounded
        return grounded

    def _grounding_summary(self, grounded: _Grounded) -> dict[str, Any]:
        report = GroundingReport("grounding-v1", True, grounded.reports, grounded.state.decisions, {}, None)
        summary = report.summary()
        summary["citation_outcomes"] = dict(Counter(o.outcome.value for o in grounded.state.citations))
        return summary

    def _retriever(self) -> Retriever:
        return Retriever(
            self.session, qdrant=self.qdrant, embedder=self.embedder, rrf_k=self.settings.rrf_k,
            candidates=self.settings.retrieval_candidates, today=self.today,
        )  # fmt: skip

    # ======================================================================================================
    # Stages
    # ======================================================================================================

    def _discover(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        source = self.session.get_one(m.LegalSource, job.source_id)
        if not source.enabled:
            raise PermanentError(f"source {source.id!r} is disabled", code="source_disabled")
        stored = job.input or {}
        parts = stored.get("parts", [])
        raw_hash = (parts[0]["sha256"] if len(parts) == 1 else _digest([p["sha256"] for p in parts])) if parts else None
        observation = m.SourceObservation(
            source_id=job.source_id,
            url=job.discovered_url or str(stored.get("identifier")),
            source_identifier=str(stored.get("identifier")),
            status=ObservationStatus.FETCHED if parts else ObservationStatus.LISTED,
            fetched_at=_now() if parts else None,
            raw_hash=raw_hash,
            raw_uri=";".join(p["uri"] for p in parts) or None,
            listing_payload={"metadata": stored.get("hints") or {}, "title": stored.get("title"),
                             "trigger": job.trigger, "update_job_id": str(job.id)},
        )  # fmt: skip
        self.session.add(observation)
        self.session.flush()
        job.source_observation_id = observation.id
        source_class = (job.checkpoint or {}).get("source_class", ChangeClass.NEW.value)
        self._advance(job, W.DISCOVER, {"observation_id": str(observation.id), "source_class": source_class})

    def _fetch(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        stored = dict(job.input or {})
        if stored.get("parts"):
            raw = self._load_input(job)  # checks the preserved bytes still match their hashes
            self._advance(job, W.FETCH, {"from": "submitted", "parts": len(raw.parts),
                                         "bytes": sum(len(p.data) for p in raw.parts)})  # fmt: skip
            return
        adapter = self.adapters.get(job.source_id)
        if adapter is None:
            raise PermanentError(f"no adapter configured to fetch from source {job.source_id!r}", code="no_adapter")
        item = DiscoveredItem(
            job.source_id, str(stored.get("identifier")), job.discovered_url, stored.get("title"),
            dict(stored.get("hints") or {}), stored.get("version_tag"),
        )  # fmt: skip
        try:
            fetched = adapter.fetch(item)
        except (AdapterError, NoParseableFileError, HostNotAllowedError, RobotsDisallowedError) as exc:
            raise PermanentError(f"the source refused or has nothing to fetch: {exc}", code="fetch_refused") from exc
        stored["parts"] = self._store_parts(fetched.raw)
        stored["hints"] = {**(stored.get("hints") or {}), **fetched.raw.hints}
        stored["source_url"] = fetched.raw.source_url or stored.get("source_url")
        job.input = stored
        observation = self._observation(job)
        if observation is not None:
            observation.status = ObservationStatus.FETCHED
            observation.fetched_at = fetched.retrieved_at
            observation.http_status = fetched.http_status
            observation.raw_hash = stored["parts"][0]["sha256"]
            observation.raw_uri = ";".join(p["uri"] for p in stored["parts"])
        self._advance(job, W.FETCH, {"from": "source", "parts": len(stored["parts"]),
                                     "retrieved_at": fetched.retrieved_at.isoformat()})  # fmt: skip

    def _parse(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        raw = self._load_input(job)
        text = "\n".join(extract_text(part.data, part.media_type).text for part in raw.parts)
        parsed = parse_legal_text(text)
        report = parse_report(text, parsed, min_coverage=self.settings.update_parse_min_coverage)
        job.new_hash = content_hash(text)
        observation = self._observation(job)
        if observation is not None:
            observation.content_hash = job.new_hash
        summary = {**report.as_dict(), "parser_version": PARSER_VERSION, "text_hash": job.new_hash}
        if not report.ok:
            raise PermanentError("parsing failed: " + "; ".join(report.errors), code="parse_failed", report=summary)
        self._advance(job, W.PARSE, summary)

    def _ground(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        grounded = self._grounded_state(job)
        summary = self._grounding_summary(grounded)
        state, meta = grounded.state, grounded.state.meta
        failed = next((r for r in grounded.reports if r.status == "error"), None)
        if failed is not None:
            raise PermanentError(f"grounding failed at {failed.stage.value}: {failed.issues[-1].message}",
                                 code="grounding_failed", report=summary)  # fmt: skip
        if meta is None or meta.document_number is None or meta.document_type is None:
            raise PermanentError(
                "grounding failed: the document's number or type could not be read; upload it for review",
                code="grounding_failed", report=summary,
            )  # fmt: skip
        if state.hold_reason:
            raise PermanentError(f"grounding failed: {state.hold_reason}; held for review, never merged",
                                 code="grounding_failed", report=summary)  # fmt: skip
        self._advance(job, W.GROUND, summary)

    def _validate(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        grounded = self._grounded_state(job)
        issues = [
            {"stage": i.stage.value, "code": i.code, "severity": i.severity.value, "message": i.message,
             "layer": i.layer}
            for report in grounded.reports for i in report.issues
        ]  # fmt: skip
        blocking = [i for i in issues if i["severity"] == "block"]
        summary = {"issues": issues[:_LISTED], "blocking": len(blocking),
                   "warnings": sum(1 for i in issues if i["severity"] == "warn")}  # fmt: skip
        if blocking:
            raise PermanentError(
                f"validation failed: {blocking[0]['message']}", code="validation_failed", report=summary
            )
        meta = grounded.state.meta
        if meta is None or meta.effective_date is None:
            raise PermanentError(
                "the document needs manual review: no effective date in the text, so no version can be built "
                "(a date is never guessed)", code="needs_review", report=summary,
            )  # fmt: skip
        self._advance(job, W.VALIDATE, summary)

    def _detect_changes(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        grounded = self._grounded_state(job)
        meta = grounded.state.meta
        if meta is None or meta.document_number is None:  # GROUND guarantees both; never continue without them
            raise PermanentError("change detection needs a grounded document number", code="grounding_failed")
        stored = job.input or {}
        hints: dict[str, str] = dict(stored.get("hints") or {})
        source = {"class": (job.checkpoint or {}).get("source_class", "new"), "identifier": stored.get("identifier")}
        same = self.session.scalar(
            sa.select(m.LegalDocument).where(
                m.LegalDocument.source_id == job.source_id, m.LegalDocument.content_hash == job.new_hash
            )
        )
        if same is not None:
            self._unchanged(job, same, hints, source, actor)
            return
        prior = self.session.get(m.LegalDocument, ids.document_id(job.source_id, meta.document_number))
        if prior is not None:
            self._modified(job, prior, grounded, source, hints, actor)
            return
        change_set: dict[str, Any] = {
            "source": source,
            "document": {"class": ChangeClass.NEW.value, "new_hash": job.new_hash,
                         "document_id": ids.document_id(job.source_id, meta.document_number)},
            "metadata": {"class": ChangeClass.UNCHANGED.value, "fields": {}},
            "versions": changes.predicted_version_changes(self.session, meta),
            "provision_changes": [],
            "predicted": True,
        }  # fmt: skip
        change_set["levels"] = changes.summarize_levels(change_set)
        job.change_kind = ChangeKind.NEW_DOCUMENT
        job.diff = change_set
        self._advance(job, W.DETECT_CHANGES, {"levels": change_set["levels"]})

    def _unchanged(
        self, job: m.UpdateJob, same: m.LegalDocument, hints: dict[str, str], source: dict[str, Any], actor: str
    ) -> None:
        """Same text already stored. Source-page metadata may differ: recorded for review; nothing is re-embedded."""
        job.previous_document_id, job.previous_hash = same.id, same.content_hash
        fields = changes.metadata_changes(dict(same.extra.get("source_hints") or {}), hints)
        kind = ChangeKind.METADATA_ONLY if fields else ChangeKind.DUPLICATE_DOCUMENT
        change_set: dict[str, Any] = {
            "source": source,
            "document": {"class": ChangeClass.UNCHANGED.value, "document_id": same.id},
            "metadata": {"class": (ChangeClass.MODIFIED if fields else ChangeClass.UNCHANGED).value, "fields": fields},
            "versions": [], "provision_changes": [],
        }  # fmt: skip
        change_set["levels"] = changes.summarize_levels(change_set)
        job.change_kind = kind
        job.diff = change_set if fields else None
        job.impact_report = {
            "index": {"embeddings_generated": 0, "chunks_reindexed": 0},
            "note": "text unchanged; nothing to stage or re-index"
            + ("; the source's metadata differs and is kept for the reviewer" if fields else ""),
        }
        self._set_status(job, S.SKIPPED_DUPLICATE)
        job.stage = W.DONE
        job.completed_at = _now()
        self._artifact(job, W.DETECT_CHANGES.value, {"levels": change_set["levels"], "metadata": fields})
        self._note(
            job, W.DETECT_CHANGES, "completed", job.attempts, {"outcome": "unchanged", "change_kind": kind.value}
        )
        self._audit(actor, "update.skipped", job, {"change_kind": kind.value})

    def _modified(
        self, job: m.UpdateJob, prior: m.LegalDocument, grounded: _Grounded, source: dict[str, Any],
        hints: dict[str, str], actor: str,
    ) -> None:  # fmt: skip
        """Same document number, different text: report every level of difference. Applying it is a person's call
        (a correction of the stored version, or a new version?), so the job stops here as a proposal."""
        job.change_kind = ChangeKind.CHANGED_DOCUMENT
        job.previous_document_id, job.previous_hash = prior.id, prior.content_hash
        version_id = self.session.scalar(
            sa.select(m.LegalVersionDocument.legal_version_id).where(
                m.LegalVersionDocument.legal_document_id == prior.id
            )
        )
        job.previous_version_id = version_id
        old = changes.provisions_of_version(self.session, version_id) if version_id else {}
        diff = changes.diff_provisions(old, changes.provisions_of_parsed(grounded.parsed))
        touched = [*diff.paths(ChangeClass.MODIFIED), *diff.paths(ChangeClass.UNKNOWN)]
        chunk_paths = self.session.execute(
            sa.select(m.LegalChunk.id, m.LegalChunk.provision_paths).where(
                m.LegalChunk.legal_version_id == version_id, m.LegalChunk.chunking_version == CHUNKING_VERSION
            )
        ).all()
        affected = [cid for cid, paths in chunk_paths if any(paths_overlap(p, t) for p in paths for t in touched)]
        change_set: dict[str, Any] = {
            "source": source,
            "document": {"class": ChangeClass.MODIFIED.value, "document_id": prior.id,
                         "previous_hash": prior.content_hash, "new_hash": job.new_hash},
            "metadata": {"class": ChangeClass.UNCHANGED.value,
                         "fields": changes.metadata_changes(dict(prior.extra.get("source_hints") or {}), hints)},
            "versions": [{"version_id": version_id, "class": ChangeClass.UNKNOWN.value,
                          "note": "correction of this version or a new version: a reviewer decides"}],
            "provision_changes": [{"old_version": version_id, "new_version": "incoming text", "kind": "same_number",
                                   **diff.as_dict()}],
        }  # fmt: skip
        if change_set["metadata"]["fields"]:
            change_set["metadata"]["class"] = ChangeClass.MODIFIED.value
        change_set["levels"] = changes.summarize_levels(change_set)
        job.diff = change_set
        job.impact_report = {
            "document_id": prior.id, "version_id": version_id, "chunks_needing_new_embeddings": len(affected),
            "chunks_total": len(chunk_paths), "sample_chunks": affected[:20],
        }  # fmt: skip
        job.validation_report = {
            "passed": False,
            "gates": [],
            "note": "A changed text under an existing document number is not applied automatically: decide whether "
            "it is a correction of the same version or a new one, then load it through a reviewed manual update.",
        }
        self._set_status(job, S.PROPOSED)
        job.stage = W.DONE
        self._artifact(job, W.DETECT_CHANGES.value, {"levels": change_set["levels"]})
        self._note(job, W.DETECT_CHANGES, "completed", job.attempts, {"outcome": "modified", **diff.counts})
        self._audit(actor, "update.proposed", job, {"status": S.PROPOSED.value, **diff.counts})

    def _analyze_impact(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        predicted = predicted_impact(
            self.session, (job.diff or {}).get("versions", []), eval_files=self.settings.update_impact_eval_files
        )
        job.impact_report = {"predicted": predicted}
        self._advance(job, W.ANALYZE_IMPACT, {"works": predicted["works"], "versions": predicted["versions"],
                                              "chunks": predicted["chunks"]})  # fmt: skip

    def _stage_index_evaluate(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        """Apply the update in a savepoint, build the staged index, run the gates, then roll it all back."""
        outcome = self._staged_apply(job, actor, fresh, release=False)
        persist_vectors(self.session, self.embedder, fresh)  # the dry run rolled the cache rows back with it
        predicted = (job.impact_report or {}).get("predicted")
        job.diff = outcome.change_set
        job.impact_report = {**outcome.impact, "predicted": predicted}
        job.validation_report = outcome.validation
        job.plan_fingerprint = outcome.fingerprint
        timings = outcome.timings
        self._advance(job, W.STAGE, {"document_id": outcome.document_id, "version_id": outcome.version_id,
                                     "closed_versions": outcome.closed}, ms=timings.get("stage"))  # fmt: skip
        self._advance(job, W.INDEX, outcome.impact.get("index", {}), ms=timings.get("index"))
        self._advance(job, W.EVALUATE, {"passed": outcome.passed, "plan_fingerprint": outcome.fingerprint},
                      next_stage=W.APPROVAL if outcome.passed else W.DONE, ms=timings.get("evaluate"))  # fmt: skip
        if outcome.passed:
            self._set_status(job, S.AWAITING_APPROVAL)
        else:
            self._set_status(job, S.REJECTED)
            job.error = "release gates failed on the staged index"
            job.completed_at = _now()
        self._audit(actor, "update.proposed", job, {"status": job.status.value, "gates": outcome.passed})

    def _publish(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector]) -> None:
        outcome = self._staged_apply(job, actor, fresh, release=True)
        persist_vectors(self.session, self.embedder, fresh)
        review = self.session.scalars(
            sa.select(m.UpdateReview)
            .where(m.UpdateReview.update_job_id == job.id, m.UpdateReview.decision == ReviewDecision.APPROVE)
            .order_by(m.UpdateReview.id.desc())
        ).first()
        if outcome.stale:
            if review is not None:
                review.outcome = "superseded"
            self._note(job, W.PUBLISH, "stale_plan", job.attempts,
                       {"reviewed": job.plan_fingerprint, "now": outcome.fingerprint})  # fmt: skip
            job.approved_by = job.approved_at = None
            job.error = ("the corpus or the released index changed after this proposal was evaluated; it was staged "
                         "again and needs a new approval")  # fmt: skip
            self._set_status(job, S.IMPACT_ANALYZED)
            job.stage = W.STAGE
            self._audit(actor, "update.restaged", job, {"reviewed": job.plan_fingerprint, "now": outcome.fingerprint})
            return
        job.validation_report = outcome.validation
        job.impact_report = {**outcome.impact, "predicted": (job.impact_report or {}).get("predicted")}
        job.diff = outcome.change_set
        job.completed_at = _now()
        job.stage = W.DONE
        if not outcome.passed:
            self._set_status(job, S.REJECTED)
            job.error = "release gates failed when the approved update was applied; nothing was released"
            if review is not None:
                review.outcome = "gates_failed"
            self._note(job, W.PUBLISH, "gates_failed", job.attempts)
            self._audit(actor, "update.rejected", job, {"reason": "gates_failed_at_release"})
            return
        job.discovered_document_id = outcome.document_id
        job.proposed_version_id = outcome.version_id
        job.staged_index_version_id = outcome.index_id
        job.previous_version_id = outcome.closed[0] if outcome.closed else None
        job.error = None
        self._set_status(job, S.RELEASED)
        self.session.add(
            m.PublicationEvent(
                kind=PublicationKind.PUBLISH, update_job_id=job.id, index_version_id=outcome.index_id,
                previous_index_version_id=outcome.parent_index_id, actor=actor, note=job.approval_note,
                plan_fingerprint=outcome.fingerprint,
                dataset={"document": outcome.document_id, "activated_versions": outcome.activated,
                         "closed_versions": outcome.closed},
            )
        )  # fmt: skip
        if review is not None:
            review.outcome = "released"
        published = {"index_version_id": outcome.index_id, "previous": outcome.parent_index_id}
        self._note(job, W.PUBLISH, "published", job.attempts, published, outcome.timings.get("index"))
        self._audit(actor, "update.released", job, {"index_version_id": outcome.index_id, "note": job.approval_note})

    # -- the staged apply (shared by evaluation and publication) ---------------------------------------

    def _staged_apply(self, job: m.UpdateJob, actor: str, fresh: dict[str, Vector], *, release: bool) -> _StagedOutcome:
        grounded = self._grounded_state(job)
        parent = released_index(self.session)
        retriever = self._retriever()
        predicted_versions = [str(v["version_id"]) for v in (job.diff or {}).get("versions", []) if v.get("version_id")]
        # Baselines are measured on the released state, before the update changes which versions apply.
        baseline = (
            regression_metrics(retriever, self.regression_queries, parent.id)
            if parent is not None and self.regression_queries
            else None
        )
        hits_before = self._hits_in_versions(retriever, parent, predicted_versions)
        agent_baseline = agent_evidence(self.session, self.agent_cases, self.today) if self.agent_cases else None
        ontology_before = ontology_counts(self.session) if self.settings.update_ontology_gate else None
        timings: dict[str, float] = {}
        inner = self.session.begin_nested()
        try:
            started = time.perf_counter()
            store_report = GroundingStageReport(GroundingStage.STORE)
            pipeline = GroundingPipeline(self.session, self.raw_store, today=self.today)
            pipeline.store(grounded.state, store_report, actor)
            result = grounded.state.stored
            if result is None or result.outcome is not IngestOutcome.CREATED or result.version_id is None:
                outcome = result.outcome.value if result else "nothing stored"
                issues = "; ".join((result.issues if result else [])[:5]) or "no version could be built"
                raise PermanentError(f"the document needs manual review ({outcome}): {issues}", code="needs_review",
                                     report={"issues": result.issues[:50] if result else []})  # fmt: skip
            document_id, version_id = str(result.document_id), result.version_id
            consolidated = [(item.base_version_id, item.version_id) for item in result.consolidated]
            closed = list(result.closed_versions)
            versions = changes.exact_version_changes(
                self.session, new_version_ids=[version_id], closed_version_ids=closed, consolidated=consolidated,
                document_id=document_id,
            )  # fmt: skip
            provision_changes: list[dict[str, Any]] = []
            for item in result.consolidated:
                repealed = {t for applied in item.applied if applied.get("operation") == "repeal"
                            for t in applied.get("targets", [])}  # fmt: skip
                diff = changes.diff_provisions(
                    changes.provisions_of_version(self.session, item.base_version_id),
                    changes.provisions_of_version(self.session, item.version_id),
                    repealed_paths=repealed,
                )
                provision_changes.append({"old_version": item.base_version_id, "new_version": item.version_id,
                                          "kind": "amendment", **diff.as_dict()})  # fmt: skip
            timings["stage"] = _ms(started)

            started = time.perf_counter()
            plan = plan_incremental(self.session, parent, self.embedder)
            index_report = build_incremental(
                self.session, self.qdrant, self.embedder, self.settings, actor=actor, parent=parent, plan=plan,
                fresh_vectors=fresh,
            )  # fmt: skip
            self._collections.append(index_report.collection_name)
            timings["index"] = _ms(started)

            started = time.perf_counter()
            closed_set = set(closed)
            retrieval_changed = {
                "checked": len(hits_before),
                "queries": sorted(q for q, versions_hit in hits_before.items() if versions_hit & closed_set)[:_LISTED],
            }
            impact = build_impact(
                self.session, result, index_stats=index_report.as_dict(),
                eval_files=self.settings.update_impact_eval_files, retrieval_results=retrieval_changed,
            )  # fmt: skip
            change_set = {
                **{k: v for k, v in (job.diff or {}).items() if k in {"source", "document", "metadata"}},
                "versions": versions,
                "provision_changes": provision_changes,
                "predicted": False,
            }
            change_set["levels"] = changes.summarize_levels(change_set)
            index = self.session.get_one(m.IndexVersion, index_report.index_version_id)
            version = self.session.get_one(m.LegalVersion, version_id)
            document = self.session.get_one(m.LegalDocument, document_id)
            closed_rows = [self.session.get_one(m.LegalVersion, v) for v in closed]
            excluded = sorted(
                {q for found in affected_eval_queries([self.settings.update_regression_queries], closed).values()
                 for q in found}
                | {q.id for q in self.regression_queries
                   if q.as_of is None and any(key.startswith(f"{v}#") for key in q.relevant for v in closed)}
            )  # fmt: skip
            validation = run_gates(
                self.session, self.qdrant, retriever,
                GateInputs(
                    index=index, version=version, document_number=document.document_number or "",
                    closed_versions=closed_rows, today=self.today, baseline=baseline,
                    regression_queries=self.regression_queries, excluded_queries=excluded,
                    tolerance=self.settings.update_regression_tolerance,
                    parse_report=dict((job.checkpoint or {}).get("artifacts", {}).get(W.PARSE.value, {})),
                    grounding_issues=dict((job.checkpoint or {}).get("artifacts", {}).get(W.VALIDATE.value, {})).get(
                        "issues", []),
                    ontology_before=ontology_before, change_set=change_set, impact=impact,
                    agent_cases=self.agent_cases, agent_baseline=agent_baseline,
                    max_invalid_citation_share=self.settings.update_max_invalid_citation_share,
                ),
            )  # fmt: skip
            fingerprint = plan_fingerprint(
                plan,
                {"document": document_id, "version": version_id, "consolidated": sorted(consolidated),
                 "closed": sorted((v.id, v.valid_to.isoformat() if v.valid_to else None) for v in closed_rows)},
            )  # fmt: skip
            timings["evaluate"] = _ms(started)
            outcome = _StagedOutcome(
                validation.passed, change_set, impact, validation.as_dict(), fingerprint, document_id, version_id,
                closed, [version_id, *(new for _, new in consolidated)], index.id, parent.id if parent else None,
                timings,
            )  # fmt: skip
            if release:
                if job.plan_fingerprint is not None and fingerprint != job.plan_fingerprint:
                    outcome.stale = True
                elif validation.passed:
                    index.status = IndexStatus.VALIDATED
                    index.evaluation_report = outcome.validation
                    self._alias_restore = (parent.collection_name if parent else None,)
                    release_index(self.session, self.qdrant, self.settings, index.id, actor=actor)
                    inner.commit()
                    self._collections.remove(index_report.collection_name)  # it is production now
                    outcome.released = True
                    return outcome
            inner.rollback()
            self._drop_collections()
            return outcome
        except BaseException:
            if inner.is_active:
                inner.rollback()
            raise

    def _hits_in_versions(
        self, retriever: Retriever, parent: m.IndexVersion | None, versions: list[str]
    ) -> dict[str, set[str]]:
        """Released top-10 results of each undated regression query that come from versions the update may end."""
        if parent is None or not versions or not self.regression_queries:
            return {}
        watched = set(versions)
        found: dict[str, set[str]] = {}
        for query in self.regression_queries:
            if query.as_of is not None:
                continue
            response = retriever.search(
                SearchRequest(query.query, top_k=10, mode=SearchMode.HYBRID, index_version_id=parent.id)
            )
            found[query.id] = {hit.version_id for hit in response.hits if hit.version_id in watched}
        return found


def job_trace(session: Session, job_id: uuid.UUID) -> list[dict[str, Any]]:
    """The job's event trace, oldest first."""
    rows = session.scalars(
        sa.select(m.UpdateJobEvent).where(m.UpdateJobEvent.update_job_id == job_id).order_by(m.UpdateJobEvent.seq)
    ).all()
    return [
        {"seq": e.seq, "at": e.occurred_at.isoformat(), "stage": e.stage, "event": e.event, "attempt": e.attempt,
         "status": e.status, "ms": e.duration_ms, "detail": e.detail, "trace_id": e.trace_id}
        for e in rows
    ]  # fmt: skip


def job_preview(session: Session, job: m.UpdateJob) -> dict[str, Any]:
    """What a reviewer reads before deciding: diff, impact, evaluation, approval history, publication history."""
    reviews = session.scalars(
        sa.select(m.UpdateReview).where(m.UpdateReview.update_job_id == job.id).order_by(m.UpdateReview.id)
    ).all()
    publications = session.scalars(
        sa.select(m.PublicationEvent)
        .where(m.PublicationEvent.update_job_id == job.id)
        .order_by(m.PublicationEvent.occurred_at)
    ).all()
    artifacts = (job.checkpoint or {}).get("artifacts", {})
    return {
        "id": str(job.id),
        "status": job.status.value,
        "stage": job.stage.value if job.stage else None,
        "change_kind": job.change_kind.value if job.change_kind else None,
        "levels": (job.diff or {}).get("levels"),
        "diff": job.diff,
        "impact": job.impact_report,
        "evaluation": job.validation_report,
        "plan_fingerprint": job.plan_fingerprint,
        "parse": artifacts.get(W.PARSE.value),
        "grounding": artifacts.get(W.GROUND.value),
        "failure": artifacts.get("failure"),
        "approvals": [
            {"decision": r.decision.value, "actor": r.actor, "note": r.note, "at": r.occurred_at.isoformat(),
             "plan_fingerprint": r.plan_fingerprint, "outcome": r.outcome}
            for r in reviews
        ],
        "publications": [
            {"kind": p.kind.value, "index_version_id": p.index_version_id, "previous": p.previous_index_version_id,
             "actor": p.actor, "at": p.occurred_at.isoformat(), "dataset": p.dataset}
            for p in publications
        ],
    }  # fmt: skip


def publication_history(session: Session, limit: int = 50) -> list[dict[str, Any]]:
    rows = session.scalars(
        sa.select(m.PublicationEvent).order_by(m.PublicationEvent.occurred_at.desc()).limit(limit)
    ).all()
    return [
        {"id": str(p.id), "kind": p.kind.value, "update_job_id": str(p.update_job_id) if p.update_job_id else None,
         "index_version_id": p.index_version_id, "previous_index_version_id": p.previous_index_version_id,
         "actor": p.actor, "note": p.note, "at": p.occurred_at.isoformat(), "dataset": p.dataset}
        for p in rows
    ]  # fmt: skip


__all__ = [
    "STAGE_ORDER",
    "TRANSITIONS",
    "IllegalTransitionError",
    "SourceEvent",
    "SubmitResult",
    "UpdateError",
    "UpdateWorkflow",
    "WorkflowBusyError",
    "job_preview",
    "job_trace",
    "publication_history",
]
