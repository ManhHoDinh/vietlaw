"""Draw the portfolio charts from stored evaluation results. No numbers are typed in here: every value comes
from a result file written by `vietlaw quality ladder`.

    uv run python scripts/make_charts.py [eval/results/m7_ladder_test_<stamp>.json]

Output: docs/portfolio/charts/ablation_ladder.svg and ablation_steps.svg (static SVG, light surface, readable on
GitHub; each mark has a <title> so hovering shows the exact value and interval).
"""

from __future__ import annotations

import json
import sys
from html import escape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "portfolio" / "charts"

SURFACE, INK, MUTED, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
BLUE, GREY = "#2a78d6", "#8a897f"
FONT = "font-family='system-ui,-apple-system,Segoe UI,Roboto,sans-serif'"

PANELS = [
    ("recall@5", "Recall@5", "higher is better"),
    ("mrr@10", "MRR@10", "higher is better"),
    ("leakage@5", "Leakage@5: stale law in the top 5", "lower is better"),
]
STEP_METRICS = [("entity_acc", "entity accuracy"), ("mrr@10", "MRR@10"), ("leakage@5", "leakage@5")]


def text(
    x: float, y: float, body: str, *, size: int = 12, fill: str = INK, anchor: str = "start", weight: int = 400
) -> str:
    return (
        f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' fill='{fill}' text-anchor='{anchor}' "
        f"font-weight='{weight}' {FONT}>{escape(body)}</text>"
    )


def ladder_chart(data: dict[str, Any]) -> str:
    arms = [a for a in data["arms"] if not a["skipped"]]
    width, panel_h, left, right, top = 860, 150, 230, 70, 70
    height = top + len(PANELS) * (panel_h + 46) + 30
    plot_w = width - left - right
    meta = data["meta"]
    parts = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' role='img' "
        f"aria-label='Ablation ladder on the held-out split'>",
        f"<rect width='{width}' height='{height}' fill='{SURFACE}'/>",
        text(20, 28, "Ablation ladder: what each retrieval stage adds", size=16, weight=600),
        text(
            20,
            48,
            f"Held-out split, {meta['queries']} questions, {meta['benchmark']}, evaluated {meta['evaluated_at'][:10]}. "
            "Whiskers: 95% bootstrap interval.",
            fill=MUTED,
        ),
    ]
    row_h = panel_h / len(arms)
    for index, (key, title, direction) in enumerate(PANELS):
        y0 = top + index * (panel_h + 46)
        parts.append(text(20, y0 + 4, title, size=13, weight=600))
        parts.append(text(20, y0 + 20, direction, size=11, fill=MUTED))
        for tick in (0, 0.25, 0.5, 0.75, 1.0):
            x = left + tick * plot_w
            parts.append(f"<line x1='{x:.1f}' y1='{y0 - 6}' x2='{x:.1f}' y2='{y0 + panel_h}' stroke='{GRID}'/>")
            if index == len(PANELS) - 1:
                parts.append(text(x, y0 + panel_h + 16, f"{tick:.2f}", size=11, fill=MUTED, anchor="middle"))
        for row, arm in enumerate(arms):
            metric = arm["metrics"][key]
            value, (low, high) = metric["value"], metric["interval"] or (metric["value"], metric["value"])
            y = y0 + row * row_h
            bar_w = max(value * plot_w, 1)
            colour = BLUE if arm["arm"] == arms[-1]["arm"] else GREY
            tip = f"{arm['arm']} {arm['label']}: {key} = {value:.3f} (95% interval {low:.3f}–{high:.3f}, n = {metric['n']})"
            parts.append(text(left - 8, y + row_h / 2 + 4, arm["arm"], size=11, fill=MUTED, anchor="end"))
            parts.append(
                f"<path d='M{left},{y + 3:.1f} h{bar_w - 4:.1f} a4,4 0 0 1 4,4 v{row_h - 14:.1f} a4,4 0 0 1 -4,4 "
                f"h-{bar_w - 4:.1f} z' fill='{colour}'><title>{escape(tip)}</title></path>"
            )
            mid = y + row_h / 2 - 1
            parts.append(
                f"<line x1='{left + low * plot_w:.1f}' y1='{mid:.1f}' x2='{left + high * plot_w:.1f}' y2='{mid:.1f}' "
                f"stroke='{INK}' stroke-width='1.5'><title>{escape(tip)}</title></line>"
            )
            parts.append(text(left + max(high, value) * plot_w + 6, mid + 4, f"{value:.2f}", size=11))
    legend_y = height - 14
    parts.append(f"<rect x='20' y='{legend_y - 10}' width='12' height='12' rx='2' fill='{BLUE}'/>")
    parts.append(text(38, legend_y, f"{arms[-1]['arm']}: the default pipeline", size=11, fill=MUTED))
    parts.append(f"<rect x='220' y='{legend_y - 10}' width='12' height='12' rx='2' fill='{GREY}'/>")
    parts.append(
        text(
            238, legend_y, "A0 dense only → A4, each adding one stage, all without the date filter", size=11, fill=MUTED
        )
    )
    parts.append("</svg>")
    return "\n".join(parts)


