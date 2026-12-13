"""Parse completeness (M6): did the parser keep every piece of the text, and what structure did it find?

The parser places every non-empty line somewhere: the header, the preamble, a structural node (as its label,
heading or body), the closing block, or an appendix. Completeness compares the non-whitespace characters of the
normalized text with those of everything the parser kept. A shortfall means content would be dropped silently,
so the update fails at the parse stage instead of storing a partial law.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from vietlaw.db.enums import ProvisionType
from vietlaw.grounding.pipeline import article_gaps
from vietlaw.ingest.parser import ParsedDocument, ProvisionNode
from vietlaw.ingest.text import normalize_text

MIN_COVERAGE = 0.98
_SPACE = re.compile(r"\s+")
_KINDS = {
    ProvisionType.PART: "parts",
    ProvisionType.CHAPTER: "chapters",
    ProvisionType.SECTION: "sections",
    ProvisionType.ARTICLE: "articles",
    ProvisionType.CLAUSE: "clauses",
    ProvisionType.POINT: "points",
    ProvisionType.APPENDIX: "appendices",
    ProvisionType.PREAMBLE: "preamble",
}


def _chars(text: str) -> int:
    return len(_SPACE.sub("", text))


def _kept_chars(node: ProvisionNode) -> int:
    """Characters the node keeps from the source: its printed label and heading, and its own lines."""
    kept = sum(_chars(line) for line in node.lines) + _chars(node.heading or "")
    if node.provision_type in {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}:
        kept += _chars(node.citation_label)
    elif node.provision_type is ProvisionType.ARTICLE:
        kept += _chars(f"Điều {node.number}.")
    return kept


@dataclass(slots=True)
class ParseReport:
    characters: int
    kept_characters: int
    structure: dict[str, int]
    article_gaps: list[str] = field(default_factory=list[str])
    empty_articles: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])
    errors: list[str] = field(default_factory=list[str])

    @property
    def coverage(self) -> float:
        return round(min(1.0, self.kept_characters / self.characters), 4) if self.characters else 0.0

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "coverage": self.coverage,
            "characters": self.characters,
            "kept_characters": self.kept_characters,
            "structure": self.structure,
            "article_gaps": self.article_gaps,
            "empty_articles": self.empty_articles,
            "warnings": self.warnings[:50],
            "errors": self.errors,
        }


def parse_report(text: str, parsed: ParsedDocument, *, min_coverage: float = MIN_COVERAGE) -> ParseReport:
    nodes = parsed.all_nodes()
    total = _chars(normalize_text(text))
    kept = sum(_chars(line) for line in [*parsed.header_lines, *parsed.closing_lines])
    kept += sum(_kept_chars(node) for node in nodes)
    counts = Counter(_KINDS.get(node.provision_type, node.provision_type.value) for node in nodes)
    structure = {name: counts.get(name, 0) for name in _KINDS.values()}
    articles = parsed.articles()
    report = ParseReport(
        characters=total,
        kept_characters=kept,
        structure=structure,
        article_gaps=article_gaps(articles),
        empty_articles=[a.path for a in articles if not a.own_text.strip() and not a.children and not a.heading],
        warnings=list(parsed.warnings),
    )
    if total == 0:
        report.errors.append("no text could be extracted (an image-only scan?)")
    elif not articles:
        report.errors.append("no article (Điều) was recognised: the document structure could not be parsed")
    if total and report.coverage < min_coverage:
        report.errors.append(
            f"only {report.coverage:.1%} of the text was placed in the parsed structure "
            f"(minimum {min_coverage:.0%}); storing it would silently drop content"
        )
    return report
