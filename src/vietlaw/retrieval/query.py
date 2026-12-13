"""Query analysis: what a legal question says about time, instruments and intent, read by rules.

Deterministic on purpose: every decision can be shown in the retrieval trace and tested. No LLM rewrite.

Dates. A date written in the question decides which law applies ("vào ngày 15/3/2020", "năm 2019", "trước ngày
01/01/2021"). A bare year counts as a date only after a time word or when no law title is right before it:
"Bộ luật Lao động năm 2012" names a law, "nghỉ lễ, tết năm 2020" is a moment. A year means its last day.

Intent. ``change`` when the question compares two moments or two versions; ``original`` when it asks for the
text as first enacted; otherwise ``applicable`` (the law in force on one date).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from enum import StrEnum

from vietlaw.ingest.text import strip_accents


class TemporalIntent(StrEnum):
    APPLICABLE = "applicable"  # the law in force on one date (the default)
    CHANGE = "change"  # compare two dates or two versions
    ORIGINAL = "original"  # the text as first enacted


@dataclass(frozen=True, slots=True)
class DateMention:
    day: dt.date
    text: str
    how: str  # "exact date", "month", "year", "day before"


@dataclass(slots=True)
class QueryAnalysis:
    text: str
    plain: str  # lower case, accent-free, single spaces
    has_diacritics: bool
    dates: list[DateMention] = field(default_factory=list[DateMention])
    intent: TemporalIntent = TemporalIntent.APPLICABLE
    cues: list[str] = field(default_factory=list[str])
    document_numbers: list[str] = field(default_factory=list[str])
    mentions_article: bool = False
    asks_definition: bool = False
    asks_effectivity: bool = False  # in force? replaced? repealed?
    current_cue: bool = False  # "hiện nay", "hiện hành", "mới nhất"
    implementing_cue: bool = False  # "nghị định hướng dẫn", "văn bản hướng dẫn"
    document_types: list[str] = field(default_factory=list[str])  # DocumentType values named generically


def plain_text(text: str) -> str:
    return " ".join(strip_accents(text.lower()).split())


_DMY = r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})"
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUMERIC = re.compile(rf"\b{_DMY}\b")
_LONG = re.compile(r"\bngay (\d{1,2}) thang (\d{1,2}) nam (\d{4})\b")
_MONTH = re.compile(r"\bthang (\d{1,2})(?: nam |/)(\d{4})\b")
_YEAR = re.compile(r"\bnam (\d{4})\b")
_BEFORE = re.compile(rf"\btruoc (?:ngay )?(?:{_DMY})")
_BEFORE_AND_AFTER = re.compile(rf"\btruoc va sau (?:ngay )?(?:{_DMY})")
# Unambiguous time words. Not "tu" (từ = from, but also "tư" in "Luật Đầu tư") nor "dau" (đầu / đâu) nor "o".
_TIME_WORDS = ("vao", "trong", "hoi", "truoc", "sau", "den", "toi", "diem", "giua", "cuoi", "khi")
# A year right after one of these (within a few words) is the year of a law's title, not a moment.
_LAW_WORDS = re.compile(r"\b(?:luat|nghi dinh|thong tu|nghi quyet|phap lenh|blld|bhxh|quyet dinh)\b")
_DOCUMENT_NUMBER = re.compile(r"\b\d{1,4}/\d{4}/[A-ZĐa-zđ][A-ZĐa-zđ0-9]*(?:-[A-ZĐa-zđ0-9]+)*\b")
_ARTICLE = re.compile(r"\bdieu \d+")

_CHANGE_CUES = (
    "so sanh",
    "so voi",
    "thay doi",
    "khac nhau",
    "khac gi",
    "khac biet",
    "truoc va sau",
    "diem moi",
    "cu va moi",
    "moi va cu",
    "giua bo luat",
    "giua luat",
)
_ORIGINAL_CUES = ("ban goc", "ban dau", "nguyen ban", "luc ban hanh", "khi moi ban hanh", "phien ban dau tien")
_CURRENT_CUES = ("hien nay", "hien hanh", "moi nhat", "dang co hieu luc", "hien tai", "bay gio", "hom nay")
_DEFINITION_CUES = (
    " la gi",
    "duoc hieu",
    "the nao la",
    "dinh nghia",
    "khai niem",
    "hieu nhu the nao",
    "nghia la",
)
_EFFECTIVITY_CUES = (
    "hieu luc",
    "het hieu luc",
    "thay the",
    "bai bo",
    "sua doi",
    "chuyen tiep",
    "con ap dung",
    "duoc ap dung",
)
_IMPLEMENTING_CUES = ("nghi dinh huong dan", "van ban huong dan", "huong dan thi hanh", "quy dinh chi tiet")
_GENERIC_TYPES = {
    "nghi dinh": "nghi_dinh",
    "thong tu": "thong_tu",
    "nghi quyet": "nghi_quyet",
    "quyet dinh": "quyet_dinh",
}


def _make(year: int, month: int, day: int) -> dt.date | None:
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _is_law_year(plain: str, start: int) -> bool:
    """True when 'năm YYYY' at ``start`` follows a law title rather than a time word."""
    before = plain[:start].split()
    if not _LAW_WORDS.search(" ".join(before[-6:])):
        return False  # no law named just before: "nghỉ lễ, tết năm 2020" is a moment
    return not (before and before[-1] in _TIME_WORDS)  # "Luật BHXH, vào năm 2020" is still a moment


def extract_dates(text: str) -> list[DateMention]:
    """Dates written in the question, in order of appearance, without duplicates."""
    plain = plain_text(text)
    found: list[tuple[int, DateMention]] = []
    taken: list[tuple[int, int]] = []

    def free(span: tuple[int, int]) -> bool:
        return all(span[1] <= a or span[0] >= b for a, b in taken)

    for match in _BEFORE_AND_AFTER.finditer(plain):
        day = _make(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        if day is not None:
            found.append((match.start(), DateMention(day - dt.timedelta(days=1), match.group(0), "day before")))
            found.append((match.start() + 1, DateMention(day, match.group(0), "exact date")))
            taken.append(match.span())
    for match in _BEFORE.finditer(plain):
        day = _make(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        if day is not None and free(match.span()):
            found.append((match.start(), DateMention(day - dt.timedelta(days=1), match.group(0), "day before")))
            taken.append(match.span())
    for match in _ISO.finditer(text):
        day = _make(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if day is not None:
            found.append((match.start(), DateMention(day, match.group(0), "exact date")))
    for pattern in (_LONG, _NUMERIC):
        for match in pattern.finditer(plain):
            day = _make(int(match.group(3)), int(match.group(2)), int(match.group(1)))
            if day is not None and free(match.span()):
                found.append((match.start(), DateMention(day, match.group(0), "exact date")))
                taken.append(match.span())
    for match in _MONTH.finditer(plain):
        day = _make(int(match.group(2)), int(match.group(1)), 1)
        if day is not None and free(match.span()):
            found.append((match.start(), DateMention(day, match.group(0), "month (its first day)")))
            taken.append(match.span())
    for match in _YEAR.finditer(plain):
        year = int(match.group(1))
        if 1945 <= year <= 2100 and free(match.span()) and not _is_law_year(plain, match.start()):
            found.append((match.start(), DateMention(dt.date(year, 12, 31), match.group(0), "year (its last day)")))
            taken.append(match.span())
    dates: list[DateMention] = []
    for _, mention in sorted(found, key=lambda item: item[0]):
        if all(mention.day != d.day for d in dates):
            dates.append(mention)
    return dates


def analyze_query(text: str) -> QueryAnalysis:
    plain = plain_text(text)
    analysis = QueryAnalysis(text=text, plain=plain, has_diacritics=strip_accents(text) != text)
    analysis.dates = extract_dates(text)
    analysis.document_numbers = list(dict.fromkeys(_DOCUMENT_NUMBER.findall(text)))
    analysis.mentions_article = bool(_ARTICLE.search(plain))
    padded = f" {plain} "
    analysis.current_cue = any(cue in plain for cue in _CURRENT_CUES)
    analysis.asks_definition = any(cue in padded for cue in _DEFINITION_CUES)
    analysis.asks_effectivity = any(cue in plain for cue in _EFFECTIVITY_CUES)
    analysis.implementing_cue = any(cue in plain for cue in _IMPLEMENTING_CUES)
    analysis.document_types = [kind for word, kind in _GENERIC_TYPES.items() if re.search(rf"\b{word}\b", plain)]
    change = [cue for cue in _CHANGE_CUES if cue in plain]
    original = [cue for cue in _ORIGINAL_CUES if cue in plain]
    analysis.cues = [f"change:{c}" for c in change] + [f"original:{c}" for c in original]
    if analysis.current_cue:
        analysis.cues.append("current")
    if analysis.asks_definition:
        analysis.cues.append("definition")
    if analysis.asks_effectivity:
        analysis.cues.append("effectivity")
    if analysis.implementing_cue:
        analysis.cues.append("implementing")
    if original:
        analysis.intent = TemporalIntent.ORIGINAL
    elif len(analysis.dates) >= 2 or change:
        analysis.intent = TemporalIntent.CHANGE
    return analysis
