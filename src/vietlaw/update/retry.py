"""Retry with bounded exponential backoff, and the split between transient and permanent failures (M6).

A *transient* failure (network blip, database connection lost, Qdrant or the embedding model briefly unavailable)
may succeed if the same step runs again, so it is retried a bounded number of times with growing delays. A
*permanent* failure (a document with no articles, an identity that cannot be grounded, a failed validation)
gives the same result every time, so retrying only wastes work: the job fails at once with a report.

Retrying is safe only because every stage is idempotent (see ``update/workflow.py``): running it twice leaves
the same rows, vectors and files as running it once.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import exc as sa_exc


class TransientError(RuntimeError):
    """A failure worth retrying: the same step may succeed later."""


class PermanentError(RuntimeError):
    """A failure that retrying cannot fix. ``report`` explains it to the reviewer."""

    def __init__(self, message: str, *, code: str = "failed", report: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.report: dict[str, Any] = dict(report or {})


_TRANSIENT_TYPES: tuple[type[BaseException], ...] = (
    TransientError,
    ConnectionError,
    TimeoutError,
    httpx.TransportError,
    sa_exc.OperationalError,  # connection dropped, server restarting, statement timeout
)


def _qdrant_transient(exc: BaseException) -> bool:
    try:  # qdrant-client's error types; imported lazily so this module stays light
        from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
    except ImportError:  # pragma: no cover
        return False
    if isinstance(exc, ResponseHandlingException):
        return True
    if not isinstance(exc, UnexpectedResponse):
        return False
    code = exc.status_code or 0
    return code >= 500 or code == 429


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, PermanentError):
        return False
    if isinstance(exc, _TRANSIENT_TYPES):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500 or exc.response.status_code == 429
    return _qdrant_transient(exc)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """``max_attempts`` tries per stage; delay before try n+1 is ``base * factor**(n-1)``, capped at ``max_delay``.

    ``jitter`` spreads retries of many jobs apart (so they don't all hit a recovering service at once). It is
    derived from the job's key, not from a random number, so a test or a replay sees the same delays.
    ``in_process``: wait and retry inside the current run; otherwise the job is parked in ``retry_wait`` with
    ``next_attempt_at`` and a worker (``vietlaw update process``) picks it up later.
    """

    max_attempts: int = 3
    base_delay: float = 0.5
    factor: float = 2.0
    max_delay: float = 30.0
    jitter: float = 0.1
    in_process: bool = True

    def __post_init__(self) -> None:
        if self.max_attempts < 1 or self.base_delay < 0 or self.factor < 1 or self.max_delay < 0:
            raise ValueError("invalid retry policy")

    def delay(self, attempt: int, key: str = "") -> float:
        """Seconds to wait after failed attempt ``attempt`` (1-based)."""
        raw = min(self.base_delay * self.factor ** max(0, attempt - 1), self.max_delay)
        spread = int(hashlib.sha256(f"{key}:{attempt}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        return round(min(raw * (1 + self.jitter * spread), self.max_delay), 3)

    def schedule(self, key: str = "") -> list[float]:
        return [self.delay(attempt, key) for attempt in range(1, self.max_attempts)]
