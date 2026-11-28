from __future__ import annotations

from vietlaw.agent.verifier import quote_problem

TEXT = (
    "1. người lao động làm việc đủ 12 tháng thì được nghỉ hằng năm, hưởng nguyên lương như sau: "
    "a) 12 ngày làm việc đối với người làm công việc trong điều kiện bình thường; "
    "b) 14 ngày làm việc đối với người lao động chưa thành niên."
)


def test_verbatim_quote_passes() -> None:
    assert quote_problem("được nghỉ hằng năm, hưởng nguyên lương như sau", TEXT) is None


def test_reworded_quote_reports_where_it_diverges() -> None:
    problem = quote_problem("người lao động làm việc đủ 12 tháng thì được nghỉ hàng năm", TEXT)
    assert problem is not None
    assert "matches up to" in problem
    assert "continues 'hàng năm'" in problem and "reads 'hằng năm" in problem


def test_quote_from_elsewhere_is_rejected() -> None:
    problem = quote_problem("người sử dụng lao động có quyền quy định lịch nghỉ", TEXT)
    assert problem is not None and "opening words do not occur" in problem


def test_elided_quote_passes_when_every_fragment_is_verbatim_and_in_order() -> None:
    assert quote_problem("làm việc đủ 12 tháng thì được nghỉ hằng năm ... b) 14 ngày làm việc", TEXT) is None
    assert quote_problem("làm việc đủ 12 tháng [...] 12 ngày làm việc đối với người làm công việc", TEXT) is None


def test_elided_quote_is_rejected_when_a_fragment_is_invented_reordered_or_tiny() -> None:
    invented = quote_problem("làm việc đủ 12 tháng thì được nghỉ ... c) 16 ngày làm việc đối với", TEXT)
    assert invented is not None and "does not occur" in invented

    reordered = quote_problem("b) 14 ngày làm việc đối với ... làm việc đủ 12 tháng thì được nghỉ", TEXT)
    assert reordered is not None and "only before the preceding fragment" in reordered

    tiny = quote_problem("làm việc đủ 12 tháng thì được nghỉ ... 14 ngày", TEXT)
    assert tiny is not None and "too short" in tiny


def test_edge_punctuation_and_trailing_ellipsis_are_not_compared() -> None:
    # The provision continues with a comma; the quote ends the sentence with its own full stop.
    assert quote_problem("người lao động làm việc đủ 12 tháng thì được nghỉ hằng năm.", TEXT) is None
    assert quote_problem("được nghỉ hằng năm, hưởng nguyên lương như sau...", TEXT) is None
    assert quote_problem("...", TEXT) == "the quote has no words"
    # Words still count: changing one is rejected even with the punctuation forgiven.
    assert quote_problem("người lao động làm việc đủ 12 tháng thì được nghỉ hàng năm.", TEXT) is not None


def test_a_word_doubled_by_mistake_in_the_source_may_be_dropped() -> None:
    from vietlaw.agent.verifier import _squash  # pyright: ignore[reportPrivateUsage]

    source = _squash("làm việc ở những nơi có có điều kiện sinh sống khắc nghiệt")
    assert quote_problem(_squash("làm việc ở những nơi có điều kiện sinh sống khắc nghiệt"), source) is None
    assert quote_problem(_squash("làm việc ở những nơi không có điều kiện sinh sống"), source) is not None
