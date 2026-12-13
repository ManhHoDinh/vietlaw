"""Ingestion: raw source bytes -> document, work, version, provisions, relationships, citations.

Deterministic and idempotent: re-ingesting identical content is a no-op (matched by content hash), and nothing
already stored is overwritten. A different text under an already-known document number is reported as a
conflict for the update workflow (M6) instead of being applied.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from vietlaw.db import models as m
from vietlaw.db.enums import (
    CitationStatus,
    DocumentRole,
    DocumentType,
    EntityType,
    FactStatus,
    LegalStatus,
    ProvisionType,
    RelationshipType,
    TemporalCertainty,
    VersionStatus,
)
from vietlaw.ingest import ids
from vietlaw.ingest.consolidate import Consolidated, consolidate
from vietlaw.ingest.effective import apply_split_dates
from vietlaw.ingest.extract import ExtractedText, MediaType, extract_text
from vietlaw.ingest.metadata import (
    DOC_NUMBER,
    TYPE_NAMES,
    DocumentMetadata,
    RelationshipCandidate,
    extract_metadata,
)
from vietlaw.ingest.parser import ParsedDocument, ProvisionNode, parse_legal_text
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.text import content_hash, sha256_hex
from vietlaw.logs import get_logger

log = get_logger(__name__)

PARSER_VERSION = "parser-v1"
# Only edges this certain may change another work's validity automatically; the rest wait for review.
AUTO_APPLY_CONFIDENCE = 0.9
_DIVISIONS = {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}


def _required[T](value: T | None, what: str) -> T:
    """Narrow an Optional that earlier steps guarantee; fail loudly rather than store a half-built record."""
    if value is None:
        raise ValueError(f"{what} is required at this point of ingestion")
    return value


def effective_certainty(meta: DocumentMetadata) -> TemporalCertainty:
    """The text is the authority: a date it states is STATED even when the source page disagrees (that conflict
    is kept in the document's issues). "Có hiệu lực kể từ ngày ký" gives a DERIVED date."""
    if meta.effective_date is None:
        return TemporalCertainty.UNRESOLVED
    return TemporalCertainty.DERIVED if meta.effective_on_signing else TemporalCertainty.STATED


def _edge_status(relationship_type: RelationshipType, needs_review: bool) -> FactStatus:
    if relationship_type in {RelationshipType.HAS_VERSION, RelationshipType.ISSUED_BY, RelationshipType.CONTAINS}:
        return FactStatus.STRUCTURAL
    return FactStatus.CANDIDATE if needs_review else FactStatus.VALIDATED


def hint_conflicts(meta: DocumentMetadata, hints: dict[str, str]) -> list[str]:
    """Where the source page's metadata disagrees with the text (the text wins; the disagreement is kept)."""
    return IngestionService._hint_conflicts(meta, hints)  # pyright: ignore[reportPrivateUsage]


class IngestOutcome(StrEnum):
    CREATED = "created"
    UNCHANGED = "unchanged"  # identical content from this source already stored
    NEEDS_REVIEW = "needs_review"  # stored, but identity or dates could not be established
    CONFLICT = "conflict"  # same document number from this source, different text: handled by the update flow


@dataclass(frozen=True, slots=True)
class RawPart:
    data: bytes
    media_type: MediaType
    filename: str
    url: str | None = None


@dataclass(slots=True)
class RawInput:
    source_id: str
    parts: list[RawPart]
    source_url: str | None = None
    hints: dict[str, str] = field(default_factory=dict[str, str])  # source-page metadata, never trusted over text


@dataclass(slots=True)
class IngestResult:
    outcome: IngestOutcome
    content_hash: str
    document_id: str | None = None
    legal_work_id: str | None = None
    version_id: str | None = None
    provisions: int = 0
    relationships: int = 0
    citations: int = 0
    closed_versions: list[str] = field(default_factory=list[str])
    # Consolidated versions of amended laws built from this document, and the versions they continue.
    consolidated: list[Consolidated] = field(default_factory=list[Consolidated])
    issues: list[str] = field(default_factory=list[str])


class IngestionService:
    def __init__(self, session: Session, raw_store: RawStore, *, today: dt.date | None = None) -> None:
        self.session = session
        self.raw_store = raw_store
        self.today = today or dt.date.today()

    # -- entry point -----------------------------------------------------------------------------------

    def ingest(self, raw: RawInput, *, actor: str, hold_identity: str | None = None) -> IngestResult:
        """Store a document. ``hold_identity`` (a reason) keeps it unattached to any work, for review: the grounding
        pipeline passes it when identity is uncertain, so an uncertain document is never merged into a work."""
        if not raw.parts:
            raise ValueError("nothing to ingest")
        source = self.session.get(m.LegalSource, raw.source_id)
        if source is None:
            raise ValueError(f"unknown source {raw.source_id!r}; register it first")

        stored = [self.raw_store.put(part.data, part.filename.rsplit(".", 1)[-1]) for part in raw.parts]
        extracted = [extract_text(part.data, part.media_type) for part in raw.parts]
        text = "\n".join(item.text for item in extracted)
        text_hash = content_hash(text)

        existing = self.session.scalar(
            sa.select(m.LegalDocument).where(
                m.LegalDocument.source_id == raw.source_id, m.LegalDocument.content_hash == text_hash
            )
        )
        if existing is not None:
            return IngestResult(IngestOutcome.UNCHANGED, text_hash, existing.id, existing.legal_work_id)

        parsed = parse_legal_text(text)
        preamble = next((n.own_text for n in parsed.nodes if n.provision_type is ProvisionType.PREAMBLE), "")
        meta = extract_metadata(parsed, preamble_text=preamble)
        issues = [*parsed.warnings, *meta.issues, *self._hint_conflicts(meta, raw.hints)]

        if meta.document_number is None or meta.document_type is None:
            return self._store_unidentified(raw, stored, extracted, text_hash, meta, issues, actor)
        if hold_identity:
            issues.append(f"identity held for review: {hold_identity}")
            return self._store_unidentified(raw, stored, extracted, text_hash, meta, issues, actor)

        document_id = ids.document_id(raw.source_id, meta.document_number)
        prior = self.session.get(m.LegalDocument, document_id)
        if prior is not None:
            issues.append(f"document {document_id} already stored with hash {prior.content_hash}; text differs")
            log.warning("ingest_conflict", document_id=document_id, new_hash=text_hash, old_hash=prior.content_hash)
            return IngestResult(IngestOutcome.CONFLICT, text_hash, document_id, prior.legal_work_id, issues=issues)

        return self._store_identified(raw, stored, extracted, text_hash, parsed, meta, issues, actor)

    # -- identified documents --------------------------------------------------------------------------

    def _store_identified(
        self,
        raw: RawInput,
        stored: list[tuple[str, str]],
        extracted: list[ExtractedText],
        text_hash: str,
        parsed: ParsedDocument,
        meta: DocumentMetadata,
        issues: list[str],
        actor: str,
    ) -> IngestResult:
        number = _required(meta.document_number, "document number")
        document_type = _required(meta.document_type, "document type")
        authority = self._authority(meta.issuing_authority)
        work = self._work(number, meta, authority)
        document_id = ids.document_id(raw.source_id, number)
        effective = meta.effective_date.value if meta.effective_date else None

        document = m.LegalDocument(
            id=document_id,
            legal_work_id=work.id,
            document_number=number,
            title=meta.title or TYPE_NAMES[document_type],
            document_type=document_type,
            document_role=meta.document_role,
            issuing_authority_id=authority.id if authority else None,
            promulgation_date=meta.promulgation_date.value if meta.promulgation_date else None,
            effective_date=effective,
            effective_date_certainty=effective_certainty(meta),
            source_id=raw.source_id,
            source_url=raw.source_url,
            raw_uri=";".join(uri for uri, _ in stored),
            raw_media_type=raw.parts[0].media_type.value,
            content_hash=text_hash,
            raw_hash=stored[0][1] if len(stored) == 1 else sha256_hex("".join(h for _, h in stored).encode()),
            identity_confidence=1.0,
            needs_review=effective is None,
            extra=self._document_extra(raw, extracted, parsed, meta, issues),
        )
        self.session.add(document)
        self.session.flush()

        result = IngestResult(IngestOutcome.CREATED, text_hash, document_id, work.id, issues=issues)
        if effective is None:
            # No version without a known start of validity: never guess it from the promulgation date.
            result.outcome = IngestOutcome.NEEDS_REVIEW
            self._audit(actor, "document.ingested", "document", document_id, {"outcome": result.outcome.value})
            return result

        # Only problems with our own reading of the text put the version under review; a wrong source-page
        # hint is recorded on the document but says nothing about the version.
        version, created = self._version(work, number, effective, meta, [*parsed.warnings, *meta.issues])
        result.version_id = version.id
        self.session.add(
            m.LegalVersionDocument(
                legal_version_id=version.id,
                legal_document_id=document_id,
                role=meta.document_role,
                ordinal=0,
            )
        )
        if created:
            result.provisions = self._provisions(version, document_id, parsed)
            result.citations = self._citations(version, parsed, number)
            unplaced = [
                f"provisions effective on {split.date} could not be identified ({split.location})"
                for split in apply_split_dates(self.session, version, document)
                if not split.paths
            ]
            if unplaced:
                issues.extend(unplaced)
                document.extra = {**document.extra, "issues": list(issues)}
                flag_modified(document, "extra")  # the stored list is the same object, so force the write
        result.relationships = self._relationships(document, work, version, meta, authority)
        result.closed_versions = self._apply_closures(document, meta, actor)
        if created:
            result.consolidated, consolidation_issues = consolidate(self.session, document, version, actor=actor)
            result.closed_versions.extend(item.base_version_id for item in result.consolidated)
            for item in result.consolidated:
                self.refresh_document_status(item.work_id)
            if consolidation_issues:
                issues.extend(consolidation_issues)
                document.extra = {**document.extra, "issues": list(issues)}
                flag_modified(document, "extra")
        self.refresh_document_status(work.id)
        self._audit(
            actor,
            "document.ingested",
            "document",
            document_id,
            {
                "outcome": result.outcome.value,
                "version_id": version.id,
                "provisions": result.provisions,
                "relationships": result.relationships,
                "closed_versions": result.closed_versions,
                "consolidated_versions": [item.version_id for item in result.consolidated],
            },
        )
        log.info("document_ingested", document_id=document_id, version_id=version.id, provisions=result.provisions)
        return result

    def _store_unidentified(
        self,
        raw: RawInput,
        stored: list[tuple[str, str]],
        extracted: list[ExtractedText],
        text_hash: str,
        meta: DocumentMetadata,
        issues: list[str],
        actor: str,
    ) -> IngestResult:
        """Keep the raw document and what we learned, flagged for review, without guessing an identity."""
        document_id = f"doc:{raw.source_id}:unidentified:{text_hash.split(':')[1][:16]}"
        self.session.add(
            m.LegalDocument(
                id=document_id,
                legal_work_id=None,
                document_number=meta.document_number,
                title=meta.title or raw.parts[0].filename,
                document_type=meta.document_type or DocumentType.OTHER,
                document_role=DocumentRole.OTHER,
                source_id=raw.source_id,
                source_url=raw.source_url,
                raw_uri=";".join(uri for uri, _ in stored),
                raw_media_type=raw.parts[0].media_type.value,
                content_hash=text_hash,
                raw_hash=stored[0][1],
                identity_confidence=0.0,
                needs_review=True,
                extra={"issues": issues, "source_hints": raw.hints, "extraction": [e.repairs for e in extracted]},
            )
        )
        self._audit(actor, "document.ingested", "document", document_id, {"outcome": "needs_review"})
        return IngestResult(IngestOutcome.NEEDS_REVIEW, text_hash, document_id, issues=issues)

    # -- helpers ---------------------------------------------------------------------------------------

    @staticmethod
    def _hint_conflicts(meta: DocumentMetadata, hints: dict[str, str]) -> list[str]:
        conflicts: list[str] = []
        hinted_number = hints.get("document_number")
        if hinted_number and meta.document_number and hinted_number != meta.document_number:
            conflicts.append(f"source says number {hinted_number!r}, text says {meta.document_number!r}")
        hinted_type = hints.get("document_type")
        if hinted_type and meta.document_type and hinted_type.lower() != TYPE_NAMES[meta.document_type].lower():
            conflicts.append(f"source says type {hinted_type!r}, text says {TYPE_NAMES[meta.document_type]!r}")
        hinted_effective = hints.get("effective_date")
        if hinted_effective and meta.effective_date:
            try:
                hinted = dt.datetime.strptime(hinted_effective, "%d/%m/%Y").date()
            except ValueError:
                hinted = None
            if hinted and hinted != meta.effective_date.value:
                conflicts.append(
                    f"source says effective {hinted.isoformat()}, text says {meta.effective_date.value.isoformat()}"
                    f" ({meta.effective_date.evidence.location})"
                )
        return conflicts

    @staticmethod
    def _document_extra(
        raw: RawInput,
        extracted: list[ExtractedText],
        parsed: ParsedDocument,
        meta: DocumentMetadata,
        issues: list[str],
    ) -> dict[str, Any]:
        def evidence(date: Any) -> dict[str, str] | None:
            return {"location": date.evidence.location, "snippet": date.evidence.snippet} if date else None

        return {
            "parser_version": PARSER_VERSION,
            "issues": issues,
            "source_hints": raw.hints,
            "source_files": [{"filename": p.filename, "url": p.url} for p in raw.parts],
            "extraction": [e.repairs | {"pages": e.page_count} for e in extracted],
            "promulgation_evidence": evidence(meta.promulgation_date),
            "effective_evidence": evidence(meta.effective_date),
            "effective_on_signing": meta.effective_on_signing,
            "partial_effective_dates": [
                {"date": d.value.isoformat(), "location": d.evidence.location, "snippet": d.evidence.snippet}
                for d in meta.partial_effective_dates
            ],
            "referenced_numbers": meta.referenced_numbers,
            "header": parsed.header_lines[:20],
            "closing": parsed.closing_lines[:20],
        }

    def _authority(self, name: str | None) -> m.LegalAuthority | None:
        if not name:
            return None
        authority = self.session.get(m.LegalAuthority, ids.authority_id(name))
        if authority is None:
            authority = m.LegalAuthority(id=ids.authority_id(name), name=name)
            self.session.add(authority)
            self.session.flush()
        return authority

    def _work(self, number: str, meta: DocumentMetadata, authority: m.LegalAuthority | None) -> m.LegalWork:
        document_type = _required(meta.document_type, "document type")
        issuer = authority.id if authority else None
        work = self.session.get(m.LegalWork, ids.work_id(number, issuer))
        if work is None:
            identity_key, identity_method = ids.work_identity_key(number, issuer)
            work = m.LegalWork(
                id=ids.work_id(number, issuer),
                canonical_title=meta.title or TYPE_NAMES[document_type],
                document_type=document_type,
                issuing_authority_id=issuer,
                aliases=[number, f"{TYPE_NAMES[document_type]} số {number}"],
                identity_key=identity_key,
                identity_method=identity_method,
            )
            self.session.add(work)
            self.session.flush()
        return work

    def _version(
        self, work: m.LegalWork, number: str, effective: dt.date, meta: DocumentMetadata, issues: list[str]
    ) -> tuple[m.LegalVersion, bool]:
        version_id = ids.version_id(number, effective)
        version = self.session.get(m.LegalVersion, version_id)
        if version is not None:
            return version, False  # same text from another source: reuse the version and its provisions
        valid_to = self._incoming_closure_date(work.id, effective)
        evidence = _required(meta.effective_date, "effective date").evidence
        version = m.LegalVersion(
            id=version_id,
            legal_work_id=work.id,
            version_label=f"{number} (bản gốc)",
            valid_from=effective,
            valid_to=valid_to,
            status=VersionStatus.NEEDS_REVIEW if issues else VersionStatus.ACTIVE,
            build_method=f"original_text:{PARSER_VERSION}",
            version_evidence=[
                {
                    "kind": "effective_date",
                    "location": evidence.location,
                    "snippet": evidence.snippet,
                }
            ],
            resolution_confidence=1.0,
        )
        self.session.add(version)
        self.session.flush()
        return version, True

    def _provisions(self, version: m.LegalVersion, document_id: str, parsed: ParsedDocument) -> int:
        count = 0

        def add(node: ProvisionNode, parent_id: str | None) -> None:
            nonlocal count
            text = (node.label_line or "") if node.provision_type in _DIVISIONS else node.full_text
            provision = m.LegalProvision(
                id=ids.provision_id(version.id, node.path),
                legal_version_id=version.id,
                parent_provision_id=parent_id,
                provision_type=node.provision_type,
                provision_number=node.number,
                path=node.path,
                ordinal=count,
                heading=node.heading,
                exact_text=text,
                content_hash=content_hash(text),
                provenance={
                    "document_id": document_id,
                    "line_start": node.line_start,
                    "parser": PARSER_VERSION,
                },
            )
            self.session.add(provision)
            count += 1
            for child in node.children:
                add(child, provision.id)

        for node in parsed.nodes:
            add(node, None)
        self.session.flush()
        return count

    def _citations(self, version: m.LegalVersion, parsed: ParsedDocument, own_number: str) -> int:
        mentioned = {match.group(1) for node in parsed.all_nodes() for match in DOC_NUMBER.finditer(node.own_text)}
        known: dict[str, str] = {}
        if mentioned:
            rows = self.session.execute(
                sa.select(m.LegalDocument.document_number, m.LegalDocument.id)
                .where(m.LegalDocument.document_number.in_(mentioned))
                .order_by(m.LegalDocument.id)
            ).all()
            for number, document_id in rows:
                if number is not None:
                    known.setdefault(number, document_id)
        count = 0
        for node in parsed.all_nodes():
            if node.provision_type in _DIVISIONS:
                continue
            seen: set[str] = set()
            for match in DOC_NUMBER.finditer(node.own_text):
                number = match.group(1)
                if number == own_number or number in seen:
                    continue
                seen.add(number)
                target = known.get(number)
                self.session.add(
                    m.Citation(
                        from_provision_id=ids.provision_id(version.id, node.path),
                        raw_text=node.own_text[max(0, match.start() - 60) : match.end() + 20],
                        target_document_id=target,
                        status=CitationStatus.RESOLVED if target else CitationStatus.UNRESOLVED,
                        confidence=1.0 if target else 0.0,
                    )
                )
                count += 1
        return count

    def _edge(self, values: dict[str, Any]) -> int:
        values = {"status": _edge_status(values["relationship_type"], values.get("needs_review", False)), **values}
        statement = (
            pg_insert(m.LegalRelationship)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_legal_relationships_edge")
            .returning(m.LegalRelationship.id)
        )
        # RETURNING yields a row only when the edge was actually inserted (rowcount is unreliable here).
        return 1 if self.session.execute(statement).first() is not None else 0

    def _relationships(
        self,
        document: m.LegalDocument,
        work: m.LegalWork,
        version: m.LegalVersion,
        meta: DocumentMetadata,
        authority: m.LegalAuthority | None,
    ) -> int:
        count = self._edge(
            {
                "source_entity_type": EntityType.WORK,
                "source_entity_id": work.id,
                "relationship_type": RelationshipType.HAS_VERSION,
                "target_entity_type": EntityType.VERSION,
                "target_entity_id": version.id,
                "effective_date": version.valid_from,
                "source_document_id": document.id,
                "extracted_by": "parser",
            }
        )
        if authority is not None:
            count += self._edge(
                {
                    "source_entity_type": EntityType.DOCUMENT,
                    "source_entity_id": document.id,
                    "relationship_type": RelationshipType.ISSUED_BY,
                    "target_entity_type": EntityType.AUTHORITY,
                    "target_entity_id": authority.id,
                    "source_document_id": document.id,
                    "extracted_by": "parser",
                }
            )
        for candidate in meta.relationships:
            target_work, confidence, needs_review = self._resolve_target(candidate, document.effective_date)
            if target_work is None:
                continue
            count += self._edge(
                {
                    "source_entity_type": EntityType.DOCUMENT,
                    "source_entity_id": document.id,
                    "relationship_type": candidate.relationship_type,
                    "target_entity_type": EntityType.WORK,
                    "target_entity_id": target_work,
                    "effective_date": self._candidate_date(candidate, document.effective_date),
                    "source_document_id": document.id,
                    "evidence": {
                        "location": candidate.evidence.location,
                        "snippet": candidate.evidence.snippet,
                        "scope": candidate.scope,
                        "target_document_number": candidate.target_document_number,
                        "target_title": candidate.target_title,
                    },
                    "scope": {"text": candidate.scope} if candidate.scope else None,
                    "confidence": confidence,
                    "needs_review": needs_review,
                    "extracted_by": "parser",
                }
            )
        return count

    @staticmethod
    def _candidate_date(candidate: RelationshipCandidate, own_effective: dt.date | None) -> dt.date | None:
        if candidate.effective_date is not None:
            return candidate.effective_date
        return own_effective if candidate.effective_with_this_document else None

    def _resolve_target(
        self, candidate: RelationshipCandidate, as_of: dt.date | None
    ) -> tuple[str | None, float, bool]:
        """Map a candidate to a work id. Numbers map deterministically (even before the target is ingested);
        titles are resolved against stored works and kept only when exactly one version applies."""
        if candidate.target_document_number:
            return (
                ids.work_id(candidate.target_document_number),
                candidate.confidence,
                candidate.confidence < 0.9,
            )
        if not candidate.target_title:
            return None, 0.0, True
        works = self.session.scalars(
            sa.select(m.LegalWork).where(sa.func.lower(m.LegalWork.canonical_title) == candidate.target_title.lower())
        ).all()
        if as_of is not None:
            in_force = [
                w
                for w in works
                if self.session.scalar(
                    sa.select(sa.func.count())
                    .select_from(m.LegalVersion)
                    .where(
                        m.LegalVersion.legal_work_id == w.id,
                        m.LegalVersion.valid_from <= as_of,
                        sa.or_(m.LegalVersion.valid_to.is_(None), m.LegalVersion.valid_to > as_of),
                    )
                )
            ]
            works = in_force or list(works)
        if len(works) == 1:
            return works[0].id, candidate.confidence, True
        log.info("relationship_target_unresolved", title=candidate.target_title, candidates=len(works))
        return None, 0.0, True

    def _incoming_closure_date(self, work_id: str, valid_from: dt.date) -> dt.date | None:
        """If a stored document already replaces or repeals this work, the new version ends on that date."""
        dates = self.session.scalars(
            sa.select(m.LegalRelationship.effective_date).where(
                m.LegalRelationship.target_entity_type == EntityType.WORK,
                m.LegalRelationship.target_entity_id == work_id,
                m.LegalRelationship.relationship_type.in_([RelationshipType.REPLACES, RelationshipType.REPEALS]),
                m.LegalRelationship.confidence >= AUTO_APPLY_CONFIDENCE,
                m.LegalRelationship.effective_date.is_not(None),
                m.LegalRelationship.evidence["scope"].astext.is_(None),
            )
        ).all()
        later = [d for d in dates if d is not None and d > valid_from]
        return min(later) if later else None

    def _apply_closures(self, document: m.LegalDocument, meta: DocumentMetadata, actor: str) -> list[str]:
        """Whole-document REPLACES/REPEALS close the target work's open version on the effective date."""
        closed: list[str] = []
        for candidate in meta.relationships:
            if (
                candidate.relationship_type not in {RelationshipType.REPLACES, RelationshipType.REPEALS}
                or candidate.scope is not None
                or candidate.target_document_number is None
                or candidate.confidence < AUTO_APPLY_CONFIDENCE
            ):
                continue
            when = self._candidate_date(candidate, document.effective_date)
            if when is None:
                continue
            target_work = ids.work_id(candidate.target_document_number)
            versions = self.session.scalars(
                sa.select(m.LegalVersion).where(
                    m.LegalVersion.legal_work_id == target_work,
                    m.LegalVersion.valid_from < when,
                    sa.or_(m.LegalVersion.valid_to.is_(None), m.LegalVersion.valid_to > when),
                )
            ).all()
            for version in versions:
                details = {
                    "valid_to": when.isoformat(),
                    "existing_valid_to": version.valid_to.isoformat() if version.valid_to else None,
                    "by_document": document.id,
                    "relationship": candidate.relationship_type.value,
                    "evidence": candidate.evidence.snippet,
                }
                if version.valid_to is not None:
                    # Two documents disagree on when this version ended. Keep the stored date and ask a human
                    # rather than letting the most recently ingested document win.
                    version.status = VersionStatus.NEEDS_REVIEW
                    self._audit(actor, "version.closure_conflict", "version", version.id, details)
                    continue
                version.valid_to = when
                closed.append(version.id)
                self._audit(actor, "version.closed", "version", version.id, details)
            if versions:
                self.refresh_document_status(target_work)
        self.session.flush()
        return closed

    def refresh_document_status(self, work_id: str) -> None:
        """Status as observed today. Answers about other dates use the as-of resolver, never this column."""
        versions = self.session.scalars(sa.select(m.LegalVersion).where(m.LegalVersion.legal_work_id == work_id)).all()
        documents = self.session.scalars(
            sa.select(m.LegalDocument).where(m.LegalDocument.legal_work_id == work_id)
        ).all()
        for document in documents:
            if document.effective_date is None:
                document.status = LegalStatus.UNKNOWN
            elif document.effective_date > self.today:
                document.status = LegalStatus.NOT_YET_EFFECTIVE
            elif any(v.valid_to is not None and v.valid_to <= self.today for v in versions) and not any(
                v.valid_from <= self.today and (v.valid_to is None or v.valid_to > self.today) for v in versions
            ):
                document.status = LegalStatus.EXPIRED
            else:
                document.status = LegalStatus.EFFECTIVE

    def _audit(self, actor: str, action: str, entity_type: str, entity_id: str, details: dict[str, Any]) -> None:
        self.session.add(
            m.AuditLog(actor=actor, action=action, entity_type=entity_type, entity_id=entity_id, details=details)
        )
