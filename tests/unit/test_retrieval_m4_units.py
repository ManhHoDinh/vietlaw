"""Pure parts of the M4 retrieval pipeline: query analysis, fusion, expansion, passages, metrics."""

from __future__ import annotations

import datetime as dt

import pytest

from vietlaw.db.enums import ProvisionType
from vietlaw.eval.retrieval_ablation import paired_bootstrap
from vietlaw.retrieval.entities import normalize
from vietlaw.retrieval.evidence import _Unit, paths_overlap, select_passages, split_path  # pyright: ignore[reportPrivateUsage]
from vietlaw.retrieval.fusion import FusionMethod, Ranking, fuse, minmax, rrf, zscore
from vietlaw.retrieval.graph import _is_article, article_of  # pyright: ignore[reportPrivateUsage]
from vietlaw.retrieval.lexical import query_bigrams
from vietlaw.retrieval.query import TemporalIntent, analyze_query, extract_dates
from vietlaw.retrieval.thesaurus import expansion_terms


# --- query analysis ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Vào năm 2019, người lao động kết hôn được nghỉ mấy ngày?", [dt.date(2019, 12, 31)]),
        ("Vào ngày 15/3/2020, nghỉ hằng năm bao nhiêu ngày?", [dt.date(2020, 3, 15)]),
        ("ngày 01 tháng 7 năm 2025 có gì thay đổi", [dt.date(2025, 7, 1)]),
        ("as of 2024-02-29", [dt.date(2024, 2, 29)]),
        ("tháng 6/2020 áp dụng luật nào", [dt.date(2020, 6, 1)]),
        ("Trước ngày 01/01/2021, mức lương tối thiểu vùng", [dt.date(2020, 12, 31)]),
        ("trợ cấp mai táng trước và sau ngày 01/7/2025", [dt.date(2025, 6, 30), dt.date(2025, 7, 1)]),
        ("giữa năm 2020 và năm 2022", [dt.date(2020, 12, 31), dt.date(2022, 12, 31)]),
        ("Số ngày nghỉ lễ, tết năm 2020 so với hiện nay", [dt.date(2020, 12, 31)]),
    ],
)
def test_dates_written_in_the_question(text: str, expected: list[dt.date]) -> None:
    assert [d.day for d in extract_dates(text)] == expected


@pytest.mark.parametrize(
    "text",
    [
        "Bộ luật Lao động năm 2012 quy định trợ cấp thôi việc thế nào?",
        "Theo Luật BHXH năm 2014, mức lương hưu tính thế nào?",
        "Luật sửa đổi Luật Đầu tư năm 2026 đã có hiệu lực chưa?",
        "Bộ luật Lao động 2019 quy định gì",
        "Ngày 31/02/2020",  # impossible date: ignored
    ],
)
def test_year_of_a_law_title_is_not_a_date(text: str) -> None:
    assert extract_dates(text) == []


def test_intent_and_cues() -> None:
    assert analyze_query("Tuổi nghỉ hưu thay đổi thế nào giữa năm 2020 và năm 2022?").intent is TemporalIntent.CHANGE
    assert analyze_query("So sánh BLLĐ 2012 và 2019").intent is TemporalIntent.CHANGE
    assert analyze_query("Bản gốc của Luật BHXH 2024 quy định gì").intent is TemporalIntent.ORIGINAL
    plain = analyze_query("Thời gian thử việc tối đa")
    assert plain.intent is TemporalIntent.APPLICABLE and not plain.asks_definition
    definition = analyze_query("Bảo hiểm xã hội là gì?")
    assert definition.asks_definition and "definition" in definition.cues
    implementing = analyze_query("Nghị định hướng dẫn Bộ luật Lao động về quấy rối")
    assert implementing.implementing_cue and implementing.document_types == ["nghi_dinh"]
    numbers = analyze_query("Nghị định 145/2020/NĐ-CP và Luật số 41/2024/QH15")
    assert numbers.document_numbers == ["145/2020/NĐ-CP", "41/2024/QH15"] and numbers.has_diacritics is not False


def test_entity_normalization_expands_abbreviations_and_keeps_numbers() -> None:
    assert normalize("BLLĐ quy định") == "bo luat lao dong quy dinh"
    assert normalize("Luật BHXH 2014") == "luat bao hiem xa hoi 2014"
    assert normalize("luật lao động mới") == "bo luat lao dong moi"
    assert normalize("Bộ luật Lao động") == "bo luat lao dong"  # not "bo bo luat"
    assert normalize("Nghị định 145/2020/NĐ-CP") == "nghi dinh 145/2020/nd-cp"
    assert normalize("Bộ Lao động - Thương binh") == "bo lao dong thuong binh"


# --- fusion --------------------------------------------------------------------------------------------------------
def test_rrf_uses_ranks_and_weights() -> None:
    lexical = Ranking("lexical", "lexical", ["a", "b", "c"], [30.0, 2.0, 1.0])
    vector = Ranking("vector", "vector", ["c", "b"], [0.8, 0.7])
    scores = rrf([lexical, vector], k=60)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 62) and scores["c"] == pytest.approx(1 / 63 + 1 / 61)
    assert [item for item, _ in fuse([lexical, vector], FusionMethod.RRF)] == ["c", "b", "a"]
    heavy = Ranking("vector", "vector", ["c", "b"], [0.8, 0.7], weight=3.0)
    assert fuse([lexical, heavy], FusionMethod.RRF)[0][0] == "c"


