"""The legal update workflow (FR-17, AC-3, AC-4, AC-5): propose, approve, reject, roll back.

Nothing a proposal contains reaches users before a human approves it:

1. ``propose`` classifies a discovered document (duplicate, metadata-only, changed, new). A new document is
   then applied *inside a savepoint*: ingested, indexed into a staged collection, checked by the release gates.
   The savepoint is rolled back and the staged collection dropped, so the legal store and the released index
   are untouched; only the proposal (diff, impact report, gate results) is saved on the update job.
2. ``approve`` repeats exactly the same steps for real and, if the gates still pass, moves the production
   alias to the new index. A gate failure rolls everything back and rejects the job.
3. ``rollback`` points the alias back at the previous index, reopens the versions the update had ended, and
   marks the new version as a draft, which temporal resolution ignores. Nothing is deleted.

All steps are deterministic code; no model is involved.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ChangeKind, IndexStatus, ProvisionType, UpdateJobStatus, VersionStatus
from vietlaw.eval.retrieval import EvalQuery, load_queries
from vietlaw.ingest import ids
from vietlaw.ingest.extract import MediaType, extract_text
from vietlaw.ingest.metadata import extract_metadata
from vietlaw.ingest.parser import parse_legal_text
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestOutcome, RawInput, RawPart
from vietlaw.ingest.text import content_hash
from vietlaw.logs import get_logger
from vietlaw.retrieval.chunking import CHUNKING_VERSION
from vietlaw.retrieval.embedding import Embedder
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.search import Retriever, paths_overlap
from vietlaw.update.gates import regression_metrics, run_gates
from vietlaw.update.impact import affected_eval_queries, build_impact

log = get_logger(__name__)

_DIVISIONS = {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}
_LISTED = 200


class UpdateError(ValueError):
    """The requested transition is not possible for this update job."""


@dataclass(frozen=True, slots=True)
class _Applied:
    passed: bool
    impact: dict[str, Any]
    validation: dict[str, Any]
    document_id: str
    version_id: str
    index_version_id: str
    closed_versions: list[str]


class UpdateService:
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

    # -- propose ---------------------------------------------------------------------------------------

    def propose(self, raw: RawInput, *, actor: str, discovered_url: str | None = None) -> m.UpdateJob:
        """Classify a discovered document and, when it is new, prepare a validated update proposal."""
        if not raw.parts:
            raise UpdateError("nothing to process")
        if self.session.get(m.LegalSource, raw.source_id) is None:
            raise UpdateError(f"unknown source {raw.source_id!r}; register it first")
        job = m.UpdateJob(
            source_id=raw.source_id,
            status=UpdateJobStatus.DISCOVERED,
            discovered_url=discovered_url or raw.source_url,
        )
        self.session.add(job)
        self.session.flush()

        stored = [self.raw_store.put(part.data, part.filename.rsplit(".", 1)[-1]) for part in raw.parts]
        job.input = {
            "source_url": raw.source_url,
            "hints": raw.hints,
            "parts": [
                {"uri": uri, "media_type": part.media_type.value, "filename": part.filename, "url": part.url}
                for (uri, _), part in zip(stored, raw.parts, strict=True)
            ],
        }
        text = "\n".join(extract_text(part.data, part.media_type).text for part in raw.parts)
        job.new_hash = content_hash(text)
        job.status = UpdateJobStatus.FETCHED

        same = self.session.scalar(
            sa.select(m.LegalDocument).where(
                m.LegalDocument.source_id == raw.source_id, m.LegalDocument.content_hash == job.new_hash
            )
        )
        if same is not None:
            return self._finish_duplicate(job, same, raw, actor)

        parsed = parse_legal_text(text)
        preamble = next((n.own_text for n in parsed.nodes if n.provision_type is ProvisionType.PREAMBLE), "")
        meta = extract_metadata(parsed, preamble_text=preamble)
        job.status = UpdateJobStatus.PARSED
        if meta.document_number is None or meta.document_type is None:
            return self._fail(job, actor, "the document's number or type could not be read; upload it for review")
        job.status = UpdateJobStatus.IDENTIFIED

        prior = self.session.get(m.LegalDocument, ids.document_id(raw.source_id, meta.document_number))
        if prior is not None:
            return self._propose_changed(job, prior, parsed.all_nodes(), actor)

        job.change_kind = ChangeKind.NEW_DOCUMENT
        applied = self._apply(job, raw, actor, release=False)
        if applied is None:
            return job
        job.diff = {"provision_diff": applied.impact["provision_diff"]}
        job.impact_report = applied.impact
        job.validation_report = applied.validation
        if applied.passed:
            job.status = UpdateJobStatus.AWAITING_APPROVAL
        else:
            job.status = UpdateJobStatus.REJECTED
            job.error = "release gates failed on the staged index"
            job.completed_at = dt.datetime.now(dt.UTC)
        self._audit(actor, "update.proposed", job, {"status": job.status.value, "gates": applied.validation["passed"]})
        return job

    def _finish_duplicate(self, job: m.UpdateJob, same: m.LegalDocument, raw: RawInput, actor: str) -> m.UpdateJob:
        job.previous_document_id = same.id
        job.previous_hash = same.content_hash
        stored_hints = dict(same.extra.get("source_hints") or {})
        changed = {
            key: {"stored": stored_hints.get(key), "source": value}
            for key, value in raw.hints.items()
            if stored_hints.get(key) != value
        }
        # Same text, different source-page metadata: recorded for a reviewer, and nothing is re-embedded.
        kind = ChangeKind.METADATA_ONLY if changed else ChangeKind.DUPLICATE_DOCUMENT
        job.change_kind = kind
        job.diff = {"metadata": changed} if changed else None
        job.impact_report = {"index": {"embeddings_generated": 0}, "note": "text unchanged; no re-indexing needed"}
        job.status = UpdateJobStatus.SKIPPED_DUPLICATE
        job.completed_at = dt.datetime.now(dt.UTC)
        self._audit(actor, "update.skipped", job, {"change_kind": kind.value})
        return job

    def _propose_changed(self, job: m.UpdateJob, prior: m.LegalDocument, nodes: list[Any], actor: str) -> m.UpdateJob:
        """Same document number, different text: report exactly what differs. Applying it is a human decision."""
        job.change_kind = ChangeKind.CHANGED_DOCUMENT
        job.previous_document_id = prior.id
        job.previous_hash = prior.content_hash
        version_id = self.session.scalar(
            sa.select(m.LegalVersionDocument.legal_version_id).where(
                m.LegalVersionDocument.legal_document_id == prior.id
            )
        )
        job.previous_version_id = version_id
        stored = dict(
            self.session.execute(
                sa.select(m.LegalProvision.path, m.LegalProvision.content_hash).where(
                    m.LegalProvision.legal_version_id == version_id
                )
            ).all()
        )
        incoming: dict[str, str] = {}
        for node in nodes:
            text = (node.label_line or "") if node.provision_type in _DIVISIONS else node.full_text
            incoming[node.path] = content_hash(text)
        changed = sorted(path for path in stored.keys() & incoming.keys() if stored[path] != incoming[path])
        added = sorted(incoming.keys() - stored.keys())
        removed = sorted(stored.keys() - incoming.keys())
        touched = [*changed, *removed]
        chunk_paths = self.session.execute(
            sa.select(m.LegalChunk.id, m.LegalChunk.provision_paths).where(
                m.LegalChunk.legal_version_id == version_id, m.LegalChunk.chunking_version == CHUNKING_VERSION
            )
        ).all()
        affected_chunks = [
            chunk_id for chunk_id, paths in chunk_paths if any(paths_overlap(p, t) for p in paths for t in touched)
        ]
        job.diff = {
            "changed": changed[:_LISTED],
            "added": added[:_LISTED],
            "removed": removed[:_LISTED],
            "counts": {"changed": len(changed), "added": len(added), "removed": len(removed)},
        }
        job.impact_report = {
            "document_id": prior.id,
            "version_id": version_id,
            "chunks_needing_new_embeddings": len(affected_chunks),
            "chunks_total": len(chunk_paths),
            "sample_chunks": affected_chunks[:20],
        }
        job.validation_report = {
            "passed": False,
            "gates": [],
            "note": "A changed text under an existing document number is not applied automatically: decide whether "
            "it is a correction of the same version or a new one, then load it through a reviewed manual update.",
        }
        job.status = UpdateJobStatus.PROPOSED
        self._audit(
            actor,
            "update.proposed",
            job,
            {"status": job.status.value, "changed": len(changed), "added": len(added), "removed": len(removed)},
        )
        return job

    # -- apply (dry run or for real) -------------------------------------------------------------------

    def _apply(self, job: m.UpdateJob, raw: RawInput, actor: str, *, release: bool) -> _Applied | None:
        """Ingest, build a staged index and run the gates inside a savepoint.

        With ``release=False``, or when a gate fails, the savepoint is rolled back and the collection dropped.
        Returns None when the document could not be applied at all (the job is then marked failed).
        """
        parent = released_index(self.session)
        retriever = Retriever(
            self.session, qdrant=self.qdrant, embedder=self.embedder, rrf_k=self.settings.rrf_k,
            candidates=self.settings.retrieval_candidates, today=self.today,
        )  # fmt: skip
        # The baseline must be measured before the update changes which versions are in force.
        baseline = (
            regression_metrics(retriever, self.regression_queries, parent.id)
            if parent is not None and self.regression_queries
            else None
        )
        savepoint = self.session.begin_nested()
        collection: str | None = None
        try:
            result = IngestionService(self.session, self.raw_store, today=self.today).ingest(raw, actor=actor)
            if result.outcome is not IngestOutcome.CREATED or result.version_id is None:
                savepoint.rollback()
                issues = "; ".join(result.issues[:5]) or "no version could be built"
                self._fail(job, actor, f"the document needs manual review ({result.outcome.value}): {issues}")
                return None
            report = build_index(
                self.session, self.qdrant, self.embedder, self.settings, actor=actor,
                parent_index_version_id=parent.id if parent else None,
            )  # fmt: skip
            collection = report.collection_name
            impact = build_impact(self.session, result, report, eval_files=self.settings.update_impact_eval_files)
            index = self.session.get_one(m.IndexVersion, report.index_version_id)
            version = self.session.get_one(m.LegalVersion, result.version_id)
            document = self.session.get_one(m.LegalDocument, result.document_id)
            closed = [self.session.get_one(m.LegalVersion, version_id) for version_id in result.closed_versions]
            excluded = sorted(
                {
                    query_id
                    for query_ids in affected_eval_queries(
                        [self.settings.update_regression_queries], result.closed_versions
                    ).values()
                    for query_id in query_ids
                }
                | self._affected_in_memory(result.closed_versions)
            )
            validation = run_gates(
                self.session, self.qdrant, retriever, index=index, version=version,
                document_number=document.document_number or "", closed_versions=closed, baseline=baseline,
                regression_queries=self.regression_queries, excluded_queries=excluded,
                tolerance=self.settings.update_regression_tolerance, today=self.today,
            )  # fmt: skip
            applied = _Applied(
                validation.passed, impact, validation.as_dict(), document.id, version.id, index.id,
                list(result.closed_versions),
            )  # fmt: skip
            if release and validation.passed:
                index.status = IndexStatus.VALIDATED
                index.evaluation_report = applied.validation
                release_index(self.session, self.qdrant, self.settings, index.id, actor=actor)
                savepoint.commit()
            else:
                savepoint.rollback()
                self.qdrant.delete_collection(collection)
            return applied
        except Exception as exc:
            if savepoint.is_active:
                savepoint.rollback()
            if collection is not None:
                try:
                    self.qdrant.delete_collection(collection)
                except Exception as cleanup_error:  # report, but keep the original failure
                    log.error("staged_collection_cleanup_failed", collection=collection, error=str(cleanup_error)[:300])
            log.warning("update_apply_failed", job_id=str(job.id), error=str(exc)[:300])
            self._fail(job, actor, f"{type(exc).__name__}: {exc}")
            return None

    def _affected_in_memory(self, closed_version_ids: list[str]) -> set[str]:
        """Regression queries given directly (not from the configured file) that the update invalidates."""
        return {
            query.id
            for query in self.regression_queries
            if query.as_of is None
            and any(key.startswith(f"{version}#") for key in query.relevant for version in closed_version_ids)
        }

    # -- decisions -------------------------------------------------------------------------------------

    def approve(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        """Apply an awaiting proposal for real and release its index. Gates run again on the real state."""
        job = self._job(job_id)
        if job.status is not UpdateJobStatus.AWAITING_APPROVAL:
            raise UpdateError(
                f"update {job.id} is {job.status.value}; only proposals awaiting approval can be approved"
            )
        raw = self._load_input(job)
        job.approved_by, job.approved_at, job.approval_note = actor, dt.datetime.now(dt.UTC), note
        applied = self._apply(job, raw, actor, release=True)
        if applied is None:
            return job
        job.impact_report = applied.impact
        job.validation_report = applied.validation
        job.completed_at = dt.datetime.now(dt.UTC)
        if not applied.passed:
            job.status = UpdateJobStatus.REJECTED
            job.error = "release gates failed when the approved update was applied; nothing was released"
            self._audit(actor, "update.rejected", job, {"reason": "gates_failed_at_release"})
            return job
        job.discovered_document_id = applied.document_id
        job.proposed_version_id = applied.version_id
        job.staged_index_version_id = applied.index_version_id
        job.previous_version_id = applied.closed_versions[0] if applied.closed_versions else None
        job.status = UpdateJobStatus.RELEASED
        self._audit(actor, "update.released", job, {"index_version_id": applied.index_version_id, "note": note})
        return job

    def reject(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        job = self._job(job_id)
        if job.status not in {UpdateJobStatus.AWAITING_APPROVAL, UpdateJobStatus.PROPOSED}:
            raise UpdateError(f"update {job.id} is {job.status.value}; only open proposals can be rejected")
        job.status = UpdateJobStatus.REJECTED
        job.approved_by, job.approved_at, job.approval_note = actor, dt.datetime.now(dt.UTC), note
        job.completed_at = dt.datetime.now(dt.UTC)
        self._audit(actor, "update.rejected", job, {"reason": "reviewer", "note": note})
        return job

    def rollback(self, job_id: uuid.UUID, *, actor: str, note: str | None = None) -> m.UpdateJob:
        """Undo a released update: previous index back in production, ended versions reopened."""
        job = self._job(job_id)
        if job.status is not UpdateJobStatus.RELEASED or job.staged_index_version_id is None:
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
        job.status = UpdateJobStatus.ROLLED_BACK
        job.completed_at = dt.datetime.now(dt.UTC)
        self._audit(
            actor, "update.rolled_back", job,
            {"restored_index": current.parent_index_version_id, "reopened_versions": reopened, "note": note},
        )  # fmt: skip
        return job

    # -- helpers ---------------------------------------------------------------------------------------

    def _job(self, job_id: uuid.UUID) -> m.UpdateJob:
        job = self.session.get(m.UpdateJob, job_id)
        if job is None:
            raise UpdateError(f"no update job {job_id}")
        return job

    def _load_input(self, job: m.UpdateJob) -> RawInput:
        stored = job.input or {}
        parts = [
            RawPart(self.raw_store.get(part["uri"]), MediaType(part["media_type"]), part["filename"], part.get("url"))
            for part in stored.get("parts", [])
        ]
        if not parts:
            raise UpdateError(f"update {job.id} has no stored input to apply")
        return RawInput(
            job.source_id, parts, source_url=stored.get("source_url"), hints=dict(stored.get("hints") or {})
        )

    def _fail(self, job: m.UpdateJob, actor: str, error: str) -> m.UpdateJob:
        job.status = UpdateJobStatus.FAILED
        job.error = error[:2000]
        job.completed_at = dt.datetime.now(dt.UTC)
        self._audit(actor, "update.failed", job, {"error": error[:300]})
        return job

    def _audit(self, actor: str, action: str, job: m.UpdateJob, details: dict[str, Any]) -> None:
        self.session.add(
            m.AuditLog(
                actor=actor, action=action, entity_type="update_job", entity_id=str(job.id), update_job_id=job.id,
                details=details,
            )
        )  # fmt: skip
        self.session.flush()
