from __future__ import annotations

from fastapi import HTTPException
from fastapi.testclient import TestClient

from vietlaw.api.main import REQUEST_ID_HEADER, create_app
from vietlaw.config import Settings


def _client() -> TestClient:
    app = create_app(Settings(_env_file=None), health_checks=[])  # pyright: ignore[reportCallIssue]

    @app.get("/test/boom")
    def boom() -> None:
        raise RuntimeError("secret internal detail")

    @app.get("/test/not-found")
    def not_found() -> None:
        raise HTTPException(404, "no such thing")

    return TestClient(app)


def test_unhandled_errors_return_500_with_request_id_and_no_internals() -> None:
    response = _client().get("/test/boom", headers={REQUEST_ID_HEADER: "req-42"})
    assert response.status_code == 500
    assert response.json() == {"detail": "internal server error", "request_id": "req-42"}
    assert response.headers[REQUEST_ID_HEADER] == "req-42"
    assert "secret" not in response.text


def test_http_errors_keep_their_status_and_detail() -> None:
    response = _client().get("/test/not-found")
    assert response.status_code == 404
    assert response.json() == {"detail": "no such thing"}
    assert response.headers[REQUEST_ID_HEADER]


def test_invalid_request_id_is_replaced() -> None:
    response = _client().get("/test/not-found", headers={REQUEST_ID_HEADER: "x" * 100})
    assert len(response.headers[REQUEST_ID_HEADER]) == 32
