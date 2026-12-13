"""Repositories: the only place that turns ontology questions into SQL.

Each repository has a ``Protocol`` (what callers may rely on) and one SQLAlchemy implementation. Services depend on
the protocols, so a test can pass an in-memory fake, and the SQL lives in one place per entity.

Transactions: repositories never commit. ``unit_of_work`` opens one transaction around a block of work and
commits it only if the block finishes; any exception rolls everything back, so a half-written fact never exists.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, FactType, RelationshipType
from vietlaw.ingest import ids
from vietlaw.ingest.text import normalize_label
from vietlaw.legal.temporal import in_force_clause
from vietlaw.ontology.domain import (
    NewCitationMention,
    NewCitationResolution,
    NewEvidence,
    NewRelationship,
    NewTerm,
    NewVersion,
)


@contextmanager
def unit_of_work(session_factory: Callable[[], Session]) -> Generator[Session]:
    """One transaction: commit on success, roll back on any error."""
    with session_factory() as session, session.begin():
        yield session


def quote_hash(quote: str) -> str:
    return "sha256:" + hashlib.sha256(quote.encode("utf-8")).hexdigest()


# --- Protocols ---------------------------------------------------------------------------------------------
class WorkRepository(Protocol):
    def get(self, work_id: str) -> m.LegalWork | None: ...
    def by_identity_key(self, key: str) -> m.LegalWork | None: ...
    def by_reference(self, reference: str) -> m.LegalWork | None: ...


class DocumentRepository(Protocol):
    def get(self, document_id: str) -> m.LegalDocument | None: ...
    def by_number(self, number: str) -> Sequence[m.LegalDocument]: ...
    def of_work(self, work_id: str) -> Sequence[m.LegalDocument]: ...


class VersionRepository(Protocol):
    def get(self, version_id: str) -> m.LegalVersion | None: ...
    def of_work(self, work_id: str) -> Sequence[m.LegalVersion]: ...
    def in_force(self, work_id: str, day: dt.date) -> Sequence[m.LegalVersion]: ...
    def add(self, command: NewVersion) -> m.LegalVersion: ...


class ProvisionRepository(Protocol):
    def get(self, provision_id: str) -> m.LegalProvision | None: ...
    def by_path(self, version_id: str, path: str) -> m.LegalProvision | None: ...
    def children(self, provision_id: str) -> Sequence[m.LegalProvision]: ...
    def ancestors(self, provision: m.LegalProvision) -> list[m.LegalProvision]: ...


class RelationshipRepository(Protocol):
    def outgoing(
        self, entity_type: EntityType, entity_id: str, types: Sequence[RelationshipType] | None = None
    ) -> Sequence[m.LegalRelationship]: ...
    def incoming(
        self, entity_type: EntityType, entity_id: str, types: Sequence[RelationshipType] | None = None
    ) -> Sequence[m.LegalRelationship]: ...
    def add(self, command: NewRelationship) -> m.LegalRelationship: ...


# --- SQLAlchemy implementations ----------------------------------------------------------------------------
class SqlWorkRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, work_id: str) -> m.LegalWork | None:
        return self.session.get(m.LegalWork, work_id)

    def by_identity_key(self, key: str) -> m.LegalWork | None:
        return self.session.scalar(sa.select(m.LegalWork).where(m.LegalWork.identity_key == key))

    def by_reference(self, reference: str) -> m.LegalWork | None:
        """A work id, a document id, or a document number ("45/2019/QH14")."""
        reference = reference.strip()
        found = self.get(reference)
        if found is not None:
            return found
        key, _ = ids.work_identity_key(reference)
        found = self.by_identity_key(key)
        if found is not None:
            return found
        document = (
            self.session.get(m.LegalDocument, reference)
            or self.session.scalars(
                sa.select(m.LegalDocument).where(sa.func.upper(m.LegalDocument.document_number) == reference.upper())
            ).first()
        )
        return self.get(document.legal_work_id) if document and document.legal_work_id else None


class SqlDocumentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, document_id: str) -> m.LegalDocument | None:
        return self.session.get(m.LegalDocument, document_id)

    def by_number(self, number: str) -> Sequence[m.LegalDocument]:
        return self.session.scalars(
            sa.select(m.LegalDocument)
            .where(sa.func.upper(m.LegalDocument.document_number) == number.strip().upper())
            .order_by(m.LegalDocument.id)
        ).all()

    def of_work(self, work_id: str) -> Sequence[m.LegalDocument]:
        return self.session.scalars(
            sa.select(m.LegalDocument)
            .where(m.LegalDocument.legal_work_id == work_id)
            .order_by(m.LegalDocument.effective_date.nulls_last(), m.LegalDocument.id)
        ).all()


class SqlVersionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, version_id: str) -> m.LegalVersion | None:
        return self.session.get(m.LegalVersion, version_id)

    def of_work(self, work_id: str) -> Sequence[m.LegalVersion]:
        return self.session.scalars(
            sa.select(m.LegalVersion).where(m.LegalVersion.legal_work_id == work_id).order_by(m.LegalVersion.valid_from)
        ).all()

    def in_force(self, work_id: str, day: dt.date) -> Sequence[m.LegalVersion]:
        """Released versions whose half-open interval [valid_from, valid_to) contains ``day``."""
        return self.session.scalars(
            sa.select(m.LegalVersion)
            .where(m.LegalVersion.legal_work_id == work_id, in_force_clause(day))
            .order_by(m.LegalVersion.valid_from.desc())
        ).all()

    def add(self, command: NewVersion) -> m.LegalVersion:
        if self.session.get(m.LegalWork, command.legal_work_id) is None:
            raise LookupError(f"work {command.legal_work_id} does not exist; create the work first")
        version = m.LegalVersion(
            id=command.id,
            legal_work_id=command.legal_work_id,
            version_label=command.version_label,
            valid_from=command.valid_from,
            valid_to=command.valid_to,
            status=command.status,
            temporal_certainty=command.temporal_certainty,
            build_method=command.build_method,
            # Also kept in the legacy JSON column, which version resolution (legal/versions.py) reads today.
            version_evidence=[
                {"kind": "effective_date", "location": e.provision_id, "snippet": e.quote} for e in command.evidence
            ],
        )
        self.session.add(version)
        self.session.flush()
        for ordinal, document_id in enumerate(command.source_document_ids):
            document = self.session.get(m.LegalDocument, document_id)
            if document is None:
                raise LookupError(f"document {document_id} does not exist; a version must cite its source documents")
            self.session.add(
                m.LegalVersionDocument(
                    legal_version_id=version.id, legal_document_id=document_id, role=document.document_role,
                    ordinal=ordinal,
                )
            )  # fmt: skip
        self.session.flush()
        return version

    def add_boundary_evidence(self, version_id: str, evidence: NewEvidence) -> None:
        """Ground a version's start date. Separate from ``add`` because the quote lives in the version's own
        provisions, which are written after the version row."""
        add_evidence(self.session, FactType.VERSION_BOUNDARY, version_id, evidence)


class SqlProvisionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, provision_id: str) -> m.LegalProvision | None:
        return self.session.get(m.LegalProvision, provision_id)

    def by_path(self, version_id: str, path: str) -> m.LegalProvision | None:
        return self.session.scalar(
            sa.select(m.LegalProvision).where(
                m.LegalProvision.legal_version_id == version_id, m.LegalProvision.path == path
            )
        )

    def children(self, provision_id: str) -> Sequence[m.LegalProvision]:
        return self.session.scalars(
            sa.select(m.LegalProvision)
            .where(m.LegalProvision.parent_provision_id == provision_id)
            .order_by(m.LegalProvision.ordinal)
        ).all()

    def ancestors(self, provision: m.LegalProvision) -> list[m.LegalProvision]:
        """Root first. One recursive query rather than one query per level."""
        if provision.parent_provision_id is None:
            return []
        tree = (
            sa.select(m.LegalProvision.id, m.LegalProvision.parent_provision_id, sa.literal(1).label("depth"))
            .where(m.LegalProvision.id == provision.parent_provision_id)
            .cte("ancestors", recursive=True)
        )
        parent = aliased(m.LegalProvision)
        tree = tree.union_all(
            sa.select(parent.id, parent.parent_provision_id, (tree.c.depth + 1).label("depth")).where(
                parent.id == tree.c.parent_provision_id
            )
        )
        rows = self.session.execute(sa.select(tree.c.id, tree.c.depth).order_by(tree.c.depth.desc())).all()
        found = {p.id: p for p in self.session.scalars(
            sa.select(m.LegalProvision).where(m.LegalProvision.id.in_([r.id for r in rows]))
        )}  # fmt: skip
        return [found[r.id] for r in rows]


class SqlRelationshipRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _query(
        self, side: str, entity_type: EntityType, entity_id: str, types: Sequence[RelationshipType] | None
    ) -> Sequence[m.LegalRelationship]:
        r = m.LegalRelationship
        type_col, id_col = (
            (r.source_entity_type, r.source_entity_id)
            if side == "source"
            else (r.target_entity_type, r.target_entity_id)
        )
        statement = sa.select(r).where(type_col == entity_type, id_col == entity_id)
        if types:
            statement = statement.where(r.relationship_type.in_(types))
        return self.session.scalars(statement.order_by(r.effective_date.nulls_last(), r.relationship_type)).all()

    def outgoing(
        self, entity_type: EntityType, entity_id: str, types: Sequence[RelationshipType] | None = None
    ) -> Sequence[m.LegalRelationship]:
        return self._query("source", entity_type, entity_id, types)

    def incoming(
        self, entity_type: EntityType, entity_id: str, types: Sequence[RelationshipType] | None = None
    ) -> Sequence[m.LegalRelationship]:
        return self._query("target", entity_type, entity_id, types)

    def add(self, command: NewRelationship) -> m.LegalRelationship:
        """Insert an edge and its evidence. Both endpoints must exist (edges are polymorphic, so no FK can say so)."""
        for entity_type, entity_id in (
            (command.source_entity_type, command.source_entity_id),
            (command.target_entity_type, command.target_entity_id),
        ):
            if not entity_exists(self.session, entity_type, entity_id):
                raise LookupError(f"{entity_type.value} {entity_id} does not exist; an edge needs both endpoints")
        edge = m.LegalRelationship(
            **command.model_dump(exclude={"evidence"}),
            needs_review=command.status.value == "candidate",
        )
        self.session.add(edge)
        self.session.flush()
        for evidence in command.evidence:
            add_evidence(self.session, FactType.RELATIONSHIP, str(edge.id), evidence)
        return edge


# --- Facts that are not repositories of their own ----------------------------------------------------------
_ENTITY_TABLES: dict[EntityType, type[m.Base]] = {
    EntityType.WORK: m.LegalWork,
    EntityType.DOCUMENT: m.LegalDocument,
    EntityType.VERSION: m.LegalVersion,
    EntityType.PROVISION: m.LegalProvision,
    EntityType.AUTHORITY: m.LegalAuthority,
    EntityType.TERM: m.LegalTerm,
    EntityType.CONCEPT: m.LegalConcept,
    EntityType.TOPIC: m.Topic,
}


def entity_table(entity_type: EntityType) -> type[m.Base]:
    return _ENTITY_TABLES[entity_type]


def entity_exists(session: Session, entity_type: EntityType, entity_id: str) -> bool:
    return session.get(entity_table(entity_type), entity_id) is not None


def add_evidence(session: Session, fact_type: FactType, fact_id: str, command: NewEvidence) -> m.EvidenceSpan:
    """Store an evidence span (once) and link it to a fact (GROUNDED_BY)."""
    span_id = ids.evidence_span_id(command.legal_document_id, command.char_start, command.char_end, command.quote)
    span = session.get(m.EvidenceSpan, span_id)
    if span is None:
        span = m.EvidenceSpan(
            id=span_id,
            legal_document_id=command.legal_document_id,
            provision_id=command.provision_id,
            raw_hash=command.raw_hash,
            char_start=command.char_start,
            char_end=command.char_end,
            quote=command.quote,
            quote_hash=quote_hash(command.quote),
            extractor=command.extractor,
        )
        session.add(span)
        session.flush()
    session.merge(m.FactEvidence(fact_type=fact_type, fact_id=fact_id, evidence_span_id=span.id, role=command.role))
    session.flush()
    return span


def add_term(session: Session, command: NewTerm, evidence: NewEvidence | None = None) -> m.LegalTerm:
    term = m.LegalTerm(
        id=ids.term_id(command.label, command.defining_provision_id),
        label=command.label,
        normalized_label=normalize_label(command.label),
        definition_text=command.definition_text,
        defining_provision_id=command.defining_provision_id,
        scope_kind=command.scope_kind,
        status=command.status,
        method=command.method,
    )
    session.add(term)
    session.flush()
    if evidence is not None:
        add_evidence(session, FactType.TERM_DEFINITION, term.id, evidence)
    return term


def add_citation(
    session: Session, mention: NewCitationMention, resolutions: Sequence[NewCitationResolution]
) -> m.CitationMention:
    """A mention with its candidate resolutions. At most one may be selected (also a partial unique index)."""
    if sum(r.selected for r in resolutions) > 1:
        raise ValueError("at most one resolution of a mention may be selected")
    row = m.CitationMention(
        id=ids.mention_id(mention.from_provision_id, mention.char_start, mention.char_end, mention.raw_text),
        **mention.model_dump(),
    )
    session.add(row)
    session.flush()
    for resolution in resolutions:
        target = resolution.target_entity_id + (f"#{resolution.target_path}" if resolution.target_path else "")
        session.add(
            m.CitationResolution(
                id=f"{row.id}->{target}",
                mention_id=row.id,
                **resolution.model_dump(),
            )
        )
    session.flush()
    return row
