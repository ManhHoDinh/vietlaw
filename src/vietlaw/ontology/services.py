"""Read-side domain services: look things up in the ontology and answer "which version applied on day d?".

Services take repositories (protocols), return domain models, and raise ``NotFound`` with a message that names
what was asked for. They never write, and they hold no agent logic.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, FactStatus, RelationshipType, TemporalCertainty
from vietlaw.legal.versions import resolve_version
from vietlaw.ontology.domain import (
    ApplicabilityRuleOut,
    Document,
    Provision,
    ProvisionContext,
    Relationship,
    Version,
    VersionAsOf,
    Work,
)
from vietlaw.ontology.repositories import (
    DocumentRepository,
    ProvisionRepository,
    RelationshipRepository,
    SqlDocumentRepository,
    SqlProvisionRepository,
    SqlRelationshipRepository,
    SqlVersionRepository,
    SqlWorkRepository,
    VersionRepository,
    WorkRepository,
)

Direction = Literal["outgoing", "incoming", "both"]


class NotFoundError(LookupError):
    """Nothing matches the reference; the message says what was asked for."""


class LegalLookupService:
    def __init__(
        self,
        session: Session,
        *,
        works: WorkRepository | None = None,
        documents: DocumentRepository | None = None,
        versions: VersionRepository | None = None,
        provisions: ProvisionRepository | None = None,
        relationships: RelationshipRepository | None = None,
    ) -> None:
        self.session = session
        self.works = works or SqlWorkRepository(session)
        self.documents = documents or SqlDocumentRepository(session)
        self.versions = versions or SqlVersionRepository(session)
        self.provisions = provisions or SqlProvisionRepository(session)
        self.relationships = relationships or SqlRelationshipRepository(session)

    # -- entities ------------------------------------------------------------------------------------------
    def work(self, reference: str) -> Work:
        found = self.works.by_reference(reference)
        if found is None:
            raise NotFoundError(
                f"no work matches {reference!r} (try a work id, document id or number like 45/2019/QH14)"
            )
        return Work.model_validate(found)

    def documents_of(self, reference: str) -> list[Document]:
        work = self.work(reference)
        return [Document.model_validate(d) for d in self.documents.of_work(work.id)]

    def document(self, document_id: str) -> Document:
        found = self.documents.get(document_id)
        if found is None:
            raise NotFoundError(f"no document {document_id!r}")
        return Document.model_validate(found)

    def version(self, version_id: str) -> Version:
        found = self.versions.get(version_id)
        if found is None:
            raise NotFoundError(f"no version {version_id!r}")
        return Version.model_validate(found)

    def versions_of(self, reference: str) -> list[Version]:
        work = self.work(reference)
        return [Version.model_validate(v) for v in self.versions.of_work(work.id)]

    def provision(self, provision_id: str) -> ProvisionContext:
        found = self.provisions.get(provision_id)
        if found is None:
            raise NotFoundError(f"no provision {provision_id!r} (ids look like '<version id>#dieu-3/khoan-1')")
        return self._context(found)

    def provision_by_path(self, version_id: str, path: str) -> ProvisionContext:
        found = self.provisions.by_path(version_id, path)
        if found is None:
            raise NotFoundError(f"version {version_id!r} has no provision at path {path!r}")
        return self._context(found)

    def _context(self, provision: m.LegalProvision) -> ProvisionContext:
        version = self.versions.get(provision.legal_version_id)
        if version is None:  # the foreign key makes this impossible; fail clearly if it ever happens
            raise NotFoundError(f"provision {provision.id} points to a missing version {provision.legal_version_id}")
        return ProvisionContext(
            provision=Provision.model_validate(provision),
            version=Version.model_validate(version),
            ancestors=[Provision.model_validate(p) for p in self.provisions.ancestors(provision)],
            children=[Provision.model_validate(p) for p in self.provisions.children(provision.id)],
        )

    # -- time ----------------------------------------------------------------------------------------------
    def version_as_of(self, reference: str, as_of: dt.date, *, fact_date: dt.date | None = None) -> VersionAsOf:
        """The version that applies, with every reason the answer may be incomplete.

        ``fact_date`` (when the legal fact happened: a contract signed, a violation) decides the version when it
        is given; otherwise ``as_of`` does (decision O-6). If both are given and different versions apply on the
        two dates, both are reported.

        The effective date alone does not settle applicability. Besides the version interval this reports:
        provisions with their own effective dates, partial changes not yet in the stored text, dates that are not
        stated in the text, unreviewed edges, and transition rules under which an older version may still govern
        a fact that happened before a change. Transition rules are surfaced, never applied (decision O-4).
        """
        work_row = self.works.by_reference(reference)
        if work_row is None:
            raise NotFoundError(f"no work matches {reference!r}")
        resolved_on = fact_date or as_of
        resolution = resolve_version(self.session, work_row, resolved_on)
        uncertainties = list(resolution.uncertainties)
        if fact_date is not None and fact_date != as_of:
            other = resolve_version(self.session, work_row, as_of)
            if (other.version.id if other.version else None) != (resolution.version.id if resolution.version else None):
                uncertainties.append(
                    f"Resolved on the fact date {fact_date}. On {as_of} the answer differs: {other.explanation}"
                )
        version = resolution.version
        if version is not None and version.temporal_certainty is not TemporalCertainty.STATED:
            uncertainties.append(
                f"The dates of version {version.id} are '{version.temporal_certainty.value}', not stated in the text."
            )
        for document in self.documents.of_work(work_row.id):
            if document.effective_date_certainty in {TemporalCertainty.CONFLICTING, TemporalCertainty.UNRESOLVED}:
                uncertainties.append(
                    f"Document {document.id} has effective date certainty '{document.effective_date_certainty.value}'."
                )
        rules = self._applicability_rules(work_row.id, fact_date)
        if rules:
            uncertainties.append(
                f"{len(rules)} transition rule(s) may decide which version governs a given fact "
                "(see applicability_rules)."
            )
        return VersionAsOf(
            work=Work.model_validate(work_row),
            as_of=as_of,
            fact_date=fact_date,
            resolved_on=resolved_on,
            status=resolution.status.value,
            version=Version.model_validate(version) if version is not None else None,
            explanation=resolution.explanation,
            uncertainties=uncertainties,
            applicability_rules=rules,
        )

    def _applicability_rules(self, work_id: str, fact_date: dt.date | None) -> list[ApplicabilityRuleOut]:
        rule = m.ApplicabilityRule
        statement = sa.select(rule).where(rule.applies_to_work_id == work_id, rule.status != FactStatus.REJECTED)
        if fact_date is not None:
            statement = statement.where(
                sa.or_(rule.fact_date_before.is_(None), rule.fact_date_before > fact_date),
                sa.or_(rule.fact_date_from.is_(None), rule.fact_date_from <= fact_date),
            )
        return [ApplicabilityRuleOut.model_validate(r) for r in self.session.scalars(statement.order_by(rule.id))]

    # -- relationships -------------------------------------------------------------------------------------
    def relationships_of(
        self,
        entity_type: EntityType,
        entity_id: str,
        *,
        direction: Direction = "both",
        types: Sequence[RelationshipType] | None = None,
        include_candidates: bool = True,
    ) -> list[Relationship]:
        edges: list[m.LegalRelationship] = []
        if direction in {"outgoing", "both"}:
            edges.extend(self.relationships.outgoing(entity_type, entity_id, types))
        if direction in {"incoming", "both"}:
            edges.extend(self.relationships.incoming(entity_type, entity_id, types))
        if not include_candidates:
            edges = [e for e in edges if e.status in {FactStatus.VALIDATED, FactStatus.STRUCTURAL}]
        return [Relationship.model_validate(e) for e in edges if e.status is not FactStatus.REJECTED]

    def cited_by(self, entity_type: EntityType, entity_id: str) -> list[str]:
        """CITED_BY is not stored: it is the inverse of selected citation resolutions. Returns citing provisions."""
        mention, resolution = m.CitationMention, m.CitationResolution
        return list(
            self.session.scalars(
                sa.select(mention.from_provision_id)
                .join(resolution, resolution.mention_id == mention.id)
                .where(
                    resolution.selected,
                    resolution.target_entity_type == entity_type,
                    resolution.target_entity_id == entity_id,
                    resolution.status != FactStatus.REJECTED,
                )
                .distinct()
                .order_by(mention.from_provision_id)
            )
        )
