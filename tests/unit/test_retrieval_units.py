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


def test_official_listing_titles_and_keyword_ranking() -> None:
    from vietlaw.agent.official import rank_entries
    from vietlaw.sources.congbao import parse_listing_entries

    page = (
        '<a href="/van-ban/a-1.htm">Luật số 1/2026/QH16 luật <b>Bảo hiểm</b> xã hội</a>'
        '<a href="/van-ban/a-1.htm#print">In</a>'
        '<a href="/van-ban/b-2.htm">Luật số 2/2026/QH16 luật Đất đai</a>'
    )
    entries = parse_listing_entries(page)
    assert entries == [
        ("https://congbao.chinhphu.vn/van-ban/a-1.htm", "Luật số 1/2026/QH16 luật Bảo hiểm xã hội"),
        ("https://congbao.chinhphu.vn/van-ban/b-2.htm", "Luật số 2/2026/QH16 luật Đất đai"),
    ]
    assert [t for _, t in rank_entries(entries, ["bao hiem xa hoi"])] == ["Luật số 1/2026/QH16 luật Bảo hiểm xã hội"]
    assert rank_entries(entries, ["thuế"]) == []


def test_anthropic_settings_add_fallbacks_only_where_supported() -> None:
    from vietlaw.agent.research import model_settings_for
    from vietlaw.config import Settings

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    sonnet = dict(model_settings_for(settings, "anthropic:claude-sonnet-5-5"))
    assert sonnet["extra_body"] == {"fallbacks": "default"}
    assert sonnet["anthropic_betas"] == ["server-side-fallback-2026-07-01"]
    assert sonnet["anthropic_effort"] == "medium"
    haiku = dict(model_settings_for(settings, "anthropic:claude-haiku-5-5"))
    assert "extra_body" not in haiku  # no server-side fallback for Haiku
    other = dict(model_settings_for(settings, "openai:some-model"))
    assert set(other) == {"max_tokens", "parallel_tool_calls"}
    assert sonnet["parallel_tool_calls"] is False and other["parallel_tool_calls"] is False
    parallel = settings.model_copy(update={"agent_parallel_tool_calls": True})
    assert dict(model_settings_for(parallel, "openai:some-model"))["parallel_tool_calls"] is True


def test_explicit_anthropic_key_builds_a_provider_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai.models.anthropic import AnthropicModel

    from vietlaw.agent.research import resolve_model
    from vietlaw.config import Settings

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # No key: the SDK-built client resolves credentials (API key, auth token, or `ant auth login` profile).
    keyless = resolve_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue]
    assert isinstance(keyless, AnthropicModel) and keyless.model_name == "claude-sonnet-5-5"
    assert resolve_model(Settings(_env_file=None, llm_model="openai:gpt-x")) == "openai:gpt-x"  # pyright: ignore[reportCallIssue]
    from pydantic import SecretStr
    from pydantic_ai.models.openai import OpenAIChatModel

    endpoint = {"llm_model": "openai:vietlaw-llm", "llm_base_url": "https://example.test/v1"}
    hosted = resolve_model(
        Settings(_env_file=None).model_copy(update={**endpoint, "llm_api_key": SecretStr("k")})  # pyright: ignore[reportCallIssue]
    )
    assert isinstance(hosted, OpenAIChatModel) and hosted.model_name == "vietlaw-llm"
    assert str(hosted.base_url).rstrip("/") == "https://example.test/v1"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    model = resolve_model(Settings(_env_file=None))  # pyright: ignore[reportCallIssue]
    assert isinstance(model, AnthropicModel) and model.model_name == "claude-sonnet-5-5"
    assert "test-key-not-real" not in repr(Settings(_env_file=None))  # pyright: ignore[reportCallIssue]
