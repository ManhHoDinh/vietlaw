"""Tests for M7 benchmark datasets and evaluation API."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from vietlaw.api.health import HealthCheck
from vietlaw.api.main import create_app
from vietlaw.config import Settings

REQUIRED_CATEGORIES = {
    "simple_lookup",
    "multi_provision",
    "exact_citation",
    "historical",
    "latest_law",
    "comparison",
    "amendment_detection",
    "repeal_detection",
    "ambiguous",
    "insufficient_evidence",
    "conflicting_source",
    "prompt_injection",
}


def _load(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_benchmark_v1_splits_cover_all_categories_and_do_not_overlap() -> None:
    dev = _load(Path("eval/benchmark_v1_dev.jsonl"))
    test = _load(Path("eval/benchmark_v1_test.jsonl"))

    assert len(dev) == 24
    assert len(test) == 24
    assert {str(r["category"]) for r in dev} == REQUIRED_CATEGORIES
    assert {str(r["category"]) for r in test} == REQUIRED_CATEGORIES

    dev_queries = {str(r["query"]).strip().lower() for r in dev}
    test_queries = {str(r["query"]).strip().lower() for r in test}
    assert dev_queries.isdisjoint(test_queries)


def test_eval_api_lists_datasets_and_runs() -> None:
    app = create_app(Settings(), health_checks=[HealthCheck("ok", lambda: None)])
    client = TestClient(app)

    datasets = client.get("/eval/datasets")
    assert datasets.status_code == 200
    names = {item["name"] for item in datasets.json()}
    assert {"benchmark_v1_dev", "benchmark_v1_test"}.issubset(names)

    runs = client.get("/eval/runs")
    assert runs.status_code == 200
    assert isinstance(runs.json(), list)

    bad = client.get("/eval/runs/..%2Fsecret.json")
    assert bad.status_code in {400, 404}
