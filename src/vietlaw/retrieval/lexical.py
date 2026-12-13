"""Lexical retrieval: PostgreSQL full-text search for candidates, BM25 for ranking (FR-9).

PostgreSQL's ts_rank has no inverse document frequency, so on Vietnamese text (where syllables such as "người"
or "lao" are everywhere) it lets common words dominate. Full-text search with OR semantics is used for recall,
then the candidates are re-scored with BM25 using document frequencies of the same index version.
"""

from __future__ import annotations

import datetime as dt
import itertools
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
_TERM = re.compile(r"^\w+$")  # expansion terms go into a tsquery, so only plain word tokens are accepted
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


def query_bigrams(query: str) -> list[tuple[str, str]]:
    """Adjacent syllable pairs, accent-free, skipping pairs that touch a stopword.

    Vietnamese words are often two syllables ("thử việc", "nghỉ hưu"); a bigram is a cheap stand-in for word
    segmentation. Compared accent-free so that "thu viec" still matches, which is safe at bigram level where a
    single accent-free syllable ("nghi" = nghỉ / nghị) is not.
    """
    tokens = tokenize(query)
    pairs: list[tuple[str, str]] = []
    for left, right in itertools.pairwise(tokens):
        if left in STOPWORDS or right in STOPWORDS or left.isdigit() or right.isdigit():
            continue
        pair = (strip_accents(left), strip_accents(right))
        if pair not in pairs:
            pairs.append(pair)
    return pairs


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
    version_ids: list[str] | None = None,
    extra_terms: list[WeightedTerm] | None = None,
    bigram_weight: float = 0.0,
) -> list[LexicalHit]:
    """BM25 over Postgres full-text candidates.

    ``extra_terms`` adds weighted expansion terms (query expansion); ``bigram_weight`` > 0 adds a bonus for each
    adjacent syllable pair of the query found in the chunk; ``version_ids`` restricts to those versions.
    """
    terms = query_terms(query)
    known = {term.term for term in terms}
    for extra in extra_terms or []:
        if extra.term not in known and _TERM.match(extra.term):
            terms.append(extra)
            known.add(extra.term)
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
    if version_ids:
        statement = statement.where(m.LegalChunk.legal_version_id.in_(version_ids))
    rows = session.execute(statement).all()
    if not rows:
        return []

    stats = _stats(session, index_version_id)
    pairs = query_bigrams(query) if bigram_weight > 0 else []

    def idf(term: str) -> float:
        df = stats.document_frequency.get(term, 1)
        return math.log(1 + (stats.documents - df + 0.5) / (df + 0.5))

    scored: list[LexicalHit] = []
    for chunk_id, embedding_text, search_ascii in rows:
        counts = Counter(tokenize(embedding_text) + tokenize(search_ascii))
        length = sum(counts.values())
        score = 0.0
        for term in terms:
            frequency = counts.get(term.term, 0)
            if not frequency:
                continue
            norm = frequency * (_K1 + 1) / (frequency + _K1 * (1 - _B + _B * length / stats.average_length))
            score += term.weight * idf(term.term) * norm
        if pairs:
            ascii_tokens = tokenize(search_ascii)
            present = set(itertools.pairwise(ascii_tokens))
            # Binary match: a phrase either occurs or not. Its rarity is approximated by its rarer syllable.
            score += bigram_weight * sum(max(idf(a), idf(b)) for a, b in pairs if (a, b) in present)
        scored.append(LexicalHit(chunk_id, score))
    scored.sort(key=lambda hit: (-hit.score, hit.chunk_id))
    return scored[:limit]


def clear_stats_cache() -> None:
    """Forget cached BM25 statistics (index ids are reused only in tests, where databases are recreated)."""
    with _stats_lock:
        _stats_cache.clear()
