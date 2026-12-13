"""API hardening: rate limits, request-size cap, security headers and an optional access token.

All of it is in-process and dependency-free on purpose. The rate limiter keeps its counters in this process's
memory, so it is correct for the single-worker deployment this project ships; several workers or replicas each
get their own counters and need a shared store (or the limit at the reverse proxy) instead.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from vietlaw.config import Settings
from vietlaw.logs import get_logger

log = get_logger(__name__)

# Requests that spend LLM budget. They get the strict limit.
LLM_PATHS: frozenset[str] = frozenset({"/chat", "/research", "/demo/agent"})
# Multipart uploads are capped by the upload limit inside their handlers, not by the JSON body cap.
UPLOAD_PATHS: frozenset[str] = frozenset({"/admin/documents", "/admin/ground", "/admin/updates"})
EXEMPT_PREFIXES: tuple[str, ...] = ("/health",)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-site",
}
API_KEY_HEADER = "X-API-Key"
_bearer = HTTPBearer(auto_error=False)


class SlidingWindowLimiter:
    """At most ``limit`` events per ``window_seconds`` for each key. Thread-safe; memory is bounded by ``max_keys``."""

    def __init__(
        self,
        limit: int,
        window_seconds: float = 60.0,
        *,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str) -> float:
        """Record one event. Returns 0 when allowed, else the seconds until the next event is allowed."""
        if self.limit <= 0:
            return 0.0
        now = self._clock()
        with self._lock:
            events = self._events.get(key)
            if events is None:
                events = self._events[key] = deque()
                while len(self._events) > self._max_keys:
                    self._events.popitem(last=False)  # drop the least recently seen client
            else:
                self._events.move_to_end(key)
            while events and now - events[0] >= self.window_seconds:
                events.popleft()
            if len(events) >= self.limit:
                return max(self.window_seconds - (now - events[0]), 0.001)
            events.append(now)
            return 0.0


def client_key(request: Request) -> str:
    # uvicorn rewrites request.client from X-Forwarded-For only for proxies listed in VIETLAW_FORWARDED_ALLOW_IPS,
    # so a client cannot pick its own key by sending the header.
    return request.client.host if request.client else "unknown"


def _reject(status_code: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)


def install_security(app: FastAPI, settings: Settings) -> None:
    """Add the hardening middleware. Call before the request-id middleware so that one stays outermost."""
    general = SlidingWindowLimiter(settings.rate_limit_per_minute)
    llm = SlidingWindowLimiter(settings.rate_limit_llm_per_minute)
    app.state.rate_limiters = {"general": general, "llm": llm}
    max_body = settings.max_request_body_bytes

    @app.middleware("http")
    async def hardening(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or path.startswith(EXEMPT_PREFIXES):
            return await call_next(request)

        if request.method in {"POST", "PUT", "PATCH"} and path not in UPLOAD_PATHS:
            declared = request.headers.get("content-length")
            if declared is None and "chunked" in request.headers.get("transfer-encoding", "").lower():
                return _reject(status.HTTP_411_LENGTH_REQUIRED, "Content-Length is required")
            if declared is not None and (not declared.isdigit() or int(declared) > max_body):
                return _reject(status.HTTP_413_CONTENT_TOO_LARGE, f"request body exceeds {max_body} bytes")

        is_llm = request.method == "POST" and path in LLM_PATHS
        limiter, bucket = (llm, "llm") if is_llm else (general, "general")
        retry_after = limiter.check(client_key(request))
        if retry_after:
            log.warning("rate_limited", bucket=bucket, path=path)
            return _reject(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"rate limit exceeded ({limiter.limit} requests per minute)",
                {"Retry-After": str(int(retry_after) + 1)},
            )

        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if path not in {"/docs", "/redoc", "/openapi.json"}:
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def require_access(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> None:
    """Optional shared token for endpoints that spend LLM budget or return stored questions.

    Off unless ``VIETLAW_API_ACCESS_TOKEN`` is set. The admin token is accepted too.
    """
    settings: Settings = request.app.state.settings
    if settings.api_access_token is None:
        return
    presented = credentials.credentials if credentials else request.headers.get(API_KEY_HEADER, "")
    accepted = [settings.api_access_token.get_secret_value()]
    if settings.admin_api_token is not None:
        accepted.append(settings.admin_api_token.get_secret_value())
    # Compare against every accepted value so timing does not reveal which one matched.
    matches = [secrets.compare_digest(presented.encode(), value.encode()) for value in accepted]
    if not any(matches):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid or missing access token", headers={"WWW-Authenticate": "Bearer"}
        )


AccessGuard = Depends(require_access)
