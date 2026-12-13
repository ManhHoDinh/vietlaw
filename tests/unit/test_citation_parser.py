"""Citation parsing on real sentences from the stored corpus (labour and social insurance laws) and edge cases.

Parsing only: no database. Expected keys are ``<instrument>|<path>``; relative references use the citing path
``dieu-9/khoan-4``.
"""

from __future__ import annotations

import pytest

from vietlaw.db.enums import CitationContextKind
from vietlaw.grounding.citation_parser import (
    InstrumentKind,
    named_instruments,
    normalize_title,
    parse_citations,
)

CITING = "dieu-9/khoan-4"


def keys(text: str) -> list[str]:
    return [c.target_key(CITING) for c in parse_citations(text)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Real sentences (Bộ luật Lao động 2012/2019, Luật BHXH 2014/2024, Nghị định 145/2020/NĐ-CP).
        ("trừ trường hợp quy định tại khoản 2 Điều này.", ["self|dieu-9/khoan-2"]),
        ("các trường hợp quy định tại Điều 32 của Bộ luật này, người lao động", ["self|dieu-32"]),
        ("theo quy định tại điểm a khoản này thống nhất", ["self|dieu-9/khoan-4/diem-a"]),
        ("quy định tại Mục 1 Chương XI của Bộ luật này.", ["self|chuong-xi/muc-1"]),
        ("tại khoản 5 Điều 328 của Bộ luật Tố tụng hình sự, tử hình",
         ["title:bo luat to tung hinh su|dieu-328/khoan-5"]),
        ("tại khoản 3 Điều 169 của Bộ luật Lao động và có đủ 15 năm", ["title:bo luat lao dong|dieu-169/khoan-3"]),
        ("Sửa đổi, bổ sung Điều 32 của Bộ luật Tố tụng dân sự số 92/2015/QH13 như sau:", ["num:92/2015/QH13|dieu-32"]),
        ("Bãi bỏ khoản 2 Điều 17 của Luật Người cao tuổi số 39/2009/QH12.", ["num:39/2009/QH12|dieu-17/khoan-2"]),
        ("quy định tại Điều 10 Nghị định số 105/2020/NĐ-CP ngày 08 tháng 9 năm 2020 của Chính phủ",
         ["num:105/2020/NĐ-CP|dieu-10"]),
        ("Bộ luật lao động số 35/2002/QH10, Luật sửa đổi", ["num:35/2002/QH10|"]),
        ("quy định tại Điều 15.", ["implicit|dieu-15"]),
    ],
)  # fmt: skip
def test_real_citation_forms(text: str, expected: list[str]) -> None:
    assert keys(text) == expected


def test_lists_keep_the_whole_surface_string_and_split_targets() -> None:
    text = "tại các điểm a, b, c, d, đ, g và h khoản 1 Điều 23 của Bộ luật này."
    citations = parse_citations(text)
    assert [c.target.point for c in citations if c.target] == ["a", "b", "c", "d", "g", "h", "đ"]
    assert {c.raw for c in citations} == {"điểm a, b, c, d, đ, g và h khoản 1 Điều 23 của Bộ luật này"}
    assert all(text[c.start : c.end] == c.raw for c in citations)  # offsets point at the raw string


def test_modifiers_bind_to_the_first_item_only() -> None:
    # Real: Luật BHXH 2024 Điều 33 — points a..l belong to clause 1; clause 2 is cited whole.
    assert keys("đối tượng quy định tại các điểm a, b và i khoản 1 và khoản 2 Điều 2 của Luật này") == [
        "self|dieu-2/khoan-1/diem-a", "self|dieu-2/khoan-1/diem-b", "self|dieu-2/khoan-1/diem-i", "self|dieu-2/khoan-2",
    ]  # fmt: skip
    # Real: Luật BHXH 2014 Điều 39 — clauses belong to Article 34; Article 37 is cited whole.
    assert keys("tại Điều 32, Điều 33, các khoản 2, 4 Điều 34, Điều 37 của Luật này") == [
        "self|dieu-32", "self|dieu-33", "self|dieu-34/khoan-2", "self|dieu-34/khoan-4", "self|dieu-37",
    ]  # fmt: skip


