"""Citation resolution (FR-11): "điểm a khoản 1 Điều 113 Bộ luật Lao động 2019" -> a stored provision.

Exact and normalized matching only: document numbers, titles, and a few common abbreviations, compared without
diacritics. When more than one work or version fits, every candidate is returned instead of picking one.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import DocumentType
from vietlaw.ingest.metadata import TYPE_NAMES
from vietlaw.ingest.text import strip_accents
from vietlaw.legal.temporal import latest_version, version_in_force

_MARKER = re.compile(
    r"(?:(?:điểm|diem)\s+(?P<point>[a-zđ])\b\s*,?\s*)?"
    r"(?:(?:khoản|khoan)\s+(?P<clause>\d+[a-zđ]?)\b\s*,?\s*)?"
    r"(?:điều|dieu)\s+(?P<article>\d+[a-zđ]?)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\b(\d{1,4}/\d{4}/[a-zđ][a-zđ0-9]*(?:-[a-zđ0-9]+)*)\b", re.IGNORECASE)
_SHORT_NUMBER = re.compile(
    r"\b(nghị định|nghi dinh|thông tư|thong tu|bộ luật|bo luat|luật|luat|nghị quyết|nghi quyet)\s+(?:số\s+|so\s+)?"
    r"(\d{1,4})(?:/(\d{4}))?\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(19[5-9]\d|20\d{2})\b")
# Abbreviations, matched in normalized (accent-free, lower-case) text.
_ABBREVIATIONS = [
    (re.compile(r"\bblld\b"), "bo luat lao dong"),
    (re.compile(r"\bbhxh\b"), "bao hiem xa hoi"),
    (re.compile(r"\bbhyt\b"), "bao hiem y te"),
    (re.compile(r"\bblds\b"), "bo luat dan su"),
    (re.compile(r"\bblhs\b"), "bo luat hinh su"),
]
_WINDOW = 120


class CitationStatus(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"  # several works or versions fit; candidates returned
    DOCUMENT_UNKNOWN = "document_unknown"  # article given, document not identified
    PROVISION_NOT_FOUND = "provision_not_found"  # document resolved, but it has no such provision


@dataclass(frozen=True, slots=True)
class CitationCandidate:
    work_id: str
    document_type: str
    title: str
    document_number: str | None
    version_id: str | None
    valid_from: dt.date | None
    valid_to: dt.date | None
    provision_id: str | None
    label: str
    reason: str


@dataclass(slots=True)
class ResolvedCitation:
    raw: str
    article: str
    clause: str | None
    point: str | None
    status: CitationStatus
    candidates: list[CitationCandidate] = field(default_factory=list[CitationCandidate])

    @property
    def path(self) -> str:
        return provision_path(self.article, self.clause, self.point)


def provision_path(article: str, clause: str | None = None, point: str | None = None) -> str:
    path = f"dieu-{article.lower()}"
    if clause:
        path += f"/khoan-{clause.lower()}"
    if point:
        path += f"/diem-{point.lower()}"
    return path


_LABELS = {"dieu": "Điều", "khoan": "khoản", "diem": "điểm", "chuong": "Chương", "muc": "Mục", "phan": "Phần"}


def path_label(path: str) -> str:
    """'dieu-113/khoan-1/diem-a' -> 'Điểm a khoản 1 Điều 113' (the order used in Vietnamese citations)."""
    parts: list[str] = []
    for segment in path.split("/"):
        if segment.startswith("phu-luc"):
            parts.append("Phụ lục")
            continue
        if segment == "mo-dau":
            parts.append("Phần mở đầu")
            continue
        kind, _, number = segment.rpartition("-")
        parts.append(f"{_LABELS.get(kind, kind)} {number.split('~')[0]}")
    label = " ".join(reversed(parts))
    return label[:1].upper() + label[1:]


def normalize(text: str) -> str:
    normalized = " ".join(strip_accents(text.lower()).split())
    for pattern, replacement in _ABBREVIATIONS:
        normalized = pattern.sub(replacement, normalized)
    return normalized


@dataclass(frozen=True, slots=True)
class _WorkRow:
    id: str
    title: str
    number: str | None
    document_type: DocumentType
    year: int | None


def _works(session: Session) -> list[_WorkRow]:
    rows = session.execute(
        sa.select(m.LegalWork.id, m.LegalWork.canonical_title, m.LegalWork.aliases, m.LegalWork.document_type)
    ).all()
    works: list[_WorkRow] = []
    for work_id, title, aliases, document_type in rows:
        number = aliases[0] if aliases else None
        year = re.search(r"/(\d{4})/", number or "")
        works.append(_WorkRow(work_id, title, number, document_type, int(year.group(1)) if year else None))
    return works


def _match_works(window: str, works: list[_WorkRow]) -> tuple[list[_WorkRow], str]:
    """Works named in a text window, most specific evidence first: full number, short number, then title."""
    numbers = {number.upper() for number in _NUMBER.findall(window)}
    by_number = [w for w in works if w.number and w.number.upper() in numbers]
    if by_number:
        return by_number, "document number"

    short = _SHORT_NUMBER.search(window)
    if short:
        kind = normalize(short.group(1))
        number, year = short.group(2), short.group(3)
        hits = [
            w for w in works
            if w.number and w.number.startswith(f"{number}/") and (year is None or f"/{year}/" in w.number)
            and normalize(TYPE_NAMES[w.document_type]).endswith(kind)
        ]  # fmt: skip
        if hits:
            return hits, "short document number"

    normalized_window = normalize(window)
    best_length = 0
    hits = []
    for work in works:
        title = normalize(work.title)
        if len(title) >= 6 and title in normalized_window:
            if len(title) > best_length:
                best_length, hits = len(title), [work]
            elif len(title) == best_length:
                hits.append(work)
    if hits:
        years = {int(year) for year in _YEAR.findall(window)}
        dated = [w for w in hits if w.year in years]
        return (dated or hits), ("title and year" if dated else "title")
    return [], ""


def resolve_citations(session: Session, text: str, *, as_of: dt.date | None = None) -> list[ResolvedCitation]:
    """Find every 'Điều N' reference in ``text`` and resolve it as of ``as_of`` (default: today)."""
    as_of = as_of or dt.date.today()
    works = _works(session)
    results: list[ResolvedCitation] = []
    matches = list(_MARKER.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        window = text[match.end() : min(end, match.end() + _WINDOW)]
        candidates, how = _match_works(window, works)
        if not candidates:
            candidates, how = _match_works(text, works)  # e.g. the title comes before the article reference
        citation = ResolvedCitation(
            raw=match.group(0),
            article=match.group("article"),
            clause=match.group("clause"),
            point=match.group("point").lower() if match.group("point") else None,
            status=CitationStatus.DOCUMENT_UNKNOWN,
        )
        if candidates:
            _attach_candidates(session, citation, candidates, how, as_of)
        results.append(citation)
    return results


def _attach_candidates(
    session: Session, citation: ResolvedCitation, works: list[_WorkRow], how: str, as_of: dt.date
) -> None:
    in_force = [(w, v) for w in works if (v := version_in_force(session, w.id, as_of)) is not None]
    chosen = in_force or [(w, latest_version(session, w.id)) for w in works]
    reason = how + (f"; in force on {as_of.isoformat()}" if in_force else "; no version in force on that date")
    for work, version in chosen:
        provision_id = None
        if version is not None:
            candidate_id = f"{version.id}#{citation.path}"
            if session.get(m.LegalProvision, candidate_id) is not None:
                provision_id = candidate_id
        citation.candidates.append(
            CitationCandidate(
                work_id=work.id,
                document_type=work.document_type.value,
                title=work.title,
                document_number=work.number,
                version_id=version.id if version else None,
                valid_from=version.valid_from if version else None,
                valid_to=version.valid_to if version else None,
                provision_id=provision_id,
                label=f"{path_label(citation.path)} {work.title}" + (f" ({work.number})" if work.number else ""),
                reason=reason,
            )
        )
    if len(chosen) > 1:
        citation.status = CitationStatus.AMBIGUOUS
    elif citation.candidates and citation.candidates[0].provision_id is None:
        citation.status = CitationStatus.PROVISION_NOT_FOUND
    else:
        citation.status = CitationStatus.RESOLVED
