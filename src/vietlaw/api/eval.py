"""Evaluation datasets and saved benchmark runs (FR-24)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

router = APIRouter(prefix="/eval", tags=["evaluation"])

EVAL_DIR = Path("eval")
RESULTS_DIR = EVAL_DIR / "results"


class DatasetSummary(BaseModel):
    name: str
    path: str
    count: int
    categories: dict[str, int]


class EvalRunSummary(BaseModel):
    filename: str
    kind: str
    evaluated_at: str | None
    meta: dict[str, Any]


@router.get("/datasets", response_model=list[DatasetSummary])
def list_datasets() -> list[DatasetSummary]:
    if not EVAL_DIR.is_dir():
        return []
    out: list[DatasetSummary] = []
    for path in sorted(EVAL_DIR.glob("*.jsonl")):
        cats: Counter[str] = Counter()
        total = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            total += 1
            row = json.loads(line)
            cats[str(row.get("category") or row.get("use_case") or "other")] += 1
        out.append(DatasetSummary(name=path.stem, path=path.as_posix(), count=total, categories=dict(cats)))
    return out


@router.get("/runs", response_model=list[EvalRunSummary])
def list_runs() -> list[EvalRunSummary]:
    if not RESULTS_DIR.is_dir():
        return []
    runs: list[EvalRunSummary] = []
    for path in sorted(RESULTS_DIR.glob("*.json"), reverse=True):
        data: Any = json.loads(path.read_text(encoding="utf-8"))
        data_dict: dict[str, Any] = cast(dict[str, Any], data) if isinstance(data, dict) else {}
        raw_meta: object = data_dict.get("meta")
        meta: dict[str, Any] = cast(dict[str, Any], raw_meta) if isinstance(raw_meta, dict) else {}
        kind = path.name.split("_", 1)[0]
        evaluated_at = str(meta["evaluated_at"]) if meta.get("evaluated_at") is not None else None
        runs.append(
            EvalRunSummary(
                filename=path.name,
                kind=kind,
                evaluated_at=evaluated_at,
                meta=meta,
            )
        )
    return runs


@router.get("/runs/{filename}")
def get_run(filename: str) -> dict[str, Any]:
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".json"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid run filename")
    path = RESULTS_DIR / filename
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"evaluation run {filename!r} not found")
    return json.loads(path.read_text(encoding="utf-8"))
