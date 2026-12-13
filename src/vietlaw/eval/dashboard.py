"""The M7 quality report: one static HTML page and a Markdown summary, built from the result files.

No server, no database, no JavaScript framework: the page is a file that can be opened, committed and diffed.
It shows, from the latest ``m7_run``, ``m7_answers`` and ``m7_ladder`` results: system quality per suite, retrieval
and agent metrics, the update pipeline, where failures fall, latency and cost, the ablation ladder, and the
comparison with the regression baseline.
"""

from __future__ import annotations

import html
import json
from collections import Counter
from pathlib import Path
from typing import Any

from vietlaw.eval import regression

HEADLINE = {  # the one number shown per suite on the top row
    "data_quality": "articles_in_released_index", "ontology": "validation_pass_rate", "citation": "target_accuracy",
    "retrieval": "recall@5", "temporal": "version_accuracy", "update": "scenario_pass_rate",
    "verifier": "clean_answers_accepted", "agent": "citation_precision", "end_to_end": "pass_rate",
}  # fmt: skip
TITLES = {
    "data_quality": "Data quality", "ontology": "Ontology quality", "citation": "Citation grounding",
    "retrieval": "Retrieval", "temporal": "Temporal reasoning", "update": "Update pipeline",
    "verifier": "Answer verifier (fault injection)", "agent": "Agent", "end_to_end": "End-to-end answers",
}  # fmt: skip
_CSS = """
:root{--bg:#fbfbf9;--fg:#1c1d1f;--muted:#666a70;--line:#dcdcd6;--card:#fff;--good:#1f7a4d;--bad:#b3261e;--bar:#3b6ea5}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#15171a;--fg:#e8e8e6;--muted:#9a9ea5;
--line:#2c3036;--card:#1c1f23;--good:#5fc08a;--bad:#f0857d;--bar:#7aa7d8}}
:root[data-theme="dark"]{--bg:#15171a;--fg:#e8e8e6;--muted:#9a9ea5;--line:#2c3036;--card:#1c1f23;--good:#5fc08a;
--bad:#f0857d;--bar:#7aa7d8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px 64px}h1{font-size:24px;margin:0 0 4px}
h2{font-size:18px;margin:36px 0 8px;padding-top:12px;border-top:1px solid var(--line)}
p.meta,td.note,.muted{color:var(--muted);font-size:13px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px;margin:16px 0}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px}
.tile b{display:block;font-size:26px;font-variant-numeric:tabular-nums}.tile span{font-size:13px;color:var(--muted)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px;margin:8px 0}
th,td{text-align:left;padding:5px 10px 5px 0;border-bottom:1px solid var(--line);vertical-align:top}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{display:inline-block;height:10px;background:var(--bar);border-radius:2px;vertical-align:middle;margin-right:6px}
.good{color:var(--good)}.bad{color:var(--bad)}code{font-size:13px}
"""


def _load(path: Path | None) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else None


def _latest(results: Path, action: str) -> Path | None:
    """The newest result of an action, preferring the held-out split when both exist."""
    found = sorted(results.glob(f"m7_{action}_*.json"), key=lambda p: p.name.rsplit("_", 1)[-1])
    test = [path for path in found if f"m7_{action}_test_" in path.name]
    return (test or found or [None])[-1]


def fmt(metric: dict[str, Any]) -> str:
    value = metric.get("value")
    if value is None:
        return "n/a"
    unit = metric.get("unit", "share")
    if unit == "share":
        return f"{value * 100:.1f}%" if 0 <= value <= 1 else f"{value:.3f}"
    if unit == "ms":
        return f"{value:,.0f} ms"
    if unit == "s":
        return f"{value:.1f} s"
    if unit == "usd":
        return f"${value:.4f}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _interval(metric: dict[str, Any]) -> str:
    interval = metric.get("interval")
    if not interval or metric.get("unit", "share") != "share":
        return ""
    return f"{interval[0] * 100:.0f}–{interval[1] * 100:.0f}%"


