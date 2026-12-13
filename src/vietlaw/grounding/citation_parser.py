"""Parse Vietnamese legal citations into structured references. Parsing only: nothing here looks at the database.

Patterns come from a survey of the stored corpus (5,035 provisions of six laws and decrees, 2026-11-28), most
frequent first:

| Surface form                                          | Count | Meaning                                        |
| ----------------------------------------------------- | ----: | ---------------------------------------------- |
| "Điều 23 của Bộ luật này"                             | 1,171 | an article of the citing document              |
| "khoản 2 Điều này"                                    |   664 | a clause of the citing article                 |
| "khoản 2 Điều 169 của Bộ luật Lao động"               |   394 | an instrument named by title only               |
| "điểm b và điểm c khoản 1 Điều này"                   |   191 | lists of points                                |
| "điểm a khoản này"                                    |    96 | a point of the citing clause                   |
| "Điều 44 và Điều 45 của Bộ luật này"                  |    95 | several articles sharing one qualifier         |
| "các khoản 1, 2, 3, 5, 6, 7, 9 và 10 Điều 36"         |    66 | lists of clauses                               |
| "các điều 37, 38 và 39 của Bộ luật này"               |    37 | lists of articles                              |
| "Điều 32 của Bộ luật Tố tụng dân sự số 92/2015/QH13"  |    16 | title and number                               |
| "Mục 1 Chương XI của Bộ luật này"                     |     8 | divisions                                      |
| "Điều 10 Nghị định số 105/2020/NĐ-CP ngày 08 tháng 9 năm 2020" | 6 | number and issue date                  |

Each cited target becomes one ``ParsedCitation`` that keeps the whole surface string (``raw``) and its offsets.
A list such as "điểm a, b và c khoản 1 Điều 23" yields three citations with the same ``raw``.

Inside quotation marks (the new wording an amending law inserts) "Luật này" means the *amended* law, not the
citing one; ``in_quote`` records that so the resolver does not guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from vietlaw.db.enums import CitationContextKind
from vietlaw.ingest.text import strip_accents

PARSER_VERSION = "citation-parser-v1"

_TYPE_WORDS = r"Bộ luật|Luật|Nghị định|Nghị quyết|Thông tư liên tịch|Thông tư|Pháp lệnh|Quyết định|Hiến pháp|Lệnh"
_NUM = r"\d{1,4}/\d{4}/[A-ZĐ][A-ZĐa-zđ0-9]*(?:-[A-ZĐa-zđ0-9]+)*"
_ART = r"\d{1,3}[a-zđ]?"
_SEP = r"\s*(?:,\s*|\s+và\s+|\s+hoặc\s+)"


# Points: "điểm a", "điểm a, b, c và h", "điểm b và điểm c"
def _points(group: str) -> str:
    return rf"điểm\s+(?P<{group}>[a-zđ](?:{_SEP}(?:điểm\s+)?[a-zđ](?![\wà-ỹ]))*)\s+"


# Clauses: "khoản 2", "các khoản 1, 2 và 3", "khoản 1 và khoản 2"
_CLAUSE_NO = r"\d{1,3}[a-zđ]?(?![\w/])"
_CLAUSES = rf"(?:các\s+)?khoản\s+(?P<clauses>{_CLAUSE_NO}(?:{_SEP}(?:khoản\s+)?{_CLAUSE_NO})*)"
# Articles: "Điều 15", "các điều 37, 38 và 39", "Điều 44 và Điều 45"
_ARTICLE_LIST = rf"(?:các\s+)?[Đđ]iều\s+(?P<articles>{_ART}(?:{_SEP}(?:[Đđ]iều\s+)?{_ART}(?![\d/]))*)"
_ARTICLES = rf"(?:{_ARTICLE_LIST}|(?P<article_this>[Đđ]iều\s+này))"

_REF = re.compile(
    rf"(?:{_points('points')})?(?:(?:{_CLAUSES})\s+)?{_ARTICLES}"
    rf"|(?:{_points('points_this')})?(?P<clause_this>khoản\s+này)",
    re.IGNORECASE,
)
_DIVISION = re.compile(
    r"(?:(?P<section>Mục)\s+(?P<section_no>\d{1,2})\s+)?(?P<chapter>Chương)\s+(?P<chapter_no>[IVXLC]+)\b"
)
# Qualifier right after a reference: "của Bộ luật này", "Nghị định số 105/2020/NĐ-CP ngày ...",
# "của Luật Việc làm số 38/2013/QH13"
_QUALIFIER = re.compile(
    rf"^\s*(?:,\s*)?(?:của|tại|theo)?\s*(?P<type>{_TYPE_WORDS})\s+"
    rf"(?:(?P<this>này)\b"
    rf"|(?:số\s+)?(?P<number>{_NUM})"
    rf"|(?P<name>[A-ZĐ][^\s,.;:()“”\"]*(?:\s+(?!số\b|ngày\b|năm\b|và\b|hoặc\b|thì\b|được\b|như\b|này\b|đã\b|mà\b|là\b|để\b|khi\b|theo\b|quy\b|về\b|trong\b|tại\b|của\b|có\b)[^\s,.;:()“”\"]+){{0,6}})"
    rf"(?:\s+số\s+(?P<name_number>{_NUM}))?(?:\s+năm\s+(?P<year>\d{{4}}))?)"
    rf"(?:\s+ngày\s+(?P<date>\d{{1,2}}(?:/\d{{1,2}}/\d{{4}}|\s+tháng\s+\d{{1,2}}\s+năm\s+\d{{4}})))?",
)
_CHAIN = re.compile(r"^\s*(?:,\s*|\s+và\s+|\s+hoặc\s+|,\s*và\s+)(?=(?:các\s+)?(?:điểm|khoản|[Đđ]iều)\b)", re.IGNORECASE)
_STANDALONE_NUMBER = re.compile(rf"(?P<type>{_TYPE_WORDS})\s+(?:[^\d\n]{{0,80}}?\s)?số\s+(?P<number>{_NUM})")
_QUOTES = re.compile(r"“[^”]*”|\"[^\"]*\"", re.S)


class InstrumentKind(StrEnum):
    SELF = "self"  # "của Luật này" / "Điều này"
    NUMBER = "number"  # "Nghị định số 105/2020/NĐ-CP"
    TITLE = "title"  # "Bộ luật Lao động" (no number)
    IMPLICIT = "implicit"  # bare "Điều 15": by drafting convention, the citing document


@dataclass(frozen=True, slots=True)
class InstrumentRef:
    kind: InstrumentKind
    document_type: str | None = None  # surface type word: "Bộ luật", "Nghị định"
    number: str | None = None  # "105/2020/NĐ-CP"
    name: str | None = None  # "Tố tụng dân sự"
    year: str | None = None
    date_text: str | None = None  # "08 tháng 9 năm 2020"

    @property
    def title(self) -> str | None:
        return f"{self.document_type} {self.name}" if self.document_type and self.name else None

    @property
    def key(self) -> str:
        if self.kind is InstrumentKind.NUMBER and self.number:
            return f"num:{self.number.upper()}"
        if self.kind is InstrumentKind.TITLE and self.title:
            return f"title:{normalize_title(self.title)}" + (f"@{self.year}" if self.year else "")
        return self.kind.value


@dataclass(frozen=True, slots=True)
class Target:
    article: str | None = None  # None with this_article=True means "Điều này"
    clause: str | None = None
    point: str | None = None
    chapter: str | None = None
    section: str | None = None
    this_article: bool = False  # "khoản 2 Điều này"
    this_clause: bool = False  # "điểm a khoản này"

    def path(self, citing_path: str | None = None) -> str | None:
        """Canonical provision path ("dieu-15/khoan-2/diem-a"). Relative targets need the citing path."""
        if self.chapter:
            chapter = f"chuong-{self.chapter.lower()}"
            return f"{chapter}/muc-{self.section}" if self.section else chapter
        article, clause = self.article, self.clause
        if self.this_article or self.this_clause:
            if citing_path is None:
                return None
            segments = dict(_split_path(citing_path))
            article = segments.get("dieu")
            if self.this_clause:
                clause = segments.get("khoan")
            if article is None or (self.this_clause and clause is None):
                return None
        if article is None:
            return None
        path = f"dieu-{article.lower()}"
        if clause:
            path += f"/khoan-{clause.lower()}"
        if self.point:
            path += f"/diem-{self.point.lower()}"
        return path

    @property
    def label(self) -> str:
        parts = []
        if self.point:
            parts.append(f"điểm {self.point}")
        if self.this_clause:
            parts.append("khoản này")
        elif self.clause:
            parts.append(f"khoản {self.clause}")
        if self.this_article:
            parts.append("Điều này")
        elif self.article:
            parts.append(f"Điều {self.article}")
        if self.chapter:
            parts = ([f"Mục {self.section}"] if self.section else []) + [f"Chương {self.chapter}"]
        return " ".join(parts)


@dataclass(frozen=True, slots=True)
class ParsedCitation:
    raw: str  # the whole surface string, never discarded
    start: int
    end: int
    target: Target | None  # None: the instrument itself is cited ("Luật Việc làm số 38/2013/QH13")
    instrument: InstrumentRef
    in_quote: bool = False
    issues: tuple[str, ...] = field(default=())

    @property
    def context_kind(self) -> CitationContextKind:
        if self.instrument.kind is InstrumentKind.NUMBER:
            return CitationContextKind.EXPLICIT_NUMBER
        if self.instrument.kind is InstrumentKind.TITLE:
            return CitationContextKind.LAW_NAME
        if (
            self.instrument.kind is InstrumentKind.SELF
            and self.target
            and (self.target.this_article or self.target.this_clause)
        ):
            return CitationContextKind.RELATIVE
        if self.instrument.kind is InstrumentKind.SELF:
            return CitationContextKind.ANAPHORA
        return CitationContextKind.RELATIVE  # implicit same document

    def target_key(self, citing_path: str | None = None) -> str:
        path = self.target.path(citing_path) if self.target else ""
        return f"{self.instrument.key}|{path or (self.target.label if self.target else '')}"

    def normalized(self) -> dict[str, object]:
        t, i = self.target, self.instrument
        return {
            "instrument": {"kind": i.kind.value, "document_type": i.document_type, "number": i.number,
                           "name": i.name, "year": i.year, "date_text": i.date_text},
            "target": None if t is None else {"article": t.article, "clause": t.clause, "point": t.point,
                                              "chapter": t.chapter, "section": t.section,
                                              "this_article": t.this_article, "this_clause": t.this_clause},
            "label": (t.label + " " if t else "") + (i.title or i.number or i.kind.value),
            "in_quote": self.in_quote,
            "issues": list(self.issues),
        }  # fmt: skip


def normalize_title(title: str) -> str:
    """Accent-free, lower-case, single-spaced: "Bộ luật  Lao động" -> "bo luat lao dong"."""
    return " ".join(strip_accents(title).lower().split())


def _split_path(path: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for segment in path.split("/"):
        kind, _, number = segment.rpartition("-")
        out.append((kind, number.split("~")[0]))
    return out


def _items(text: str | None) -> list[str]:
    if not text:
        return []
    cleaned = re.sub(r"(?i)\b(?:điểm|khoản|điều)\b", " ", text)
    return [item for item in re.split(r"\s*,\s*|\s+và\s+|\s+hoặc\s+", cleaned.strip()) if item.strip()]


def _qualifier(text: str) -> tuple[InstrumentRef | None, int]:
    match = _QUALIFIER.match(text)
    if not match:
        return None, 0
    doc_type = match.group("type")
    if match.group("this"):
        return InstrumentRef(InstrumentKind.SELF, doc_type), match.end()
    if match.group("number"):
        return InstrumentRef(InstrumentKind.NUMBER, doc_type, number=match.group("number"),
                             date_text=match.group("date")), match.end()  # fmt: skip
    name = match.group("name")
    if match.group("name_number"):
        return InstrumentRef(InstrumentKind.NUMBER, doc_type, number=match.group("name_number"), name=name,
                             year=match.group("year"), date_text=match.group("date")), match.end()  # fmt: skip
    return InstrumentRef(InstrumentKind.TITLE, doc_type, name=name, year=match.group("year")), match.end()


def _targets(match: re.Match[str]) -> list[Target]:
    points = _items(match.group("points") or match.group("points_this"))
    if match.group("clause_this"):
        return [Target(point=p, this_clause=True) for p in points] or [Target(this_clause=True)]
    clauses = _items(match.group("clauses"))
    this_article = bool(match.group("article_this"))
    articles = [None] if this_article else _items(match.group("articles"))
    # Modifiers bind to the first item of the list that follows them, as Vietnamese drafting writes it:
    # "điểm a, b khoản 1 và khoản 2 Điều 2" = points a, b of clause 1, and clause 2 as a whole;
    # "các khoản 2, 4 Điều 34, Điều 37" = clauses 2 and 4 of Article 34, and Article 37 as a whole.
    out: list[Target] = []
    for a_index, article in enumerate(articles):
        article_clauses = (clauses or [None]) if a_index == 0 else [None]
        for c_index, clause in enumerate(article_clauses):
            clause_points = (points or [None]) if (a_index == 0 and c_index == 0) else [None]
            for point in clause_points:
                out.append(Target(article=article, clause=clause, point=point, this_article=this_article))
    return out


def parse_citations(text: str) -> list[ParsedCitation]:
    """Every citation in ``text``, in order. Offsets refer to ``text``."""
    quotes = [(q.start(), q.end()) for q in _QUOTES.finditer(text)]

    def in_quote(position: int) -> bool:
        return any(start < position < end for start, end in quotes)

    results: list[ParsedCitation] = []
    consumed: list[tuple[int, int]] = []
    position = 0
    while True:
        match = _REF.search(text, position)
        if match is None:
            break
        # A chain of references shares the qualifier at its end:
        # "điểm a khoản 1 Điều 36, các điều 42, 44 và khoản 1 Điều 125 của Bộ luật này".
        chain = [match]
        cursor = match.end()
        while (link := _CHAIN.match(text[cursor:])) and (nxt := _REF.match(text, cursor + link.end())):
            chain.append(nxt)
            cursor = nxt.end()
        instrument, length = _qualifier(text[cursor:])
        end = cursor + length
        start = chain[0].start()
        raw = text[start:end]
        for item in chain:
            for target in _targets(item):
                kind = instrument
                if kind is None:
                    relative = target.this_article or target.this_clause
                    kind = InstrumentRef(InstrumentKind.SELF if relative else InstrumentKind.IMPLICIT)
                issues: tuple[str, ...] = ()
                if in_quote(start) and kind.kind in {InstrumentKind.SELF, InstrumentKind.IMPLICIT}:
                    issues = ("inside quoted amending text: 'this law' may mean the amended law",)
                results.append(ParsedCitation(raw, start, end, target, kind, in_quote(start), issues))
        consumed.append((start, end))
        position = end if end > start else start + 1
    for match in _DIVISION.finditer(text):
        if any(s <= match.start() < e for s, e in consumed):
            continue
        instrument, length = _qualifier(text[match.end() :])
        end = match.end() + length
        target = Target(chapter=match.group("chapter_no"), section=match.group("section_no"))
        kind = instrument or InstrumentRef(InstrumentKind.IMPLICIT)
        results.append(
            ParsedCitation(text[match.start() : end], match.start(), end, target, kind, in_quote(match.start()))
        )
        consumed.append((match.start(), end))
    for match in _STANDALONE_NUMBER.finditer(text):
        number_start = match.start("number")
        if any(s <= number_start < e for s, e in consumed):
            continue
        instrument = InstrumentRef(InstrumentKind.NUMBER, match.group("type"), number=match.group("number"))
        results.append(ParsedCitation(match.group(0), match.start(), match.end(), None, instrument,
                                      in_quote(match.start())))  # fmt: skip
    results.sort(key=lambda c: (c.start, c.target.path() or "" if c.target else ""))
    return results


_TYPE_START = re.compile(rf"(?<![\w])(?:{_TYPE_WORDS})\s")


def named_instruments(text: str) -> list[InstrumentRef]:
    """Every instrument named in ``text`` by number or title, citation or not ("một số điều của Bộ luật Lao động").

    Used for context: a bare "khoản 5 Điều 107" under such a sentence belongs to the law it names.
    """
    found: list[InstrumentRef] = []
    for match in _TYPE_START.finditer(text):
        instrument, _ = _qualifier(text[match.start() :])
        if instrument is not None and instrument.kind in {InstrumentKind.NUMBER, InstrumentKind.TITLE}:
            found.append(instrument)
    return found
