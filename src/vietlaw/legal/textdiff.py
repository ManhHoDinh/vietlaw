"""Word-level diff between two provision texts and a keyword-based change classification (FR-13).

Pure functions, no database. The diff is exact. The classification is a set of signals found by keyword rules:
it says what kind of wording changed, never what the change means legally.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from enum import StrEnum

from vietlaw.ingest.text import strip_accents, word_tokens

# "Điều 113.", "1.", "a)" at the start of a provision: numbering, not content.
_MARKER = re.compile(r"^\s*(?:điều\s+\d+[a-zđ]?\s*[.:]|\d+[a-zđ]?\s*\.|[a-zđ]\s*\))\s*", re.IGNORECASE)
_CONTEXT_WORDS = 2
_REWRITE_RATIO = 0.4


class SegmentKind(StrEnum):
    UNCHANGED = "unchanged"
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


@dataclass(frozen=True, slots=True)
class Segment:
    kind: SegmentKind
    old: str  # wording in the old text; "" when added
    new: str  # wording in the new text; "" when removed


class ChangeCategory(StrEnum):
    WORDING = "wording_change"
    ADDED_OBLIGATION = "added_obligation"
    REMOVED_OBLIGATION = "removed_obligation"
    CHANGED_RIGHT = "changed_right"
    CHANGED_SCOPE = "changed_scope"
    CHANGED_DEADLINE = "changed_deadline"
    CHANGED_CONDITION = "changed_condition"
    CHANGED_PENALTY = "changed_penalty"
    CHANGED_AUTHORITY = "changed_authority"
    UNCLEAR = "unclear"


@dataclass(frozen=True, slots=True)
class ChangeSignal:
    category: ChangeCategory
    basis: str  # the changed words that triggered the rule


@dataclass(frozen=True, slots=True)
class Classification:
    signals: list[ChangeSignal]
    needs_review: bool


def strip_marker(text: str) -> str:
    return _MARKER.sub("", text, count=1)


def diff_words(old: str, new: str) -> list[Segment]:
    """Exact word-level diff. Joining the old (or new) sides with spaces gives back the whitespace-collapsed text."""
    old_words, new_words = old.split(), new.split()
    segments: list[Segment] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old_words, b=new_words, autojunk=False).get_opcodes():
        old_part, new_part = " ".join(old_words[i1:i2]), " ".join(new_words[j1:j2])
        kind = {
            "equal": SegmentKind.UNCHANGED,
            "insert": SegmentKind.ADDED,
            "delete": SegmentKind.REMOVED,
            "replace": SegmentKind.MODIFIED,
        }[tag]
        segments.append(Segment(kind, old_part, new_part))
    return segments


def similarity(old: str, new: str) -> float:
    """Share of words the two texts have in common, in order (0-1), ignoring accents, case and punctuation."""
    a, b = word_tokens(strip_accents(old)), word_tokens(strip_accents(new))
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio()


def _rule(*phrases: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + "|".join(phrases) + r")(?!\w)")


_OBLIGATION = _rule("phải", "có trách nhiệm", "có nghĩa vụ", "không được", "nghiêm cấm", "bắt buộc")
_QUANTITY = re.compile(r"(?<!\w)\d+(?:[.,]\d+)?\s*(?:ngày|tháng|năm|giờ|tuần|phút)(?!\w)")
# Rules that fire when the keyword is among the changed words on either side.
_EITHER_SIDE: list[tuple[ChangeCategory, re.Pattern[str]]] = [
    (ChangeCategory.CHANGED_RIGHT, _rule("có quyền", "được quyền", "được hưởng", "được nghỉ", "được trả", "quyền lợi")),
    (
        ChangeCategory.CHANGED_PENALTY,
        _rule("phạt", "kỷ luật", "sa thải", "bồi thường", "xử lý vi phạm", "truy cứu", "chế tài"),
    ),
    (
        ChangeCategory.CHANGED_AUTHORITY,
        _rule(
            "chính phủ",
            "thủ tướng",
            "bộ trưởng",
            "bộ lao động",
            "ủy ban nhân dân",
            "uỷ ban nhân dân",
            "tòa án",
            "toà án",
            "thanh tra",
            "hội đồng trọng tài",
            "cơ quan nhà nước",
            "cơ quan quản lý nhà nước",
            "cơ quan chuyên môn",
            "thẩm quyền",
        ),
    ),
    (
        ChangeCategory.CHANGED_CONDITION,
        _rule("nếu", "trường hợp", "điều kiện", "trừ khi", "trừ trường hợp"),
    ),
    (
        ChangeCategory.CHANGED_SCOPE,
        _rule("áp dụng", "đối tượng", "phạm vi", "đối với", "bao gồm"),
    ),
    (ChangeCategory.CHANGED_DEADLINE, _rule("thời hạn", "chậm nhất", "trước ngày", "kể từ ngày")),
]


def _found(pattern: re.Pattern[str], text: str) -> list[str]:
    return sorted({" ".join(match.split()) for match in pattern.findall(text)})


def classify_change(old: str, new: str) -> Classification:
    """Keyword signals for how ``new`` differs from ``old``. An empty side means the provision was added/removed."""
    old_words, new_words = strip_marker(old).lower().split(), strip_marker(new).lower().split()
    if word_tokens(strip_accents(" ".join(old_words))) == word_tokens(strip_accents(" ".join(new_words))):
        if old_words == new_words:
            return Classification([], needs_review=False)
        return Classification(
            [ChangeSignal(ChangeCategory.WORDING, "spelling, punctuation or capitalisation only")], needs_review=False
        )

    matcher = difflib.SequenceMatcher(a=old_words, b=new_words, autojunk=False)
    old_changed: list[str] = []
    new_changed: list[str] = []
    old_context: list[str] = []
    new_context: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        old_changed.append(" ".join(old_words[i1:i2]))
        new_changed.append(" ".join(new_words[j1:j2]))
        # A changed number only reads as a quantity next to its unit ("12" -> "14" before "ngày").
        old_context.append(" ".join(old_words[max(0, i1 - _CONTEXT_WORDS) : i2 + _CONTEXT_WORDS]))
        new_context.append(" ".join(new_words[max(0, j1 - _CONTEXT_WORDS) : j2 + _CONTEXT_WORDS]))
    old_text, new_text = " | ".join(old_changed), " | ".join(new_changed)

    signals: list[ChangeSignal] = []
    old_duty, new_duty = _found(_OBLIGATION, old_text), _found(_OBLIGATION, new_text)
    if new_duty and not old_duty:
        signals.append(ChangeSignal(ChangeCategory.ADDED_OBLIGATION, ", ".join(new_duty)))
    if old_duty and not new_duty:
        signals.append(ChangeSignal(ChangeCategory.REMOVED_OBLIGATION, ", ".join(old_duty)))

    old_amounts, new_amounts = _found(_QUANTITY, " | ".join(old_context)), _found(_QUANTITY, " | ".join(new_context))
    deadline_basis = ""
    if old_amounts != new_amounts:
        deadline_basis = f"{', '.join(old_amounts) or '(none)'} → {', '.join(new_amounts) or '(none)'}"
    for category, pattern in _EITHER_SIDE:
        words = sorted({*_found(pattern, old_text), *_found(pattern, new_text)})
        if category is ChangeCategory.CHANGED_DEADLINE:
            basis = "; ".join(part for part in (deadline_basis, ", ".join(words)) if part)
            if basis:
                signals.append(ChangeSignal(category, basis))
        elif words:
            signals.append(ChangeSignal(category, ", ".join(words)))

    rewritten = bool(old_words) and bool(new_words) and matcher.ratio() < _REWRITE_RATIO
    if rewritten:
        signals.append(ChangeSignal(ChangeCategory.UNCLEAR, "most of the text was rewritten"))
    elif not signals:
        signals.append(ChangeSignal(ChangeCategory.UNCLEAR, "no rule matched the changed words"))
    return Classification(signals, needs_review=rewritten or signals[-1].category is ChangeCategory.UNCLEAR)
