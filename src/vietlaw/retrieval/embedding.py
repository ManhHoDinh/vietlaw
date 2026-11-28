"""Embedding models behind one small interface (FR-7).

The model is loaded read-only, with the query/document prompts it was trained with, and identified by a version
string derived from its files, so every stored vector says exactly which model produced it. Nothing here writes
to a checkpoint directory or trains anything.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from vietlaw.config import EmbeddingBackend, Settings
from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents
from vietlaw.logs import get_logger

log = get_logger(__name__)

Vector = list[float]
_IDENTITY_FILES = ("config_sentence_transformers.json", "modules.json", "config.json")


class Embedder(Protocol):
    @property
    def model_version(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    @property
    def query_prompt(self) -> str: ...

    @property
    def document_prompt(self) -> str: ...

    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[Vector]: ...


class SentenceTransformerEmbedder:
    """A Sentence Transformers model from the hub cache or a local checkpoint, loaded lazily on first use."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._source = (
            str(settings.embedding_model_path)
            if settings.embedding_backend is EmbeddingBackend.LOCAL and settings.embedding_model_path
            else settings.embedding_model_id
        )
        self._model: Any = None
        self._lock = threading.Lock()
        self._version: str | None = None

    @property
    def query_prompt(self) -> str:
        return self._settings.embedding_query_prompt_name

    @property
    def document_prompt(self) -> str:
        return self._settings.embedding_document_prompt_name

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                import torch
                from sentence_transformers import SentenceTransformer

                dtype = getattr(torch, self._settings.embedding_dtype)
                model = SentenceTransformer(self._source, device=self._settings.embedding_device,
                                            model_kwargs={"dtype": dtype})  # fmt: skip
                model.max_seq_length = self._settings.embedding_max_seq_length
                prompts = getattr(model, "prompts", {}) or {}
                for name in (self.query_prompt, self.document_prompt):
                    if name not in prompts:
                        raise ValueError(f"model {self._source!r} defines no prompt named {name!r}")
                self._model = model
                log.info("embedding_model_loaded", source=self._source, version=self.model_version)
        return self._model

    @property
    def model_version(self) -> str:
        if self._version is None:
            self._version = _model_version(self._source, self._settings.embedding_backend)
        return self._version

    @property
    def dimension(self) -> int:
        model = self._load()
        # Renamed in sentence-transformers 6; keep working on either side of the rename.
        getter = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
        return int(getter())

    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[Vector]:
        if not texts:
            return []
        model = self._load()
        output = model.encode(
            list(texts),
            prompt_name=prompt_name,
            batch_size=self._settings.embedding_batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return [[float(x) for x in row] for row in output.tolist()]


def _model_version(source: str, backend: EmbeddingBackend) -> str:
    """'<id>@<hash of the model's config files>': changes whenever the weights' identity changes."""
    directory: Path | None
    if backend is EmbeddingBackend.LOCAL:
        directory = Path(source)
    else:
        from huggingface_hub import try_to_load_from_cache

        cached = try_to_load_from_cache(source, "modules.json")
        directory = Path(cached).parent if isinstance(cached, str) else None
    digest = hashlib.sha256()
    if directory is not None:
        for name in _IDENTITY_FILES:
            path = directory / name
            if path.is_file():
                digest.update(name.encode())
                digest.update(path.read_bytes())
        weights = directory / "model.safetensors"
        if weights.is_file():
            digest.update(str(weights.stat().st_size).encode())
    label = source if backend is EmbeddingBackend.HUB else f"local:{Path(source).name}"
    return f"{label}@{digest.hexdigest()[:12]}"


class HashingEmbedder:
    """Deterministic bag-of-words embedder for tests and offline smoke runs. Not a real semantic model."""

    def __init__(self, dimension: int = 64) -> None:
        self._dimension = dimension

    @property
    def model_version(self) -> str:
        return f"hashing-v1-{self._dimension}"

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def query_prompt(self) -> str:
        return "query"

    @property
    def document_prompt(self) -> str:
        return "document"

    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[Vector]:
        vectors: list[Vector] = []
        for text in texts:
            vector = [0.0] * self._dimension
            for token in re.findall(r"\w+", strip_accents(text.lower())):
                bucket = int(hashlib.md5(token.encode(), usedforsecurity=False).hexdigest(), 16) % self._dimension
                vector[bucket] += 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


@dataclass(frozen=True, slots=True)
class CachedEncoding:
    vectors: list[Vector]
    reused: list[bool]


def encode_with_cache(
    session: Session, embedder: Embedder, texts: Sequence[str], content_hashes: Sequence[str], *, prompt_name: str
) -> CachedEncoding:
    """Return one vector per text, encoding only those not already cached for this model and prompt."""
    if len(texts) != len(content_hashes):
        raise ValueError("texts and content_hashes must align")
    version = embedder.model_version
    wanted = sorted(set(content_hashes))
    cached: dict[str, Vector] = {}
    for start in range(0, len(wanted), 1000):
        rows = session.execute(
            sa.select(m.EmbeddingCache.content_hash, m.EmbeddingCache.vector).where(
                m.EmbeddingCache.embedding_model_version == version,
                m.EmbeddingCache.prompt_name == prompt_name,
                m.EmbeddingCache.content_hash.in_(wanted[start : start + 1000]),
            )
        ).all()
        cached.update({content_hash: list(vector) for content_hash, vector in rows})

    missing_hashes: list[str] = []
    missing_texts: list[str] = []
    for text, content_hash in zip(texts, content_hashes, strict=True):
        if content_hash not in cached and content_hash not in missing_hashes:
            missing_hashes.append(content_hash)
            missing_texts.append(text)
    if missing_texts:
        fresh = embedder.encode(missing_texts, prompt_name=prompt_name)
        for content_hash, vector in zip(missing_hashes, fresh, strict=True):
            cached[content_hash] = vector
        for start in range(0, len(missing_hashes), 500):
            batch = list(zip(missing_hashes[start : start + 500], fresh[start : start + 500], strict=True))
            session.execute(
                pg_insert(m.EmbeddingCache)
                .values([
                    {"content_hash": h, "embedding_model_version": version, "prompt_name": prompt_name,
                     "dimension": len(v), "vector": v}
                    for h, v in batch
                ])
                .on_conflict_do_nothing()
            )  # fmt: skip
    newly = set(missing_hashes)
    return CachedEncoding(
        vectors=[cached[h] for h in content_hashes],
        reused=[h not in newly for h in content_hashes],
    )
