"""Amendment instructions in an amending document, read into operations (FR-6, consolidation).

An amending law ("Luật sửa đổi, bổ sung một số điều của Luật ...") changes another law by instructions such as

    1. Sửa đổi, bổ sung khoản 2 Điều 5 như sau:
       “2. ...”
    2. Bổ sung một số điểm, khoản của Điều 6 như sau:
       a) Bổ sung điểm m vào sau điểm l khoản 1 như sau: “m) ...”
       b) Bổ sung khoản 2a vào sau khoản 2 như sau: “2a. ...”
    3. Bãi bỏ khoản 3 Điều 7.
    4. Thay thế cụm từ “A” bằng cụm từ “B” tại khoản 1 Điều 8.

``read_instructions`` turns them into ``Instruction`` objects with provision paths in the amended law. Reading is
strict: an instruction it cannot read exactly (several verbs in one sentence, a title change, an appendix) comes
back as ``UNSUPPORTED`` with the reason, and is never guessed. Pure functions, no database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from vietlaw.db.enums import ProvisionType


class OpKind(StrEnum):
    AMEND = "amend"  # replace the named provisions with the quoted text (adds them when they do not exist)
    INSERT = "insert"  # add the quoted provisions after an anchor, or at the end of a parent
    REPEAL = "repeal"  # remove the named provisions
    PHRASE = "phrase"  # replace (or delete) a phrase inside the named provisions
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class SourceNode:
    """A provision of the amending document, as stored."""

    path: str
    provision_type: ProvisionType
    heading: str | None
    text: str  # exact text, including children
    children: list[SourceNode] = field(default_factory=list["SourceNode"])


@dataclass(slots=True)
class Instruction:
    kind: OpKind
    source_path: str  # where the instruction is in the amending document
    target_number: str | None  # document number of the amended law
    targets: list[str] = field(default_factory=list[str])  # provision paths in the amended law
    anchor: str | None = None  # INSERT after this provision
    parent: str | None = None  # INSERT at the end of this provision when there is no anchor
    content: str = ""  # quoted new text, quotes removed
    old_phrase: str | None = None
    new_phrase: str | None = None
    raw: str = ""
    problem: str | None = None


DOCUMENT_NUMBER = re.compile(r"\b(\d{1,4}/\d{4}/[A-ZĐ0-9]+(?:-[A-ZĐ0-9]+)*)")
_MARKER = re.compile(r"^\s*(?:Điều\s+\d+[a-zđ]?\.|\d+[a-zđ]?\.|[a-zđ]\))\s*")
_VERB = re.compile(r"^(?:Sửa đổi|Bổ sung|Bãi bỏ|Thay thế|Thay|Bỏ)\b")
_AMENDING_HEADING = re.compile(r"\b(?:Sửa đổi|Bổ sung|Bãi bỏ|Thay thế)\b", re.IGNORECASE)
_TOKEN = re.compile(r"(?P<kind>điểm|khoản|điều)\s+(?P<number>\d+[a-zđ]?|[a-zđ])(?![\w/])", re.IGNORECASE)
_PHRASE = re.compile(
    r"^(?P<verb>Thay thế|Thay|Bỏ)\s+(?:các\s+)?cụm từ\s+“(?P<old>[^”]+)”"
    r"(?:\s+bằng\s+(?:cụm từ\s+)?“(?P<new>[^”]*)”)?\s+(?:tại|ở|trong)\s+(?P<where>.+?)\s*[.;:]?$"
)
_REPEAL = re.compile(r"^Bãi bỏ\s+(?P<where>.+?)\s*[.;]?$")
_INSERT = re.compile(r"^Bổ sung\s+(?P<what>.+?)\s+vào\s+(?:sau\s+(?P<after>.+?)|(?P<into>.+?))\s*[.:;]?$")
_AMEND = re.compile(r"^(?:Sửa đổi, bổ sung|Sửa đổi|Bổ sung)\s+(?P<what>.+?)\s*[.:;]?$")
_AS_FOLLOWS = re.compile(r"\s+như sau\s*:?\s*$")
_OF_LAW = re.compile(r"\s+(?:của|tại)\s+(?:Luật|Bộ luật|Nghị định|Pháp lệnh)\b")
_SEVERAL_VERBS = re.compile(r"\b(?:sửa đổi|bổ sung|bãi bỏ|thay thế)\b", re.IGNORECASE)
_TITLE = re.compile(r"\b(?:tên|tiêu đề)\s+(?:của\s+)?(?:Điều|Chương|Mục|Phần|Luật|Bộ luật)\b", re.IGNORECASE)


@dataclass(slots=True)
class _Context:
    number: str | None
    article: str | None = None
    clause: str | None = None


def _refs(text: str, article: str | None = None, clause: str | None = None) -> list[str]:
    """'điểm a, điểm b khoản 1 và khoản 2 Điều 5' -> paths. Missing levels come from the context; a reference
    that still has no article is dropped."""
    pending: list[dict[str, str]] = []
    done: list[dict[str, str]] = []
    for token in _TOKEN.finditer(text):
        kind, number = token.group("kind").lower(), token.group("number").lower()
        if kind == "điểm":
            pending.append({"point": number})
        elif kind == "khoản":
            open_points = [ref for ref in pending if "point" in ref and "clause" not in ref]
            if open_points:
                for ref in open_points:
                    ref["clause"] = number
            else:
                pending.append({"clause": number})
        else:
            for ref in pending:
                ref.setdefault("article", number)
            done.extend(pending or [{"article": number}])
            pending = []
    done.extend(pending)
    paths: list[str] = []
    for ref in done:
        ref_article = ref.get("article", article)
        if ref_article is None:
            continue
        path = f"dieu-{ref_article}"
        if "point" in ref:
            ref_clause = ref.get("clause", clause)
            if ref_clause is None:
                continue
            path += f"/khoan-{ref_clause}/diem-{ref['point']}"
        elif "clause" in ref:
            path += f"/khoan-{ref['clause']}"
        paths.append(path)
    return list(dict.fromkeys(paths))


def _split(path: str) -> tuple[str | None, str | None]:
    """Article and clause numbers of a path."""
    article = clause = None
    for segment in path.split("/"):
        if segment.startswith("dieu-"):
            article = segment[5:]
        elif segment.startswith("khoan-"):
            clause = segment[6:]
    return article, clause


def unquote(source: str) -> str:
    """The text between the first opening and the last closing quote, with per-line quote marks removed."""
    start, end = source.find("“"), source.rfind("”")
    if start < 0 or end < start:
        return ""
    lines: list[str] = []
    for line in source[start + 1 : end].split("\n"):
        line = line.strip()
        if line.count("“") > line.count("”") and line.startswith("“"):
            line = line[1:]
        if line.count("”") > line.count("“"):
            line = re.sub(r"”[\s.,;]*$", "", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _first_line(node: SourceNode) -> str:
    line = node.text.split("\n", 1)[0]
    return _MARKER.sub("", line, count=1).strip()


def _number(text: str) -> str | None:
    match = DOCUMENT_NUMBER.search(text)
    return match.group(1) if match else None


def _instruction(node: SourceNode, context: _Context) -> Instruction:
    first_raw = node.text.split("\n", 1)[0]
    first = _first_line(node)
    head, _, inline = first.partition("“") if not first.startswith(("Thay", "Bỏ")) else (first, "", "")
    head = head.strip()
    number = _number(head) or context.number
    # The scope ends before "của Luật ... số ..." (that names the amended law) and before "như sau".
    as_follows = _AS_FOLLOWS.search(head) is not None
    scope = _AS_FOLLOWS.sub("", _OF_LAW.split(_AS_FOLLOWS.sub("", head))[0]).strip()
    content_source = node.text[len(first_raw) :]
    if inline:
        content_source = "“" + inline + content_source
    made = Instruction(OpKind.UNSUPPORTED, node.path, number, raw=first)

    if phrase := _PHRASE.match(first):
        where = _OF_LAW.split(phrase.group("where"))[0]
        if phrase.group("verb") != "Bỏ" and phrase.group("new") is None:
            made.problem = "phrase replacement without a replacement phrase"
            return made
        made.kind, made.old_phrase = OpKind.PHRASE, phrase.group("old")
        made.new_phrase = phrase.group("new") or ""
        made.targets = _refs(where, context.article, context.clause)
    elif (repeal := _REPEAL.match(scope)) and not as_follows:
        made.kind, made.targets = OpKind.REPEAL, _refs(repeal.group("where"), context.article, context.clause)
    elif (insert := _INSERT.match(scope)) and not _SEVERAL_VERBS.search(insert.group("what")):
        anchor_text = insert.group("after") or insert.group("into") or ""
        anchors = _refs(anchor_text, context.article, context.clause)
        if len(anchors) != 1:
            made.problem = f"cannot place the new text: {anchor_text!r}"
            return made
        article, clause = _split(anchors[0])
        made.kind, made.targets = OpKind.INSERT, _refs(insert.group("what"), article, clause)
        if insert.group("after"):
            made.anchor = anchors[0]
        else:
            made.parent = anchors[0]
    elif as_follows and (amend := _AMEND.match(scope)) and not _SEVERAL_VERBS.search(amend.group("what")):
        if _TITLE.search(amend.group("what")):
            made.problem = "changes a title, which is not supported"
            return made
        made.kind, made.targets = OpKind.AMEND, _refs(amend.group("what"), context.article, context.clause)
    else:
        made.problem = "instruction not recognised"
        return made

    if not made.targets:
        made.kind, made.problem = OpKind.UNSUPPORTED, "no provision of the amended law could be identified"
        return made
    if made.kind in {OpKind.AMEND, OpKind.INSERT}:
        made.content = unquote(content_source)
        if not made.content:
            made.kind, made.problem = OpKind.UNSUPPORTED, "no quoted new text"
    return made


def _visit(node: SourceNode, context: _Context, out: list[Instruction]) -> None:
    first = _first_line(node)
    if node.children and "“" not in first:
        # "Bổ sung một số điểm, khoản của Điều 6 như sau:" -- the children are the instructions.
        refs = _refs(first, context.article, context.clause)
        article, clause = _split(refs[0]) if len(refs) == 1 else (context.article, context.clause)
        inner = _Context(_number(first) or context.number, article, clause)
        for child in node.children:
            _visit(child, inner, out)
        return
    out.append(_instruction(node, context))


def read_instructions(articles: list[SourceNode], default_number: str | None) -> list[Instruction]:
    """Instructions in an amending document. ``default_number`` is the law amended when an instruction does not
    name one (usually the law named in the document's title)."""
    out: list[Instruction] = []
    for article in articles:
        if article.provision_type is not ProvisionType.ARTICLE:
            continue
        heading = article.heading or ""
        if _AMENDING_HEADING.search(heading) and not re.search(r"thi hành|chuyển tiếp", heading, re.IGNORECASE):
            context = _Context(_number(heading) or default_number)
            if not article.children:
                out.append(_instruction(article, context))
            for child in article.children:
                _visit(child, context, out)
            continue
        # Other articles ("Điều khoản thi hành") may amend a further law, which they then name explicitly.
        for child in article.children:
            first = _first_line(child)
            if _VERB.match(first) and _number(first.partition("“")[0]):
                _visit(child, _Context(_number(first.partition("“")[0])), out)
    return out


def amended_number(title_and_preamble: str) -> str | None:
    """The law an amending document amends by default: "... sửa đổi, bổ sung một số điều của Luật X số N"."""
    # "của" matters: the preamble also cites the Constitution "đã được sửa đổi, bổ sung ... theo Nghị quyết số N".
    # One line at a time: the title ("... của luật đầu tư") must not run on into the preamble below it.
    pattern = r"sửa đổi, bổ sung (?:một số điều )?của[^\S\n][^.;“”\n]*?\bsố\s+" + DOCUMENT_NUMBER.pattern
    match = re.search(pattern, title_and_preamble, re.IGNORECASE)
    return match.group(1) if match else None
