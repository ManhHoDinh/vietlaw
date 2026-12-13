"""Read-only ontology API: works, documents, versions, provisions, as-of resolution, relationships, validation.

IDs go in query parameters, not the path: provision ids contain "#" and "/" ("ver:…:2021-01-01#dieu-3/khoan-1").
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from vietlaw.api.deps import DbSession
from vietlaw.db.enums import EntityType, RelationshipType
from vietlaw.ontology.domain import Document, ProvisionContext, Relationship, Version, VersionAsOf, Work
from vietlaw.ontology.services import Direction, LegalLookupService, NotFoundError
from vietlaw.ontology.validation import ValidationReport, run_validation
from vietlaw.ontology.vocabulary import RELATIONSHIPS

router = APIRouter(prefix="/ontology", tags=["ontology"])


@contextmanager
def _not_found_is_404() -> Generator[None]:
    try:
        yield
    except NotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get("/work", response_model=Work)
def get_work(session: DbSession, ref: Annotated[str, Query(min_length=1, max_length=255)]) -> Work:
    """A work by id, document id or document number (e.g. ``45/2019/QH14``)."""
    with _not_found_is_404():
        return LegalLookupService(session).work(ref)


@router.get("/work/documents", response_model=list[Document])
def get_work_documents(session: DbSession, ref: Annotated[str, Query(min_length=1, max_length=255)]) -> list[Document]:
    with _not_found_is_404():
        return LegalLookupService(session).documents_of(ref)


@router.get("/work/versions", response_model=list[Version])
def get_work_versions(session: DbSession, ref: Annotated[str, Query(min_length=1, max_length=255)]) -> list[Version]:
    with _not_found_is_404():
        return LegalLookupService(session).versions_of(ref)


@router.get("/document", response_model=Document)
def get_document(session: DbSession, id: Annotated[str, Query(min_length=1, max_length=255)]) -> Document:
    with _not_found_is_404():
        return LegalLookupService(session).document(id)


@router.get("/version", response_model=Version)
def get_version(session: DbSession, id: Annotated[str, Query(min_length=1, max_length=255)]) -> Version:
    with _not_found_is_404():
        return LegalLookupService(session).version(id)


@router.get("/provision", response_model=ProvisionContext)
def get_provision(
    session: DbSession,
    id: Annotated[str | None, Query(max_length=800)] = None,
    version: Annotated[str | None, Query(max_length=255)] = None,
    path: Annotated[str | None, Query(max_length=500)] = None,
) -> ProvisionContext:
    """A provision with its ancestors and children, by id or by (version, path)."""
    service = LegalLookupService(session)
    if id:
        with _not_found_is_404():
            return service.provision(id)
    if version and path:
        with _not_found_is_404():
            return service.provision_by_path(version, path)
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "give id, or both version and path")


@router.get("/as-of", response_model=VersionAsOf)
def get_version_as_of(
    session: DbSession,
    work: Annotated[str, Query(min_length=1, max_length=255)],
    as_of: dt.date,
    fact_date: dt.date | None = None,
) -> VersionAsOf:
    """Which version applied, with uncertainties and transition rules. ``fact_date`` decides when given."""
    with _not_found_is_404():
        return LegalLookupService(session).version_as_of(work, as_of, fact_date=fact_date)


@router.get("/relationships", response_model=list[Relationship])
def get_relationships(
    session: DbSession,
    entity_type: EntityType,
    entity_id: Annotated[str, Query(min_length=1, max_length=800)],
    direction: Direction = "both",
    type: Annotated[list[RelationshipType] | None, Query()] = None,
    validated_only: bool = False,
) -> list[Relationship]:
    return LegalLookupService(session).relationships_of(
        entity_type, entity_id, direction=direction, types=type, include_candidates=not validated_only
    )


@router.get("/cited-by", response_model=list[str])
def get_cited_by(
    session: DbSession, entity_type: EntityType, entity_id: Annotated[str, Query(min_length=1, max_length=800)]
) -> list[str]:
    """CITED_BY is derived from selected citation resolutions; returns the citing provision ids."""
    return LegalLookupService(session).cited_by(entity_type, entity_id)


@router.get("/validation", response_model=ValidationReport)
def get_validation(
    session: DbSession, rule: Annotated[list[str] | None, Query()] = None, limit: int = Query(50, ge=1, le=500)
) -> ValidationReport:
    try:
        return run_validation(session, rule, limit=limit)
    except KeyError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc.args[0])) from exc


class RelationshipSpecOut(BaseModel):
    name: str
    domain: list[str]
    range: list[str]
    storage: str
    meaning: str
    requires_scope: bool
    export_as: str | None


@router.get("/vocabulary", response_model=list[RelationshipSpecOut])
def get_vocabulary() -> list[RelationshipSpecOut]:
    """The relationship vocabulary: allowed source and target types, and how each relationship is stored."""
    return [
        RelationshipSpecOut(
            name=s.name, domain=sorted(t.value for t in s.domain), range=sorted(t.value for t in s.range),
            storage=s.storage.value, meaning=s.meaning, requires_scope=s.requires_scope, export_as=s.eli,
        )
        for s in RELATIONSHIPS.values()
    ]  # fmt: skip
