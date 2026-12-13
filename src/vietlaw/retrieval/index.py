"""Versioned retrieval indexes: build (staged), release (alias swap), roll back (FR-8, FR-20, AC-4).

Every build gets its own Qdrant collection and its own chunk membership in Postgres, so lexical and vector search
always read the same index version. Production traffic goes through a Qdrant alias; releasing is an atomic alias
swap, and rolling back is the same swap in reverse. Old collections are kept, never mutated in place.
"""

from __future__ import annotations

import datetime as dt
import time
import uuid
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from qdrant_client import QdrantClient
from qdrant_client import models as qm
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import IndexStatus
from vietlaw.ingest.text import slugify
from vietlaw.logs import get_logger
from vietlaw.retrieval.chunking import CHUNKING_VERSION, ensure_chunks
from vietlaw.retrieval.early import early_from_by_chunk
from vietlaw.retrieval.embedding import Embedder, encode_with_cache

log = get_logger(__name__)

_POINT_NAMESPACE = uuid.UUID("2f1c7f8e-6a52-4f5e-9a39-6d1f1b0f8c11")
_UPSERT_BATCH = 64
_ENCODE_BATCH = 256


def point_id(chunk_id: str) -> str:
    """Stable vector id for a chunk, identical across index builds."""
    return str(uuid.uuid5(_POINT_NAMESPACE, chunk_id))


def qdrant_client(settings: Settings) -> QdrantClient:
    api_key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None
    return QdrantClient(url=settings.qdrant_url, api_key=api_key, timeout=30)


@dataclass(frozen=True, slots=True)
class BuildReport:
    index_version_id: str
    collection_name: str
    chunks: int
    encoded: int
    reused: int
    seconds: float


def _rfc3339(value: dt.date | None) -> str | None:
    return f"{value.isoformat()}T00:00:00Z" if value else None


def build_index(
    session: Session,
    client: QdrantClient,
    embedder: Embedder,
    settings: Settings,
    *,
    actor: str,
    parent_index_version_id: str | None = None,
) -> BuildReport:
    """Index every stored version (history included, so as-of queries work) into a new staged index."""
    started = time.monotonic()
    version_ids = list(session.scalars(sa.select(m.LegalVersion.id).order_by(m.LegalVersion.id)).all())
    ensure_chunks(session, version_ids)

    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S%f")[:-3]
    index_id = f"idx-{stamp}"
    collection = f"{settings.qdrant_collection_prefix}__{slugify(index_id).replace('-', '_')}"
    index = m.IndexVersion(
        id=index_id,
        collection_name=collection,
        status=IndexStatus.BUILDING,
        parent_index_version_id=parent_index_version_id,
        embedding_model_version=embedder.model_version,
        chunking_version=CHUNKING_VERSION,
        retrieval_config={"rrf_k": settings.rrf_k, "distance": "cosine", "dimension": embedder.dimension,
                          "document_prompt": embedder.document_prompt, "query_prompt": embedder.query_prompt},
    )  # fmt: skip
    session.add(index)
    session.flush()

    client.create_collection(
        collection, vectors_config=qm.VectorParams(size=embedder.dimension, distance=qm.Distance.COSINE)
    )
    try:
        rows_count, encoded, reused = _populate(session, client, embedder, index_id, collection, version_ids)
    except BaseException:
        # The Postgres side rolls back with the caller's transaction; don't leave a half-filled collection behind.
        log.warning("index_build_failed_dropping_collection", index=index_id, collection=collection)
        try:
            client.delete_collection(collection)
        except Exception as cleanup_error:  # report, but keep the original failure
            log.error("index_collection_cleanup_failed", collection=collection, error=str(cleanup_error)[:300])
        raise

    seconds = round(time.monotonic() - started, 1)
    index.status = IndexStatus.STAGED
    index.build_stats = {"chunks": rows_count, "encoded": encoded, "reused": reused, "seconds": seconds,
                         "versions": len(version_ids)}  # fmt: skip
    session.add(m.AuditLog(actor=actor, action="index.built", entity_type="index_version", entity_id=index_id,
                           details=index.build_stats))  # fmt: skip
    session.flush()
    return BuildReport(index_id, collection, rows_count, encoded, reused, seconds)


def create_payload_indexes(client: QdrantClient, collection: str) -> None:
    """The payload fields the temporal and type filters use (shared by full and incremental builds)."""
    for field_name, schema in (
        ("work_id", qm.PayloadSchemaType.KEYWORD),
        ("version_id", qm.PayloadSchemaType.KEYWORD),
        ("document_type", qm.PayloadSchemaType.KEYWORD),
        ("valid_from", qm.PayloadSchemaType.DATETIME),
        ("valid_to", qm.PayloadSchemaType.DATETIME),
        ("early_from", qm.PayloadSchemaType.DATETIME),
    ):
        client.create_payload_index(collection, field_name=field_name, field_schema=schema)


