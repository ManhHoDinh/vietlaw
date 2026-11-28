"""`POST /demo/agent`: the minimal demo agent over HTTP (M1 teaching example)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from pydantic_ai.models import Model

from vietlaw.agent.demo import DemoOutcome, run_demo
from vietlaw.api.deps import get_app_settings
from vietlaw.config import Settings

router = APIRouter(prefix="/demo", tags=["demo"])


class DemoRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


def get_demo_model(request: Request) -> Model | str:
    """The model for the demo agent. A dependency, so tests swap in a scripted model with dependency_overrides."""
    from vietlaw.agent.research import resolve_model

    settings: Settings = request.app.state.settings
    return resolve_model(settings, settings.llm_fast_model)


@router.post("/agent", response_model=DemoOutcome)
async def demo_agent(
    body: DemoRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_app_settings)],
    model: Annotated[Model | str, Depends(get_demo_model)],
) -> DemoOutcome:
    outcome = await run_demo(body.question, settings=settings, model=model)
    if outcome.status == "model_unavailable":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return outcome
