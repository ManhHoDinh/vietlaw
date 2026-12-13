"""POST /retrieve: the M4 retrieval pipeline over HTTP, returning structured evidence and the stage trace."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from vietlaw.api.deps import DbSession, get_app_settings
from vietlaw.config import Settings
from vietlaw.retrieval.evidence import Evidence
from vietlaw.retrieval.pipeline import (
    DEFAULT_PRESET,
    PRESETS,
    NoIndexError,
    RetrievalPipeline,
    RetrievalRequest,
    StageTrace,
    TemporalScope,
)
from vietlaw.retrieval.runtime import get_embedder, get_qdrant

router = APIRouter(tags=["retrieval"])


class RetrieveBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    as_of: dt.date | None = Field(
        default=None, description="Law applicable on this date; default: a date in the question, else today"
    )
    fact_date: dt.date | None = Field(default=None, description="When the legal fact happened; decides if given")
    include_history: bool = False
    top_k: int = Field(default=10, ge=1, le=50)
    preset: str = Field(default=DEFAULT_PRESET, pattern=r"^R[0-5]$", description="Ablation preset R0..R5")
    rerank: bool | None = Field(default=None, description="Override the preset's reranking switch")
    graph: bool | None = Field(default=None, description="Override the preset's graph expansion switch")
    document_types: list[str] | None = None
    work_ids: list[str] | None = None
    index_version_id: str | None = Field(default=None, pattern=r"^idx-\d+$")
    include_trace: bool = True


class EntityOut(BaseModel):
    mention: str
    ambiguous: bool
    in_corpus: bool
    candidates: list[dict[str, Any]]


class RetrieveOut(BaseModel):
    query: str
    config: str
    index_version_id: str
    scope: TemporalScope
    entities: list[EntityOut]
    terms: list[dict[str, str]]
    evidence: list[Evidence]
    trace: list[StageTrace]
    degraded: list[str]


@router.post("/retrieve", response_model=RetrieveOut)
def retrieve(
    body: RetrieveBody, session: DbSession, settings: Annotated[Settings, Depends(get_app_settings)]
) -> RetrieveOut:
    """Ontology-grounded hybrid retrieval. Every item says how it was found and whether it applies on the date."""
    config = PRESETS[body.preset]
    if body.rerank is not None:
        config = config.with_(rerank=body.rerank)
    if body.graph is not None:
        config = config.with_(graph=body.graph)
    pipeline = RetrievalPipeline(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings), config=config)
    try:
        result = pipeline.retrieve(
            RetrievalRequest(
                body.query,
                as_of=body.as_of,
                fact_date=body.fact_date,
                include_history=body.include_history,
                top_k=body.top_k,
                document_types=body.document_types,
                work_ids=body.work_ids,
                index_version_id=body.index_version_id,
            )
        )
    except NoIndexError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return RetrieveOut(
        query=result.query,
        config=result.config,
        index_version_id=result.index_version_id,
        scope=result.scope,
        entities=[
            EntityOut(
                mention=mn.text,
                ambiguous=mn.ambiguous,
                in_corpus=mn.in_corpus,
                candidates=[
                    {
                        "work_id": c.work_id,
                        "label": c.label,
                        "method": c.method.value,
                        "confidence": c.confidence,
                        "reason": c.reason,
                    }
                    for c in mn.candidates
                ],
            )
            for mn in result.entities.mentions
        ],
        terms=[{"term": t.term, "provision_id": t.provision_id} for t in result.entities.terms],
        evidence=result.evidence,
        trace=result.trace if body.include_trace else [],
        degraded=result.degraded,
    )
