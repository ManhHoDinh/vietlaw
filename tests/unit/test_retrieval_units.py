from __future__ import annotations

import datetime as dt

import pytest

from vietlaw.eval.retrieval import score_ranking
from vietlaw.legal.citations import normalize, path_label, provision_path
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.lexical import query_terms
from vietlaw.retrieval.search import rrf
from vietlaw.retrieval.vector import temporal_filter


def test_rrf_rewards_agreement_between_rankings() -> None:
    scores = rrf({"lexical": ["a", "b", "c"], "vector": ["b", "a", "d"]}, k=60)
    assert set(scores) == {"a", "b", "c", "d"}
    assert scores["a"] == scores["b"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["a"] > scores["c"] > 0
    assert scores["c"] == scores["d"] == pytest.approx(1 / 63)


def test_query_terms_drop_function_words_and_weight_accent_free_forms() -> None:
    terms = {t.term: t.weight for t in query_terms("Người lao động được nghỉ bao nhiêu ngày?")}
    assert "được" not in terms and "bao" not in terms and "nhiêu" not in terms
    assert terms["nghỉ"] == 1.0
    assert terms["nghi"] == pytest.approx(0.3)  # accent-free form: a weak extra match, not an equal one
    unaccented = {t.term: t.weight for t in query_terms("nghi phep bao nhieu ngay")}
    assert unaccented["nghi"] == 1.0  # the user typed without accents: full weight
    assert query_terms("và của là") == []


def test_query_terms_are_safe_for_tsquery() -> None:
    # Only \w+ tokens survive, so tsquery operators in user input cannot change the query's structure.
    terms = [t.term for t in query_terms("lao & động | !nghỉ <-> (phép)")]
    assert all(term.isalnum() for term in terms)


def test_citation_labels_and_paths() -> None:
    assert provision_path("113", "1", "A") == "dieu-113/khoan-1/diem-a"
    assert path_label("dieu-113/khoan-1/diem-a") == "Điểm a khoản 1 Điều 113"
    assert path_label("dieu-35") == "Điều 35"
    assert path_label("phu-luc~2") == "Phụ lục"
    assert normalize("Điều 113 BLLĐ") == "dieu 113 bo luat lao dong"
    assert normalize("Luật BHXH") == "luat bao hiem xa hoi"


def test_temporal_filter_excludes_future_and_closed_versions() -> None:
    query_filter = temporal_filter(dt.date(2025, 6, 30), ["luat"], None)
    assert query_filter is not None and query_filter.must is not None
    rendered = str(query_filter.must)
    assert "valid_from" in rendered and "valid_to" in rendered and "is_empty" in rendered
    assert temporal_filter(None, None, None) is None


def test_hashing_embedder_is_deterministic_and_normalized() -> None:
    embedder = HashingEmbedder(dimension=32)
    first, second = embedder.encode(["nghỉ hằng năm", "nghi hang nam"], prompt_name="query")
    assert first == second  # accent-insensitive by construction
    assert sum(x * x for x in first) == pytest.approx(1.0)


def test_ranking_metrics() -> None:
    relevant = {"a": 2, "b": 1}
    perfect = score_ranking(["a", "b", "x"], relevant)
    assert perfect["hit@1"] == 1.0 and perfect["mrr@10"] == 1.0 and perfect["ndcg@10"] == pytest.approx(1.0)
    late = score_ranking(["x", "y", "a"], relevant)
    assert late["hit@1"] == 0.0 and late["hit@3"] == 1.0 and late["mrr@10"] == pytest.approx(1 / 3)
    assert late["recall@10"] == 0.5
    assert score_ranking(["b"], relevant)["hit@10"] == 0.0  # grade-1 context alone is not a hit


def test_paths_overlap_is_segment_aware() -> None:
    from vietlaw.retrieval.search import paths_overlap

    assert paths_overlap("dieu-113/khoan-1", "dieu-113")
    assert paths_overlap("dieu-113", "dieu-113/khoan-1/diem-a")
    assert paths_overlap("dieu-113/khoan-1", "dieu-113/khoan-1")
    assert not paths_overlap("dieu-113/khoan-10", "dieu-113/khoan-1")
    assert not paths_overlap("dieu-11", "dieu-113")
