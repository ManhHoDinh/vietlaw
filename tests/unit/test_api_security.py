from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from vietlaw.api.main import REQUEST_ID_HEADER, create_app
from vietlaw.api.security import SlidingWindowLimiter
from vietlaw.config import Settings


def _client(**overrides: object) -> TestClient:
    settings = Settings(_env_file=None, **overrides)  # pyright: ignore[reportCallIssue, reportArgumentType]
    return TestClient(create_app(settings, health_checks=[]))


def test_limiter_allows_the_limit_then_reports_the_wait_and_recovers() -> None:
    now = [0.0]
    limiter = SlidingWindowLimiter(2, 60, clock=lambda: now[0])
    assert limiter.check("a") == 0 and limiter.check("a") == 0
    assert limiter.check("a") == pytest.approx(60)
    assert limiter.check("b") == 0  # another client is unaffected
    now[0] = 61
    assert limiter.check("a") == 0


def test_limiter_memory_is_bounded() -> None:
    limiter = SlidingWindowLimiter(1, 60, max_keys=3)
    for i in range(10):
        limiter.check(f"client-{i}")
    assert len(limiter._events) == 3  # pyright: ignore[reportPrivateUsage]


def test_zero_limit_means_unlimited() -> None:
    limiter = SlidingWindowLimiter(0)
    assert all(limiter.check("a") == 0 for _ in range(50))


def test_general_rate_limit_returns_429_with_retry_after_and_request_id() -> None:
    client = _client(rate_limit_per_minute=3)
    assert [client.get("/research/tools").status_code for _ in range(3)] == [200, 200, 200]
    blocked = client.get("/research/tools")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    assert blocked.headers[REQUEST_ID_HEADER]


def test_llm_endpoints_have_their_own_stricter_limit() -> None:
    client = _client(rate_limit_llm_per_minute=1)
    # An invalid body is rejected by validation (422) after the limiter has counted the call.
    assert client.post("/chat", json={}).status_code == 422
    assert client.post("/chat", json={}).status_code == 429
    assert client.post("/research", json={}).status_code == 429  # same bucket
    assert client.get("/research/tools").status_code == 200  # the general bucket is separate


def test_health_is_exempt_from_rate_limits() -> None:
    client = _client(rate_limit_per_minute=1)
    assert [client.get("/health").status_code for _ in range(5)] == [200] * 5


def test_oversized_json_body_is_rejected_before_parsing() -> None:
    client = _client(max_request_body_bytes=1024)
    response = client.post("/search", content=b"x" * 2000, headers={"content-type": "application/json"})
    assert response.status_code == 413


def test_security_headers_are_set() -> None:
    response = _client().get("/research/tools")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_access_token_is_off_by_default_and_enforced_when_set() -> None:
    assert _client().get("/research/tools").status_code == 200

    client = _client(api_access_token="reader-token", admin_api_token="admin-token")
    assert client.get("/research/tools").status_code == 401
    assert client.get("/research/tools", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/research/tools", headers={"Authorization": "Bearer reader-token"}).status_code == 200
    assert client.get("/research/tools", headers={"X-API-Key": "reader-token"}).status_code == 200
    assert client.get("/research/tools", headers={"Authorization": "Bearer admin-token"}).status_code == 200
    assert client.get("/health").status_code == 200  # probes stay open


@pytest.mark.parametrize(
    "overrides",
    [
        {"admin_api_token": "short"},
        {"admin_api_token": "a" * 32},  # development database password
        {"admin_api_token": "a" * 32, "database_url": "postgresql+psycopg://u:p@db/x", "cors_origins": ["*"]},
    ],
)
def test_prod_refuses_weak_configuration(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="prod", **overrides)  # pyright: ignore[reportCallIssue, reportArgumentType]


def test_prod_accepts_a_complete_configuration() -> None:
    overrides: dict[str, object] = {
        "admin_api_token": "a" * 32,
        "database_url": "postgresql+psycopg://vietlaw:a-real-password@db/vietlaw",
    }
    settings = Settings(_env_file=None, env="prod", **overrides)  # pyright: ignore[reportCallIssue, reportArgumentType]
    assert settings.env.value == "prod"
