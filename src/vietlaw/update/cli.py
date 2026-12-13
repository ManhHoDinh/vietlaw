"""M6 subcommands of `vietlaw update`: manual source runs, the worker step, resume, trace, preview, publications,
directory sources and the demo. Wired into ``vietlaw.cli`` by ``add_parsers`` / ``handle``."""

from __future__ import annotations

import argparse
import json
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.session import session_scope
from vietlaw.sources.adapters import AdapterError, adapter_for, register_directory_source
from vietlaw.update import monitor
from vietlaw.update.workflow import UpdateError, UpdateWorkflow, job_preview, job_trace, publication_history

ACTIONS = {"run", "process", "resume", "trace", "preview", "publications", "add-directory", "demo"}
ACTOR = "cli"


def add_parsers(actions: Any) -> None:
    run = actions.add_parser("run", help="manual trigger: discover a source's records and stage what is new")
    run.add_argument("source")
    run.add_argument("--limit", type=int, default=None, help="new records to submit this pass")
    run.add_argument("--no-run", action="store_true", help="only submit events; `update process` runs them")
    process = actions.add_parser("process", help="worker step: run queued jobs and parked retries that are due")
    process.add_argument("--limit", type=int, default=10)
    resume = actions.add_parser("resume", help="restart a dead-lettered or parked job at the stage that failed")
    resume.add_argument("job_id", type=uuid.UUID)
    resume.add_argument("--note", default=None)
    trace = actions.add_parser("trace", help="every stage event of a job (start, success, failure, retry, decision)")
    trace.add_argument("job_id", type=uuid.UUID)
    preview = actions.add_parser("preview", help="what a reviewer reads: diff, impact, evaluation, approvals (JSON)")
    preview.add_argument("job_id", type=uuid.UUID)
    actions.add_parser("publications", help="history of publish and rollback events")
    directory = actions.add_parser("add-directory", help="configure a local folder of official files as a source")
    directory.add_argument("source_id")
    directory.add_argument("path", type=Path)
    directory.add_argument("--name", default=None)
    actions.add_parser("demo", help="narrated M6 walkthrough on a throwaway database (needs Postgres only)")


def _print_trace(session: Session, job_id: uuid.UUID) -> None:
    for event in job_trace(session, job_id):
        ms = f"{event['ms']:.0f} ms" if event["ms"] is not None else ""
        detail = json.dumps(event["detail"], ensure_ascii=False)[:160] if event["detail"] else ""
        print(f"{event['seq']:>4} {event['at'][11:19]} {event['stage']:<15} {event['event']:<18} "
              f"#{event['attempt']} -> {event['status']:<18} {ms:>9} {detail}")  # fmt: skip


def handle(
    args: argparse.Namespace,
    settings: Settings,
    workflow_for: Callable[[Session], UpdateWorkflow],
    print_job: Callable[[m.UpdateJob], None],
) -> int:
    if args.action == "demo":
        from vietlaw.update.demo import run_demo

        print(json.dumps(run_demo(settings), indent=2, ensure_ascii=False))
        return 0
    with session_scope() as session:
        if args.action == "trace":
            _print_trace(session, args.job_id)
            return 0
        if args.action == "preview":
            job = session.get(m.UpdateJob, args.job_id)
            if job is None:
                raise SystemExit(f"no update job {args.job_id}")
            print(json.dumps(job_preview(session, job), indent=2, ensure_ascii=False, default=str))
            return 0
        if args.action == "publications":
            for item in publication_history(session):
                print(f"{item['at'][:19]}  {item['kind']:<8} {item['index_version_id']:<24} "
                      f"(was {item['previous_index_version_id']})  job {item['update_job_id']}  "
                      f"by {item['actor']}")  # fmt: skip
            return 0
        if args.action == "add-directory":
            source = register_directory_source(session, args.source_id, args.path.resolve(), name=args.name)
            session.commit()
            print(f"source {source.id}: {source.monitoring_strategy}")
            return 0
        workflow = workflow_for(session)
        try:
            if args.action == "run":
                source = session.get(m.LegalSource, args.source)
                if source is None:
                    raise SystemExit(f"unknown source {args.source!r}")
                adapter = adapter_for(source)
                try:
                    report = monitor.run_source(
                        session, adapter, workflow, actor=ACTOR, limit=args.limit or settings.update_max_new_per_check,
                        trigger="manual", run=not args.no_run,
                    )  # fmt: skip
                finally:
                    adapter.close()
                print(json.dumps(asdict(report), indent=2, ensure_ascii=False))
                return 1 if report.errors and not report.submitted else 0
            if args.action == "process":
                for job in workflow.process_due(actor=ACTOR, limit=args.limit):
                    print_job(job)
                return 0
            job = workflow.resume(args.job_id, actor=ACTOR, note=args.note)
        except (UpdateError, AdapterError, monitor.MonitorError) as exc:
            raise SystemExit(str(exc)) from exc
        print_job(job)
        return 0
