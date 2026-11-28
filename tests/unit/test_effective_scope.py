from __future__ import annotations

import datetime as dt

from vietlaw.legal.effective_scope import scope_paths

# Điều 2 of Luật 24/2026/QH16 and Điều 124 of Luật 58/2014/QH13, as stored.
INVESTMENT = (
    "Điều 2. Điều khoản thi hành\n"
    "1. Luật này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2027, trừ quy định tại khoản 2 Điều này.\n"
    "2. Khoản 1 Điều 1 và khoản 1 Điều 3 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027.\n"
    "3. Bộ, cơ quan ngang bộ quy định giải pháp, phương án quản lý thay thế."
)
SOCIAL_INSURANCE = (
    "Điều 124. Hiệu lực thi hành\n"
    "1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2016, trừ quy định tại điểm b khoản 1 và khoản 2 "
    "Điều 2 của Luật này thì có hiệu lực thi hành kể từ ngày 01 tháng 01 năm 2018.\n"
    "2. Luật bảo hiểm xã hội số 71/2006/QH11 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành."
)


def test_clauses_listed_with_their_own_articles() -> None:
    assert scope_paths(INVESTMENT, "2", dt.date(2027, 1, 1)) == ["dieu-1/khoan-1", "dieu-3/khoan-1"]


def test_trailing_article_applies_to_every_reference_before_it() -> None:
    assert scope_paths(SOCIAL_INSURANCE, "124", dt.date(2018, 1, 1)) == ["dieu-2/khoan-1/diem-b", "dieu-2/khoan-2"]


def test_main_date_and_unknown_dates_name_nothing() -> None:
    # The law's own start date is not a split date; its "trừ quy định tại khoản 2 Điều này" is not a scope.
    assert scope_paths(INVESTMENT, "2", dt.date(2027, 3, 1)) == []
    assert scope_paths(INVESTMENT, "2", dt.date(2030, 1, 1)) == []


def test_this_article_and_whole_articles() -> None:
    text = "1. Điều 5 và khoản 2 Điều này có hiệu lực thi hành từ ngày 01 tháng 7 năm 2026."
    assert scope_paths(text, "9", dt.date(2026, 7, 1)) == ["dieu-5", "dieu-9/khoan-2"]


def test_references_to_another_document_or_without_an_article_are_dropped() -> None:
    other = "2. Khoản 3 Điều 10 của Luật số 12/2020/QH14 có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027."
    assert scope_paths(other, "2", dt.date(2027, 1, 1)) == []
    loose = "2. Khoản 3 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027."
    assert scope_paths(loose, "2", dt.date(2027, 1, 1)) == []
    point_only = "2. Điểm a Điều 4 có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027."
    assert scope_paths(point_only, "2", dt.date(2027, 1, 1)) == []
