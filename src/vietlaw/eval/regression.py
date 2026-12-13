"""Regression gate (M7): compare a run with a stored baseline and fail loudly when quality drops.

A baseline is a JSON file of ``"suite.metric": {value, better, tolerance, n}``. ``compare`` classifies every gated
metric as ok / improved / regressed / missing. The gate fails on *regressed* and on *missing* (a metric that
silently stops being computed is how regressions hide).

Tolerance is the part that needs judgement. A metric on n cases cannot move by less than 1/n, and metrics from
model runs vary between identical runs. So the default tolerance is one case (1/n) for deterministic suites and
is set wider, by hand, for the agent suites. A gate tighter than the noise fails at random and gets ignored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BASELINE_PATH = Path("eval/baselines/m7_baseline.json")
# Suites whose numbers are exactly repeatable: gated at one case. The rest: gated at NOISY_TOLERANCE.
DETERMINISTIC = {"data_quality", "ontology", "citation", "temporal", "update", "verifier", "retrieval"}
NOISY_TOLERANCE = 0.10
# Wall-clock and spend metrics depend on the machine and the provider: reported, compared, never gated.
UNGATED_UNITS = {"ms", "s", "usd", "tokens"}


@dataclass(frozen=True, slots=True)
class Change:
    key: str
    state: str  # ok | improved | regressed | missing | new
    baseline: float | None
    current: float | None
    tolerance: float
    better: str

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "state": self.state, "baseline": self.baseline, "current": self.current,
                "tolerance": self.tolerance, "better": self.better}  # fmt: skip


def gated_metrics(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Flatten a run to ``suite.metric`` entries that a gate can hold: a value, a direction, not a timing."""
    flat: dict[str, dict[str, Any]] = {}
    for suite_name, suite in run.get("suites", {}).items():
        if suite.get("skipped"):
            continue
        for metric_name, metric in suite["metrics"].items():
            if metric["value"] is None or metric["better"] == "info" or metric["unit"] in UNGATED_UNITS:
                continue
            flat[f"{suite_name}.{metric_name}"] = metric
    return flat


def default_tolerance(suite: str, metric: dict[str, Any]) -> float:
    if suite.split(":")[0] not in DETERMINISTIC:
        return NOISY_TOLERANCE
    if metric["unit"] == "count":
        return 0.0
    n = metric.get("n")
    return round(1 / n, 4) if n else 0.0


def make_baseline(run: dict[str, Any], *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """A baseline from a run. Tolerances edited by hand in the previous baseline are kept."""
    old = (previous or {}).get("metrics", {})
    metrics: dict[str, Any] = {}
    for key, metric in gated_metrics(run).items():
        suite = key.split(".")[0]
        tolerance = old.get(key, {}).get("tolerance", default_tolerance(suite, metric))
        metrics[key] = {"value": metric["value"], "better": metric["better"], "n": metric.get("n"),
                        "tolerance": tolerance}  # fmt: skip
    return {"from_run": run.get("meta", {}), "metrics": metrics}


def compare(run: dict[str, Any], baseline: dict[str, Any], *, suites: set[str] | None = None) -> list[Change]:
    """Every baseline metric against the run. ``suites`` limits the check to the suites that were run."""
    current = gated_metrics(run)
    changes: list[Change] = []
    for key, expected in baseline["metrics"].items():
        suite = key.split(".")[0]
        if suites is not None and suite not in suites:
            continue
        tolerance, better, old = float(expected["tolerance"]), expected["better"], float(expected["value"])
        if key not in current:
            changes.append(Change(key, "missing", old, None, tolerance, better))
            continue
        new = float(current[key]["value"])
        gain = new - old if better == "higher" else old - new
        state = "regressed" if gain < -tolerance - 1e-9 else ("improved" if gain > tolerance + 1e-9 else "ok")
        changes.append(Change(key, state, old, new, tolerance, better))
    for key, metric in current.items():
        if key not in baseline["metrics"] and (suites is None or key.split(".")[0] in suites):
            changes.append(Change(key, "new", None, float(metric["value"]), 0.0, metric["better"]))
    return changes


def failed(changes: list[Change]) -> list[Change]:
    return [change for change in changes if change.state in {"regressed", "missing"}]


def load(path: Path = BASELINE_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save(baseline: dict[str, Any], path: Path = BASELINE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def render(changes: list[Change]) -> str:
    lines: list[str] = []
    for change in sorted(changes, key=lambda c: ({"regressed": 0, "missing": 1, "improved": 2}.get(c.state, 3), c.key)):
        if change.state == "ok":
            continue
        old = "-" if change.baseline is None else f"{change.baseline:.3f}"
        new = "-" if change.current is None else f"{change.current:.3f}"
        lines.append(f"{change.state.upper():<9} {change.key}: {old} -> {new} (tolerance {change.tolerance:g})")
    bad = failed(changes)
    checked = sum(change.state != "new" for change in changes)
    lines.append(f"{checked} gated metrics checked, {len(bad)} failing")
    return "\n".join(lines)
