from __future__ import annotations

import pytest

from vietlaw.legal.textdiff import (
    ChangeCategory,
    SegmentKind,
    classify_change,
    diff_words,
    similarity,
    strip_marker,
)


def _categories(old: str, new: str) -> set[ChangeCategory]:
    return {signal.category for signal in classify_change(old, new).signals}


def test_diff_is_exact_and_reconstructs_both_texts() -> None:
    old = "1. Người lao động được nghỉ 12 ngày làm việc."
    new = "1. Người lao động được nghỉ 14 ngày làm việc trong năm."
    segments = diff_words(old, new)

    assert " ".join(s.old for s in segments if s.old) == old
    assert " ".join(s.new for s in segments if s.new) == new
    assert [(s.kind, s.old, s.new) for s in segments if s.kind is not SegmentKind.UNCHANGED] == [
        (SegmentKind.MODIFIED, "12", "14"),
        (SegmentKind.MODIFIED, "việc.", "việc trong năm."),
    ]


def test_diff_of_added_and_removed_text() -> None:
    assert [(s.kind, s.new) for s in diff_words("", "Điều mới")] == [(SegmentKind.ADDED, "Điều mới")]
    assert [(s.kind, s.old) for s in diff_words("Điều cũ", "")] == [(SegmentKind.REMOVED, "Điều cũ")]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Điều 113. Nghỉ hằng năm", "Nghỉ hằng năm"),
        ("1. Người lao động", "Người lao động"),
        ("12a. Người lao động", "Người lao động"),
        ("đ) 16 ngày làm việc", "16 ngày làm việc"),
        ("12 ngày làm việc", "12 ngày làm việc"),  # a quantity, not a marker
    ],
)
def test_strip_marker(text: str, expected: str) -> None:
    assert strip_marker(text) == expected


def test_renumbering_alone_is_not_a_change() -> None:
    result = classify_change("Điều 111. Nghỉ hàng năm\nNội dung.", "Điều 113. Nghỉ hàng năm\nNội dung.")
    assert result.signals == [] and not result.needs_review


def test_spelling_only_change_is_wording() -> None:
    result = classify_change("Nghỉ hàng năm, hưởng nguyên lương", "nghỉ hằng năm hưởng nguyên lương")
    assert [s.category for s in result.signals] == [ChangeCategory.WORDING]
    assert not result.needs_review


def test_changed_quantity_is_reported_with_both_values() -> None:
    result = classify_change("Người lao động được nghỉ 12 ngày.", "Người lao động được nghỉ 14 ngày.")
    [signal] = result.signals
    assert signal.category is ChangeCategory.CHANGED_DEADLINE
    assert signal.basis == "12 ngày → 14 ngày"


def test_obligation_added_and_removed() -> None:
    may = "Người sử dụng lao động có thể thông báo cho người lao động."
    must = "Người sử dụng lao động phải thông báo cho người lao động."
    assert ChangeCategory.ADDED_OBLIGATION in _categories(may, must)
    assert ChangeCategory.REMOVED_OBLIGATION in _categories(must, may)
    assert ChangeCategory.ADDED_OBLIGATION in _categories("", must)  # a new provision that imposes a duty


def test_authority_and_penalty_keywords_only_count_when_changed() -> None:
    old = "Chính phủ quy định chi tiết mức phạt đối với hành vi này."
    assert _categories(old, old.replace("Chính phủ", "Bộ trưởng")) == {ChangeCategory.CHANGED_AUTHORITY}
    assert _categories(old, old.replace("hành vi này", "vi phạm này")) == {ChangeCategory.UNCLEAR}


def test_rewrite_is_flagged_for_review() -> None:
    result = classify_change(
        "Người lao động làm việc trong điều kiện bình thường được nghỉ hằng năm.",
        "Hội đồng trọng tài lao động giải quyết tranh chấp theo yêu cầu của các bên.",
    )
    assert result.needs_review
    assert result.signals[-1].category is ChangeCategory.UNCLEAR


def test_similarity_ignores_accents_and_punctuation() -> None:
    assert similarity("Nghỉ hàng năm.", "nghỉ hằng năm") == 1.0
    assert similarity("", "") == 1.0
    assert similarity("nghỉ hằng năm", "tiền lương làm thêm giờ") < 0.3
