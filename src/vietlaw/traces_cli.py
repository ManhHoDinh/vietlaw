"""CLI command ``vietlaw trace``: export the stored trace of one agent run (wired in vietlaw.cli).

vietlaw trace <run_id> [--format md|json] [--out PATH] [--no-redact]
vietlaw trace --last N
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from vietlaw.config import Settings


def add_trace_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:  # pyright: ignore[reportPrivateUsage]
    trace = commands.add_parser("trace", help="export one agent run's trace (Markdown or JSON), or list recent runs")
    trace.add_argument("run_id", nargs="?", default=None, help="id of the run (see --last)")
    trace.add_argument("--format", choices=["md", "json"], default="md")
    trace.add_argument("--out", type=Path, default=None, help="write to this file instead of standard output")
    trace.add_argument("--no-redact", action="store_true", help="keep secrets and personal data as stored")
    trace.add_argument("--last", type=int, default=None, metavar="N", help="list the N most recent runs and exit")


def trace_command(args: argparse.Namespace, settings: Settings) -> int:
    """Run ``vietlaw trace``. Returns the process exit code: 0, 1 (run not found) or 2 (bad arguments).

    ``settings`` is accepted for symmetry with the other commands; a trace is built from stored rows only and
    never contains configuration.
    """
    from vietlaw.db.session import session_scope
    from vietlaw.traces import build_trace, recent_runs, render_markdown

    del settings
    if args.last is not None:
        with session_scope() as session:
            runs = recent_runs(session, max(1, min(int(args.last), 200)))
        for run in runs:
            print(f"{run['run_id']}  {run['created_at']}  {run['status']:<22} {run['question']}")
        return 0
    if args.run_id is None:
        print("give a run id, or --last N to list recent runs", file=sys.stderr)
        return 2
    try:
        run_id = uuid.UUID(str(args.run_id))
    except ValueError:
        print(f"not a run id: {args.run_id!r}", file=sys.stderr)
        return 2
    try:
        with session_scope() as session:
            trace = build_trace(session, run_id, redact_content=not args.no_redact)
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.format == "json":
        text = json.dumps(trace, ensure_ascii=False, indent=2, default=str) + "\n"
    else:
        text = render_markdown(trace)
    out: Path | None = args.out
    if out is None:
        print(text, end="")
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"written {out}")
    return 0
