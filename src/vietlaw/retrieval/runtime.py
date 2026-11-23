"""Process-wide retrieval resources, created lazily: the embedding model is large and optional."""

from __future__ import annotations

import importlib.util
import threading

from qdrant_client import QdrantClient

from vietlaw.config import Settings
from vietlaw.logs import get_logger
from vietlaw.retrieval.embedding import Embedder, SentenceTransformerEmbedder
from vietlaw.retrieval.index import qdrant_client

log = get_logger(__name__)

_lock = threading.Lock()
_embedders: dict[str, Embedder] = {}
_qdrant: dict[str, QdrantClient] = {}


def embedding_available() -> bool:
    return importlib.util.find_spec("sentence_transformers") is not None


def get_embedder(settings: Settings) -> Embedder | None:
    """The configured model, or None when the 'embed' extra is not installed (search then degrades)."""
    if not embedding_available():
        return None
    key = f"{settings.embedding_backend}:{settings.embedding_model_path or settings.embedding_model_id}"
    with _lock:
        if key not in _embedders:
            _embedders[key] = SentenceTransformerEmbedder(settings)
        return _embedders[key]


def get_qdrant(settings: Settings) -> QdrantClient:
    with _lock:
        if settings.qdrant_url not in _qdrant:
            _qdrant[settings.qdrant_url] = qdrant_client(settings)
        return _qdrant[settings.qdrant_url]
