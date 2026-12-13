"""The M4 retrieval pipeline end to end on a small synthetic corpus (not real law).

Postgres for chunks, lexical search and the ontology; an in-memory Qdrant; the deterministic hashing embedder.
The corpus: two versions of "Luật Thử nghiệm" (2010, replaced in 2021), a decree detailing the 2020 law, and a law
promulgated but not in force until 2031. Documents go through the grounding pipeline, so citations are resolved.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.grounding.pipeline import GroundingPipeline
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.entities import clear_entity_cache
from vietlaw.retrieval.evidence import TemporalStatus
from vietlaw.retrieval.fusion import FusionMethod
from vietlaw.retrieval.graph import GraphConfig, GraphExpander, clear_alignment_cache
from vietlaw.retrieval.index import build_index, release_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.retrieval.pipeline import PRESETS, PipelineConfig, RetrievalPipeline, RetrievalRequest
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

pytestmark = pytest.mark.integration
TODAY = dt.date(2026, 11, 28)
OLD_V = "ver:1-2010-qh12:2011-01-01"
NEW_V = "ver:2-2020-qh14:2021-01-01"
DECREE_V = "ver:5-2021-nd-cp:2021-03-01"
FUTURE_V = "ver:3-2030-qh15:2031-01-01"

OLD = """\
QUỐC HỘI
Luật số: 1/2010/QH12
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Điều 1. Thời gian nghỉ
Người làm thử được nghỉ 12 ngày trong một năm.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2011.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2010.
"""

NEW = """\
QUỐC HỘI
Luật số: 2/2020/QH14
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Điều 1. Giải thích từ ngữ
Trong Luật này, các từ ngữ dưới đây được hiểu như sau:
1. Người làm thử là người làm việc theo thỏa thuận thử nghiệm với đơn vị.
2. Ngày nghỉ bù là ngày nghỉ thay cho ngày đã làm thêm.
Điều 2. Thời gian nghỉ
1. Người làm thử được nghỉ 14 ngày trong một năm.
2. Người làm thử làm việc ban đêm được nghỉ thêm theo quy định tại Điều 3 của Luật này.
Điều 3. Nghỉ thêm
Người làm thử làm việc ban đêm được nghỉ thêm 02 ngày, theo cách tính tại Điều 2 và Điều 4 của Luật này.
Điều 4. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2021.
2. Luật Thử nghiệm số 1/2010/QH12 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành.
Luật này đã được Quốc hội thông qua ngày 20 tháng 11 năm 2020.
"""

DECREE = """\
CHÍNH PHỦ
Số: 5/2021/NĐ-CP
NGHỊ ĐỊNH
Quy định chi tiết và hướng dẫn thi hành một số điều của Luật Thử nghiệm
Căn cứ Luật Thử nghiệm số 2/2020/QH14;
Điều 1. Cách tính ngày nghỉ
Ngày nghỉ quy định tại khoản 1 Điều 2 của Luật số 2/2020/QH14 được tính theo ngày làm việc của người làm thử.
Điều 2. Hiệu lực thi hành
Nghị định này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2021.
Nghị định này được ban hành ngày 15 tháng 01 năm 2021.
"""

FUTURE = """\
QUỐC HỘI
Luật số: 3/2030/QH15
LUẬT
TƯƠNG LAI
Căn cứ Hiến pháp;
Điều 1. Thời gian nghỉ dài hạn
Người làm thử được nghỉ 20 ngày trong một năm.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2031.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2030.
"""


def _raw(text: str, name: str) -> RawInput:
    url = f"https://example.test/{name}"
    return RawInput(MANUAL_SOURCE_ID, [RawPart(text.encode(), MediaType.TEXT, f"{name}.txt", url)], source_url=url)


@pytest.fixture
def qdrant() -> Iterator[QdrantClient]:
    client = QdrantClient(":memory:")
    yield client
    client.close()


@pytest.fixture
def corpus(db_session: Session, tmp_path: Path, qdrant: QdrantClient) -> Session:
    ensure_default_sources(db_session)
    pipeline = GroundingPipeline(db_session, RawStore(tmp_path / "raw"), today=TODAY)
    for name, text in (("old", OLD), ("new", NEW), ("decree", DECREE), ("future", FUTURE)):
        report = pipeline.run(_raw(text, name), actor="test")
        assert report.stored is not None, report.issues
    db_session.commit()
    clear_stats_cache()
    clear_entity_cache()
    clear_alignment_cache()
    settings = Settings(_env_file=None, qdrant_collection_prefix="m4_chunks", qdrant_production_alias="m4_prod")  # pyright: ignore[reportCallIssue]
    built = build_index(db_session, qdrant, HashingEmbedder(), settings, actor="test")
    release_index(db_session, qdrant, settings, built.index_version_id, actor="test")
    db_session.commit()
    return db_session


def _pipeline(
    session: Session, qdrant: QdrantClient, config: PipelineConfig | None = None, reranker: object | None = None
) -> RetrievalPipeline:
    return RetrievalPipeline(session, qdrant=qdrant, embedder=HashingEmbedder(), config=config or PRESETS["R4"],
                             today=TODAY, reranker=reranker)  # type: ignore[arg-type]  # fmt: skip


def _get(session: Session, qdrant: QdrantClient, query: str, config: PipelineConfig | None = None, **kwargs: object):
    return _pipeline(session, qdrant, config).retrieve(RetrievalRequest(query, **kwargs))  # type: ignore[arg-type]


# --- citations and numbers ---------------------------------------------------------------------------------------
def test_exact_citation_is_first_with_the_cited_clause(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "khoản 1 Điều 2 Luật Thử nghiệm")
    top = result.evidence[0]
    assert top.provision_id == f"{NEW_V}#dieu-2"
    assert "citation" in top.retrieval.methods
    assert top.passages[0].provision_id == f"{NEW_V}#dieu-2/khoan-1" and top.passages[0].reason == "cited"
    assert (top.article, top.temporal.status) == ("2", TemporalStatus.IN_FORCE)


def test_document_number_names_an_old_law_which_is_labelled_not_in_force(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Luật số 1/2010/QH12 quy định thời gian nghỉ thế nào?")
    assert [c.method.value for m in result.entities.mentions for c in m.candidates] == ["exact_number"]
    old = next(e for e in result.evidence if e.version_id == OLD_V)
    assert old.temporal.status is TemporalStatus.NO_LONGER_IN_FORCE
    assert "2/2020/QH14" in old.temporal.explanation  # names what ended it
    # Without entity resolution the old law cannot come back: the date filter excludes it.
    plain = _get(corpus, qdrant, "Luật số 1/2010/QH12 quy định thời gian nghỉ thế nào?", PRESETS["R1"])
    assert all(e.version_id != OLD_V for e in plain.evidence)


def test_title_with_year_or_cue_selects_the_version(corpus: Session, qdrant: QdrantClient) -> None:
    by_year = _get(corpus, qdrant, "Luật Thử nghiệm năm 2010 quy định nghỉ bao nhiêu ngày?")
    assert by_year.entities.works == ["work:1-2010-qh12"]
    old_cue = _get(corpus, qdrant, "Luật Thử nghiệm cũ quy định nghỉ bao nhiêu ngày?")
    assert old_cue.entities.works == ["work:1-2010-qh12"]
    current = _get(corpus, qdrant, "Luật Thử nghiệm quy định nghỉ bao nhiêu ngày?")
    assert current.entities.works == ["work:2-2020-qh14"]  # shared title: the one in force today


def test_implementing_decree_is_resolved_from_the_law(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Nghị định hướng dẫn Luật Thử nghiệm về cách tính ngày nghỉ")
    methods = {c.work_id: c.method.value for m in result.entities.mentions for c in m.candidates}
    assert methods.get("work:5-2021-nd-cp") == "implements"
    assert result.evidence[0].version_id == DECREE_V


# --- temporal ----------------------------------------------------------------------------------------------------
def test_default_date_today_and_history(corpus: Session, qdrant: QdrantClient) -> None:
    today = _get(corpus, qdrant, "người làm thử được nghỉ bao nhiêu ngày", PRESETS["R2"])
    assert today.scope.mode == "applicable" and today.scope.date == TODAY and today.scope.basis == "today"
    assert {e.version_id for e in today.evidence} <= {NEW_V, DECREE_V}  # not the replaced or the future law
    past = _get(corpus, qdrant, "người làm thử được nghỉ bao nhiêu ngày", PRESETS["R2"], as_of=dt.date(2015, 1, 1))
    assert {e.version_id for e in past.evidence} == {OLD_V}
    history = _get(corpus, qdrant, "người làm thử được nghỉ bao nhiêu ngày", PRESETS["R2"], include_history=True)
    assert {OLD_V, NEW_V, FUTURE_V} <= {e.version_id for e in history.evidence}
    assert all(e.temporal.status is TemporalStatus.NOT_CHECKED for e in history.evidence)


def test_date_written_in_the_question_decides(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Vào năm 2015, người làm thử được nghỉ bao nhiêu ngày?")
    assert (result.scope.date, result.scope.basis) == (dt.date(2015, 12, 31), "question")
    assert result.evidence[0].version_id == OLD_V
    assert result.evidence[0].temporal.status is TemporalStatus.IN_FORCE
    # A fact date given with the request wins over today.
    fact = _get(corpus, qdrant, "người làm thử được nghỉ bao nhiêu ngày", fact_date=dt.date(2012, 5, 1))
    assert fact.scope.basis == "fact_date" and fact.evidence[0].version_id == OLD_V


def test_change_question_retrieves_both_versions(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Thời gian nghỉ thay đổi thế nào giữa năm 2015 và năm 2022?")
    assert result.scope.mode == "change" and result.scope.dates == [dt.date(2015, 12, 31), dt.date(2022, 12, 31)]
    versions = {e.version_id for e in result.evidence[:5]}
    assert {OLD_V, NEW_V} <= versions
    old = next(e for e in result.evidence if e.version_id == OLD_V)
    assert old.temporal.applicable_on == [dt.date(2015, 12, 31)]


def test_not_yet_effective_law_is_excluded_unless_named(corpus: Session, qdrant: QdrantClient) -> None:
    unnamed = _get(corpus, qdrant, "người làm thử được nghỉ 20 ngày", PRESETS["R2"])
    assert all(e.version_id != FUTURE_V for e in unnamed.evidence)
    named = _get(corpus, qdrant, "Luật Tương lai quy định thời gian nghỉ dài hạn thế nào?")
    future = next(e for e in named.evidence if e.version_id == FUTURE_V)
    assert future.temporal.status is TemporalStatus.NOT_YET_IN_FORCE
    assert "takes effect 2031-01-01" in future.temporal.explanation


def test_plain_rag_without_the_temporal_filter_mixes_versions(corpus: Session, qdrant: QdrantClient) -> None:
    config = PRESETS["R1"].with_(temporal_filter=False)
    result = _get(corpus, qdrant, "người làm thử được nghỉ bao nhiêu ngày", config)
    assert {OLD_V, NEW_V} <= {e.version_id for e in result.evidence}
    assert result.scope.mode == "history"


# --- ontology, definitions, ambiguity ---------------------------------------------------------------------------
def test_definition_question_returns_the_defining_clause(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Người làm thử là gì?")
    top = result.evidence[0]
    assert top.provision_id == f"{NEW_V}#dieu-1"
    assert top.passages[0].provision_id == f"{NEW_V}#dieu-1/khoan-1" and top.passages[0].reason == "definition"
    assert "ontology" in top.retrieval.methods


def test_bare_article_reference_returns_every_applicable_candidate(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Điều 1 quy định gì?")
    notes = next(t for t in result.trace if t.stage == "ontology_lists").details
    assert set(notes["bare_article"]) == {f"{NEW_V}#dieu-1", f"{DECREE_V}#dieu-1"}  # not the old or future law
    assert {e.provision_id for e in result.evidence[:2]} == {f"{NEW_V}#dieu-1", f"{DECREE_V}#dieu-1"}


def test_unknown_provision_is_reported_not_invented(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "Điều 99 Luật Thử nghiệm quy định gì?")
    pins = next(t for t in result.trace if t.stage == "citation_pins").details
    assert pins["pinned"] == [] and any("provision_not_found" in n for n in pins["notes"])
    assert all("citation" not in e.retrieval.methods for e in result.evidence)


def test_hard_ontology_filter_restricts_to_the_named_work(corpus: Session, qdrant: QdrantClient) -> None:
    config = PRESETS["R3"].with_(ontology="hard")
    result = _get(corpus, qdrant, "Nghị định 5/2021/NĐ-CP quy định ngày nghỉ", config)
    assert {e.legal_work_id for e in result.evidence} == {"work:5-2021-nd-cp"}


# --- graph expansion --------------------------------------------------------------------------------------------
def test_graph_expansion_is_bounded_and_explained(corpus: Session) -> None:
    statuses = ("validated", "structural", "candidate")
    seeds: Sequence[tuple[str, float]] = [(f"{NEW_V}#dieu-3", 1.0)]
    wide = GraphExpander(corpus, GraphConfig(budget=5, per_seed=5, statuses=statuses)).expand(
        seeds, applicable=lambda v: v == NEW_V
    )
    assert {n.article_id for n in wide.neighbours} == {f"{NEW_V}#dieu-2", f"{NEW_V}#dieu-4"}
    assert all(n.reason == "cites" and n.score == 0.5 for n in wide.neighbours)
    narrow = GraphExpander(corpus, GraphConfig(budget=1, per_seed=5, statuses=statuses)).expand(
        seeds, applicable=lambda v: v == NEW_V
    )
    assert len(narrow.neighbours) == 1 and narrow.dropped_budget == 1
    blocked = GraphExpander(corpus, GraphConfig(statuses=statuses)).expand(seeds, applicable=lambda v: False)
    assert blocked.neighbours == [] and blocked.dropped_not_applicable >= 2


def test_graph_finds_the_decree_detailing_a_law_article(corpus: Session) -> None:
    config = GraphConfig(statuses=("validated", "structural", "candidate"))
    report = GraphExpander(corpus, config).expand([(f"{NEW_V}#dieu-2", 1.0)], applicable=lambda v: True)
    assert (f"{DECREE_V}#dieu-1", "cited_by") in {(n.article_id, n.reason) for n in report.neighbours}


def test_graph_lineage_links_old_and_new_versions(corpus: Session) -> None:
    report = GraphExpander(corpus, GraphConfig(kinds=("lineage",))).expand(
        [(f"{OLD_V}#dieu-1", 1.0)], applicable=lambda v: True
    )
    assert [(n.article_id, n.reason) for n in report.neighbours] == [(f"{NEW_V}#dieu-2", "lineage")]


# --- fusion, reranking, evidence, empty -------------------------------------------------------------------------
def test_fusion_methods_and_trace(corpus: Session, qdrant: QdrantClient) -> None:
    for method in FusionMethod:
        config = PRESETS["R1"].with_(fusion=method)
        result = _get(corpus, qdrant, "được nghỉ thêm 02 ngày", config)
        fusion = next(t for t in result.trace if t.stage == "fusion").details
        assert fusion["method"] == method.value and set(fusion["lists"]) == {"lexical@2026-11-28", "vector@2026-11-28"}
        assert result.evidence[0].provision_id == f"{NEW_V}#dieu-3"
    stages = [t.stage for t in result.trace]  # pyright: ignore[reportPossiblyUnboundVariable]
    assert stages[:3] == ["analysis", "temporal_scope", "entities"] and stages[-1] == "evidence"


class _ReverseReranker:
    name = "reverse"

    def __init__(self) -> None:
        self.calls = 0

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls += 1
        return [float(i) for i in range(len(passages))]  # later candidates score higher


def test_reranker_reorders_but_never_moves_a_pinned_citation(corpus: Session, qdrant: QdrantClient) -> None:
    reranker = _ReverseReranker()
    query = "khoản 1 Điều 2 Luật Thử nghiệm người làm thử nghỉ"
    base = _pipeline(corpus, qdrant, PRESETS["R4"]).retrieve(RetrievalRequest(query))
    reranked = _pipeline(corpus, qdrant, PRESETS["R5"], reranker).retrieve(RetrievalRequest(query))
    assert reranker.calls == 1
    assert reranked.evidence[0].provision_id == base.evidence[0].provision_id == f"{NEW_V}#dieu-2"
    rest_before = [e.provision_id for e in base.evidence[1:]]
    rest_after = [e.provision_id for e in reranked.evidence[1:]]
    assert rest_after == list(reversed(rest_before))
    assert all("rerank" in e.retrieval.methods for e in reranked.evidence[1:])
    assert reranked.evidence[1].retrieval.rerank_score is not None
    off = _pipeline(corpus, qdrant, PRESETS["R4"], reranker).retrieve(RetrievalRequest(query))
    assert reranker.calls == 1 and next(t for t in off.trace if t.stage == "rerank").enabled is False


def test_evidence_carries_identity_time_source_and_provenance(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "khoản 1 Điều 2 Luật Thử nghiệm")
    item = result.evidence[0]
    assert (item.legal_work_id, item.document_id, item.version_id) == (
        "work:2-2020-qh14", "doc:manual:2-2020-qh14", NEW_V,
    )  # fmt: skip
    assert item.document_number == "2/2020/QH14" and item.title == "Luật Thử nghiệm"
    assert item.issuing_authority == "QUỐC HỘI" and item.document_type == "luat"
    assert (item.version_valid_from, item.version_valid_to) == (dt.date(2021, 1, 1), None)
    assert item.effective_from == dt.date(2021, 1, 1) and item.heading == "Thời gian nghỉ"
    assert "14 ngày" in item.text
    assert item.provenance.source_url == "https://example.test/new" and item.provenance.raw_hash
    assert item.provenance.chunk_ids and item.provenance.index_version_id == result.index_version_id
    assert item.provenance.embedding_model_version == "hashing-v1-64"
    assert item.retrieval.ranks and item.label.startswith("Điều 2 Luật Thử nghiệm")


def test_empty_query_returns_no_evidence(corpus: Session, qdrant: QdrantClient) -> None:
    result = _get(corpus, qdrant, "??? !!!", PRESETS["R3"].with_(dense=False))
    assert result.evidence == [] and result.degraded == []


def test_missing_vector_store_degrades_to_lexical(corpus: Session) -> None:
    pipeline = RetrievalPipeline(corpus, qdrant=None, embedder=None, config=PRESETS["R3"], today=TODAY)
    result = pipeline.retrieve(RetrievalRequest("người làm thử nghỉ thêm ban đêm"))
    assert result.degraded and result.evidence[0].provision_id == f"{NEW_V}#dieu-3"


def test_retrieve_endpoint(corpus: Session, qdrant: QdrantClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from vietlaw.api import retrieve as retrieve_api
    from vietlaw.api.deps import get_db
    from vietlaw.api.main import create_app

    monkeypatch.setattr(retrieve_api, "get_qdrant", lambda settings: qdrant)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    monkeypatch.setattr(retrieve_api, "get_embedder", lambda settings: HashingEmbedder())  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    app = create_app()
    app.dependency_overrides[get_db] = lambda: corpus
    response = TestClient(app).post("/retrieve", json={"query": "khoản 1 Điều 2 Luật Thử nghiệm", "top_k": 3,
                                                        "as_of": TODAY.isoformat()})  # fmt: skip
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["evidence"][0]["provision_id"] == f"{NEW_V}#dieu-2"
    assert body["evidence"][0]["temporal"]["status"] == "in_force"
    assert body["scope"]["basis"] == "request" and body["trace"]


@pytest.mark.parametrize("mode", ["soft", "hard"])
def test_naming_an_old_and_a_new_version_scopes_both_evenly(corpus: Session, qdrant: QdrantClient, mode: str) -> None:
    config = PRESETS["R3"].with_(ontology=mode)
    result = _get(corpus, qdrant, "Luật Thử nghiệm 2010 và 2020 quy định thời gian nghỉ khác nhau thế nào?", config)
    assert set(result.entities.works) == {"work:1-2010-qh12", "work:2-2020-qh14"}
    runs = next(t for t in result.trace if t.stage == "retrieval").details["runs"]
    named = [r for r in runs if r.get("run") == "@works@named"]
    assert len(named) == 1 and set(named[0]["version_ids"]) >= {OLD_V, NEW_V}
    if mode == "hard":
        assert all(r.get("run") != "@named-version" for r in runs)  # no second vote for the old version
    top = {e.version_id for e in result.evidence[:3]}
    assert {OLD_V, NEW_V} <= top
