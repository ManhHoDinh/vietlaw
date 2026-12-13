"""Readable trace export of one agent run (M7): ``GET /runs/{run_id}/trace`` as JSON or Markdown.

Redaction is always on here: the export is meant to be shared, and the raw rows stay available to operators
through the CLI (``vietlaw trace --no-redact``).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse

from vietlaw.api.deps import DbSession
from vietlaw.traces import build_trace, render_markdown

router = APIRouter(tags=["observability"])


@router.get(
    "/runs/{run_id}/trace",
    responses={200: {"content": {"application/json": {}, "text/markdown": {}}}, 404: {"description": "unknown run"}},
)
def run_trace(
    run_id: uuid.UUID,
    session: DbSession,
    format: Annotated[Literal["json", "markdown"], Query(description="json (default) or markdown")] = "json",
) -> Response:
    """The run's trace in eleven sections, from the request to the outcome, with secrets and personal data masked."""
    try:
        trace = build_trace(session, run_id, redact_content=True)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found") from exc
    if format == "markdown":
        return Response(render_markdown(trace), media_type="text/markdown; charset=utf-8")
    return JSONResponse(trace)
