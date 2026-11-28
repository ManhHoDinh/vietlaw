"""Deterministic parser for the structure of Vietnamese legal documents.

Recognizes Phần / Chương / Mục / Điều / Khoản (``1.``) / Điểm (``a)``) and Phụ lục. Text inside quotation marks
(e.g. the new wording in an amending law: ``"Điều 10. ..."``) is kept as body text, never parsed as structure.

Provision paths are rooted at the article ("dieu-113/khoan-1/diem-a"), not the chapter, because article numbers
are unique within a document and stay stable when chapters are reorganized. That makes paths align across
versions of the same work.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vietlaw.db.enums import ProvisionType
from vietlaw.ingest.text import normalize_text, slugify

# Vietnamese legal point letters skip f, j, w, z and include đ.
POINT_LETTERS = [
    "a",
    "b",
    "c",
    "d",
    "đ",
    "e",
    "g",
    "h",
    "i",
    "k",
    "l",
    "m",
    "n",
    "o",
    "p",
    "q",
    "r",
    "s",
    "t",
    "u",
    "v",
    "x",
    "y",
]

_PART = re.compile(r"^Phần\s+(thứ\s+[\wÀ-ỹ]+|[IVXLC]+)\b\.?\s*(.*)$", re.IGNORECASE)
_CHAPTER = re.compile(r"^(?:Chương|CHƯƠNG)\s+([IVXLC]+|\d+)\b\.?\s*(.*)$")
_SECTION = re.compile(r"^(?:Mục|MỤC)\s+(\d+)\b\.?\s*(.*)$")
_ARTICLE = re.compile(r"^(?:Điều|ĐIỀU)\s+(\d+[a-zđ]?)\s*[.:]\s*(.*)$")
_CLAUSE = re.compile(r"^(\d+)([a-zđ]?)\.\s+(\S.*)$")
_POINT = re.compile(r"^([a-zđ])\)\s+(\S.*)$")
_APPENDIX = re.compile(r"^PHỤ LỤC\b")
# Closing formula after the last article, e.g. "Bộ luật này được Quốc hội ... thông qua ngày ...".
_CLOSING = re.compile(
    r"^((Bộ luật|Luật|Pháp lệnh|Nghị quyết) này (đã )?được (Quốc hội|Ủy ban [Tt]hường vụ Quốc hội)"
    r"|Nơi nhận\s*:|TM\. |KT\. |CHỦ TỊCH QUỐC HỘI$)"
)
_DIVISION_SLUGS = {ProvisionType.PART: "phan", ProvisionType.CHAPTER: "chuong", ProvisionType.SECTION: "muc"}
_SENTENCE_END = re.compile(r"[.;:!?]\s*$|\.\/\.$")
# An article heading quoted inside an amending instruction ("“Điều 10a. Nghỉ bù") ends its line like a heading.
_QUOTED_ARTICLE = re.compile(r"^“(?:Điều|ĐIỀU)\s+\d+[a-zđ]?\.\s")


@dataclass(slots=True)
class ProvisionNode:
    provision_type: ProvisionType
    number: str | None
    path: str
    heading: str | None = None
    lines: list[str] = field(default_factory=list[str])
    children: list[ProvisionNode] = field(default_factory=list["ProvisionNode"])
    line_start: int = 0

    @property
    def own_text(self) -> str:
        return _join_wrapped(self.lines)

    @property
    def label_line(self) -> str | None:
        """The structural line as printed, e.g. "Điều 113. Nghỉ hằng năm" or "Chương VII\\nTHỜI GIỜ ..."."""
        match self.provision_type:
            case ProvisionType.ARTICLE:
                return f"Điều {self.number}. {self.heading}" if self.heading else f"Điều {self.number}."
            case ProvisionType.PART | ProvisionType.CHAPTER | ProvisionType.SECTION:
                return f"{self.citation_label}\n{self.heading}" if self.heading else self.citation_label
            case _:
                return None  # clause/point markers are already part of their first line

    @property
    def full_text(self) -> str:
        """Exact text of the node and all its descendants, in document order, with markers kept."""
        parts = [self.label_line or "", self.own_text]
        parts.extend(child.full_text for child in self.children)
        return "\n".join(part for part in parts if part)

    @property
    def citation_label(self) -> str:
        return {
            ProvisionType.PART: f"Phần {self.number}",
            ProvisionType.CHAPTER: f"Chương {self.number}",
            ProvisionType.SECTION: f"Mục {self.number}",
            ProvisionType.ARTICLE: f"Điều {self.number}",
            ProvisionType.CLAUSE: f"Khoản {self.number}",
            ProvisionType.POINT: f"Điểm {self.number}",
            ProvisionType.PREAMBLE: "Phần mở đầu",
            ProvisionType.APPENDIX: "Phụ lục",
        }.get(self.provision_type, self.provision_type.value)

    def walk(self) -> list[ProvisionNode]:
        nodes: list[ProvisionNode] = [self]
        for child in self.children:
            nodes.extend(child.walk())
        return nodes


@dataclass(slots=True)
class ParsedDocument:
    header_lines: list[str]
    nodes: list[ProvisionNode]  # top-level: preamble, parts/chapters or articles, appendix
    closing_lines: list[str]
    warnings: list[str]

    @property
    def header_text(self) -> str:
        return "\n".join(self.header_lines)

    @property
    def closing_text(self) -> str:
        return "\n".join(self.closing_lines)

    def all_nodes(self) -> list[ProvisionNode]:
        out: list[ProvisionNode] = []
        for node in self.nodes:
            out.extend(node.walk())
        return out

    def articles(self) -> list[ProvisionNode]:
        return [node for node in self.all_nodes() if node.provision_type is ProvisionType.ARTICLE]

    def find(self, path: str) -> ProvisionNode | None:
        return next((node for node in self.all_nodes() if node.path == path), None)


def _join_wrapped(lines: list[str]) -> str:
    """Undo hard line wraps: join a line to the previous one unless the previous line ends a sentence."""
    out: list[str] = []
    for line in lines:
        if not line:
            continue
        if out and not _SENTENCE_END.search(out[-1]) and not _QUOTED_ARTICLE.match(out[-1]):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return "\n".join(out)


def _quote_delta(line: str) -> int:
    return line.count("“") - line.count("”")


_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def _ordinal_value(number: str) -> int | None:
    """'IV' -> 4, '12' -> 12; None for forms like 'thứ nhất'."""
    if number.isdigit():
        return int(number)
    upper = number.upper()
    if not upper or any(ch not in _ROMAN for ch in upper):
        return None
    total = 0
    for current, following in zip(upper, [*upper[1:], ""], strict=True):
        value = _ROMAN[current]
        total += -value if following and _ROMAN[following] > value else value
    return total


def _next_point_letter(previous: str | None) -> str:
    if previous is None:
        return "a"
    index = POINT_LETTERS.index(previous) if previous in POINT_LETTERS else -1
    return POINT_LETTERS[index + 1] if 0 <= index < len(POINT_LETTERS) - 1 else ""


class _Parser:
    def __init__(self, text: str, ignored_quote_lines: frozenset[int] = frozenset()) -> None:
        self.lines = normalize_text(text).split("\n")
        self.ignored_quote_lines = ignored_quote_lines
        self.quote_open_line: int | None = None
        self.header: list[str] = []
        self.closing: list[str] = []
        self.top: list[ProvisionNode] = []
        self.warnings: list[str] = []
        self.part: ProvisionNode | None = None
        self.chapter: ProvisionNode | None = None
        self.section: ProvisionNode | None = None
        self.article: ProvisionNode | None = None
        self.clause: ProvisionNode | None = None
        self.point: ProvisionNode | None = None
        self.preamble: ProvisionNode | None = None
        self.appendix: ProvisionNode | None = None
        self.quote_depth = 0
        self.in_closing = False
        self.last_article_base: int | None = None
        self.last_part: int | None = None
        self.last_chapter: int | None = None
        self.last_section: int | None = None
        self.used_paths: set[str] = set()
        self.heading_target: ProvisionNode | None = None  # node whose heading may continue on the next line

    def _unique_path(self, path: str, index: int) -> str:
        """Paths are primary-key material: never emit the same one twice, even for malformed input."""
        if path not in self.used_paths:
            self.used_paths.add(path)
            return path
        suffix = 2
        while f"{path}~{suffix}" in self.used_paths:
            suffix += 1
        self.warnings.append(f"line {index + 1}: duplicate structural path {path!r}")
        self.used_paths.add(f"{path}~{suffix}")
        return f"{path}~{suffix}"

    # -- structure helpers --

    def _container(self) -> ProvisionNode | None:
        return self.section or self.chapter or self.part

    def _attach(self, node: ProvisionNode) -> None:
        parent = self._container()
        (parent.children if parent else self.top).append(node)

    def _current(self) -> ProvisionNode | None:
        return self.point or self.clause or self.article or self.appendix

    # -- line handlers --

    def _accepts_division(self, kind: ProvisionType, number: str, rest: str, index: int) -> bool:
        """A division marker moves its numbering forward and is not the start of a sentence.

        "Chương III và Chương IV của Luật này." is body text. A forward gap is accepted with a warning, so one
        chapter line lost by PDF extraction does not make every later chapter disappear.
        """
        if rest[:1].islower():
            return False
        value = _ordinal_value(number)
        if value is None:
            return True  # "Phần thứ nhất" and similar: no reliable ordering to check
        if kind is ProvisionType.CHAPTER:
            last = self.last_chapter
        elif kind is ProvisionType.SECTION:
            last = self.last_section
        else:
            last = self.last_part
        if last is not None and value <= last:
            return False
        if value > (last or 0) + 1:
            self.warnings.append(f"line {index + 1}: {kind.value} numbering jumps to {number}")
        return True

    def _start_division(self, kind: ProvisionType, number: str, heading: str, index: int) -> None:
        value = _ordinal_value(number)
        if kind is ProvisionType.PART:
            self.last_part, self.last_chapter, self.last_section = value, None, None
        elif kind is ProvisionType.CHAPTER:
            self.last_chapter, self.last_section = value, None
        else:
            self.last_section = value
        path = f"{_DIVISION_SLUGS[kind]}-{slugify(number)}"
        if kind is ProvisionType.SECTION:  # "Mục 1" repeats in every chapter, so qualify it
            path = f"{self.chapter.path if self.chapter else 'root'}/{path}"
        path = self._unique_path(path, index)
        node = ProvisionNode(kind, number, path, heading or None, line_start=index)
        if kind is ProvisionType.PART:
            self.top.append(node)
            self.part, self.chapter, self.section = node, None, None
        elif kind is ProvisionType.CHAPTER:
            (self.part.children if self.part else self.top).append(node)
            self.chapter, self.section = node, None
        else:
            (self.chapter.children if self.chapter else self.part.children if self.part else self.top).append(node)
            self.section = node
        self.article = self.clause = self.point = None
        self.heading_target = node

    def _accepts_article(self, number: str, heading: str) -> bool:
        """Article numbers run in order. Anything else at line start is a wrapped cross-reference."""
        base = int(re.sub(r"\D", "", number))
        suffix = number[len(str(base)) :]
        last = self.last_article_base
        if last is None or base == last + 1 or (suffix and base == last):
            return True
        return base > last + 1 and bool(heading)  # a gap, accepted only with a real heading

    def _start_article(self, number: str, heading: str, index: int) -> None:
        base = int(re.sub(r"\D", "", number))
        if self.last_article_base is not None and base > self.last_article_base + 1:
            self.warnings.append(f"line {index + 1}: article numbering jumps to Điều {number}")
        self.last_article_base = base
        path = self._unique_path(f"dieu-{slugify(number)}", index)
        node = ProvisionNode(ProvisionType.ARTICLE, number, path, heading or None, line_start=index)
        self._attach(node)
        self.article, self.clause, self.point = node, None, None
        self.heading_target = node

    def _try_clause(self, line: str, index: int) -> bool:
        match = _CLAUSE.match(line)
        if not match or self.article is None:
            return False
        number = match.group(1) + match.group(2)
        previous = self.clause.number if self.clause else None
        base_previous = int(re.sub(r"\D", "", previous)) if previous else 0
        expected = base_previous + 1
        is_insert = bool(match.group(2)) and int(match.group(1)) == base_previous  # "2a." after "2."
        if int(match.group(1)) != expected and not is_insert:
            return False
        node = ProvisionNode(
            ProvisionType.CLAUSE,
            number,
            self._unique_path(f"{self.article.path}/khoan-{number}", index),
            lines=[line],
            line_start=index,
        )
        self.article.children.append(node)
        self.clause, self.point = node, None
        return True

    def _try_point(self, line: str, index: int) -> bool:
        match = _POINT.match(line)
        parent = self.clause or self.article
        if not match or parent is None:
            return False
        letter = match.group(1)
        previous = self.point.number if self.point else None
        if letter != _next_point_letter(previous):
            return False
        node = ProvisionNode(
            ProvisionType.POINT,
            letter,
            self._unique_path(f"{parent.path}/diem-{letter}", index),
            lines=[line],
            line_start=index,
        )
        parent.children.append(node)
        self.point = node
        return True

    def parse(self) -> ParsedDocument:
        for index, line in enumerate(self.lines):
            self._handle(line, index)
        if not any(node.provision_type is ProvisionType.ARTICLE for node in self._all()):
            self.warnings.append("no articles (Điều) recognized")
        return ParsedDocument(self.header, self.top, self.closing, self.warnings)

    def _all(self) -> list[ProvisionNode]:
        out: list[ProvisionNode] = []
        for node in self.top:
            out.extend(node.walk())
        return out

    def _handle(self, line: str, index: int) -> None:
        if self.in_closing:
            self.closing.append(line)
            return
        if not line:
            if self.heading_target is not None and self.heading_target.provision_type is ProvisionType.ARTICLE:
                self.heading_target = None
            self._append_body("")
            return

        quoted = self.quote_depth > 0
        delta = 0 if index in self.ignored_quote_lines else _quote_delta(line)
        if self.quote_depth == 0 and delta > 0:
            self.quote_open_line = index
        self.quote_depth = max(0, self.quote_depth + delta)
        if quoted:
            self._append_body(line)
            return

        if self.article is not None and _CLOSING.match(line):
            self.in_closing = True
            self.closing.append(line)
            return
        if _APPENDIX.match(line):
            self.appendix = ProvisionNode(
                ProvisionType.APPENDIX, None, self._unique_path("phu-luc", index), line, line_start=index
            )
            self.top.append(self.appendix)
            self.part = self.chapter = self.section = self.article = self.clause = self.point = None
            self.heading_target = None
            return
        if self.appendix is not None:
            self.appendix.lines.append(line)
            return

        for pattern, kind in ((_PART, ProvisionType.PART), (_CHAPTER, ProvisionType.CHAPTER),
                              (_SECTION, ProvisionType.SECTION)):  # fmt: skip
            match = pattern.match(line)
            if match and self._accepts_division(kind, match.group(1), match.group(2).strip(), index):
                self._start_division(kind, match.group(1), match.group(2).strip(), index)
                return
        match = _ARTICLE.match(line)
        if match and self._accepts_article(match.group(1), match.group(2).strip()):
            self._start_article(match.group(1), match.group(2).strip(), index)
            return
        if self._try_clause(line, index) or self._try_point(line, index):
            self.heading_target = None
            return

        # Heading continuation: division headings are upper-case lines; article headings wrap onto a
        # following line that starts in lower case.
        target = self.heading_target
        if target is not None:
            is_division = target.provision_type in {
                ProvisionType.PART,
                ProvisionType.CHAPTER,
                ProvisionType.SECTION,
            }
            if is_division and (line.isupper() or not target.heading):
                target.heading = f"{target.heading} {line}".strip() if target.heading else line
                return
            if target.provision_type is ProvisionType.ARTICLE and line[:1].islower() and not target.lines:
                target.heading = f"{target.heading} {line}".strip() if target.heading else line
                return
            self.heading_target = None

        if self.article is None and self.chapter is None and self.part is None:
            # Before the first structural marker: header block, then the preamble ("Căn cứ ...").
            if self.preamble is None and (line.startswith("Căn cứ") or line.startswith("Theo đề nghị")):
                self.preamble = ProvisionNode(ProvisionType.PREAMBLE, None, "mo-dau", line_start=index)
                self.top.append(self.preamble)
            if self.preamble is not None:
                self.preamble.lines.append(line)
            else:
                self.header.append(line)
            return
        self._append_body(line)

    def _append_body(self, line: str) -> None:
        current = self._current()
        if current is not None:
            current.lines.append(line)
        elif line:
            # Text directly under a chapter with no article yet: keep it rather than dropping it.
            container = self._container()
            if container is not None:
                container.lines.append(line)


_MAX_QUOTE_REPAIRS = 20


def parse_legal_text(text: str) -> ParsedDocument:
    """Parse, recovering from unbalanced quotation marks.

    Quoted text (new wording in amendments) is never parsed as structure. A “ that is never closed, which is
    common in noisy PDF text, would otherwise hide every later article. If a quote is still open at the end,
    the opening mark is ignored and the document is parsed again, with a warning.
    """
    ignored: set[int] = set()
    parser = _Parser(text)
    parsed = parser.parse()
    for _ in range(_MAX_QUOTE_REPAIRS):
        if parser.quote_depth == 0 or parser.quote_open_line is None or parser.quote_open_line in ignored:
            break
        ignored.add(parser.quote_open_line)
        parser = _Parser(text, frozenset(ignored))
        parsed = parser.parse()
    parsed.warnings.extend(f"line {line + 1}: unbalanced quotation mark ignored" for line in sorted(ignored))
    return parsed
