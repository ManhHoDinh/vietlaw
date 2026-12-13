"""Incremental index builds (M6): process only the chunks an update affects.

A new index version is still its own Qdrant collection (copy-on-write), so staging, release and rollback stay
atomic alias swaps and an old index is never mutated. What changes is how the collection is filled:

| Chunk, compared with the parent index             | What happens                                  | Encoded? |
| ------------------------------------------------- | --------------------------------------------- | -------- |
| same text (content hash), same payload             | ``unchanged``: vector + payload copied        | no       |
| same text, new payload (e.g. its version now ends) | ``payload_updated``: vector copied, payload rewritten | no |
| not in the parent, text embedded before            | ``added_reused``: vector from the embedding cache | no   |
| not in the parent, new text                        | ``added_encoded``: encoded with the configured model | yes |
| in the parent, no longer wanted (draft version)    | deactivated: left out (the parent index keeps it) | -     |

Identity: a chunk id is derived from its provision id, chunking version and position, so it is stable across
builds; ``content_hash`` is the hash of the exact text that gets embedded and ``metadata_hash`` the hash of its
payload. A metadata-only change therefore never re-embeds text. Vectors always come from the configured model
with its document prompt (the existing inference contract); nothing here trains anything.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import sqlalchemy as sa
from qdrant_client import QdrantClient
from qdrant_client import models as qm
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ChunkChange, IndexStatus, ProvisionType, VersionStatus
from vietlaw.ingest.text import sha256_hex, slugify
from vietlaw.logs import get_logger
from vietlaw.retrieval.chunking import CHUNKING_VERSION, ensure_chunks
from vietlaw.retrieval.early import early_from_by_chunk
from vietlaw.retrieval.embedding import Embedder, Vector
from vietlaw.retrieval.index import create_payload_indexes, point_id

log = get_logger(__name__)

_BATCH = 256
_UPSERT_BATCH = 64
_LISTED = 50


def _rfc3339(value: dt.date | None) -> str | None:
    return f"{value.isoformat()}T00:00:00Z" if value else None


def chunk_payload(
    chunk: m.LegalChunk, version: m.LegalVersion, work: m.LegalWork, early_from: dt.date | None
) -> dict[str, Any]:
    """The Qdrant payload of a chunk: exactly what the full build writes (retrieval filters read these keys)."""
    payload: dict[str, Any] = {
        "chunk_id": chunk.id,
        "provision_id": chunk.provision_id,
        "version_id": version.id,
        "work_id": work.id,
        "document_type": work.document_type.value,
        "valid_from": _rfc3339(version.valid_from),
        "provision_paths": list(chunk.provision_paths),
    }
    if version.valid_to is not None:
        payload["valid_to"] = _rfc3339(version.valid_to)
    if early_from is not None:
        payload["early_from"] = _rfc3339(early_from)
    return payload


def metadata_hash(payload: dict[str, Any]) -> str:
    return sha256_hex(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))


@dataclass(frozen=True, slots=True)
class _Target:
    chunk_id: str
    content_hash: str
    embedding_text: str
    payload: dict[str, Any]
    metadata_hash: str


@dataclass(slots=True)
class IndexPlan:
    """What an incremental build will do, decided before any vector is touched."""

    parent_index_version_id: str | None
    parent_collection: str | None
    vectors_reusable: bool  # False when the parent was built with another embedding model
    targets: list[_Target]
    planned: dict[str, str]  # chunk id -> "unchanged" | "payload_updated" | "added"
    removed: list[str]

    def counts(self) -> dict[str, int]:
        tally = Counter(self.planned.values())
        return {"unchanged": tally["unchanged"], "payload_updated": tally["payload_updated"],
                "added": tally["added"], "removed": len(self.removed)}  # fmt: skip

    def fingerprint_items(self) -> list[Any]:
        """Everything that differs from the parent; with the parent id, it pins the exact resulting index."""
        changed = sorted(
            (t.chunk_id, self.planned[t.chunk_id], t.content_hash, t.metadata_hash)
            for t in self.targets
            if self.planned[t.chunk_id] != "unchanged"
        )
        return [self.parent_index_version_id, changed, sorted(self.removed)]


@dataclass(slots=True)
class IncrementalReport:
    index_version_id: str
    collection_name: str
    parent_index_version_id: str | None
    changes: dict[str, int]
    encoded: int
    reused_from_parent: int
    reused_from_cache: int
    removed: int
    seconds: float
    removed_sample: list[str] = field(default_factory=list[str])

    @property
    def chunks(self) -> int:
        return sum(self.changes.values())

    def as_dict(self) -> dict[str, Any]:
        return {
            "index_version_id": self.index_version_id,
            "parent_index_version_id": self.parent_index_version_id,
            "chunks_total": self.chunks,
            "changes": self.changes,
            "embeddings_generated": self.encoded,
            "vectors_copied_from_parent": self.reused_from_parent,
            "vectors_from_cache": self.reused_from_cache,
            "chunks_deactivated": self.removed,
            "deactivated_sample": self.removed_sample,
            "seconds": self.seconds,
        }


def indexable_version_ids(session: Session) -> list[str]:
    """Versions that belong in a published index: everything except drafts (unreleased or rolled back)."""
    return list(
        session.scalars(
            sa.select(m.LegalVersion.id).where(m.LegalVersion.status != VersionStatus.DRAFT).order_by(m.LegalVersion.id)
        ).all()
    )


def plan_incremental(session: Session, parent: m.IndexVersion | None, embedder: Embedder) -> IndexPlan:
    version_ids = indexable_version_ids(session)
    ensure_chunks(session, version_ids)
    rows = session.execute(
        sa.select(m.LegalChunk, m.LegalVersion, m.LegalWork)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
        .join(m.LegalWork, m.LegalWork.id == m.LegalVersion.legal_work_id)
        .where(m.LegalChunk.chunking_version == CHUNKING_VERSION, m.LegalChunk.legal_version_id.in_(version_ids))
        .order_by(m.LegalChunk.id)
    ).all()
    early = early_from_by_chunk(session, [(chunk, version) for chunk, version, _ in rows])
    parent_members: dict[str, tuple[str | None, str | None]] = {}
    if parent is not None:
        parent_members = {
            chunk_id: (content, meta)
            for chunk_id, content, meta in session.execute(
                sa.select(
                    m.IndexVersionChunk.chunk_id, m.IndexVersionChunk.content_hash, m.IndexVersionChunk.metadata_hash
                ).where(m.IndexVersionChunk.index_version_id == parent.id)
            ).all()
        }
    reusable = parent is not None and parent.embedding_model_version == embedder.model_version
    targets: list[_Target] = []
    planned: dict[str, str] = {}
    for chunk, version, work in rows:
        payload = chunk_payload(chunk, version, work, early.get(chunk.id))
        target = _Target(chunk.id, chunk.content_hash, chunk.embedding_text, payload, metadata_hash(payload))
        targets.append(target)
        member = parent_members.get(chunk.id)
        if member is None or not reusable:
            planned[chunk.id] = "added"
        elif member[0] not in {None, chunk.content_hash}:
            planned[chunk.id] = "added"  # text differs from what the parent embedded: never reuse that vector
        elif member[1] == target.metadata_hash:
            planned[chunk.id] = "unchanged"
        else:
            planned[chunk.id] = "payload_updated"  # includes parents built before metadata hashes existed
    wanted = {t.chunk_id for t in targets}
    removed = sorted(chunk_id for chunk_id in parent_members if chunk_id not in wanted)
    return IndexPlan(
        parent.id if parent else None, parent.collection_name if parent else None, reusable, targets, planned, removed
    )


def _parent_vectors(client: QdrantClient, collection: str, chunk_ids: Sequence[str]) -> dict[str, Vector]:
    vectors: dict[str, Vector] = {}
    for start in range(0, len(chunk_ids), _BATCH):
        batch = list(chunk_ids[start : start + _BATCH])
        records = client.retrieve(
            collection, ids=[point_id(c) for c in batch], with_vectors=True, with_payload=["chunk_id"]
        )
        for record in records:
            chunk_id = (record.payload or {}).get("chunk_id")
            vector = cast(list[float] | None, record.vector if isinstance(record.vector, list) else None)
            if isinstance(chunk_id, str) and vector is not None:
                vectors[chunk_id] = [float(x) for x in vector]
    return vectors


def _cached_or_encoded(
    session: Session, embedder: Embedder, targets: Sequence[_Target], fresh: dict[str, Vector]
) -> tuple[dict[str, Vector], set[str]]:
    """Vectors by content hash, and the hashes that had to be encoded now. New vectors go to ``fresh`` too, so a
    caller that rolls the transaction back (a staged dry run) can keep them: they are pure functions of the text."""
    version, prompt = embedder.model_version, embedder.document_prompt
    hashes = sorted({t.content_hash for t in targets})
    found: dict[str, Vector] = {h: fresh[h] for h in hashes if h in fresh}
    lookup = [h for h in hashes if h not in found]
    for start in range(0, len(lookup), 1000):
        rows = session.execute(
            sa.select(m.EmbeddingCache.content_hash, m.EmbeddingCache.vector).where(
                m.EmbeddingCache.embedding_model_version == version,
                m.EmbeddingCache.prompt_name == prompt,
                m.EmbeddingCache.content_hash.in_(lookup[start : start + 1000]),
            )
        ).all()
        found.update({h: list(v) for h, v in rows})
    missing: dict[str, str] = {}
    for target in targets:
        if target.content_hash not in found:
            missing.setdefault(target.content_hash, target.embedding_text)
    encoded: set[str] = set()
    items = list(missing.items())
    for start in range(0, len(items), _BATCH):
        batch = items[start : start + _BATCH]
        vectors = embedder.encode([text for _, text in batch], prompt_name=prompt)
        if len(vectors) != len(batch):
            raise RuntimeError(f"the embedder returned {len(vectors)} vectors for {len(batch)} texts")
        for (digest, _), vector in zip(batch, vectors, strict=True):
            found[digest] = vector
            fresh[digest] = vector
            encoded.add(digest)
        persist_vectors(session, embedder, {digest: found[digest] for digest, _ in batch})
    return found, encoded


def persist_vectors(session: Session, embedder: Embedder, vectors: dict[str, Vector]) -> int:
    """Insert vectors into the embedding cache; already cached ones are left alone (idempotent)."""
    items = list(vectors.items())
    for start in range(0, len(items), 500):
        batch = items[start : start + 500]
        session.execute(
            pg_insert(m.EmbeddingCache)
            .values([
                {"content_hash": digest, "embedding_model_version": embedder.model_version,
                 "prompt_name": embedder.document_prompt, "dimension": len(vector), "vector": vector}
                for digest, vector in batch
            ])
            .on_conflict_do_nothing()
        )  # fmt: skip
    return len(items)


def build_incremental(
    session: Session,
    client: QdrantClient,
    embedder: Embedder,
    settings: Settings,
    *,
    actor: str,
    parent: m.IndexVersion | None,
    plan: IndexPlan | None = None,
    fresh_vectors: dict[str, Vector] | None = None,
) -> IncrementalReport:
    """Create a staged index version from ``parent`` plus the planned changes."""
    started = time.monotonic()
    plan = plan or plan_incremental(session, parent, embedder)
    fresh = fresh_vectors if fresh_vectors is not None else {}
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S%f")[:-3]
    index_id = f"idx-{stamp}"
    collection = f"{settings.qdrant_collection_prefix}__{slugify(index_id).replace('-', '_')}"
    index = m.IndexVersion(
        id=index_id,
        collection_name=collection,
        status=IndexStatus.BUILDING,
        parent_index_version_id=plan.parent_index_version_id,
        embedding_model_version=embedder.model_version,
        chunking_version=CHUNKING_VERSION,
        retrieval_config={"rrf_k": settings.rrf_k, "distance": "cosine", "dimension": embedder.dimension,
                          "document_prompt": embedder.document_prompt, "query_prompt": embedder.query_prompt,
                          "build": "incremental"},
    )  # fmt: skip
    session.add(index)
    session.flush()
    client.create_collection(
        collection, vectors_config=qm.VectorParams(size=embedder.dimension, distance=qm.Distance.COSINE)
    )
    try:
        create_payload_indexes(client, collection)
        copied = (
            _parent_vectors(client, plan.parent_collection, [c for c, kind in plan.planned.items() if kind != "added"])
            if plan.parent_collection and plan.vectors_reusable
            else {}
        )
        need_vectors = [t for t in plan.targets if t.chunk_id not in copied]
        by_hash, encoded_hashes = _cached_or_encoded(session, embedder, need_vectors, fresh)
        changes: Counter[str] = Counter()
        from_parent = from_cache = 0
        points: list[qm.PointStruct] = []
        for target in plan.targets:
            planned = plan.planned[target.chunk_id]
            if target.chunk_id in copied:
                vector, from_parent = copied[target.chunk_id], from_parent + 1
                change = ChunkChange.UNCHANGED if planned == "unchanged" else ChunkChange.PAYLOAD_UPDATED
            else:
                vector = by_hash[target.content_hash]
                encoded = target.content_hash in encoded_hashes
                from_cache += not encoded
                change = ChunkChange.ADDED_ENCODED if encoded else ChunkChange.ADDED_REUSED
            changes[change.value] += 1
            points.append(qm.PointStruct(id=point_id(target.chunk_id), vector=vector, payload=target.payload))
            session.add(
                m.IndexVersionChunk(
                    index_version_id=index_id, chunk_id=target.chunk_id, vector_id=uuid.UUID(point_id(target.chunk_id)),
                    embedding_reused=change is not ChunkChange.ADDED_ENCODED, content_hash=target.content_hash,
                    metadata_hash=target.metadata_hash, change=change,
                )
            )  # fmt: skip
        for offset in range(0, len(points), _UPSERT_BATCH):
            client.upsert(collection, points=points[offset : offset + _UPSERT_BATCH], wait=True)
        session.flush()
    except BaseException:
        log.warning("incremental_build_failed_dropping_collection", index=index_id, collection=collection)
        try:
            client.delete_collection(collection)
        except Exception as cleanup_error:  # report, but keep the original failure
            log.error("index_collection_cleanup_failed", collection=collection, error=str(cleanup_error)[:300])
        raise

    encoded_count = changes[ChunkChange.ADDED_ENCODED.value]
    report = IncrementalReport(
        index_id, collection, plan.parent_index_version_id,
        {kind.value: changes[kind.value] for kind in ChunkChange}, encoded_count, from_parent, from_cache,
        len(plan.removed), round(time.monotonic() - started, 2), plan.removed[:_LISTED],
    )  # fmt: skip
    index.status = IndexStatus.STAGED
    index.build_stats = {**report.as_dict(), "chunks": report.chunks, "encoded": encoded_count,
                         "reused": report.chunks - encoded_count, "plan": plan.counts()}  # fmt: skip
    session.add(m.AuditLog(actor=actor, action="index.built_incremental", entity_type="index_version",
                           entity_id=index_id, details=index.build_stats))  # fmt: skip
    session.flush()
    return report


def plan_fingerprint(plan: IndexPlan, extra: dict[str, Any]) -> str:
    payload = json.dumps({"index": plan.fingerprint_items(), **extra}, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


# -- consistency -------------------------------------------------------------------------------------------


def check_consistency(
    session: Session, client: QdrantClient, index: m.IndexVersion, *, sample: int = 20
) -> dict[str, Any]:
    """Postgres membership and the Qdrant collection describe the same index, and it holds what it should.

    Checked: member count == point count; the same chunk ids on both sides; each point's payload hashes to the
    member's metadata hash; members carry their chunk's current content hash; no member belongs to a draft
    version; every indexable version with articles has members; sampled vectors have the configured dimension.
    """
    problems: list[str] = []
    members = {
        chunk_id: (content, meta)
        for chunk_id, content, meta in session.execute(
            sa.select(m.IndexVersionChunk.chunk_id, m.IndexVersionChunk.content_hash, m.IndexVersionChunk.metadata_hash)
            .where(m.IndexVersionChunk.index_version_id == index.id)
        ).all()
    }  # fmt: skip
    points = client.count(index.collection_name, exact=True).count
    if points != len(members):
        problems.append(f"{len(members)} index members but {points} vectors")
    seen: set[str] = set()
    offset: Any = None
    payload_mismatch = 0
    while True:
        records, offset = client.scroll(index.collection_name, limit=512, offset=offset, with_payload=True)
        for record in records:
            payload = dict(record.payload or {})
            chunk_id = str(payload.get("chunk_id", ""))
            seen.add(chunk_id)
            expected = members.get(chunk_id)
            if expected is None:
                problems.append(f"vector for {chunk_id or record.id} has no index member")
            elif expected[1] is not None and metadata_hash(payload) != expected[1]:
                payload_mismatch += 1
        if offset is None:
            break
    if payload_mismatch:
        problems.append(f"{payload_mismatch} vectors carry a payload that differs from the recorded metadata hash")
    missing = [chunk_id for chunk_id in members if chunk_id not in seen]
    if missing:
        problems.append(f"{len(missing)} index members have no vector, e.g. {missing[0]}")
    stale = session.scalar(
        sa.select(sa.func.count())
        .select_from(m.IndexVersionChunk)
        .join(m.LegalChunk, m.LegalChunk.id == m.IndexVersionChunk.chunk_id)
        .where(
            m.IndexVersionChunk.index_version_id == index.id,
            m.IndexVersionChunk.content_hash.is_not(None),
            m.IndexVersionChunk.content_hash != m.LegalChunk.content_hash,
        )
    )
    if stale:
        problems.append(f"{stale} members were indexed with text that differs from their chunk's current text")
    drafts = session.scalar(
        sa.select(sa.func.count())
        .select_from(m.IndexVersionChunk)
        .join(m.LegalChunk, m.LegalChunk.id == m.IndexVersionChunk.chunk_id)
        .join(m.LegalVersion, m.LegalVersion.id == m.LegalChunk.legal_version_id)
        .where(m.IndexVersionChunk.index_version_id == index.id, m.LegalVersion.status == VersionStatus.DRAFT)
    )
    if drafts:
        problems.append(f"{drafts} members belong to draft versions")
    member_versions = (
        sa.select(m.LegalChunk.legal_version_id)
        .join(m.IndexVersionChunk, m.IndexVersionChunk.chunk_id == m.LegalChunk.id)
        .where(m.IndexVersionChunk.index_version_id == index.id)
    )
    orphans = session.scalars(
        sa.select(m.LegalVersion.id).where(
            m.LegalVersion.status != VersionStatus.DRAFT,
            m.LegalVersion.id.not_in(member_versions),
            sa.exists().where(
                m.LegalProvision.legal_version_id == m.LegalVersion.id,
                m.LegalProvision.provision_type == ProvisionType.ARTICLE,
            ),
        )
    ).all()
    if orphans:
        problems.append(f"{len(orphans)} versions with articles have no indexed chunks, e.g. {orphans[0]}")
    dimension = int((index.retrieval_config or {}).get("dimension") or 0)
    if dimension and members:
        ids = [point_id(chunk_id) for chunk_id in list(members)[:sample]]
        for record in client.retrieve(index.collection_name, ids=ids, with_vectors=True):
            if isinstance(record.vector, list) and len(record.vector) != dimension:
                problems.append(f"vector {record.id} has dimension {len(record.vector)}, expected {dimension}")
                break
    return {
        "ok": not problems,
        "problems": problems,
        "members": len(members),
        "vectors": points,
        "orphan_versions": list(orphans[:10]),
    }
