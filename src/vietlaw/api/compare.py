"""Version resolution and old/new comparison endpoints (FR-12, FR-13). Read-only."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from vietlaw.api.deps import DbSession
from vietlaw.db import models as m
from vietlaw.legal import compare as service
from vietlaw.legal.textdiff import Classification, Segment
from vietlaw.legal.versions import find_work, resolve_version

router = APIRouter(tags=["comparison"])

CLASSIFICATION_NOTE = (
    "Keyword signals about what kind of wording changed. They are not a legal conclusion; read the diff."
)


class VersionOut(BaseModel):
    id: str
    work_id: str
    valid_from: dt.date
    valid_to: dt.date | None
    status: str


class EvidenceOut(BaseModel):
    kind: str
    text: str
    document_id: str | None
    location: str | None
    date: dt.date | None


class RelatedWorkOut(BaseModel):
    relation: Literal["predecessor", "successor"]
    work_id: str
    title: str | None
    relationship: str
    effective_date: dt.date | None
    version_in_force: VersionOut | None
    needs_review: bool


class VersionResolutionOut(BaseModel):
    work_id: str
    title: str
    as_of: dt.date
    status: str
    version: VersionOut | None
    explanation: str
    candidates: list[VersionOut]
    evidence: list[EvidenceOut]
    uncertainties: list[str]
    related: list[RelatedWorkOut]


class ProvisionRefOut(BaseModel):
    provision_id: str
    citation: str
    path: str
    heading: str | None
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None


class ProvisionTextOut(ProvisionRefOut):
    text: str


class PairingOut(BaseModel):
    method: str
    score: float
    margin: float
    needs_review: bool


class SegmentOut(BaseModel):
    kind: str
    old: str
    new: str


class SignalOut(BaseModel):
    category: str
    basis: str


class ClassificationOut(BaseModel):
    signals: list[SignalOut]
    needs_review: bool
    note: str = CLASSIFICATION_NOTE


class CandidateOut(BaseModel):
    provision: ProvisionRefOut
    score: float


class ProvisionComparisonOut(BaseModel):
    status: str
    old: ProvisionTextOut | None
    new: ProvisionTextOut | None
    pairing: PairingOut | None
    similarity: float | None
    segments: list[SegmentOut]
    classification: ClassificationOut
    closest: CandidateOut | None
    children: list[ProvisionComparisonOut]


class AlignedPairOut(BaseModel):
    status: str
    old: ProvisionRefOut | None
    new: ProvisionRefOut | None
    pairing: PairingOut | None
    closest: CandidateOut | None


class VersionAlignmentOut(BaseModel):
    old_version: VersionOut
    new_version: VersionOut
    same_work: bool
    counts: dict[str, int]
    pairs: list[AlignedPairOut]


class CounterpartOut(BaseModel):
    source: ProvisionRefOut
    direction: str
    target_version: VersionOut | None
    match: ProvisionRefOut | None
    pairing: PairingOut | None
    alternatives: list[CandidateOut]
    notes: list[str]


def version_out(version: m.LegalVersion) -> VersionOut:
    return VersionOut(
        id=version.id, work_id=version.legal_work_id, valid_from=version.valid_from, valid_to=version.valid_to,
        status=version.status.value,
    )  # fmt: skip


def _ref(ref: service.ProvisionRef) -> ProvisionRefOut:
    return ProvisionRefOut(
        provision_id=ref.provision_id, citation=ref.citation, path=ref.path, heading=ref.heading,
        version_id=ref.version_id, valid_from=ref.valid_from, valid_to=ref.valid_to,
    )  # fmt: skip


def _text(ref: service.ProvisionRef | None) -> ProvisionTextOut | None:
    return ProvisionTextOut(**_ref(ref).model_dump(), text=ref.text) if ref else None


def _pairing(pairing: service.Pairing | None) -> PairingOut | None:
    if pairing is None:
        return None
    return PairingOut(
        method=pairing.method.value, score=pairing.score, margin=pairing.margin, needs_review=pairing.needs_review
    )


def _candidate(candidate: tuple[service.ProvisionRef, float] | None) -> CandidateOut | None:
    return CandidateOut(provision=_ref(candidate[0]), score=candidate[1]) if candidate else None


def _segments(segments: list[Segment]) -> list[SegmentOut]:
    return [SegmentOut(kind=s.kind.value, old=s.old, new=s.new) for s in segments]


def _classification(classification: Classification) -> ClassificationOut:
    return ClassificationOut(
        signals=[SignalOut(category=s.category.value, basis=s.basis) for s in classification.signals],
        needs_review=classification.needs_review,
    )


def _comparison(comparison: service.ProvisionComparison) -> ProvisionComparisonOut:
    return ProvisionComparisonOut(
        status=comparison.status.value,
        old=_text(comparison.old),
        new=_text(comparison.new),
        pairing=_pairing(comparison.pairing),
        similarity=comparison.similarity,
        segments=_segments(comparison.segments),
        classification=_classification(comparison.classification),
        closest=_candidate(comparison.closest),
        children=[_comparison(child) for child in comparison.children],
    )


def _http_error(exc: service.ComparisonError) -> HTTPException:
    """Unknown ids are 404; requests that cannot be compared (a chapter, too many provisions) are 422."""
    missing = isinstance(exc, service.NotFoundError)
    return HTTPException(status.HTTP_404_NOT_FOUND if missing else status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


@router.get("/versions/resolve", response_model=VersionResolutionOut)
def resolve(
    session: DbSession,
    work: Annotated[str, Query(min_length=1, max_length=255, description="Work id, document id or document number")],
    as_of: Annotated[dt.date | None, Query(description="Date to resolve; default today")] = None,
) -> VersionResolutionOut:
    """Which version of a legal work applied on a date, with the evidence and anything uncertain about it."""
    found = find_work(session, work)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"legal work {work!r} not found")
    resolution = resolve_version(session, found, as_of or dt.date.today())
    return VersionResolutionOut(
        work_id=found.id,
        title=found.canonical_title,
        as_of=resolution.as_of,
        status=resolution.status.value,
        version=version_out(resolution.version) if resolution.version else None,
        explanation=resolution.explanation,
        candidates=[version_out(v) for v in resolution.candidates],
        evidence=[
            EvidenceOut(kind=e.kind, text=e.text, document_id=e.document_id, location=e.location, date=e.date)
            for e in resolution.evidence
        ],
        uncertainties=resolution.uncertainties,
        related=[
            RelatedWorkOut(
                relation=r.relation,
                work_id=r.work_id,
                title=r.title,
                relationship=r.relationship,
                effective_date=r.effective_date,
                version_in_force=version_out(r.version_in_force) if r.version_in_force else None,
                needs_review=r.needs_review,
            )
            for r in resolution.related
        ],
    )


@router.get("/compare/provisions", response_model=ProvisionComparisonOut)
def compare_two_provisions(
    session: DbSession,
    old: Annotated[str, Query(min_length=1, max_length=255, description="Earlier provision id")],
    new: Annotated[str, Query(min_length=1, max_length=255, description="Later provision id")],
) -> ProvisionComparisonOut:
    """Word-level diff of two provisions, with their clauses and points paired and diffed as well."""
    try:
        return _comparison(service.compare_provisions(session, old, new))
    except service.ComparisonError as exc:
        raise _http_error(exc) from exc


@router.get("/compare/versions", response_model=VersionAlignmentOut)
def compare_two_versions(
    session: DbSession,
    old: Annotated[str, Query(min_length=1, max_length=255, description="Earlier version id")],
    new: Annotated[str, Query(min_length=1, max_length=255, description="Later version id")],
) -> VersionAlignmentOut:
    """Every article of the old version paired with its counterpart in the new one (no diffs)."""
    try:
        alignment = service.align_versions(session, old, new)
    except service.ComparisonError as exc:
        raise _http_error(exc) from exc
    return VersionAlignmentOut(
        old_version=version_out(alignment.old_version),
        new_version=version_out(alignment.new_version),
        same_work=alignment.same_work,
        counts=alignment.counts(),
        pairs=[
            AlignedPairOut(
                status=pair.status.value,
                old=_ref(pair.old) if pair.old else None,
                new=_ref(pair.new) if pair.new else None,
                pairing=_pairing(pair.pairing),
                closest=_candidate(pair.closest),
            )
            for pair in alignment.pairs
        ],
    )


@router.get("/compare/counterpart", response_model=CounterpartOut)
def counterpart(
    session: DbSession,
    provision_id: Annotated[str, Query(min_length=1, max_length=255)],
    direction: Annotated[Literal["previous", "next"], Query()] = "previous",
    target_version: Annotated[
        str | None, Query(max_length=255, description="Default: the neighbouring version")
    ] = None,
) -> CounterpartOut:
    """The provision that corresponds to this one in the previous (or next) version of the law."""
    try:
        found = service.find_counterpart(session, provision_id, direction, target_version)
    except service.ComparisonError as exc:
        raise _http_error(exc) from exc
    return CounterpartOut(
        source=_ref(found.source),
        direction=found.direction,
        target_version=version_out(found.target_version) if found.target_version else None,
        match=_ref(found.match) if found.match else None,
        pairing=_pairing(found.pairing),
        alternatives=[CandidateOut(provision=_ref(ref), score=score) for ref, score in found.alternatives],
        notes=found.notes,
    )