def _populate(
    session: Session,
    client: QdrantClient,
    embedder: Embedder,
    index_id: str,
    collection: str,
    version_ids: list[str],
) -> tuple[int, int, int]:
    """Fill a new collection and its membership rows. Returns (chunks, encoded, reused)."""
    create_payload_indexes(client, collection)

    rows = session.execute(
        sa.select(m.LegalChunk, m.LegalVersion, m.LegalWork)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
        .join(m.LegalWork, m.LegalWork.id == m.LegalVersion.legal_work_id)
        .where(m.LegalChunk.chunking_version == CHUNKING_VERSION, m.LegalChunk.legal_version_id.in_(version_ids))
        .order_by(m.LegalChunk.id)
    ).all()

    early = early_from_by_chunk(session, [(chunk, version) for chunk, version, _ in rows])
    encoded = reused = 0
    for start in range(0, len(rows), _ENCODE_BATCH):
        batch = rows[start : start + _ENCODE_BATCH]
        result = encode_with_cache(
            session,
            embedder,
            [chunk.embedding_text for chunk, _, _ in batch],
            [chunk.content_hash for chunk, _, _ in batch],
            prompt_name=embedder.document_prompt,
        )
        points: list[qm.PointStruct] = []
        for (chunk, version, work), vector, was_reused in zip(batch, result.vectors, result.reused, strict=True):
            payload: dict[str, Any] = {
                "chunk_id": chunk.id,
                "provision_id": chunk.provision_id,
                "version_id": version.id,
                "work_id": work.id,
                "document_type": work.document_type.value,
                "valid_from": _rfc3339(version.valid_from),
                "provision_paths": chunk.provision_paths,
            }
            if version.valid_to is not None:
                payload["valid_to"] = _rfc3339(version.valid_to)
            if chunk.id in early:
                payload["early_from"] = _rfc3339(early[chunk.id])
            points.append(qm.PointStruct(id=point_id(chunk.id), vector=vector, payload=payload))
            session.add(
                m.IndexVersionChunk(
                    index_version_id=index_id,
                    chunk_id=chunk.id,
                    vector_id=uuid.UUID(point_id(chunk.id)),
                    embedding_reused=was_reused,
                )
            )
            reused += was_reused
            encoded += not was_reused
        for offset in range(0, len(points), _UPSERT_BATCH):
            client.upsert(collection, points=points[offset : offset + _UPSERT_BATCH], wait=True)
        session.flush()
        log.info("index_build_progress", index=index_id, done=min(start + _ENCODE_BATCH, len(rows)), total=len(rows))
    return len(rows), encoded, reused


def released_index(session: Session) -> m.IndexVersion | None:
    return session.scalars(
        sa.select(m.IndexVersion)
        .where(m.IndexVersion.status == IndexStatus.RELEASED)
        .order_by(m.IndexVersion.released_at.desc())
    ).first()


def release_index(
    session: Session, client: QdrantClient, settings: Settings, index_version_id: str, *, actor: str
) -> m.IndexVersion:
    """Point the production alias at a staged index. The previously released index is retired, not deleted."""
    index = session.get(m.IndexVersion, index_version_id)
    if index is None:
        raise ValueError(f"unknown index version {index_version_id!r}")
    if index.status not in {IndexStatus.STAGED, IndexStatus.VALIDATED, IndexStatus.RETIRED, IndexStatus.ROLLED_BACK}:
        raise ValueError(
            f"index {index_version_id} is {index.status.value}; only staged/validated/retired can be released"
        )
    previous = released_index(session)
    alias = settings.qdrant_production_alias
    operations: list[qm.AliasOperations] = []
    if previous is not None or _alias_exists(client, alias):
        operations.append(qm.DeleteAliasOperation(delete_alias=qm.DeleteAlias(alias_name=alias)))
    operations.append(
        qm.CreateAliasOperation(create_alias=qm.CreateAlias(collection_name=index.collection_name, alias_name=alias))
    )
    client.update_collection_aliases(change_aliases_operations=operations)  # one atomic request

    if previous is not None and previous.id != index.id:
        previous.status = IndexStatus.RETIRED
    index.status = IndexStatus.RELEASED
    index.released_at = dt.datetime.now(dt.UTC)
    index.approved_by = actor
    session.add(m.AuditLog(actor=actor, action="index.released", entity_type="index_version", entity_id=index.id,
                           details={"previous": previous.id if previous else None, "alias": alias}))  # fmt: skip
    session.flush()
    return index


def _alias_exists(client: QdrantClient, alias: str) -> bool:
    return any(a.alias_name == alias for a in client.get_aliases().aliases)
