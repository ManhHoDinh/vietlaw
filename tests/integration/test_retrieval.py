"""Index build, release, and search end to end: Postgres for chunks and lexical search, an in-memory Qdrant for
vectors, and a deterministic hashing embedder instead of the real model (fast and reproducible)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
import sqlalchemy as sa
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW, TODAY, raw_input
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import IndexStatus
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService
from vietlaw.legal.citations import CitationStatus, resolve_citations
from vietlaw.retrieval.embedding import HashingEmbedder
from vietlaw.retrieval.index import build_index, release_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.retrieval.search import NoIndexError, Retriever, SearchMode, SearchRequest
from vietlaw.sources.registry import ensure_default_sources

pytestmark = pytest.mark.integration


@pytest.fixture
def qdrant() -> Iterator[QdrantClient]:
    client = QdrantClient(":memory:")
    yield client
    client.close()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, qdrant_collection_prefix="test_chunks", qdrant_production_alias="test_prod")  # pyright: ignore[reportCallIssue]


@pytest.fixture
def corpus(db_session: Session, tmp_path: Path) -> Session:
    ensure_default_sources(db_session)
    service = IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY)
    service.ingest(raw_input(OLD_LAW), actor="test")
    service.ingest(raw_input(NEW_LAW), actor="test")
    db_session.commit()
    clear_stats_cache()
    return db_session


def _released(session: Session, qdrant: QdrantClient, settings: Settings) -> str:
    report = build_index(session, qdrant, HashingEmbedder(), settings, actor="test")
    release_index(session, qdrant, settings, report.index_version_id, actor="test")
    session.commit()
    return report.index_version_id


def _retriever(session: Session, qdrant: QdrantClient | None, embedder: HashingEmbedder | None = None) -> Retriever:
    return Retriever(session, qdrant=qdrant, embedder=embedder or HashingEmbedder(), today=TODAY)


def test_search_without_released_index_fails_clearly(corpus: Session, qdrant: QdrantClient) -> None:
    with pytest.raises(NoIndexError):
        _retriever(corpus, qdrant).search(SearchRequest("nghỉ"))


def test_build_release_and_incremental_rebuild(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    first = build_index(corpus, qdrant, HashingEmbedder(), settings, actor="test")
    assert first.chunks == 4 and first.encoded == 4 and first.reused == 0  # 2 articles x 2 versions
    release_index(corpus, qdrant, settings, first.index_version_id, actor="test")
    corpus.commit()

    second = build_index(corpus, qdrant, HashingEmbedder(), settings, actor="test",
                         parent_index_version_id=first.index_version_id)  # fmt: skip
    assert (second.encoded, second.reused) == (0, 4)  # unchanged text is never re-embedded
    release_index(corpus, qdrant, settings, second.index_version_id, actor="test")
    corpus.commit()

    statuses = dict(corpus.execute(sa.select(m.IndexVersion.id, m.IndexVersion.status)).all())
    assert statuses == {first.index_version_id: IndexStatus.RETIRED, second.index_version_id: IndexStatus.RELEASED}
    alias = next(a for a in qdrant.get_aliases().aliases if a.alias_name == "test_prod")
    assert alias.collection_name == second.collection_name

    # Rolling back is releasing the earlier build again.
    release_index(corpus, qdrant, settings, first.index_version_id, actor="test")
    corpus.commit()
    alias = next(a for a in qdrant.get_aliases().aliases if a.alias_name == "test_prod")
    assert alias.collection_name == first.collection_name


@pytest.mark.parametrize("mode", [SearchMode.LEXICAL, SearchMode.VECTOR, SearchMode.HYBRID])
def test_default_search_answers_with_the_law_in_force_today(
    corpus: Session, qdrant: QdrantClient, settings: Settings, mode: SearchMode
) -> None:
    _released(corpus, qdrant, settings)
    response = _retriever(corpus, qdrant).search(SearchRequest("thời gian nghỉ ngày", mode=mode, top_k=5))
    assert response.as_of == TODAY
    assert response.hits, mode
    assert {hit.version_id for hit in response.hits} == {"ver:2-2020-qh14:2021-01-01"}
    assert response.hits[0].provision_id == "ver:2-2020-qh14:2021-01-01#dieu-1"


def test_as_of_and_history(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    _released(corpus, qdrant, settings)
    retriever = _retriever(corpus, qdrant)
    past = retriever.search(SearchRequest("thời gian nghỉ ngày", as_of=dt.date(2015, 1, 1), top_k=5))
    assert {hit.version_id for hit in past.hits} == {"ver:1-2010-qh12:2011-01-01"}
    assert "12 ngày" in past.hits[0].text
    before_any = retriever.search(SearchRequest("thời gian nghỉ ngày", as_of=dt.date(2005, 1, 1)))
    assert before_any.hits == []
    every = retriever.search(SearchRequest("thời gian nghỉ ngày", include_history=True, top_k=10))
    assert {hit.version_id for hit in every.hits} == {"ver:1-2010-qh12:2011-01-01", "ver:2-2020-qh14:2021-01-01"}


def test_exact_citation_is_pinned_first(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    _released(corpus, qdrant, settings)
    response = _retriever(corpus, qdrant).search(SearchRequest("Điều 2 Luật Thử nghiệm"))
    assert response.citations[0].status is CitationStatus.RESOLVED
    assert response.hits[0].provision_id == "ver:2-2020-qh14:2021-01-01#dieu-2"
    assert "citation" in response.hits[0].sources
    assert response.hits[0].label == "Điều 2 Luật Thử nghiệm (2/2020/QH14)"


def test_citation_disambiguation_by_date_year_or_candidates(corpus: Session) -> None:
    # Both test laws are titled "Luật Thử nghiệm".
    [citation] = resolve_citations(corpus, "Điều 1 Luật Thử nghiệm", as_of=dt.date(2021, 1, 1))
    assert citation.status is CitationStatus.RESOLVED  # only the 2020 law is in force on that day
    assert citation.candidates[0].document_number == "2/2020/QH14"
    [by_year] = resolve_citations(corpus, "Điều 1 Luật Thử nghiệm năm 2010", as_of=dt.date(2021, 1, 1))
    assert by_year.candidates[0].document_number == "1/2010/QH12"  # explicit year wins, flagged by reason
    assert "no version in force" in by_year.candidates[0].reason
    # Before either law existed, nothing decides between them: both come back as candidates.
    [ambiguous] = resolve_citations(corpus, "Điều 1 Luật Thử nghiệm", as_of=dt.date(2005, 1, 1))
    assert ambiguous.status is CitationStatus.AMBIGUOUS
    assert {c.document_number for c in ambiguous.candidates} == {"1/2010/QH12", "2/2020/QH14"}


def test_search_degrades_to_lexical_without_vectors(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    _released(corpus, qdrant, settings)
    response = Retriever(corpus, qdrant=None, embedder=None, today=TODAY).search(SearchRequest("thời gian nghỉ"))
    assert response.hits
    assert response.degraded == ["vector search unavailable: no embedding model or vector store configured"]
    assert all(set(hit.sources) <= {"lexical", "citation"} for hit in response.hits)


def test_accent_free_query_finds_accented_text(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    _released(corpus, qdrant, settings)
    response = _retriever(corpus, qdrant).search(SearchRequest("thoi gian nghi", mode=SearchMode.LEXICAL))
    assert response.hits and response.hits[0].provision_id.endswith("#dieu-1")


def test_citation_outside_the_search_date_is_reported_but_not_pinned(
    corpus: Session, qdrant: QdrantClient, settings: Settings
) -> None:
    _released(corpus, qdrant, settings)
    # The 2020 law is named explicitly (by year) but was not in force in 2015.
    response = _retriever(corpus, qdrant).search(
        SearchRequest("Điều 2 Luật Thử nghiệm năm 2020", as_of=dt.date(2015, 1, 1), top_k=5)
    )
    assert response.citations[0].candidates[0].document_number == "2/2020/QH14"
    assert all("citation" not in hit.sources for hit in response.hits)
    assert {hit.version_id for hit in response.hits} <= {"ver:1-2010-qh12:2011-01-01"}


def test_citation_pin_respects_work_filter(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    _released(corpus, qdrant, settings)
    response = _retriever(corpus, qdrant).search(
        SearchRequest("Điều 2 Luật Thử nghiệm", work_ids=["work:1-2010-qh12"], include_history=True)
    )
    assert all("citation" not in hit.sources for hit in response.hits)
    assert {hit.work_id for hit in response.hits} == {"work:1-2010-qh12"}


class _FailingEmbedder(HashingEmbedder):
    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[list[float]]:
        raise RuntimeError("model crashed")


def test_failed_build_leaves_no_collection_behind(corpus: Session, qdrant: QdrantClient, settings: Settings) -> None:
    with pytest.raises(RuntimeError, match="model crashed"):
        build_index(corpus, qdrant, _FailingEmbedder(), settings, actor="test")
    corpus.rollback()
    assert [c.name for c in qdrant.get_collections().collections if c.name.startswith("test_chunks")] == []
    assert corpus.scalar(sa.select(sa.func.count()).select_from(m.IndexVersion)) == 0


def test_provisions_in_force_early_are_searchable_from_their_own_date(
    db_session: Session, qdrant: QdrantClient, settings: Settings, tmp_path: Path
) -> None:
    from tests.integration.test_compare import SPLIT_LAW

    ensure_default_sources(db_session)
    IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY).ingest(raw_input(SPLIT_LAW), actor="test")
    db_session.commit()
    clear_stats_cache()
    _released(db_session, qdrant, settings)
    retriever = _retriever(db_session, qdrant)
    version = "ver:7-2026-qh16:2027-03-01"

    def found(day: dt.date, mode: SearchMode) -> list[str]:
        request = SearchRequest("Quy định này có hiệu lực sớm hơn", as_of=day, mode=mode, use_citations=False)
        return [hit.version_id for hit in retriever.search(request).hits]

    for mode in (SearchMode.LEXICAL, SearchMode.VECTOR):
        assert version not in found(dt.date(2026, 12, 31), mode)  # before any of it applies
        assert version in found(dt.date(2027, 1, 15), mode)  # only khoản 1 Điều 1 applies
        assert version in found(dt.date(2027, 3, 1), mode)  # all of it applies

    request = SearchRequest("Quy định này có hiệu lực sớm hơn", as_of=dt.date(2027, 1, 15), mode=SearchMode.LEXICAL)
    [hit] = [h for h in retriever.search(request).hits if h.version_id == version]
    assert hit.early_from == dt.date(2027, 1, 1) and hit.valid_from == dt.date(2027, 3, 1)
    # The effectivity article holds no early provision, so it stays out until the law starts.
    effectivity = SearchRequest("Điều khoản thi hành hiệu lực", as_of=dt.date(2027, 1, 15), mode=SearchMode.LEXICAL)
    assert all("dieu-2" not in h.provision_id for h in retriever.search(effectivity).hits)


LATE_LAW = """QUỐC HỘI
Luật số: 8/2026/QH16
LUẬT
THỬ NGHIỆM HIỆU LỰC MUỘN
Căn cứ Hiến pháp;
Điều 1. Quy định chung
1. Quy định chung về chế độ trợ cấp áp dụng ngay khi Luật có hiệu lực.
2. Quy định về chế độ trợ cấp bổ sung có hiệu lực muộn hơn phần còn lại.
Điều 2. Chế độ trợ cấp mới
1. Người lao động được hưởng chế độ trợ cấp mới theo quy định của Chính phủ.
Điều 3. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2027, trừ quy định tại khoản 2 Điều này.
2. Khoản 2 Điều 1 và Điều 2 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2028.
Luật này đã được Quốc hội thông qua ngày 24 tháng 8 năm 2026.
"""


def test_provisions_in_force_late_are_left_out_until_their_date(
    db_session: Session, qdrant: QdrantClient, settings: Settings, tmp_path: Path
) -> None:
    ensure_default_sources(db_session)
    IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY).ingest(raw_input(LATE_LAW), actor="test")
    db_session.commit()
    clear_stats_cache()
    _released(db_session, qdrant, settings)
    retriever = _retriever(db_session, qdrant)
    version = "ver:8-2026-qh16:2027-03-01"

    def hits(day: dt.date, mode: SearchMode) -> dict[str, list[tuple[str, dt.date]]]:
        request = SearchRequest("chế độ trợ cấp mới", as_of=day, mode=mode, use_citations=False)
        return {
            h.provision_id: [(p.path, p.effective_from) for p in h.not_yet_in_force]
            for h in retriever.search(request).hits
            if h.version_id == version
        }

    for mode in (SearchMode.LEXICAL, SearchMode.VECTOR):
        before = hits(dt.date(2027, 6, 1), mode)
        assert f"{version}#dieu-2" not in before  # nothing in Điều 2 applies yet
        assert before[f"{version}#dieu-1"] == [("dieu-1/khoan-2", dt.date(2028, 1, 1))]  # partly in force
        after = hits(dt.date(2028, 1, 1), mode)
        assert after[f"{version}#dieu-2"] == [] and after[f"{version}#dieu-1"] == []


def test_search_degrades_to_lexical_when_qdrant_is_down(
    corpus: Session, qdrant: QdrantClient, settings: Settings
) -> None:
    """Master prompt §16 'vector database unavailable': Qdrant unreachable at query time, not just unconfigured."""
    _released(corpus, qdrant, settings)
    # Nothing listens on the discard port.
    down = QdrantClient(url="http://127.0.0.1:9", timeout=1, check_compatibility=False)
    try:
        response = _retriever(corpus, down).search(SearchRequest("thời gian nghỉ"))
    finally:
        down.close()
    assert response.hits
    assert len(response.degraded) == 1 and response.degraded[0].startswith("vector search failed:")
    assert all(set(hit.sources) <= {"lexical", "citation"} for hit in response.hits)
