"""Optional reranking of the fused candidates with a cross-encoder.

A bi-encoder (the embedding model) scores query and document separately; a cross-encoder reads them together, so
it can weigh which words of the question the provision actually answers. It is much slower, so it only reorders
the top ``depth`` candidates. Off by default: it is enabled only where the M4 ablation shows a gain worth its
latency (docs/eval/M4_retrieval_ablation.md).

The reranker never moves exact citations (they stay pinned above everything) and never adds candidates.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Any, Protocol

from vietlaw.logs import get_logger

log = get_logger(__name__)

DEFAULT_RERANKER = "BAAI/bge-reranker-v2-m3"  # multilingual (incl. Vietnamese), Apache-2.0


class Reranker(Protocol):
    @property
    def name(self) -> str: ...

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


class CrossEncoderReranker:
    """A Sentence Transformers cross-encoder, loaded on first use from the local Hugging Face cache."""

    def __init__(self, model_id: str = DEFAULT_RERANKER, *, device: str = "cpu", max_length: int = 512) -> None:
        self._model_id = model_id
        self._device = device
        self._max_length = max_length
        self._model: Any = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._model_id

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                self._model = CrossEncoder(self._model_id, device=self._device, max_length=self._max_length)
                log.info("reranker_loaded", model=self._model_id)
        return self._model

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        model = self._load()
        output = model.predict([(query, p) for p in passages], batch_size=8, show_progress_bar=False)
        return [float(x) for x in output]


_lock = threading.Lock()
_rerankers: dict[str, CrossEncoderReranker] = {}


def get_reranker(model_id: str = DEFAULT_RERANKER, device: str = "cpu") -> CrossEncoderReranker:
    with _lock:
        key = f"{model_id}@{device}"
        if key not in _rerankers:
            _rerankers[key] = CrossEncoderReranker(model_id, device=device)
        return _rerankers[key]
