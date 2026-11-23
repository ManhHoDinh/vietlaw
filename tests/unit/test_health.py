from __future__ import annotations

import time

from fastapi.testclient import TestClient

from vietlaw.api.health import HealthCheck
from vietlaw.api.main import REQUEST_ID_HEADER, create_app
from vietlaw.config import Settings


def _ok() -> None:
    return None


def _boom() -> None:
    raise ConnectionError("connection refused")


def _slow() -> None:
    time.sleep(1.0)


def _client(*checks: HealthCheck, timeout: float = 2.0) -> TestClient:
    settings = Settings(_env_file=None, health_check_timeout_seconds=timeout)  # pyright: ignore[reportCallIssue]
    return TestClient(create_app(settings, health_checks=list(checks)))


def test_liveness_does_not_touch_dependencies() -> None:
    response = _client(HealthCheck("postgres", _boom)).get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readiness_ok_when_all_components_ok() -> None:
    response = _client(HealthCheck("postgres", _ok), HealthCheck("qdrant", _ok)).get("/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {c["name"]: c["status"] for c in body["components"]} == {"postgres": "ok", "qdrant": "ok"}


def test_readiness_reports_the_failing_component_with_503() -> None:
    response = _client(HealthCheck("postgres", _ok), HealthCheck("qdrant", _boom)).get("/health/ready")
    assert response.status_code == 503
    components = {c["name"]: c for c in response.json()["components"]}
    assert components["postgres"]["status"] == "ok"
    assert components["qdrant"]["status"] == "down"
    assert "connection refused" in components["qdrant"]["error"]


def test_readiness_times_out_slow_component() -> None:
    response = _client(HealthCheck("qdrant", _slow), timeout=0.1).get("/health/ready")
    assert response.status_code == 503
    assert response.json()["components"][0]["error"] == "timeout"


def test_request_id_is_echoed_or_generated() -> None:
    client = _client()
    assert (
        client.get("/health", headers={REQUEST_ID_HEADER: "abc-123"}).headers[REQUEST_ID_HEADER] == "abc-123"
    )
    generated = client.get("/health").headers[REQUEST_ID_HEADER]
    assert len(generated) == 32


def test_oversized_request_id_is_replaced() -> None:
    response = _client().get("/health", headers={REQUEST_ID_HEADER: "x" * 500})
    assert response.headers[REQUEST_ID_HEADER] != "x" * 500
