"""Turn raw source bytes (PDF, DOCX, HTML, TXT) into normalized plain text with line structure preserved."""

from __future__ import annotations

import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from html.parser import HTMLParser
from typing import override

from vietlaw.ingest.text import normalize_text


class MediaType(StrEnum):
    PDF = "application/pdf"
    DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    HTML = "text/html"
    TEXT = "text/plain"


_EXTENSIONS = {".pdf": MediaType.PDF, ".docx": MediaType.DOCX, ".html": MediaType.HTML, ".htm": MediaType.HTML,
               ".txt": MediaType.TEXT}  # fmt: skip


class UnsupportedFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ExtractedText:
    text: str
    media_type: MediaType
    page_count: int | None = None
    repairs: dict[str, int] = field(default_factory=dict[str, int])


def media_type_for(filename: str, declared: str | None = None) -> MediaType:
    if declared:
        base = declared.split(";")[0].strip().lower()
        for member in MediaType:
            if member.value == base:
                return member
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix in _EXTENSIONS:
        return _EXTENSIONS[suffix]
    raise UnsupportedFormatError(f"unsupported file type: {filename!r} ({declared or 'no media type'})")


def extract_text(data: bytes, media_type: MediaType) -> ExtractedText:
    """Extract text. Source content is untrusted data: it is only parsed, never executed or followed."""
    match media_type:
        case MediaType.PDF:
            return _extract_pdf(data)
        case MediaType.DOCX:
            return _extract_docx(data)
        case MediaType.HTML:
            return ExtractedText(normalize_text(_HtmlTextExtractor.run(data.decode("utf-8", "replace"))), media_type)
        case MediaType.TEXT:
            return ExtractedText(normalize_text(data.decode("utf-8-sig", "replace")), media_type)


# --- PDF ---------------------------------------------------------------------------------------------

# Running headers of the official gazette, e.g. "CÔNG BÁO/Số 993 + 994/Ngày 26-12-2019 95" or "4 CÔNG BÁO/...".
_GAZETTE_HEADER = re.compile(r"^(\d+\s+)?CÔNG BÁO/Số [\d +]+/Ngày \S+(\s+\d+)?$")
_PAGE_NUMBER = re.compile(r"^-?\s*\d{1,4}\s*-?$")


