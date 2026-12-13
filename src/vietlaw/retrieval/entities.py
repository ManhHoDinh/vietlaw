"""Entity resolution for queries: which legal works, authorities and defined terms a question names.

Strategies, most certain first, each recorded as ``method`` with a confidence:

1. ``exact_number``  "45/2019/QH14", "Nghị định 145/2020/NĐ-CP"
2. ``short_number``  "Nghị định 145", "Luật số 41"
3. ``title_year``    "Bộ luật Lao động 2012", "Luật BHXH năm 2014" (abbreviations expanded first)
4. ``title_cue``     "Bộ luật Lao động cũ" / "Luật BHXH mới"
5. ``title_date``    a title shared by several works ("Bộ luật Lao động"): the one in force on the date
6. ``implements``    "nghị định hướng dẫn Bộ luật Lao động": decrees with an IMPLEMENTS edge to the named law

Nothing is guessed: a title that no date or year can settle comes back ``ambiguous`` with every candidate.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, FactStatus, ProvisionType, RelationshipType, VersionStatus
from vietlaw.ingest.text import strip_accents
from vietlaw.retrieval.query import QueryAnalysis, plain_text


class MatchMethod(StrEnum):
    EXACT_NUMBER = "exact_number"
    SHORT_NUMBER = "short_number"
    TITLE_YEAR = "title_year"
    TITLE_CUE = "title_cue"
    TITLE_DATE = "title_date"
    IMPLEMENTS = "implements"


CONFIDENCE = {
    MatchMethod.EXACT_NUMBER: 1.0,
    MatchMethod.SHORT_NUMBER: 0.95,
    MatchMethod.TITLE_YEAR: 0.95,
    MatchMethod.TITLE_CUE: 0.85,
    MatchMethod.TITLE_DATE: 0.8,
    MatchMethod.IMPLEMENTS: 0.7,
}

# Abbreviations and informal names, applied to the normalized query before title matching.
_ABBREVIATIONS = [
    (re.compile(r"\bblld\b"), "bo luat lao dong"),
    (re.compile(r"\bbhxh\b"), "bao hiem xa hoi"),
    (re.compile(r"\bbhyt\b"), "bao hiem y te"),
    (re.compile(r"\bbhtn\b"), "bao hiem that nghiep"),
    # "luật lao động" alone means the Code, but not inside "kỷ luật lao động" (discipline) or "pháp luật lao động".
    (re.compile(r"(?<!\bbo )(?<!\bky )(?<!\bphap )\bluat lao dong\b"), "bo luat lao dong"),
]
_FULL_NUMBER = re.compile(r"\b\d{1,4}/\d{4}/[a-z][a-z0-9]*(?:-[a-z0-9]+)*\b")
_SHORT_NUMBER = re.compile(
    r"\b(bo luat|luat|nghi dinh|thong tu|nghi quyet|phap lenh|quyet dinh) (?:so )?(\d{1,4})(?:/(\d{4}))?\b"
)
_YEARS_AFTER = re.compile(r"^\s*(?:\(|nam |so )?(\d{4})\)?((?:\s*(?:va|,|hoac)\s*(?:nam )?\d{4})*)")
_OLD_CUE = re.compile(r"^\s*(?:cu|truoc day|truoc kia|da het hieu luc)\b")
_NEW_CUE = re.compile(r"^\s*(?:moi nhat|moi|hien hanh|hien nay|hien tai|dang co hieu luc)\b")
_TYPE_WORDS = {
    "bo luat": "bo_luat",
    "luat": "luat",
    "nghi dinh": "nghi_dinh",
    "thong tu": "thong_tu",
    "nghi quyet": "nghi_quyet",
    "phap lenh": "phap_lenh",
    "quyet dinh": "quyet_dinh",
}
# "pháp luật bảo hiểm xã hội", "kỷ luật lao động": the words of a title, but not the instrument.
_NOT_A_TITLE = re.compile(r"\b(?:phap|ky)\s*$")
_AMENDING_TITLE = re.compile(r"^luat sua doi bo sung mot so dieu cua (luat .+)$")
_DEFINITION_HEADING = "giai thich tu ngu"
_TERM = re.compile(r"^\d+[a-z]?\.\s*(.{3,120}?)\s+(?:là|được hiểu là)\s", re.IGNORECASE)


def normalize(text: str) -> str:
    """Accent-free, lower case, punctuation as spaces, abbreviations expanded."""
    value = re.sub(r"[^\w/-]+", " ", plain_text(text))  # keep '/' and '-': "145/2020/nd-cp"
    value = re.sub(r"(?<!\w)-|-(?!\w)", " ", value)  # a dash between words ("Lao động - Thương binh") is a space
    value = " ".join(value.split())
    for pattern, replacement in _ABBREVIATIONS:
        value = pattern.sub(replacement, value)
    return value


def _number_key(number: str) -> str:
    return strip_accents(number).upper().replace(" ", "")


@dataclass(frozen=True, slots=True)
class VersionSpan:
    id: str
    valid_from: dt.date
    valid_to: dt.date | None

    def applies(self, day: dt.date) -> bool:
        return self.valid_from <= day and (self.valid_to is None or self.valid_to > day)


@dataclass(slots=True)
class WorkEntry:
    id: str
    title: str
    title_key: str  # normalized canonical title: works sharing it form one family
    number: str | None
    document_type: str
    authority_id: str | None
    year: int | None
    versions: list[VersionSpan] = field(default_factory=list[VersionSpan])

    def version_on(self, day: dt.date) -> VersionSpan | None:
        return next(
            (v for v in sorted(self.versions, key=lambda v: v.valid_from, reverse=True) if v.applies(day)), None
        )


@dataclass(frozen=True, slots=True)
class WorkCandidate:
    work_id: str
    label: str
    method: MatchMethod
    confidence: float
    reason: str


@dataclass(slots=True)
class WorkMention:
    text: str
    candidates: list[WorkCandidate] = field(default_factory=list[WorkCandidate])
    ambiguous: bool = False
    in_corpus: bool = True  # False: a document number or title that matches no stored work


@dataclass(frozen=True, slots=True)
class TermHit:
    term: str
    provision_id: str  # the defining clause
    version_id: str
    work_id: str


@dataclass(slots=True)
class EntityResolution:
    mentions: list[WorkMention] = field(default_factory=list[WorkMention])
    authorities: list[str] = field(default_factory=list[str])
    terms: list[TermHit] = field(default_factory=list[TermHit])

    @property
    def works(self) -> list[str]:
        """Selected work ids, mention order, no duplicates (ambiguous mentions contribute every candidate)."""
        return list(dict.fromkeys(c.work_id for mention in self.mentions for c in mention.candidates))

    @property
    def confident_works(self) -> list[str]:
        return list(
            dict.fromkeys(
                c.work_id
                for mention in self.mentions
                if not mention.ambiguous
                for c in mention.candidates
                if c.confidence >= 0.8
            )
        )

    @property
    def ambiguous(self) -> bool:
        return any(mention.ambiguous for mention in self.mentions)


class EntityIndex:
    """Works, aliases, authorities, implementing links and defined terms, loaded once per process and corpus."""

    def __init__(self, session: Session) -> None:
        self.works: dict[str, WorkEntry] = {}
        self.families: dict[str, list[str]] = defaultdict(list)
        self.aliases: list[tuple[str, str]] = []  # (normalized alias, family key), longest first
        self.implemented_by: dict[str, list[str]] = defaultdict(list)  # law work id -> decree work ids
        self.authorities: list[tuple[str, str]] = []  # (normalized name, authority id)
        self.terms: list[tuple[str, TermHit]] = []  # (normalized term, hit), longest first
        self._load(session)

    def _load(self, session: Session) -> None:
        for work in session.scalars(sa.select(m.LegalWork).order_by(m.LegalWork.id)):
            number = work.aliases[0] if work.aliases else None
            year = re.search(r"/(\d{4})/", number or "")
            entry = WorkEntry(
                id=work.id,
                title=work.canonical_title,
                title_key=normalize(work.canonical_title),
                number=number,
                document_type=work.document_type.value,
                authority_id=work.issuing_authority_id,
                year=int(year.group(1)) if year else None,
            )
            self.works[work.id] = entry
            self.families[entry.title_key].append(work.id)
        for version in session.scalars(sa.select(m.LegalVersion).where(m.LegalVersion.status != VersionStatus.DRAFT)):
            if version.legal_work_id in self.works:
                self.works[version.legal_work_id].versions.append(
                    VersionSpan(version.id, version.valid_from, version.valid_to)
                )
        aliases: dict[str, str] = {}
        for key in self.families:
            aliases[key] = key
            amending = _AMENDING_TITLE.match(key)
            if amending:  # "Luật sửa đổi, bổ sung một số điều của Luật X" is called "Luật sửa đổi Luật X"
                aliases[f"luat sua doi {amending.group(1)}"] = key
                aliases[f"luat sua doi bo sung {amending.group(1)}"] = key
        self.aliases = sorted(aliases.items(), key=lambda item: -len(item[0]))

        document_work = dict(session.execute(sa.select(m.LegalDocument.id, m.LegalDocument.legal_work_id)).all())
        for source_id, target_id in session.execute(
            sa.select(m.LegalRelationship.source_entity_id, m.LegalRelationship.target_entity_id).where(
                m.LegalRelationship.relationship_type == RelationshipType.IMPLEMENTS,
                m.LegalRelationship.target_entity_type == EntityType.WORK,
                m.LegalRelationship.status != FactStatus.REJECTED,
            )
        ):
            decree = document_work.get(source_id)
            if decree and target_id in self.works and decree not in self.implemented_by[target_id]:
                self.implemented_by[target_id].append(decree)

        for authority in session.scalars(sa.select(m.LegalAuthority)):
            for name in [authority.name, *authority.aliases]:
                self.authorities.append((normalize(name), authority.id))
        self._load_terms(session)

    def _load_terms(self, session: Session) -> None:
        """Defined terms from "Giải thích từ ngữ" articles (the legal_terms table is used when it has rows)."""
        stored = session.execute(
            sa.select(m.LegalTerm.label, m.LegalTerm.defining_provision_id, m.LegalProvision.legal_version_id)
            .join(m.LegalProvision, m.LegalProvision.id == m.LegalTerm.defining_provision_id)
            .where(m.LegalTerm.status != FactStatus.REJECTED)
        ).all()
        version_work = dict(session.execute(sa.select(m.LegalVersion.id, m.LegalVersion.legal_work_id)).all())
        found: dict[tuple[str, str], TermHit] = {}
        for label, provision_id, version_id in stored:
            hit = TermHit(label, provision_id, version_id, version_work.get(version_id, ""))
            found[(normalize(label), provision_id)] = hit
        if not found:
            articles = session.execute(
                sa.select(m.LegalProvision.id, m.LegalProvision.legal_version_id, m.LegalProvision.heading).where(
                    m.LegalProvision.provision_type == ProvisionType.ARTICLE
                )
            ).all()
            definition_articles = {
                pid: vid for pid, vid, heading in articles if heading and plain_text(heading) == _DEFINITION_HEADING
            }
            if definition_articles:
                clauses = session.execute(
                    sa.select(
                        m.LegalProvision.id, m.LegalProvision.parent_provision_id, m.LegalProvision.exact_text
                    ).where(m.LegalProvision.parent_provision_id.in_(list(definition_articles)))
                ).all()
                for clause_id, parent_id, text in clauses:
                    match = _TERM.match(text.strip())
                    if not match or len(match.group(1).split()) > 12:
                        continue
                    label = match.group(1).strip(" ,;:")
                    version_id = definition_articles[parent_id or ""]
                    found[(normalize(label), clause_id)] = TermHit(
                        label, clause_id, version_id, version_work.get(version_id, "")
                    )
        self.terms = sorted(
            ((key, hit) for (key, _), hit in found.items() if len(key.split()) >= 2), key=lambda item: -len(item[0])
        )

    # -- resolution ---------------------------------------------------------------------------------------------
    def resolve(self, analysis: QueryAnalysis, dates: list[dt.date]) -> EntityResolution:
        """Works, authorities and defined terms named in the query. ``dates`` decide shared titles (first = main)."""
        result = EntityResolution()
        text = normalize(analysis.text)
        taken: list[tuple[int, int]] = []

        def free(span: tuple[int, int]) -> bool:
            return all(span[1] <= a or span[0] >= b for a, b in taken)

        by_number = {_number_key(w.number): w for w in self.works.values() if w.number}
        for match in _FULL_NUMBER.finditer(text):
            work = by_number.get(_number_key(match.group(0)))
            mention = WorkMention(match.group(0), in_corpus=work is not None)
            if work is not None:
                mention.candidates.append(self._candidate(work, MatchMethod.EXACT_NUMBER, "document number"))
            result.mentions.append(mention)
            taken.append(self._extend_left(text, match.span()))
        for match in _SHORT_NUMBER.finditer(text):
            if not free(match.span()):
                continue
            kind = _TYPE_WORDS[match.group(1)]
            number, year = match.group(2), match.group(3)
            hits = [
                w
                for w in self.works.values()
                if w.number
                and w.number.split("/")[0] == number
                and (year is None or f"/{year}/" in w.number)
                and (w.document_type == kind or (kind == "luat" and w.document_type == "bo_luat"))
            ]
            mention = WorkMention(match.group(0), in_corpus=bool(hits), ambiguous=len(hits) > 1)
            mention.candidates = [self._candidate(w, MatchMethod.SHORT_NUMBER, "type and number") for w in hits]
            result.mentions.append(mention)
            taken.append(match.span())

        for alias, family in self.aliases:
            for match in re.finditer(rf"\b{re.escape(alias)}\b", text):
                if not free(match.span()) or _NOT_A_TITLE.search(text[: match.start()]):
                    continue
                taken.append(match.span())
                result.mentions.append(self._resolve_title(family, match.group(0), text[match.end() :], dates))

        if analysis.implementing_cue:
            laws = [c.work_id for mention in result.mentions for c in mention.candidates]
            for law in laws:
                for decree in self.implemented_by.get(law, []):
                    if decree not in laws:
                        mention = WorkMention(f"văn bản hướng dẫn {self.works[law].title}")
                        mention.candidates.append(
                            self._candidate(self.works[decree], MatchMethod.IMPLEMENTS, f"implements {law}")
                        )
                        result.mentions.append(mention)

        for name, authority_id in self.authorities:
            if len(name) >= 6 and re.search(rf"\b{re.escape(name)}\b", text) and authority_id not in result.authorities:
                result.authorities.append(authority_id)
        result.terms = self.match_terms(text)
        return result

    @staticmethod
    def _extend_left(text: str, span: tuple[int, int]) -> tuple[int, int]:
        """Cover "Nghị định số" before a full number, so the short-number pattern does not match it again."""
        before = text[: span[0]]
        found = re.search(r"(?:bo luat|luat|nghi dinh|thong tu|nghi quyet|van ban)(?: so)?\s*$", before)
        return (found.start(), span[1]) if found else span

    def _candidate(self, work: WorkEntry, method: MatchMethod, reason: str) -> WorkCandidate:
        label = work.title + (f" ({work.number})" if work.number else "")
        return WorkCandidate(work.id, label, method, CONFIDENCE[method], reason)

    def _resolve_title(self, family: str, raw: str, after: str, dates: list[dt.date]) -> WorkMention:
        members = [self.works[w] for w in self.families[family]]
        mention = WorkMention(raw)
        if len(members) == 1:
            mention.candidates.append(self._candidate(members[0], MatchMethod.TITLE_YEAR, "only work with this title"))
            return mention
        years_match = _YEARS_AFTER.match(after)
        if years_match:
            years = {int(years_match.group(1)), *(int(y) for y in re.findall(r"\d{4}", years_match.group(2) or ""))}
            chosen = [w for w in members if w.year in years] or [
                w for w in members if any(v.valid_from.year in years for v in w.versions)
            ]
            if chosen:
                mention.candidates = [self._candidate(w, MatchMethod.TITLE_YEAR, "title and year") for w in chosen]
                return mention
        main = dates[0] if dates else dt.date.today()
        current = [w for w in members if w.version_on(main)]
        if _OLD_CUE.match(after):
            ended = [
                w for w in members if w not in current and any(v.valid_to and v.valid_to <= main for v in w.versions)
            ]
            ended.sort(key=lambda w: max(v.valid_to or dt.date.max for v in w.versions), reverse=True)
            if ended:
                mention.candidates.append(
                    self._candidate(ended[0], MatchMethod.TITLE_CUE, "title + 'cũ': the previous one")
                )
                return mention
        if _NEW_CUE.match(after) and current:
            mention.candidates = [self._candidate(w, MatchMethod.TITLE_CUE, "title + 'mới/hiện hành'") for w in current]
            return mention
        chosen_ids: list[str] = []
        for day in dates or [main]:
            for work in members:
                if work.version_on(day) and work.id not in chosen_ids:
                    chosen_ids.append(work.id)
        if chosen_ids:
            reason = "in force on " + ", ".join(d.isoformat() for d in (dates or [main]))
            mention.candidates = [self._candidate(self.works[w], MatchMethod.TITLE_DATE, reason) for w in chosen_ids]
            return mention
        mention.ambiguous = True
        mention.candidates = [
            WorkCandidate(
                w.id,
                w.title + (f" ({w.number})" if w.number else ""),
                MatchMethod.TITLE_DATE,
                0.4,
                "shared title; none in force on the date",
            )
            for w in members
        ]
        return mention

    def match_terms(self, normalized_query: str) -> list[TermHit]:
        hits: list[TermHit] = []
        taken: list[tuple[int, int]] = []
        for key, hit in self.terms:
            for match in re.finditer(rf"\b{re.escape(key)}\b", normalized_query):
                span = match.span()
                inside_longer = any(a <= span[0] and span[1] <= b and (a, b) != span for a, b in taken)
                if not inside_longer:
                    taken.append(span)
                    hits.append(hit)
                break
        return hits

    def works_of_types(self, types: list[str]) -> list[str]:
        return [w.id for w in self.works.values() if w.document_type in types]

    def works_of_authorities(self, authority_ids: list[str]) -> list[str]:
        return [w.id for w in self.works.values() if w.authority_id in authority_ids]


_SUBJECT_BEFORE = ("la gi", "duoc hieu", "hieu nhu the nao", "nghia la", "la nhu the nao")
_SUBJECT_AFTER = ("the nao la", "dinh nghia", "khai niem", "giai thich")


def is_definition_subject(normalized_query: str, term: str) -> bool:
    """True when ``term`` is what a definition question asks about, not just a word somewhere in it.

    "Người lao động là gì?" asks for the term; "điều kiện hưởng lương hưu theo Luật Bảo hiểm xã hội là gì?" does
    not ask what "bảo hiểm xã hội" means. The term must end right before a cue like "là gì" / "được hiểu", or start
    right after one like "thế nào là" / "định nghĩa" (one word in between is allowed).
    """
    key = normalize(term)
    words = normalized_query.split()
    term_words = key.split()
    for start in range(len(words) - len(term_words) + 1):
        if words[start : start + len(term_words)] != term_words:
            continue
        after = " ".join(words[start + len(term_words) : start + len(term_words) + 5])
        before = " ".join(words[max(0, start - 4) : start])
        for cue in _SUBJECT_BEFORE:
            if after.startswith(cue) or " ".join(after.split()[1:]).startswith(cue):
                return True
        for cue in _SUBJECT_AFTER:
            tail = before.split()
            if " ".join(tail).endswith(cue) or " ".join(tail[:-1]).endswith(cue):
                return True
    return False


_cache: dict[str, EntityIndex] = {}


def entity_index(session: Session, cache_key: str | None) -> EntityIndex:
    """One index per corpus state. ``cache_key`` (the index version id) changes whenever the corpus does."""
    if cache_key is None:
        return EntityIndex(session)
    if cache_key not in _cache:
        _cache[cache_key] = EntityIndex(session)
    return _cache[cache_key]


def clear_entity_cache() -> None:
    _cache.clear()
