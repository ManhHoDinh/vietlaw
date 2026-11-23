from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW
from vietlaw.api.deps import get_db
from vietlaw.api.main import create_app
from vietlaw.config import Settings

pytestmark = pytest.mark.integration

TOKEN = "test-admin-token"


@pytest.fixture
def client(db_session: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, admin_api_token=TOKEN, raw_store_dir=tmp_path / "raw")  # pyright: ignore[reportCallIssue]
    app = create_app(settings, health_checks=[])

    def override_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


def _upload(client: TestClient, text: str, token: str | None = TOKEN) -> dict[str, object]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = client.post(
        "/admin/documents",
        headers=headers,
        files={"file": ("law.txt", text.encode(), "text/plain")},
        data={"source_url": "https://example.test/law"},
    )
    return {"status": response.status_code, "body": response.json()}


def test_upload_requires_the_admin_token(client: TestClient) -> None:
    assert _upload(client, OLD_LAW, token=None)["status"] == 401
    assert _upload(client, OLD_LAW, token="wrong")["status"] == 401


def test_upload_then_read_back(client: TestClient) -> None:
    created = _upload(client, OLD_LAW)
    assert created["status"] == 201
    body = created["body"]
    assert isinstance(body, dict) and body["outcome"] == "created"
    _upload(client, NEW_LAW)
    assert _upload(client, OLD_LAW)["body"]["outcome"] == "unchanged"  # type: ignore[index]

    detail = client.get("/documents/doc:manual:1-2010-qh12").json()
    assert detail["status"] == "expired"
    assert detail["source_url"] == "https://example.test/law"
    assert detail["versions"] == [
        {"id": "ver:1-2010-qh12:2011-01-01", "valid_from": "2011-01-01", "valid_to": "2021-01-01", "status": "active"}
    ]

    provision = client.get("/provisions/ver:2-2020-qh14:2021-01-01#dieu-1/khoan-1".replace("#", "%23")).json()
    assert provision["exact_text"] == "1. Người lao động được nghỉ 14 ngày."
    assert provision["parent_provision_id"] == "ver:2-2020-qh14:2021-01-01#dieu-1"

    listed = client.get("/documents").json()
    assert {d["id"] for d in listed} == {"doc:manual:1-2010-qh12", "doc:manual:2-2020-qh14"}
    assert client.get("/documents/doc:missing").status_code == 404


def test_unsupported_upload_type_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/admin/documents",
        headers={"Authorization": f"Bearer {TOKEN}"},
        files={"file": ("old.doc", b"\xd0\xcf\x11\xe0", "application/msword")},
    )
    assert response.status_code == 415