def test_score_fusion_rescales_each_list() -> None:
    bm25 = Ranking("lexical", "lexical", ["a", "b"], [40.0, 10.0])
    cosine = Ranking("vector", "vector", ["b", "a"], [0.62, 0.60])
    normalized = minmax([bm25, cosine])
    assert normalized == {"a": pytest.approx(1.0), "b": pytest.approx(1.0)}  # 1 + 0 and 0 + 1: neither scale wins
    standardized = zscore([bm25, Ranking("vector", "vector", ["c"], [0.9])])
    assert standardized["c"] < standardized["a"]  # a single-item list contributes 0 (sd treated as 1)
    no_scores = Ranking("citations", "ontology", ["x", "y"])
    assert minmax([no_scores])["x"] > minmax([no_scores])["y"]


def test_fusion_is_deterministic_on_ties_and_ignores_empty_lists() -> None:
    a = Ranking("one", "lexical", ["b", "a"])
    empty = Ranking("two", "vector", [])
    tied = fuse([a, Ranking("three", "vector", ["a", "b"])], FusionMethod.RRF)
    assert [item for item, _ in tied] == ["a", "b"]  # equal scores: ordered by id
    assert fuse([empty], FusionMethod.MINMAX) == []
    with pytest.raises(ValueError, match="align"):
        Ranking("bad", "lexical", ["a"], [1.0, 2.0])


# --- lexical helpers and expansion --------------------------------------------------------------------------------
def test_query_bigrams_skip_stopwords_and_fold_accents() -> None:
    assert query_bigrams("Thời gian thử việc tối đa là bao lâu") == [
        ("thoi", "gian"), ("gian", "thu"), ("thu", "viec"), ("viec", "toi"), ("toi", "da"),
    ]  # fmt: skip
    assert query_bigrams("thu viec") == [("thu", "viec")]
    assert query_bigrams("Điều 25 của") == []


def test_concept_expansion_adds_legal_wording_at_lower_weight() -> None:
    terms, fired = expansion_terms("Công ty bắt tăng ca thì trả lương thế nào?")
    assert {e.trigger for e in fired} == {"tang ca", "cong ty"}
    weights = {t.term: t.weight for t in terms}
    assert weights["thêm"] == 0.5 and "lương" not in weights  # already in the query
    assert expansion_terms("trợ cấp mất việc làm")[1] == []  # "mất" is not "chết"
    assert expansion_terms("nghỉ việc riêng khi kết hôn")[1] == []


# --- evidence ------------------------------------------------------------------------------------------------------
def test_paths() -> None:
    assert split_path("dieu-113/khoan-1/diem-a") == ("113", "1", "a")
    assert split_path("phu-luc-1") == (None, None, None)
    assert paths_overlap("dieu-1/khoan-1", "dieu-1") and not paths_overlap("dieu-1/khoan-1", "dieu-1/khoan-10")
    assert article_of("ver:x#dieu-5/khoan-2/diem-a") == "ver:x#dieu-5"
    assert (
        _is_article("ver:x#dieu-5") and not _is_article("ver:x#chuong-ii") and not _is_article("ver:x#dieu-5/khoan-1")
    )


def _units() -> list[_Unit]:
    return [
        _Unit("v#dieu-25", "dieu-25", ProvisionType.ARTICLE, "Điều 25. Thời gian thử việc"),
        _Unit("v#dieu-25/khoan-1", "dieu-25/khoan-1", ProvisionType.CLAUSE, "1. Không quá 180 ngày, quản lý;"),
        _Unit("v#dieu-25/khoan-2", "dieu-25/khoan-2", ProvisionType.CLAUSE, "2. Không quá 60 ngày, trình độ cao đẳng;"),
        _Unit("v#dieu-25/khoan-2/diem-a", "dieu-25/khoan-2/diem-a", ProvisionType.POINT, "a) kỹ sư"),
        _Unit("v#dieu-25/khoan-3", "dieu-25/khoan-3", ProvisionType.CLAUSE, "3. Không quá 30 ngày đối với trung cấp;"),
    ]  # fmt: skip


def test_passage_selection_prefers_pins_then_best_matching_clauses() -> None:
    idf = {"cao": 2.0, "đẳng": 2.0, "cao đẳng": 2.0, "quản": 1.0, "lý": 1.0}
    best = select_passages("thử việc trình độ cao đẳng", _units(), idf=idf, limit=1, pinned=[])
    assert [p.path for p in best] == ["dieu-25/khoan-2"] and best[0].reason == "best_match"
    folded = select_passages("thu viec trinh do cao dang", _units(), idf={"cao": 2.0, "dang": 2.0}, limit=1, pinned=[])
    assert [p.path for p in folded] == ["dieu-25/khoan-2"]  # an accent-free query still finds the clause
    pinned = select_passages("cao đẳng", _units(), idf=idf, limit=2, pinned=[("v#dieu-25/khoan-2/diem-a", "cited")])
    assert [p.path for p in pinned] == ["dieu-25/khoan-2/diem-a"]  # khoản 2 overlaps the pinned point: not repeated
    assert select_passages("không liên quan gì", _units(), idf={}, limit=2, pinned=[]) == []


# --- metrics -------------------------------------------------------------------------------------------------------
def test_paired_bootstrap_is_deterministic_and_brackets_the_difference() -> None:
    a = {f"q{i}": {"m": 0.0} for i in range(30)}
    b = {f"q{i}": {"m": 1.0 if i < 20 else 0.0} for i in range(30)}
    first = paired_bootstrap(a, b, "m", samples=2000)
    assert first == paired_bootstrap(a, b, "m", samples=2000)
    assert first is not None and first["low"] <= first["diff"] <= first["high"] and first["low"] > 0
    assert (first["wins"], first["losses"], first["n"]) == (20, 0, 30)
    assert paired_bootstrap(a, b, "missing") is None
