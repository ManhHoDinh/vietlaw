"""Shared FastAPI dependencies: DB sessions and admin authentication."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db.session import get_session_factory

_bearer = HTTPBearer(auto_error=False)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def require_admin(
    settings: Annotated[Settings, Depends(get_app_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    """Bearer-token check for administrative endpoints (FR-25). Returns the actor name for audit logs."""
    if settings.admin_api_token is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "admin endpoints are disabled: no admin token set")
    expected = settings.admin_api_token.get_secret_value()
    if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), expected.encode()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid or missing admin token", headers={"WWW-Authenticate": "Bearer"}
        )
    return "admin-api"


DbSession = Annotated[Session, Depends(get_db)]
AdminActor = Annotated[str, Depends(require_admin)]
