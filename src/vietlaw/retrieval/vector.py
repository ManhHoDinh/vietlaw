"""Dense retrieval over the Qdrant collection of one index version, with the same temporal filter as lexical."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from qdrant_client import QdrantClient
from qdrant_client import models as qm

from vietlaw.retrieval.embedding import Embedder


@dataclass(frozen=True, slots=True)
class VectorHit:
    chunk_id: str
    score: float


def _midnight(day: dt.date) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)


def temporal_filter(
    as_of: dt.date | None,
    document_types: list[str] | None,
    work_ids: list[str] | None,
    version_ids: list[str] | None = None,
) -> qm.Filter | None:
    must: list[qm.Condition] = []
    if as_of is not None:
        moment = _midnight(as_of)
        # Started: the version has, or a provision in the chunk is in force early (retrieval/early.py).
        must.append(
            qm.Filter(
                should=[
                    qm.FieldCondition(key="valid_from", range=qm.DatetimeRange(lte=moment)),
                    qm.FieldCondition(key="early_from", range=qm.DatetimeRange(lte=moment)),
                ]
            )
        )
        must.append(
            qm.Filter(
                should=[
                    qm.IsEmptyCondition(is_empty=qm.PayloadField(key="valid_to")),
                    qm.FieldCondition(key="valid_to", range=qm.DatetimeRange(gt=moment)),
                ]
            )
        )
    if document_types:
        must.append(qm.FieldCondition(key="document_type", match=qm.MatchAny(any=document_types)))
    if work_ids:
        must.append(qm.FieldCondition(key="work_id", match=qm.MatchAny(any=work_ids)))
    if version_ids:
        must.append(qm.FieldCondition(key="version_id", match=qm.MatchAny(any=version_ids)))
    return qm.Filter(must=must) if must else None


def encode_query(embedder: Embedder, query: str) -> list[float]:
    """The one place a query is embedded: always with the model's query prompt (the inference contract)."""
    return embedder.encode([query], prompt_name=embedder.query_prompt)[0]


def vector_search(
    client: QdrantClient,
    embedder: Embedder,
    query: str,
    *,
    collection: str,
    as_of: dt.date | None,
    limit: int,
    document_types: list[str] | None = None,
    work_ids: list[str] | None = None,
    version_ids: list[str] | None = None,
    query_vector: list[float] | None = None,
) -> list[VectorHit]:
    """``query_vector`` reuses an embedding already computed by ``encode_query`` (several filtered runs, one encode)."""
    vector = query_vector if query_vector is not None else encode_query(embedder, query)
    response = client.query_points(
        collection,
        query=vector,
        query_filter=temporal_filter(as_of, document_types, work_ids, version_ids),
        limit=limit,
        with_payload=["chunk_id"],
    )
    return [
        VectorHit(str(point.payload["chunk_id"]), float(point.score))
        for point in response.points
        if point.payload and "chunk_id" in point.payload
    ]