def steps_chart(data: dict[str, Any]) -> str:
    labels = {a["arm"]: a["label"] for a in data["arms"]}
    rows = [(s, key, name) for s in data["steps"] for key, name in STEP_METRICS if key in s]
    width, left, right, top, row_h = 860, 330, 150, 78, 22
    group_gap = 12
    height = top + (len(rows) + len(data["steps"])) * row_h + len(data["steps"]) * group_gap + 50
    plot_w = width - left - right
    lo, hi = -0.45, 0.65

    def sx(v: float) -> float:
        return left + (min(max(v, lo), hi) - lo) / (hi - lo) * plot_w

    parts = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' role='img' "
        f"aria-label='Effect of each step with 95% intervals'>",
        f"<rect width='{width}' height='{height}' fill='{SURFACE}'/>",
        text(20, 28, "Which steps have a measurable effect?", size=16, weight=600),
        text(20, 48, "Paired difference per step on the held-out split, with its 95% bootstrap interval.", fill=MUTED),
        text(20, 64, "Filled dot: the interval excludes zero. Hollow: no measurable difference.", fill=MUTED),
    ]
    for tick in (-0.4, -0.2, 0, 0.2, 0.4, 0.6):
        x = sx(tick)
        stroke = MUTED if tick == 0 else GRID
        parts.append(f"<line x1='{x:.1f}' y1='{top}' x2='{x:.1f}' y2='{height - 34}' stroke='{stroke}'/>")
        parts.append(text(x, height - 18, f"{tick:+.1f}" if tick else "0", size=11, fill=MUTED, anchor="middle"))
    y = top + 6.0
    previous = None
    for step, key, name in rows:
        pair = f"{step['from']} → {step['to']}"
        if pair != previous:
            y += group_gap
            parts.append(text(20, y + 4, f"{pair}  {labels[step['to']]}", size=11, weight=600))
            y += row_h
            previous = pair
        entry = step[key]
        diff, low, high = entry["diff"], entry["low"], entry["high"]
        real = low > 0 or high < 0
        tip = f"{pair} {name}: {diff:+.3f} [{low:+.3f}, {high:+.3f}], wins/losses {entry['wins']}/{entry['losses']}, n = {entry['n']}"
        parts.append(text(left - 10, y + 4, name, size=11, fill=MUTED, anchor="end"))
        parts.append(
            f"<line x1='{sx(low):.1f}' y1='{y:.1f}' x2='{sx(high):.1f}' y2='{y:.1f}' stroke='{BLUE}' stroke-width='2'>"
            f"<title>{escape(tip)}</title></line>"
        )
        fill = BLUE if real else SURFACE
        parts.append(
            f"<circle cx='{sx(diff):.1f}' cy='{y:.1f}' r='5' fill='{fill}' stroke='{BLUE}' stroke-width='2'>"
            f"<title>{escape(tip)}</title></circle>"
        )
        parts.append(
            text(
                width - right + 8, y + 4, f"{diff:+.2f} [{low:+.2f}, {high:+.2f}]", size=11, weight=600 if real else 400
            )
        )
        y += row_h
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> int:
    if len(sys.argv) > 1:
        source = Path(sys.argv[1])
    else:
        candidates = sorted((ROOT / "eval" / "results").glob("m7_ladder_test_*.json"))
        if not candidates:
            print("no eval/results/m7_ladder_test_*.json; run `vietlaw quality ladder --split test` first")
            return 1
        source = candidates[-1]
    data = json.loads(source.read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ablation_ladder.svg").write_text(ladder_chart(data), encoding="utf-8", newline="\n")
    (OUT / "ablation_steps.svg").write_text(steps_chart(data), encoding="utf-8", newline="\n")
    print(f"charts written to {OUT.relative_to(ROOT)} from {source.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
