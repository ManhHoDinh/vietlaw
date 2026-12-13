"""Grounding pipeline: Discover -> Parse -> Normalize -> Ground -> Resolve -> Validate -> Store.

Each stage is a function with a typed input and output, so it can be tested alone, and each one reports what it
did (counts, issues, duration) in a ``StageReport``, logged and traced as ``grounding.<stage>``. Nothing is written
before Store; ``dry_run=True`` runs everything up to Store and writes nothing.

Grounding decides *which canonical entities* a raw document is about. It never merges silently: when identity is
uncertain (a local number without an issuer, a title that fits several works) the document is stored for review
without being attached to a work.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from opentelemetry import trace
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, ProvisionType
from vietlaw.grounding.citation_parser import parse_citations
from vietlaw.grounding.citation_resolver import (
    CitationResolver,
    CitingContext,
    PendingVersion,
    ResolutionOutcome,
    resolve_version,
)
from vietlaw.ingest import ids
from vietlaw.ingest.extract import ExtractedText, extract_text
from vietlaw.ingest.metadata import DocumentMetadata, extract_metadata
from vietlaw.ingest.parser import ParsedDocument, ProvisionNode, parse_legal_text
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import (
    IngestionService,
    IngestOutcome,
    IngestResult,
    RawInput,
    effective_certainty,
    hint_conflicts,
)
from vietlaw.ingest.text import content_hash, normalize_label, sha256_hex
from vietlaw.logs import get_logger

log = get_logger(__name__)
tracer = trace.get_tracer("vietlaw.grounding")

PIPELINE_VERSION = "grounding-v1"


class Stage(StrEnum):
    DISCOVER = "discover"
    PARSE = "parse"
    NORMALIZE = "normalize"
    GROUND = "ground"
    RESOLVE = "resolve"
    VALIDATE = "validate"
    STORE = "store"


class Severity(StrEnum):
    INFO = "info"
    WARN = "warn"
    BLOCK = "block"  # the document is stored for review only (identity), or not at all (nothing parsed)


@dataclass(frozen=True, slots=True)
class Issue:
    stage: Stage
    code: str
    severity: Severity
    message: str
    hint: str = ""
    layer: str = ""  # structural | referential | temporal | citation | semantic (validation issues)


@dataclass(slots=True)
class StageReport:
    stage: Stage
    status: str = "ok"  # ok | warn | blocked | error | skipped
    duration_ms: float = 0.0
    counts: dict[str, Any] = field(default_factory=dict[str, Any])
    issues: list[Issue] = field(default_factory=list[Issue])


class Decision(StrEnum):
    MATCHED = "matched"  # an existing entity with the same canonical identity
    NEW = "new"  # no such entity yet; it will be created
    UNCERTAIN = "uncertain"  # identity cannot be established; held for review, never merged
    DUPLICATE = "duplicate"  # the same bytes from the same source are already stored
    CONFLICT = "conflict"  # same identity, different text: the update workflow decides


@dataclass(slots=True)
class EntityDecision:
    entity: str  # work | document | authority | version | relationship
    decision: Decision
    canonical_id: str | None
    reason: str


@dataclass(slots=True)
class PipelineState:
    raw: RawInput
    observation_id: str | None = None
    raw_hash: str | None = None
    extracted: list[ExtractedText] = field(default_factory=list[ExtractedText])
    text: str = ""
    text_hash: str = ""
    parsed: ParsedDocument | None = None
    meta: DocumentMetadata | None = None
    decisions: list[EntityDecision] = field(default_factory=list[EntityDecision])
    work_id: str | None = None
    version_id: str | None = None
    citations: list[ResolutionOutcome] = field(default_factory=list[ResolutionOutcome])
    hold_reason: str | None = None
    stored: IngestResult | None = None


@dataclass(slots=True)
class GroundingReport:
    pipeline_version: str
    dry_run: bool
    stages: list[StageReport]
    decisions: list[EntityDecision]
    citation_outcomes: dict[str, int]
    stored: IngestResult | None = None

    @property
    def issues(self) -> list[Issue]:
        return [issue for stage in self.stages for issue in stage.issues]

    @property
    def blocked(self) -> bool:
        return any(i.severity is Severity.BLOCK for i in self.issues)

    def summary(self) -> dict[str, Any]:
        return {
            "pipeline_version": self.pipeline_version,
            "stages": {s.stage.value: {"status": s.status, "ms": s.duration_ms, **s.counts} for s in self.stages},
            "decisions": [asdict(d) | {"decision": d.decision.value} for d in self.decisions],
            "citation_outcomes": self.citation_outcomes,
            "issues": [asdict(i) | {"stage": i.stage.value, "severity": i.severity.value} for i in self.issues],
        }


class GroundingError(RuntimeError):
    pass


class GroundingPipeline:
    def __init__(self, session: Session, raw_store: RawStore, *, today: dt.date | None = None) -> None:
        self.session = session
        self.raw_store = raw_store
        self.today = today or dt.date.today()

    # -- orchestration -------------------------------------------------------------------------------------
    def run(self, raw: RawInput, *, actor: str, dry_run: bool = False) -> GroundingReport:
        state = PipelineState(raw)
        reports: list[StageReport] = []
        steps: list[tuple[Stage, Callable[[PipelineState, StageReport], None]]] = [
            (Stage.DISCOVER, self.discover),
            (Stage.PARSE, self.parse),
            (Stage.NORMALIZE, self.normalize),
            (Stage.GROUND, self.ground),
            (Stage.RESOLVE, self.resolve),
            (Stage.VALIDATE, self.validate),
        ]
        for stage, step in steps:
            report = self._run_stage(stage, step, state)
            reports.append(report)
            if report.status == "error":
                break
        store = StageReport(Stage.STORE)
        failed = any(r.status == "error" for r in reports)
        if dry_run or failed:
            store.status = "skipped"
            store.counts["reason"] = "dry run" if dry_run else "an earlier stage failed"
            reports.append(store)
            return self._report(state, reports, dry_run, None)
        reports.append(self._run_stage(Stage.STORE, lambda s, r: self.store(s, r, actor), state))
        return self._report(state, reports, dry_run, state.stored)

    def _run_stage(
        self, stage: Stage, step: Callable[[PipelineState, StageReport], None], state: PipelineState
    ) -> StageReport:
        report = StageReport(stage)
        started = time.perf_counter()
        with tracer.start_as_current_span(f"grounding.{stage.value}") as span:
            try:
                step(state, report)
            except GroundingError as exc:
                report.status = "error"
                report.issues.append(Issue(stage, "STAGE_FAILED", Severity.BLOCK, str(exc)))
            report.duration_ms = round((time.perf_counter() - started) * 1000, 1)
            if report.status == "ok" and any(i.severity is Severity.BLOCK for i in report.issues):
                report.status = "blocked"
            elif report.status == "ok" and any(i.severity is Severity.WARN for i in report.issues):
                report.status = "warn"
            span.set_attribute("grounding.status", report.status)
            span.set_attribute("grounding.issues", len(report.issues))
        log.info(
            "grounding_stage",
            stage=stage.value,
            status=report.status,
            ms=report.duration_ms,
            **{k: v for k, v in report.counts.items() if isinstance(v, int | str)},
        )
        return report

    def _report(
        self, state: PipelineState, reports: list[StageReport], dry_run: bool, stored: IngestResult | None
    ) -> GroundingReport:
        outcomes = Counter(o.outcome.value for o in state.citations)
        return GroundingReport(PIPELINE_VERSION, dry_run, reports, state.decisions, dict(outcomes), stored)

    # -- 1. discover ---------------------------------------------------------------------------------------
    def discover(self, state: PipelineState, report: StageReport) -> None:
        """Record where the bytes came from and when (an append-only source observation)."""
        raw = state.raw
        if not raw.parts:
            raise GroundingError("nothing to ingest: no files")
        if self.session.get(m.LegalSource, raw.source_id) is None:
            raise GroundingError(f"unknown source {raw.source_id!r}; register it first (vietlaw sources init)")
        hashes = [sha256_hex(p.data) for p in raw.parts]
        state.raw_hash = hashes[0] if len(hashes) == 1 else sha256_hex("".join(hashes).encode())
        report.counts.update(files=len(raw.parts), bytes=sum(len(p.data) for p in raw.parts))
        if not raw.source_url and not any(p.url for p in raw.parts):
            report.issues.append(
                Issue(
                    Stage.DISCOVER,
                    "MISSING_SOURCE_ID",
                    Severity.WARN,
                    "no source URL or identifier: the document cannot be re-fetched or re-checked",
                    "pass --url with the page the file came from",
                )
            )
        observation = m.SourceObservation(
            source_id=raw.source_id,
            url=raw.source_url or f"upload:{raw.parts[0].filename}",
            fetched_at=dt.datetime.now(dt.UTC),
            raw_hash=state.raw_hash,
            listing_payload={
                "hints": raw.hints,
                "files": [p.filename for p in raw.parts],
                "pipeline_version": PIPELINE_VERSION,
            },
        )
        self.session.add(observation)
        self.session.flush()
        state.observation_id = str(observation.id)

    # -- 2. parse ------------------------------------------------------------------------------------------
    def parse(self, state: PipelineState, report: StageReport) -> None:
        state.extracted = [extract_text(p.data, p.media_type) for p in state.raw.parts]
        state.text = "\n".join(e.text for e in state.extracted)
        state.text_hash = content_hash(state.text)
        if not state.text.strip():
            raise GroundingError("no text could be extracted (scanned PDF without a text layer?)")
        state.parsed = parse_legal_text(state.text)
        kinds = Counter(n.provision_type.value for n in state.parsed.all_nodes())
        report.counts.update(characters=len(state.text), **{f"{k}s": v for k, v in sorted(kinds.items())})
        for warning in state.parsed.warnings:
            report.issues.append(Issue(Stage.PARSE, "PARSE_WARNING", Severity.WARN, warning))
        articles = state.parsed.articles()
        if not articles:
            report.issues.append(
                Issue(
                    Stage.PARSE,
                    "NO_ARTICLES",
                    Severity.WARN,
                    "no 'Điều' found: the document structure was not recognised",
                    "check the extracted text; the document may be an image scan",
                )
            )
        for gap in article_gaps(articles):
            report.issues.append(
                Issue(
                    Stage.PARSE,
                    "ARTICLE_GAP",
                    Severity.WARN,
                    gap,
                    "a missing article usually means a parsing error or a lost page",
                )
            )

    # -- 3. normalize --------------------------------------------------------------------------------------
    def normalize(self, state: PipelineState, report: StageReport) -> None:
        if state.parsed is None:
            raise GroundingError("nothing parsed")
        preamble = next((n.own_text for n in state.parsed.nodes if n.provision_type is ProvisionType.PREAMBLE), "")
        meta = extract_metadata(state.parsed, preamble_text=preamble)
        state.meta = meta
        report.counts.update(
            number=meta.document_number or "",
            type=meta.document_type.value if meta.document_type else "",
            effective=meta.effective_date.value.isoformat() if meta.effective_date else "",
            certainty=effective_certainty(meta).value,
            relationships=len(meta.relationships),
        )
        for issue in meta.issues:
            report.issues.append(Issue(Stage.NORMALIZE, "METADATA", Severity.WARN, issue))
        for conflict in hint_conflicts(meta, state.raw.hints):
            report.issues.append(
                Issue(
                    Stage.NORMALIZE,
                    "CONFLICTING_METADATA",
                    Severity.WARN,
                    conflict,
                    "the text is the authority; the source page's value is kept as a note",
                )
            )
        if meta.effective_date is None:
            report.issues.append(
                Issue(
                    Stage.NORMALIZE,
                    "NO_EFFECTIVE_DATE",
                    Severity.WARN,
                    "no effective date in the text; no version can be built",
                    "the document is stored for review; a date is never guessed",
                )
            )

    # -- 4. ground -----------------------------------------------------------------------------------------
    def ground(self, state: PipelineState, report: StageReport) -> None:
        """Decide which canonical entities this document is, without writing anything."""
        meta = state.meta
        if meta is None:
            raise GroundingError("no metadata")
        number, doc_type = meta.document_number, meta.document_type
        if number is None or doc_type is None:
            state.hold_reason = "document number or type not found in the text"
            state.decisions.append(EntityDecision("work", Decision.UNCERTAIN, None, state.hold_reason))
            report.issues.append(
                Issue(
                    Stage.GROUND,
                    "IDENTITY_UNKNOWN",
                    Severity.BLOCK,
                    state.hold_reason,
                    "stored for review without a work",
                )
            )
            return
        authority_id = ids.authority_id(meta.issuing_authority) if meta.issuing_authority else None
        if authority_id:
            known = self.session.get(m.LegalAuthority, authority_id) is not None
            state.decisions.append(
                EntityDecision(
                    "authority",
                    Decision.MATCHED if known else Decision.NEW,
                    authority_id,
                    f"issuer '{meta.issuing_authority}'",
                )
            )
        key, method = ids.work_identity_key(number, authority_id)
        if method == "local_number_without_issuer":
            state.hold_reason = f"{number} is a local number and the issuing authority was not found"
            state.decisions.append(EntityDecision("work", Decision.UNCERTAIN, None, state.hold_reason))
            report.issues.append(
                Issue(
                    Stage.GROUND,
                    "LOCAL_NUMBER_NO_ISSUER",
                    Severity.BLOCK,
                    state.hold_reason,
                    "the same local number exists in every province; record the issuer first",
                )
            )
            return
        work_id = ids.work_id(number, authority_id)
        existing = self.session.scalar(sa.select(m.LegalWork).where(m.LegalWork.identity_key == key))
        if existing is not None:
            state.decisions.append(EntityDecision("work", Decision.MATCHED, existing.id, f"identity key {key}"))
            work_id = existing.id
        else:
            state.decisions.append(EntityDecision("work", Decision.NEW, work_id, f"identity key {key}"))
            title = normalize_label(meta.title or "")
            same_title = [
                w.id
                for w in self.session.scalars(sa.select(m.LegalWork))
                if title and normalize_label(w.canonical_title) == title
            ]
            if same_title:
                report.issues.append(
                    Issue(
                        Stage.GROUND,
                        "TITLE_SHARED",
                        Severity.INFO,
                        f"title '{meta.title}' is shared with {', '.join(same_title)}; kept "
                        "as a separate work because the numbers differ",
                    )
                )
        state.work_id = work_id
        document_id = ids.document_id(state.raw.source_id, number)
        duplicate = self.session.scalar(
            sa.select(m.LegalDocument.id).where(
                m.LegalDocument.source_id == state.raw.source_id, m.LegalDocument.content_hash == state.text_hash
            )
        )
        prior = self.session.get(m.LegalDocument, document_id)
        if duplicate is not None:
            state.decisions.append(EntityDecision("document", Decision.DUPLICATE, duplicate, "same text, same source"))
        elif prior is not None:
            state.decisions.append(
                EntityDecision(
                    "document", Decision.CONFLICT, document_id, "same number from this source, different text"
                )
            )
            report.issues.append(
                Issue(
                    Stage.GROUND,
                    "DOCUMENT_CONFLICT",
                    Severity.WARN,
                    f"{document_id} exists with different text",
                    "use the update workflow (vietlaw update propose) to review the change",
                )
            )
        else:
            state.decisions.append(EntityDecision("document", Decision.NEW, document_id, "new text"))
        if meta.effective_date is not None:
            state.version_id = ids.version_id(number, meta.effective_date.value)
            exists = self.session.get(m.LegalVersion, state.version_id) is not None
            state.decisions.append(
                EntityDecision(
                    "version",
                    Decision.MATCHED if exists else Decision.NEW,
                    state.version_id,
                    f"valid from {meta.effective_date.value}",
                )
            )
        for candidate in meta.relationships:
            target = candidate.target_document_number
            if target:
                target_key, _ = ids.work_identity_key(target)
                found = self.session.scalar(sa.select(m.LegalWork.id).where(m.LegalWork.identity_key == target_key))
                decision = Decision.MATCHED if found else Decision.NEW
                reason = f"{candidate.relationship_type.value} {target}" + ("" if found else " (not ingested yet)")
                state.decisions.append(EntityDecision("relationship", decision, found or ids.work_id(target), reason))
            elif candidate.target_title:
                title = normalize_label(candidate.target_title)
                works = [
                    w.id
                    for w in self.session.scalars(sa.select(m.LegalWork))
                    if normalize_label(w.canonical_title) == title
                ]
                decision = Decision.MATCHED if len(works) == 1 else Decision.UNCERTAIN
                state.decisions.append(
                    EntityDecision(
                        "relationship",
                        decision,
                        works[0] if len(works) == 1 else None,
                        f"{candidate.relationship_type.value} '{candidate.target_title}' -> {len(works)} works",
                    )
                )
                if decision is Decision.UNCERTAIN:
                    report.issues.append(
                        Issue(
                            Stage.GROUND,
                            "RELATIONSHIP_TARGET_UNCERTAIN",
                            Severity.WARN,
                            f"'{candidate.target_title}' fits {len(works)} works; the edge is "
                            "kept as a candidate for review",
                        )
                    )
        report.counts.update(Counter(f"{d.entity}_{d.decision.value}" for d in state.decisions))

    # -- 5. resolve ----------------------------------------------------------------------------------------
    def resolve(self, state: PipelineState, report: StageReport) -> None:
        """Resolve every citation against the stored corpus plus this document (not yet stored)."""
        if state.parsed is None or state.work_id is None or state.version_id is None or state.meta is None:
            report.status = "skipped"
            report.counts["reason"] = "no version to resolve citations in"
            return
        if state.meta.effective_date is None:
            return
        pending = PendingVersion.from_parsed(
            state.work_id, state.version_id, state.meta.effective_date.value, state.parsed, title=state.meta.title or ""
        )
        resolver = CitationResolver(self.session, pending=pending)
        for node, context_text in _nodes_with_context(state.parsed):
            context = CitingContext(
                ids.provision_id(state.version_id, node.path),
                node.path,
                state.version_id,
                state.work_id,
                state.meta.effective_date.value,
                node.own_text,
                context_text,
            )
            state.citations.extend(resolver.resolve(c, context) for c in parse_citations(node.own_text))
        counts = Counter(o.outcome.value for o in state.citations)
        report.counts.update(mentions=len(state.citations), **counts)
        invalid = [o for o in state.citations if o.outcome is CitationOutcome.INVALID]
        for outcome in invalid[:20]:
            report.issues.append(
                Issue(
                    Stage.RESOLVE,
                    "CITATION_INVALID",
                    Severity.WARN,
                    f"'{outcome.citation.raw}' -> {outcome.target_key}: {outcome.reasons[-1]}",
                    "check the parse of the cited provision, or the citation in the source",
                )
            )

    # -- 6. validate ---------------------------------------------------------------------------------------
    def validate(self, state: PipelineState, report: StageReport) -> None:
        from vietlaw.grounding.layers import validate_state

        for issue in validate_state(state):
            report.issues.append(issue)
        report.counts.update(Counter(f"{i.code}" for i in report.issues))

    # -- 7. store ------------------------------------------------------------------------------------------
    def store(self, state: PipelineState, report: StageReport, actor: str) -> None:
        service = IngestionService(self.session, self.raw_store, today=self.today)
        result = service.ingest(state.raw, actor=actor, hold_identity=state.hold_reason)
        state.stored = result
        report.counts.update(
            outcome=result.outcome.value, document=result.document_id or "", provisions=result.provisions
        )
        if state.observation_id:
            observation = self.session.get(m.SourceObservation, state.observation_id)
            if observation is not None:
                observation.legal_document_id = result.document_id
        stored_mentions = 0
        version_ids = [result.version_id] if result.version_id and result.outcome is not IngestOutcome.UNCHANGED else []
        version_ids += [c.version_id for c in result.consolidated]
        for version_id in version_ids:
            stats = resolve_version(self.session, version_id)
            stored_mentions += stats.mentions
        report.counts["citation_mentions_stored"] = stored_mentions
        if result.document_id:
            document = self.session.get(m.LegalDocument, result.document_id)
            if document is not None and result.outcome is not IngestOutcome.UNCHANGED:
                document.extra = {
                    **(document.extra or {}),
                    "grounding": {
                        "pipeline_version": PIPELINE_VERSION,
                        "observation_id": state.observation_id,
                        "decisions": [f"{d.entity}:{d.decision.value}:{d.canonical_id}" for d in state.decisions],
                    },
                }
        self.session.flush()


def article_gaps(articles: list[ProvisionNode]) -> list[str]:
    """Missing article numbers between the first and last article ("Điều 7 missing between 6 and 8")."""
    numbers: list[int] = []
    for article in articles:
        match = re.match(r"\d+", article.number or "")
        if match and article.number and article.number.isdigit():
            numbers.append(int(match.group()))
    gaps: list[str] = []
    seen = sorted(set(numbers))
    for low, high in itertools.pairwise(seen):
        if high - low > 1:
            missing = f"Điều {low + 1}" if high - low == 2 else f"Điều {low + 1}–{high - 1}"
            gaps.append(f"{missing} missing between Điều {low} and Điều {high}")
    return gaps


def _nodes_with_context(parsed: ParsedDocument) -> Iterator[tuple[ProvisionNode, str]]:
    def walk(node: ProvisionNode, context: list[str]) -> Iterator[tuple[ProvisionNode, str]]:
        yield node, "\n".join(context)
        extra = [node.label_line] if node.provision_type is ProvisionType.ARTICLE and node.label_line else []
        for child in node.children:
            yield from walk(child, [*context, *extra, node.own_text])

    for top in parsed.nodes:
        yield from walk(top, [])