def _extract_pdf(data: bytes) -> ExtractedText:
    from pypdf import PdfReader  # deferred: heavy import only needed for PDFs

    reader = PdfReader(io.BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    lines: list[str] = []
    removed_headers = 0
    for page in pages:
        for line in normalize_text(page).split("\n"):
            if _GAZETTE_HEADER.match(line) or _PAGE_NUMBER.match(line):
                removed_headers += 1
                continue
            lines.append(line)
    text, hyphens = repair_hyphen_glyphs("\n".join(lines))
    text, numbers = repair_split_document_numbers(text)
    text, merged = repair_split_syllables(text)
    return ExtractedText(
        normalize_text(text),
        MediaType.PDF,
        page_count=len(pages),
        repairs={
            "page_headers_removed": removed_headers,
            "hyphen_glyphs_replaced": hyphens,
            "document_numbers_joined": numbers,
            "split_syllables_merged": merged,
        },
    )


# Some gazette PDFs map "-" to a Vietnamese letter glyph: "Bộ Lao động ộ Thương binh", "05ộ8ộ2012". A standalone
# "ộ"/"Ị" token is never a Vietnamese word, so it is treated as a hyphen only when the text has no real hyphens.
_HYPHEN_GLYPH_TOKEN = re.compile(r"(?<=\s)[ộỊ](?=\s)")
_HYPHEN_GLYPH_IN_NUMBER = re.compile(r"(?<=\d)ộ(?=\d)")


def repair_hyphen_glyphs(text: str) -> tuple[str, int]:
    if "-" in text or len(_HYPHEN_GLYPH_TOKEN.findall(text)) < 3:
        return text, 0
    text, standalone = _HYPHEN_GLYPH_TOKEN.subn("-", text)
    text, in_numbers = _HYPHEN_GLYPH_IN_NUMBER.subn("-", text)
    return text, standalone + in_numbers


# "122/2020/N Đ-CP" -> "122/2020/NĐ-CP": a space inside a document number's issuer code.
_SPLIT_NUMBER = re.compile(r"(\b\d{1,4}/\d{4}/[A-ZĐ]{1,6}) ([A-ZĐ]{1,6}(?:-[A-ZĐ0-9]+)+)\b")


def repair_split_document_numbers(text: str) -> tuple[str, int]:
    return _SPLIT_NUMBER.subn(r"\1\2", text)


# --- Split-syllable repair ---------------------------------------------------------------------------
# PDF text layers often insert a space inside a syllable before an accented vowel: "ng ười", "h ợp".

_TONE_MARKS = {"̀", "́", "̃", "̉", "̣"}
_VOWEL_MARKS = {"̆", "̂", "̛"}  # breve, circumflex, horn
_ONSET_ONLY = re.compile(r"^(ngh|ng|nh|ch|gh|gi|kh|ph|qu|th|tr|[bcdđghklmnpqrstvx])$", re.IGNORECASE)
_SYLLABLE_SHAPE = re.compile(
    r"^(ngh|ng|nh|ch|gh|gi|kh|ph|qu|th|tr|[bcdghklmnpqrstvx])?[aeiouy]{1,3}(ch|nh|ng|[cmnpt])?$"
)
# Left token: optional leading punctuation, then a word with nothing after it. Right token: a word, then
# optional trailing punctuation. So "(ng ười," repairs to "(người," but "người, h" never merges across a comma.
_LEFT = re.compile(r"^(\W*)(\w+)$")
_RIGHT = re.compile(r"^(\w+)(\W*)$")


def _marks(char: str) -> set[str]:
    return set(unicodedata.normalize("NFD", char)[1:])


def _starts_with_marked_vowel(token: str) -> bool:
    base = unicodedata.normalize("NFD", token[0])[0].lower()
    return base in "aeiouy" and bool(_marks(token[0]) & (_TONE_MARKS | _VOWEL_MARKS))


def _is_syllable_shape(token: str) -> bool:
    decomposed = unicodedata.normalize("NFD", token.lower())
    if sum(ch in _TONE_MARKS for ch in decomposed) > 1:
        return False
    bare = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn").replace("đ", "d")
    return bool(_SYLLABLE_SHAPE.match(bare))


def repair_split_syllables(text: str) -> tuple[str, int]:
    """Merge 'X Y' into 'XY' when it is clearly one broken syllable.

    Conservative by design: Y must start with an accented vowel, XY must look like a single syllable, and
    either X is a bare consonant onset (never a word alone) or XY occurs intact elsewhere in the document.
    """
    whole = Counter(re.findall(r"\w+", text))
    merged = 0

    def should_merge(left: str, right: str) -> bool:
        joined = left + right
        return (
            not left.isdigit()
            and _starts_with_marked_vowel(right)
            and _is_syllable_shape(joined)
            and (bool(_ONSET_ONLY.match(left)) or whole[joined] > 0)
        )

    lines: list[str] = []
    for line in text.split("\n"):
        out: list[str] = []
        for token in line.split(" "):
            if out:
                left = _LEFT.match(out[-1])
                right = _RIGHT.match(token)
                if left and right and should_merge(left.group(2), right.group(1)):
                    out[-1] = out[-1] + token
                    merged += 1
                    continue
            out.append(token)
        lines.append(" ".join(out))
    return "\n".join(lines), merged


# --- DOCX / HTML -------------------------------------------------------------------------------------


def _extract_docx(data: bytes) -> ExtractedText:
    import docx  # deferred import
    from docx.table import Table

    document = docx.Document(io.BytesIO(data))
    lines: list[str] = []
    # Body order matters: the header block (issuer, "Luật số: ...", date) is usually a table at the top, and
    # metadata extraction reads the number from the first lines.
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                previous = None
                for cell in row.cells:
                    if cell._tc is not previous:  # pyright: ignore[reportPrivateUsage]  # merged cells repeat per column
                        lines.append(cell.text)
                    previous = cell._tc  # pyright: ignore[reportPrivateUsage]
        else:
            lines.append(block.text)
    return ExtractedText(normalize_text("\n".join(lines)), MediaType.DOCX)


class _HtmlTextExtractor(HTMLParser):
    _BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"})
    _SKIP = frozenset({"script", "style", "noscript", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    @classmethod
    def run(cls, html: str) -> str:
        parser = cls()
        parser.feed(html)
        parser.close()
        return "".join(parser.parts)

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    @override
    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)