def _suite_rows(suite: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for key, metric in suite["metrics"].items():
        if metric["value"] is None:
            continue
        direction = {"higher": "↑", "lower": "↓", "info": ""}[metric["better"]]
        rows.append([key, fmt(metric), "" if metric.get("n") is None else str(metric["n"]), _interval(metric),
                     direction, metric.get("note") or ""])  # fmt: skip
    return rows


def failure_distribution(*reports: dict[str, Any] | None) -> list[tuple[str, int]]:
    """Failing cases by kind over every suite of the given reports, most frequent first."""
    kinds: Counter[str] = Counter()
    for report in reports:
        for suite in (report or {}).get("suites", {}).values():
            for failure in suite.get("failures", []):
                kinds[str(failure["kind"]).split(":")[0] if failure["kind"].startswith("abstained_wrongly")
                      else str(failure["kind"])] += int(failure.get("count", 1) if failure["kind"].startswith(
                          "validation") else 1)  # fmt: skip
    return kinds.most_common()


def ladder_rows(ladder: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    keys = ["recall@5", "mrr@10", "ndcg@10", "provision_recall@5", "citation_acc", "entity_acc", "temporal_acc",
            "leakage@5", "latency_p50_ms"]  # fmt: skip
    rows: list[list[str]] = []
    for arm in ladder["arms"]:
        if arm.get("skipped"):
            rows.append([arm["arm"], arm["label"], *["–"] * len(keys)])
            continue
        cells = [f"{arm['metrics'][k]['value']:.3f}" if k in arm["metrics"] and k != "latency_p50_ms"
                 else (f"{arm['metrics'][k]['value']:,.0f}" if k in arm["metrics"] else "") for k in keys]  # fmt: skip
        rows.append([arm["arm"], arm["label"], *cells])
    return ["arm", "adds", *keys], rows


def step_rows(ladder: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    keys = ["recall@5", "mrr@10", "ndcg@10", "temporal_acc", "leakage@5", "entity_acc"]
    rows: list[list[str]] = []
    for step in ladder["steps"]:
        cells: list[str] = []
        for key in keys:
            diff = step.get(key)
            if not diff:
                cells.append("")
                continue
            clear = diff["low"] > 0 or diff["high"] < 0
            text = f"{diff['diff']:+.3f} [{diff['low']:+.3f}, {diff['high']:+.3f}] ({diff['wins']}/{diff['losses']})"
            cells.append(f"**{text}**" if clear else text)
        rows.append([f"{step['from']} → {step['to']}", *cells])
    return ["step", *keys], rows


def _md_table(head: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def ladder_markdown(ladder: dict[str, Any]) -> str:
    verifier = ladder["verifier"]["metrics"]
    parts = [_md_table(*ladder_rows(ladder)), "", "Paired differences (95% bootstrap interval; wins/losses):", "",
             _md_table(*step_rows(ladder)), "", "A6/A7 at answer level (fault injection):", ""]  # fmt: skip
    parts.append(_md_table(["metric", "value", "n"],
                           [[k, fmt(v), str(v.get("n") or "")] for k, v in verifier.items() if v["value"] is not None]))  # fmt: skip  # noqa: E501
    return "\n".join(parts)


def _html_table(head: list[str], rows: list[list[str]], numeric_from: int = 1) -> str:
    def cell(tag: str, index: int, text: str) -> str:
        cls = ' class="num"' if index >= numeric_from else ""
        body = html.escape(text).replace("**", "")
        return f"<{tag}{cls}>{body}</{tag}>"

    out = ['<div class="scroll"><table><thead><tr>']
    out += [cell("th", i, h) for i, h in enumerate(head)]
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>" + "".join(cell("td", i, c) for i, c in enumerate(row)) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def build_report(results: Path, baseline_path: Path) -> tuple[str, str]:
    """(html, markdown) from the latest result files. Sections with no data say so instead of disappearing."""
    run_path, answers_path, ladder_path = (_latest(results, action) for action in ("run", "answers", "ladder"))
    run, answers, ladder = _load(run_path), _load(answers_path), _load(ladder_path)
    suites: dict[str, Any] = {**(run or {}).get("suites", {}), **(answers or {}).get("suites", {})}
    md: list[str] = ["# VietLaw quality report (M7)", ""]
    page: list[str] = ["<h1>VietLaw quality report</h1>"]
    sources = [f"{label}: `{path.name}`" for label, path in
               (("suites", run_path), ("answers", answers_path), ("ladder", ladder_path)) if path]  # fmt: skip
    meta = (run or answers or ladder or {}).get("meta", {})
    line = (f"Benchmark {meta.get('benchmark', '?')} (digest {meta.get('benchmark_digest', '?')}), commit "
            f"{meta.get('commit', '?')}. " + "; ".join(sources))  # fmt: skip
    md += [line, ""]
    page.append(f'<p class="meta">{html.escape(line).replace("`", "")}</p>')

    tiles: list[str] = []
    headline_rows: list[list[str]] = []
    for name, suite in suites.items():
        base = name.split(":")[0]
        key = HEADLINE.get(base)
        if key is None or suite.get("skipped") or key not in suite["metrics"]:
            continue
        metric = suite["metrics"][key]
        label = f"{TITLES.get(base, base)}{' (' + name.split(':')[1] + ')' if ':' in name else ''}"
        tiles.append(f'<div class="tile"><span>{html.escape(label)}</span><b>{fmt(metric)}</b>'
                     f"<span>{html.escape(key)}, n={metric.get('n') or '–'}</span></div>")  # fmt: skip
        headline_rows.append([label, key, fmt(metric), str(metric.get("n") or ""), _interval(metric)])
    page.append('<h2>System quality</h2><div class="tiles">' + "".join(tiles) + "</div>")
    md += ["## System quality", "", _md_table(["suite", "headline metric", "value", "n", "95% interval"],
                                              headline_rows), ""]  # fmt: skip

    for name, suite in suites.items():
        base = name.split(":")[0]
        title = f"{TITLES.get(base, base)}{' — ' + name.split(':')[1] if ':' in name else ''}"
        page.append(f"<h2>{html.escape(title)}</h2>")
        md += [f"## {title}", ""]
        if suite.get("skipped"):
            page.append(f'<p class="bad">Skipped: {html.escape(suite["skipped"])}</p>')
            md += [f"Skipped: {suite['skipped']}", ""]
            continue
        head = ["metric", "value", "n", "95% interval", "better", "note"]
        rows = _suite_rows(suite)
        page.append(_html_table(head, rows))
        md += [_md_table(head, rows), ""]
        for note in suite.get("notes", []):
            page.append(f'<p class="muted">{html.escape(note)}</p>')
            md += [f"_{note}_", ""]
        categories = suite.get("details", {}).get("by_category")
        if categories:
            cat_rows = [[cat, str(v["n"]), str(v.get("passed", v["n"] - v.get("failed", 0)))]
                        for cat, v in sorted(categories.items())]  # fmt: skip
            page.append(_html_table(["category", "cases", "passed"], cat_rows))
            md += [_md_table(["category", "cases", "passed"], cat_rows), ""]

    distribution = failure_distribution(run, answers)
    page.append("<h2>Failure distribution</h2>")
    md += ["## Failure distribution", ""]
    if distribution:
        top = max(count for _, count in distribution)
        body = "".join(
            f"<tr><td>{html.escape(kind)}</td><td class='num'>{count}</td>"
            f"<td><span class='bar' style='width:{max(2, round(220 * count / top))}px'></span></td></tr>"
            for kind, count in distribution
        )
        page.append(f'<div class="scroll"><table><thead><tr><th>kind</th><th class="num">cases</th><th></th></tr>'
                    f"</thead><tbody>{body}</tbody></table></div>")  # fmt: skip
        md += [_md_table(["kind", "cases"], [[kind, str(count)] for kind, count in distribution]), ""]
    else:
        page.append("<p>No failing cases recorded.</p>")
        md += ["No failing cases recorded.", ""]

    page.append("<h2>Ablation ladder</h2>")
    md += ["## Ablation ladder", ""]
    if ladder:
        page.append(_html_table(*ladder_rows(ladder), numeric_from=2))
        page.append('<p class="muted">Paired differences, 95% bootstrap interval, (wins/losses):</p>')
        page.append(_html_table(*step_rows(ladder)))
        md += [ladder_markdown(ladder), ""]
    else:
        page.append("<p>No ladder result yet (<code>vietlaw quality ladder</code>).</p>")
        md += ["No ladder result yet.", ""]

    page.append("<h2>Regression comparison</h2>")
    md += ["## Regression comparison", ""]
    baseline = regression.load(baseline_path) if baseline_path.is_file() else None
    # A baseline belongs to one split: dev numbers and held-out numbers are different question sets.
    base_split = (baseline or {}).get("from_run", {}).get("split")
    gate_candidates = sorted(results.glob(f"m7_run_{base_split}_*.json"), key=lambda p: p.name.rsplit("_", 1)[-1])
    gate_run = _load(gate_candidates[-1]) if baseline and gate_candidates else None
    if baseline is not None and gate_run is not None:
        gated = gate_run["suites"]
        changes = regression.compare(gate_run, baseline, suites=set(gated))
        moved = [c for c in changes if c.state != "ok"]
        bad = regression.failed(changes)
        improved = sum(c.state == "improved" for c in changes)
        verdict = (
            f"{gate_candidates[-1].name} ({base_split} split): {len(changes)} metrics compared with "
            f"{baseline_path.as_posix()}: {len(bad)} failing, {improved} improved."
        )
        page.append(f'<p class="{"bad" if bad else "good"}">{html.escape(verdict)}</p>')
        md += [verdict, ""]
        if moved:
            rows = [[c.state, c.key, "" if c.baseline is None else f"{c.baseline:.3f}",
                     "" if c.current is None else f"{c.current:.3f}", f"{c.tolerance:g}"] for c in moved]  # fmt: skip
            head = ["state", "metric", "baseline", "current", "tolerance"]
            page.append(_html_table(head, rows, numeric_from=2))
            md += [_md_table(head, rows), ""]
    else:
        page.append("<p>No baseline yet (<code>vietlaw quality gate --update-baseline</code>).</p>")
        md += ["No baseline yet.", ""]

    document = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>VietLaw Quality Report</title>'
        f"<style>{_CSS}</style></head><body><main>{''.join(page)}</main></body></html>"
    )
    return document, "\n".join(md)
