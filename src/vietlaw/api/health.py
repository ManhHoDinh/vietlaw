"""Liveness and readiness endpoints (NFR-1). Readiness reports per component rather than one opaque status."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from vietlaw import __version__
from vietlaw.logs import get_logger

log = get_logger(__name__)


class ComponentState(StrEnum):
    OK = "ok"
    DOWN = "down"


class ComponentHealth(BaseModel):
    name: str
    status: ComponentState
    latency_ms: float
    error: str | None = None


class LivenessResponse(BaseModel):
    status: ComponentState
    version: str


class ReadinessResponse(BaseModel):
    status: ComponentState
    version: str
    components: list[ComponentHealth]


@dataclass(frozen=True)
class HealthCheck:
    """A named, blocking probe that raises on failure. Run in a worker thread with a timeout."""

    name: str
    probe: Callable[[], None]


def database_check(engine: sa.Engine) -> HealthCheck:
    def probe() -> None:
        with engine.connect() as connection:
            connection.execute(sa.text("SELECT 1"))

    return HealthCheck("postgres", probe)


def qdrant_check(base_url: str, timeout_seconds: float, api_key: str | None = None) -> HealthCheck:
    headers = {"api-key": api_key} if api_key else {}

    def probe() -> None:
        response = httpx.get(f"{base_url.rstrip('/')}/readyz", timeout=timeout_seconds, headers=headers)
        response.raise_for_status()

    return HealthCheck("qdrant", probe)


async def _run_check(check: HealthCheck, timeout_seconds: float) -> ComponentHealth:
    started = time.perf_counter()
    try:
        await asyncio.wait_for(run_in_threadpool(check.probe), timeout=timeout_seconds)
    except Exception as exc:  # any probe failure means "down"; the reason is reported, not raised
        error = "timeout" if isinstance(exc, TimeoutError) else f"{type(exc).__name__}: {exc}"
        log.warning("health_check_failed", component=check.name, error=error)
        return ComponentHealth(
            name=check.name,
            status=ComponentState.DOWN,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            error=error[:300],
        )
    return ComponentHealth(
        name=check.name, status=ComponentState.OK, latency_ms=round((time.perf_counter() - started) * 1000, 1)
    )


def get_health_checks(request: Request) -> Sequence[HealthCheck]:
    return request.app.state.health_checks


def get_health_timeout(request: Request) -> float:
    return request.app.state.settings.health_check_timeout_seconds


router = APIRouter(prefix="/health", tags=["health"])


@router.get("", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    return LivenessResponse(status=ComponentState.OK, version=__version__)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness(
    response: Response,
    checks: Annotated[Sequence[HealthCheck], Depends(get_health_checks)],
    timeout_seconds: Annotated[float, Depends(get_health_timeout)],
) -> ReadinessResponse:
    components = list(await asyncio.gather(*(_run_check(check, timeout_seconds) for check in checks)))
    overall = (
        ComponentState.OK if all(c.status is ComponentState.OK for c in components) else ComponentState.DOWN
    )
    if overall is not ComponentState.OK:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status=overall, version=__version__, components=components)
