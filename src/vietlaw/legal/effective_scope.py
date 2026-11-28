"""Which provisions a split effectivity clause covers (FR-5).

Laws often put part of their text in force on another date:

    "1. Luật này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2027, trừ quy định tại khoản 2 Điều này.
     2. Khoản 1 Điều 1 và khoản 1 Điều 3 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027."

    "Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2016, trừ quy định tại điểm b khoản 1 và khoản 2
     Điều 2 của Luật này thì có hiệu lực thi hành kể từ ngày 01 tháng 01 năm 2018."

``scope_paths`` returns the provision paths a date applies to ("dieu-1/khoan-1", "dieu-2/khoan-1/diem-b").
It is deliberately strict: only references to this document's own articles are read, and anything it cannot
place under an article is dropped, so a wrong guess never moves a provision's date. Pure function, no database.
"""

from __future__ import annotations

import datetime as dt
import re

_EFFECTIVE = re.compile(r"có hiệu lực(?: thi hành)?(?: kể)? từ ngày\s+(\d{1,2}) tháng (\d{1,2}) năm (\d{4})")
_OTHER_DOCUMENT = re.compile(r"\d{1,4}/\d{4}/[A-ZĐ]")
# A new sentence or a new numbered clause: the scope never reaches back past one.
_BOUNDARY = re.compile(r"[.;]\s+(?=\d+[a-zđ]?\.\s|[A-ZĐÀ-Ỹ])")
_LEADING_CLAUSE = re.compile(r"^\s*\d+[a-zđ]?\.\s+")
_EXCEPT = re.compile(r"trừ (?:các )?(?:quy định|trường hợp quy định) tại", re.IGNORECASE)
_TOKEN = re.compile(
    r"(?P<kind>điểm|khoản|điều)\s+(?P<number>này|\d+[a-zđ]?|[a-zđ])(?![\w/])",
    re.IGNORECASE,
)


def _date_of(match: re.Match[str]) -> dt.date | None:
    day, month, year = (int(match.group(i)) for i in (1, 2, 3))
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _window(text: str, match: re.Match[str]) -> str:
    """The words before the effectivity phrase that name what takes effect."""
    start = 0
    for boundary in _BOUNDARY.finditer(text, 0, match.start()):
        start = boundary.end()
    for previous in _EFFECTIVE.finditer(text, start, match.start()):
        start = max(start, previous.end())
    window = _LEADING_CLAUSE.sub("", text[start : match.start()])
    exceptions = list(_EXCEPT.finditer(window))
    return window[exceptions[-1].end() :] if exceptions else window


def _paths(window: str, own_article: str) -> list[str]:
    """'điểm b khoản 1 và khoản 2 Điều 2' -> ['dieu-2/khoan-1/diem-b', 'dieu-2/khoan-2']."""
    pending: list[dict[str, str]] = []
    paths: list[str] = []
    for token in _TOKEN.finditer(window):
        kind = token.group("kind").lower()
        number = token.group("number").lower()
        if kind == "điểm":
            pending.append({"point": number})
        elif kind == "khoản":
            if pending and "point" in pending[-1] and "clause" not in pending[-1]:
                pending[-1]["clause"] = number
            else:
                pending.append({"clause": number})
        else:
            article = own_article if number == "này" else number
            if not pending:
                paths.append(f"dieu-{article}")
            for ref in pending:
                if "point" in ref and "clause" not in ref:
                    continue  # "điểm a Điều 5" without a clause cannot be placed
                path = f"dieu-{article}/khoan-{ref['clause']}"
                paths.append(f"{path}/diem-{ref['point']}" if "point" in ref else path)
            pending = []
    # References never closed by an article ("khoản 2 của Luật này") are ambiguous and dropped.
    return list(dict.fromkeys(paths))


def scope_paths(article_text: str, article_number: str, day: dt.date) -> list[str]:
    """Paths of this document's provisions that take effect on ``day``, read from its effectivity article.

    Returns [] when the clause names no provision of this document, mentions another document, or cannot be
    read; the caller then keeps the version's own date for every provision.
    """
    text = " ".join(article_text.split())
    for match in _EFFECTIVE.finditer(text):
        if _date_of(match) != day:
            continue
        window = _window(text, match)
        if _OTHER_DOCUMENT.search(window):
            return []
        paths = _paths(window, article_number.lower())
        if paths:
            return paths
    return []
