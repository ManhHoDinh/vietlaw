from __future__ import annotations

from vietlaw.legal.alignment import MatchMethod, Unit, align

LEAVE = "Người lao động làm việc đủ 12 tháng thì được nghỉ hằng năm hưởng nguyên lương theo hợp đồng lao động."
OVERTIME = "Thời gian làm thêm giờ là khoảng thời gian làm việc ngoài thời giờ làm việc bình thường."
STRIKE = "Đình công là sự ngừng việc tạm thời, tự nguyện và có tổ chức của người lao động."
PROBATION = "Thời gian thử việc do hai bên thỏa thuận căn cứ vào tính chất và mức độ phức tạp của công việc."


def _unit(key: str, number: str, heading: str | None, text: str) -> Unit:
    return Unit(key, number, heading, f"Điều {number}. {heading or ''}\n{text}")


def _pairs(old: list[Unit], new: list[Unit], *, by_number: bool) -> dict[str, tuple[str, MatchMethod]]:
    return {m.old.key: (m.new.key, m.method) for m in align(old, new, by_number=by_number).matches}


def test_renumbered_articles_pair_by_text() -> None:
    old = [
        _unit("o1", "1", "Nghỉ hàng năm", LEAVE),
        _unit("o2", "2", "Làm thêm giờ", OVERTIME),
        _unit("o3", "3", "Đình công", STRIKE),
    ]
    new = [
        _unit("n1", "1", "Thử việc", PROBATION),
        _unit("n2", "2", "Nghỉ hằng năm", LEAVE.replace("12 tháng", "06 tháng")),
        _unit("n3", "3", "Làm thêm giờ", OVERTIME),
    ]
    result = align(old, new, by_number=False)

    assert {m.old.key: m.new.key for m in result.matches} == {"o1": "n2", "o2": "n3"}
    assert [m.old.key for m in result.matches] == ["o1", "o2"]  # in old-document order
    methods = {m.old.key: m.method for m in result.matches}
    assert methods == {"o1": MatchMethod.SIMILAR_TEXT, "o2": MatchMethod.IDENTICAL_TEXT}
    assert not any(m.needs_review for m in result.matches)
    assert [u.key for u in result.unmatched_old] == ["o3"]
    assert [u.key for u in result.unmatched_new] == ["n1"]


def test_same_work_pairs_by_number_even_when_rewritten() -> None:
    old = [_unit("o1", "1", "Nghỉ hàng năm", LEAVE), _unit("o2", "2", "Làm thêm giờ", OVERTIME)]
    new = [_unit("n1", "1", "Nghỉ hàng năm", STRIKE), _unit("n2", "2", "Làm thêm giờ", OVERTIME)]

    assert _pairs(old, new, by_number=True) == {
        "o1": ("n1", MatchMethod.SAME_NUMBER),
        "o2": ("n2", MatchMethod.IDENTICAL_TEXT),
    }
    # Across works the number means nothing; the shared heading still pairs them, with a much lower score.
    rewritten = next(m for m in align(old, new, by_number=False).matches if m.old.key == "o1")
    assert rewritten.new.key == "n1" and rewritten.method is MatchMethod.SIMILAR_TEXT
    assert rewritten.score < 0.7


def test_same_work_falls_back_to_text_for_new_numbers() -> None:
    old = [_unit("o1", "1", None, LEAVE)]
    new = [_unit("n1", "1a", None, LEAVE), _unit("n2", "2", None, STRIKE)]
    assert _pairs(old, new, by_number=True) == {"o1": ("n1", MatchMethod.IDENTICAL_TEXT)}


def test_unrelated_text_is_left_unmatched_with_its_closest_candidate() -> None:
    result = align([_unit("o1", "1", None, LEAVE)], [_unit("n1", "1", None, STRIKE)], by_number=False)
    assert result.matches == []
    assert [u.key for u in result.unmatched_old] == ["o1"]
    closest = result.closest["o1"]
    assert closest.unit.key == "n1" and 0 < closest.score < 0.35


def test_near_duplicate_candidates_are_flagged_for_review() -> None:
    old = [_unit("o1", "1", None, LEAVE)]
    new = [
        _unit("n1", "1", None, LEAVE + " Chính phủ quy định chi tiết."),
        _unit("n2", "2", None, LEAVE + " Bộ trưởng quy định chi tiết."),
    ]
    [match] = align(old, new, by_number=False).matches
    assert match.method is MatchMethod.SIMILAR_TEXT
    assert match.margin < 0.05 and match.needs_review


def test_second_choice_pairing_has_a_negative_margin() -> None:
    merged = LEAVE + " " + OVERTIME
    old = [_unit("o1", "1", None, merged), _unit("o2", "2", None, LEAVE)]
    new = [_unit("n1", "1", None, merged), _unit("n2", "2", None, LEAVE + " " + STRIKE + " " + PROBATION)]
    matches = {m.old.key: m for m in align(old, new, by_number=False).matches}

    assert matches["o1"].new.key == "n1" and matches["o1"].method is MatchMethod.IDENTICAL_TEXT
    # o2 is closer to n1, which o1 took; its pairing with n2 is second choice and says so.
    assert matches["o2"].new.key == "n2"
    assert matches["o2"].margin < 0 and matches["o2"].needs_review


def test_alignment_is_deterministic() -> None:
    old = [_unit(f"o{i}", str(i), None, text) for i, text in enumerate([LEAVE, OVERTIME, STRIKE, PROBATION])]
    new = [_unit(f"n{i}", str(i), None, text) for i, text in enumerate([PROBATION, STRIKE, OVERTIME, LEAVE])]
    first = _pairs(old, new, by_number=False)
    assert first == _pairs(old, new, by_number=False)
    assert {k: v[0] for k, v in first.items()} == {"o0": "n3", "o1": "n2", "o2": "n1", "o3": "n0"}


def test_empty_sides() -> None:
    assert align([], [], by_number=False).matches == []
    only_new = align([], [_unit("n1", "1", None, LEAVE)], by_number=True)
    assert [u.key for u in only_new.unmatched_new] == ["n1"] and only_new.closest == {}
