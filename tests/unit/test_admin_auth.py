from __future__ import annotations

from fastapi.testclient import TestClient

from vietlaw.api.main import create_app
from vietlaw.config import Settings


def _client(token: str | None) -> TestClient:
    settings = Settings(_env_file=None, admin_api_token=token)  # pyright: ignore[reportCallIssue]
    return TestClient(create_app(settings, health_checks=[]))


def test_admin_endpoints_are_disabled_without_a_configured_token() -> None:
    response = _client(None).post("/admin/documents", headers={"Authorization": "Bearer anything"})
    assert response.status_code == 503


def test_admin_endpoints_reject_missing_or_wrong_token() -> None:
    client = _client("right-token")
    assert client.post("/admin/documents").status_code == 401
    response = client.post("/admin/documents", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
