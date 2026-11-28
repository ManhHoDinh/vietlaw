"""Lexical retrieval: PostgreSQL full-text search for candidates, BM25 for ranking (FR-9).

PostgreSQL's ts_rank has no inverse document frequency, so on Vietnamese text (where syllables such as "người"
or "lao" are everywhere) it lets common words dominate. Full-text search with OR semantics is used for recall,
then the candidates are re-scored with BM25 using document frequencies of the same index version.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents, word_tokens
from vietlaw.retrieval.early import chunk_in_force_clause

_INDEX_ID = re.compile(r"^idx-\d+$")
_K1, _B = 1.2, 0.75
# Function syllables that carry no retrieval signal in questions ("bao nhiêu", "có được không", ...).
STOPWORDS = frozenset(
    [
        "là",
        "của",
        "và",
        "các",
        "có",
        "được",
        "cho",
        "trong",
        "với",
        "những",
        "này",
        "theo",
        "khi",
        "thì",
        "không",
        "một",
        "để",
        "đã",
        "sẽ",
        "đến",
        "từ",
        "về",
        "tại",
        "do",
        "bị",
        "như",
        "nào",
        "gì",
        "bao",
        "nhiêu",
        "hay",
        "hoặc",
        "nếu",
        "mà",
        "thế",
        "ra",
        "vào",
        "đó",
        "ai",
        "ở",
        "hiện",
        "nay",
        "ạ",
        "nhé",
        "vậy",
        "sao",
        "gồm",
    ]
)


def tokenize(text: str) -> list[str]:  # kept as the public name used by callers
    return word_tokens(text)


def has_diacritics(text: str) -> bool:
    return strip_accents(text) != text


@dataclass(frozen=True, slots=True)
class WeightedTerm:
    term: str
    weight: float


def query_terms(query: str) -> list[WeightedTerm]:
    """Accented terms match exactly. Their accent-free forms are added at reduced weight, so a query typed
    without diacritics still matches, while a correctly accented one is not diluted ("nghỉ" vs "nghị")."""
    tokens = [t for t in tokenize(query) if t not in STOPWORDS]
    accented = has_diacritics(query)
    weights: dict[str, float] = {}
    for token in tokens:
        weights[token] = max(weights.get(token, 0.0), 1.0)
        ascii_form = strip_accents(token)
        if ascii_form != token:
            weights[ascii_form] = max(weights.get(ascii_form, 0.0), 0.3 if accented else 1.0)
    return [WeightedTerm(term, weight) for term, weight in weights.items()]


@dataclass(slots=True)
class _Stats:
    documents: int
    average_length: float
    document_frequency: dict[str, int]


_stats_cache: dict[str, _Stats] = {}
_stats_lock = threading.Lock()


def _stats(session: Session, index_version_id: str) -> _Stats:
    if not _INDEX_ID.match(index_version_id):
        raise ValueError(f"invalid index version id {index_version_id!r}")
    with _stats_lock:
        cached = _stats_cache.get(index_version_id)
    if cached is not None:
        return cached  # an index version is immutable once built, so its statistics never change
    # ts_stat takes a query as text; the id is bound as a parameter and quoted by Postgres (quote_literal).
    statistics_sql = sa.text(
        "SELECT word, ndoc FROM ts_stat("
        "'SELECT c.search_vector FROM legal_chunks c JOIN index_version_chunks i ON i.chunk_id = c.id "
        "WHERE i.index_version_id = ' || quote_literal(:index_version_id))"
    )
    frequencies = dict(session.execute(statistics_sql, {"index_version_id": index_version_id}).all())
    totals = session.execute(
        sa.select(
            sa.func.count(), sa.func.avg(m.LegalChunk.token_count)
        )  # same length definition as scoring (bm25_length)
        .select_from(m.LegalChunk)
        .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
        .where(m.IndexVersionChunk.index_version_id == index_version_id)
    ).one()
    stats = _Stats(int(totals[0] or 0), float(totals[1] or 1.0), {str(k): int(v) for k, v in frequencies.items()})
    with _stats_lock:
        _stats_cache[index_version_id] = stats
    return stats


@dataclass(frozen=True, slots=True)
class LexicalHit:
    chunk_id: str
    score: float


def lexical_search(
    session: Session,
    query: str,
    *,
    index_version_id: str,
    as_of: dt.date | None,
    limit: int,
    document_types: list[str] | None = None,
    work_ids: list[str] | None = None,
    candidates: int = 400,
) -> list[LexicalHit]:
    terms = query_terms(query)
    if not terms:
        return []
    tsquery = " | ".join(term.term for term in terms)  # \w+ tokens only, so no tsquery syntax can be injected
    statement = (
        sa.select(m.LegalChunk.id, m.LegalChunk.embedding_text, m.LegalChunk.search_ascii)
        .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
        .join(m.LegalWork, m.LegalWork.id == m.LegalVersion.legal_work_id)
        .where(
            m.IndexVersionChunk.index_version_id == index_version_id,
            m.LegalChunk.search_vector.op("@@")(sa.func.to_tsquery(sa.literal_column("'simple'::regconfig"), tsquery)),
        )
        .order_by(
            sa.func.ts_rank_cd(
                m.LegalChunk.search_vector, sa.func.to_tsquery(sa.literal_column("'simple'::regconfig"), tsquery)
            ).desc()
        )
        .limit(candidates)
    )
    if as_of is not None:
        statement = statement.where(chunk_in_force_clause(as_of))
    if document_types:
        statement = statement.where(m.LegalWork.document_type.in_(document_types))
    if work_ids:
        statement = statement.where(m.LegalWork.id.in_(work_ids))
    rows = session.execute(statement).all()
    if not rows:
        return []

    stats = _stats(session, index_version_id)
    scored: list[LexicalHit] = []
    for chunk_id, embedding_text, search_ascii in rows:
        counts = Counter(tokenize(embedding_text) + tokenize(search_ascii))
        length = sum(counts.values())
        score = 0.0
        for term in terms:
            frequency = counts.get(term.term, 0)
            if not frequency:
                continue
            df = stats.document_frequency.get(term.term, 1)
            idf = math.log(1 + (stats.documents - df + 0.5) / (df + 0.5))
            norm = frequency * (_K1 + 1) / (frequency + _K1 * (1 - _B + _B * length / stats.average_length))
            score += term.weight * idf * norm
        scored.append(LexicalHit(chunk_id, score))
    scored.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    return scored[:limit]


def clear_stats_cache() -> None:
    """Forget cached BM25 statistics (index ids are reused only in tests, where databases are recreated)."""
    with _stats_lock:
        _stats_cache.clear()
