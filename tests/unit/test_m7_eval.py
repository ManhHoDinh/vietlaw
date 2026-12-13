"""M7 evaluation framework, no database: metric correctness, benchmark loading, the regression gate, the report.

Metric tests use values worked out by hand, so a wrong formula fails here and not in a report someone trusts.
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any

import pytest

from vietlaw.eval import benchmark, regression, suites
from vietlaw.eval import metrics as mx
from vietlaw.eval.dashboard import build_report, failure_distribution

# --- metric correctness -------------------------------------------------------------------------------------------


def test_recall_mrr_ndcg_match_hand_computed_values() -> None:
    ranking = ["a", "x", "b", "y", "c"]
    assert mx.recall_at_k(ranking, {"a", "b", "c", "d"}, 3) == 0.5  # a and b of four
    assert mx.recall_at_k(ranking, set(), 3) is None  # nothing relevant: not applicable, not zero
    assert mx.reciprocal_rank(["x", "y", "b"], {"b"}) == pytest.approx(1 / 3)
    assert mx.reciprocal_rank(["x"], {"b"}) == 0.0
    # grades a=2, b=1: DCG = 3/log2(2) + 1/log2(4) = 3.5; ideal = 3/log2(2) + 1/log2(3)
    ideal = 3 + 1 / math.log2(3)
    assert mx.ndcg_at_k(ranking, {"a": 2, "b": 1}) == pytest.approx(3.5 / ideal)
    assert mx.ndcg_at_k(["a", "b"], {"a": 2, "b": 1}) == pytest.approx(1.0)


def test_citation_precision_and_recall_are_different_questions() -> None:
    gold = {"ver:x#dieu-1": 2, "ver:x#dieu-2": 1}
    # Cites the required article (at clause level) plus one unrelated article: recall 1, precision 1/2.
    precision, recall = mx.citation_scores(["ver:x#dieu-1/khoan-2", "ver:x#dieu-9"], gold, ["ver:x#dieu-1"])
    assert (precision, recall) == (0.5, 1.0)
    # Cites only useful context and misses the required article: precise but incomplete.
    assert mx.citation_scores(["ver:x#dieu-2"], gold, ["ver:x#dieu-1"]) == (1.0, 0.0)
    assert mx.citation_scores([], gold, ["ver:x#dieu-1"]) == (None, 0.0)
    assert mx.citation_scores(["ver:x#dieu-1"], {}, []) == (None, None)


def test_abstention_scores_count_each_cell() -> None:
    # (abstained, should abstain): 2 right abstentions, 1 wrong abstention, 1 missed, 1 right answer
    scores = mx.binary_scores([(True, True), (True, True), (True, False), (False, True), (False, False)])
    assert scores["precision"] == pytest.approx(2 / 3) and scores["recall"] == pytest.approx(2 / 3)
    assert (scores["tp"], scores["fp"], scores["fn"], scores["tn"]) == (2, 1, 1, 1)
    assert mx.binary_scores([(False, False)])["precision"] is None  # never abstained: precision undefined


def test_mean_skips_missing_values_and_reports_n() -> None:
    assert mx.mean([1.0, None, 0.0, True]) == (pytest.approx(2 / 3), 3)
    assert mx.mean([None, None]) == (None, 0)
    assert mx.percentile([10, 20, 30, 40], 0.5) == 20 and mx.percentile([10, 20, 30, 40], 0.95) == 40
    assert mx.percentile([], 0.5) is None


def test_wilson_interval_is_wide_for_small_samples() -> None:
    low, high = mx.wilson_interval(2, 2) or (0, 0)
    assert high == pytest.approx(1.0) and 0.3 < low < 0.4  # 2 of 2 does not mean 100%
    narrow = mx.wilson_interval(200, 200) or (0, 0)
    assert narrow[0] > 0.98
    assert mx.wilson_interval(0, 0) is None


def test_paired_difference_is_repeatable_and_signed() -> None:
    a = {"q1": 0.0, "q2": 0.0, "q3": 1.0, "q4": None}
    b = {"q1": 1.0, "q2": 1.0, "q3": 1.0, "q4": 1.0}
    first, second = mx.paired_difference(a, b), mx.paired_difference(a, b)
    assert first == second and first is not None
    assert first["diff"] == pytest.approx(2 / 3) and first["n"] == 3 and (first["wins"], first["losses"]) == (2, 0)


def test_expected_facts_accept_any_listed_wording() -> None:
    text = "Người  lao động được nghỉ 6 Tháng, theo Điều 139."
    assert mx.facts_found(text, [["06 tháng", "6 tháng"], ["điều 139"], ["12 ngày"]]) == [True, True, False]


# --- benchmark loading and contamination ----------------------------------------------------------------------------


def test_benchmark_loads_with_every_category_in_both_splits() -> None:
    examples = benchmark.load_examples()
    table = benchmark.split_summary(examples)
    assert set(table) == set(benchmark.CATEGORIES)
    assert all(counts["dev"] >= 1 and counts["test"] >= 2 for counts in table.values())
    for example in examples:
        if example.expected_abstention:
            assert not example.expected_provisions and not example.expected_answer_facts
        elif not example.expected_clarification:
            assert example.expected_provisions and example.citation_requirements.must_cite, example.id
            assert example.expected_answer_facts and example.expected_evidence, example.id


def test_manifest_pins_files_and_detects_an_edit(tmp_path: Path) -> None:
    assert benchmark.verify() == []  # the committed files match the committed manifest
    for relative in benchmark.FILES:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(benchmark.ROOT / relative, target)
    directory = tmp_path / "eval" / "benchmark_v3"
    shutil.copy(benchmark.manifest_path(), directory / benchmark.MANIFEST)
    assert benchmark.verify(tmp_path, directory) == []
    test_file = directory / "test.jsonl"
    test_file.write_text(test_file.read_text(encoding="utf-8").replace("84/2015", "85/2015"), encoding="utf-8")
    problems = benchmark.verify(tmp_path, directory)
    assert len(problems) == 1 and "test.jsonl" in problems[0]
    before = benchmark.manifest_digest(benchmark.load_manifest(directory))
    assert benchmark.record_test_run("unit", "x.json", directory=directory) >= 1
    assert benchmark.manifest_digest(benchmark.load_manifest(directory)) == before  # the run log is not content


def test_held_out_questions_do_not_appear_in_any_other_file() -> None:
    clashes = benchmark.contamination_report()
    leaks = [clash for clash in clashes if "benchmark_v3/test" in clash["a"] + clash["b"]]
    assert leaks == []
    assert not [clash for clash in clashes if "benchmark_v3/dev" in clash["a"] + clash["b"]]


def test_duplicate_ids_and_unknown_categories_are_refused(tmp_path: Path) -> None:
    row = json.loads((benchmark.BENCHMARK_DIR / "dev.jsonl").read_text(encoding="utf-8").splitlines()[0])
    (tmp_path / "dev.jsonl").write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        benchmark.load_examples("dev", directory=tmp_path)
    (tmp_path / "dev.jsonl").write_text(json.dumps({**row, "category": "made_up"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown categories"):
        benchmark.load_examples("dev", directory=tmp_path)


# --- regression gate ------------------------------------------------------------------------------------------------


def _run(**values: float | None) -> dict[str, Any]:
    metrics = {
        "recall@5": {"value": values.get("recall", 0.9), "better": "higher", "unit": "share", "n": 20},
        "leakage@5": {"value": values.get("leakage", 0.0), "better": "lower", "unit": "share", "n": 20},
        "latency_p50_ms": {"value": 500.0, "better": "lower", "unit": "ms", "n": 20},
        "works": {"value": 6.0, "better": "info", "unit": "count", "n": None},
    }
    return {"meta": {}, "suites": {"retrieval": {"metrics": metrics, "skipped": None},
                                   "agent": {"metrics": {"citation_precision": {
                                       "value": values.get("precision", 0.8), "better": "higher", "unit": "share",
                                       "n": 20}}, "skipped": None}}}  # fmt: skip


def test_baseline_gates_quality_metrics_only() -> None:
    baseline = regression.make_baseline(_run())
    assert set(baseline["metrics"]) == {"retrieval.recall@5", "retrieval.leakage@5", "agent.citation_precision"}
    assert baseline["metrics"]["retrieval.recall@5"]["tolerance"] == 0.05  # one case of 20
    assert baseline["metrics"]["agent.citation_precision"]["tolerance"] == regression.NOISY_TOLERANCE


def test_gate_passes_within_tolerance_and_fails_beyond_it() -> None:
    baseline = regression.make_baseline(_run())
    assert regression.failed(regression.compare(_run(recall=0.85), baseline)) == []  # one case lower: noise
    worse = regression.compare(_run(recall=0.80, leakage=0.10), baseline)
    assert {c.key for c in regression.failed(worse)} == {"retrieval.recall@5", "retrieval.leakage@5"}
    better = regression.compare(_run(recall=1.0), baseline)
    assert [c.state for c in better if c.key == "retrieval.recall@5"] == ["improved"]
    assert "REGRESSED" in regression.render(worse)


def test_a_metric_that_disappears_fails_the_gate() -> None:
    baseline = regression.make_baseline(_run())
    run = _run()
    del run["suites"]["retrieval"]["metrics"]["recall@5"]
    assert [c.state for c in regression.failed(regression.compare(run, baseline))] == ["missing"]
    # ... unless that suite was not run at all and the caller says so.
    del run["suites"]["retrieval"]
    assert regression.failed(regression.compare(run, baseline, suites={"agent"})) == []


def test_hand_edited_tolerances_survive_a_baseline_update() -> None:
    baseline = regression.make_baseline(_run())
    baseline["metrics"]["agent.citation_precision"]["tolerance"] = 0.2
    updated = regression.make_baseline(_run(precision=0.7), previous=baseline)
    assert updated["metrics"]["agent.citation_precision"] == {"value": 0.7, "better": "higher", "n": 20,
                                                              "tolerance": 0.2}  # fmt: skip


# --- suites: pure parts ---------------------------------------------------------------------------------------------


def test_update_metrics_regroup_the_scenarios() -> None:
    names = {name for scenarios in suites.UPDATE_METRICS.values() for name in scenarios}
    report = {"cases": [{"name": name, "passed": name != "rollback_restores_state", "detail": "d"} for name in names],
              "efficiency": {"replacement": {"chunks_in_index": 4, "embeddings_generated": 1}}}  # fmt: skip
    result = suites.update_pipeline(None, report=report)  # pyright: ignore[reportArgumentType]
    assert result.metrics["rollback_correctness"].value == 0.0 and result.metrics["idempotency"].value == 1.0
    assert result.metrics["incremental_processing_efficiency"].value == 0.75
    assert [f["id"] for f in result.failures] == ["rollback_restores_state"]


def test_a_crashing_suite_is_reported_not_raised() -> None:
    def boom() -> suites.SuiteResult:
        raise RuntimeError("no index")

    result = suites.timed("retrieval", boom)
    assert result.skipped == "RuntimeError: no index" and result.as_dict()["metrics"] == {}


def test_share_reports_none_when_nothing_was_counted() -> None:
    assert suites.share(0, 0).value is None
    metric = suites.share(3, 4, better="lower")
    assert metric.value == 0.75 and metric.n == 4 and metric.interval is not None


# --- dashboard ------------------------------------------------------------------------------------------------------


def test_report_renders_every_section_from_result_files(tmp_path: Path) -> None:
    run = _run()
    run["meta"] = {"benchmark": "vietlaw-bench 3.0.0", "benchmark_digest": "abc", "commit": "1234567", "split": "dev"}
    run["suites"]["retrieval"].update(failures=[{"kind": "retrieval_ranked_low", "id": "q1", "detail": "<b>x</b>"}],
                                      notes=["a <note>"], details={})  # fmt: skip
    run["suites"]["agent"].update(failures=[], notes=[], details={})
    (tmp_path / "m7_run_dev_20261129T000000.json").write_text(json.dumps(run), encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    earlier = _run(recall=1.0)
    earlier["meta"] = {"split": "dev"}
    regression.save(regression.make_baseline(earlier), baseline)
    page, markdown = build_report(tmp_path, baseline)
    for heading in ("System quality", "Retrieval", "Agent", "Failure distribution", "Ablation ladder",
                    "Regression comparison"):  # fmt: skip
        assert heading in page and heading in markdown
    assert "<b>x</b>" not in page and "a &lt;note&gt;" in page  # result text is escaped
    assert "retrieval_ranked_low" in markdown and "regressed" in markdown
    assert failure_distribution(run) == [("retrieval_ranked_low", 1)]


def test_report_without_results_says_so(tmp_path: Path) -> None:
    page, markdown = build_report(tmp_path, tmp_path / "none.json")
    assert "No ladder result yet" in markdown and "No baseline yet" in markdown and "<html" in page