def test_a_chain_shares_the_qualifier_at_its_end() -> None:
    text = "tại điểm a khoản 1 Điều 36, các điều 42, 44 và khoản 1 Điều 128 của Bộ luật này."
    assert sorted(keys(text)) == sorted(
        ["self|dieu-36/khoan-1/diem-a", "self|dieu-42", "self|dieu-44", "self|dieu-128/khoan-1"]
    )


def test_amendment_clause_numbers_with_letters() -> None:
    assert keys("theo quy định tại khoản 2a Điều 6") == ["implicit|dieu-6/khoan-2a"]


def test_quoted_amending_text_is_flagged() -> None:
    text = "của Luật Việc làm số 38/2013/QH13 như sau: “e) theo khoản 2 Điều này”"
    citations = parse_citations(text)
    assert citations[0].instrument.kind is InstrumentKind.NUMBER and not citations[0].in_quote
    quoted = citations[1]
    assert quoted.in_quote and quoted.issues  # "Điều này" may mean the amended law, not the citing one


def test_context_kinds() -> None:
    kinds = {c.target_key(CITING): c.context_kind for c in parse_citations(
        "khoản 2 Điều này; Điều 5 của Luật này; Điều 3 Nghị định số 1/2020/NĐ-CP; Điều 4 của Bộ luật Lao động; Điều 6."
    )}  # fmt: skip
    assert kinds == {
        "self|dieu-9/khoan-2": CitationContextKind.RELATIVE,
        "self|dieu-5": CitationContextKind.ANAPHORA,
        "num:1/2020/NĐ-CP|dieu-3": CitationContextKind.EXPLICIT_NUMBER,
        "title:bo luat lao dong|dieu-4": CitationContextKind.LAW_NAME,
        "implicit|dieu-6": CitationContextKind.RELATIVE,
    }


def test_relative_reference_without_a_clause_cannot_be_placed() -> None:
    (citation,) = parse_citations("điểm a khoản này")
    assert citation.target is not None and citation.target.path("dieu-3") is None  # no clause in the citing path


def test_normalized_record_keeps_every_parsed_part() -> None:
    (citation,) = parse_citations("Điều 10 Nghị định số 105/2020/NĐ-CP ngày 08 tháng 9 năm 2020")
    record = citation.normalized()
    assert record["instrument"] == {"kind": "number", "document_type": "Nghị định", "number": "105/2020/NĐ-CP",
                                    "name": None, "year": None, "date_text": "08 tháng 9 năm 2020"}  # fmt: skip
    assert record["target"]["article"] == "10"  # type: ignore[index]


def test_similar_numbers_stay_distinct() -> None:
    texts = ["Điều 1 Luật số 2/2020/QH14", "Điều 1 Luật số 12/2020/QH14", "Điều 1 Nghị định số 2/2020/NĐ-CP"]
    assert [keys(t)[0] for t in texts] == ["num:2/2020/QH14|dieu-1", "num:12/2020/QH14|dieu-1",
                                           "num:2/2020/NĐ-CP|dieu-1"]  # fmt: skip


def test_no_false_positives_in_plain_text() -> None:
    assert parse_citations("Người lao động được nghỉ 12 ngày làm việc mỗi năm.") == []
    assert parse_citations("điều kiện lao động và quan hệ lao động") == []


def test_named_instruments_finds_titles_without_articles() -> None:
    found = named_instruments("Nghị định này quy định chi tiết một số điều của Bộ luật Lao động về điều kiện lao động")
    assert [i.title for i in found] == ["Bộ luật Lao động"]
    assert normalize_title("Bộ luật  Lao động") == "bo luat lao dong"
