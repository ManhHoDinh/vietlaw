"""`vietlaw update demo`: the M6 workflow, narrated, on a throwaway database.

A local folder plays the official source. The demo publishes a first law, re-checks the source (nothing new),
receives a metadata-only change, then a replacing law (staged, incremental index, impact, gates, approval),
survives an injected embedding outage (retry), sees a record disappear from the source (not a repeal), and
finally rolls the replacement back. Every step prints what the workflow decided and why.
"""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.ingest.raw_store import RawStore
from vietlaw.legal.temporal import version_in_force
from vietlaw.retrieval.index import released_index
from vietlaw.retrieval.lexical import clear_stats_cache
from vietlaw.sources.adapters import DirectoryAdapter, register_directory_source
from vietlaw.sources.registry import ensure_default_sources
from vietlaw.update import monitor
from vietlaw.update.retry import RetryPolicy
from vietlaw.update.sandbox import scratch_session
from vietlaw.update.scenarios import LAW_OLD, LAW_REPLACING, FlakyEmbedder, FlakyQdrant
from vietlaw.update.workflow import UpdateWorkflow, job_trace, publication_history

TODAY = dt.date(2026, 11, 23)
Echo = Callable[[str], None]


def _job(session: Session, report: monitor.SourceRunReport) -> m.UpdateJob:
    return session.get_one(m.UpdateJob, uuid.UUID(report.submitted[0]))


def _show_trace(session: Session, job: m.UpdateJob, echo: Echo) -> None:
    for event in job_trace(session, job.id):
        if event["event"] in {"started"}:
            continue
        extra = {k: v for k, v in event["detail"].items() if k in {"delay_seconds", "error", "outcome", "next"}}
        echo(f"      {event['seq']:>3} {event['stage']:<15} {event['event']:<17} -> {event['status']:<18} "
             f"{json.dumps(extra, ensure_ascii=False)[:110] if extra else ''}")  # fmt: skip


def run_demo(settings: Settings, echo: Echo = print) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp, scratch_session(settings.database_url, prefix="vietlaw_demo") as session:
        root = Path(tmp)
        inbox = root / "inbox"
        inbox.mkdir()
        demo_settings = Settings(  # pyright: ignore[reportCallIssue]
            _env_file=None,  # pyright: ignore[reportCallIssue]
            qdrant_collection_prefix="demo_chunks", qdrant_production_alias="demo_prod",
            update_impact_eval_files=[], update_regression_queries=root / "none.jsonl",
            update_agent_regression_cases=root / "none.jsonl",
        )  # fmt: skip
        embedder, qdrant = FlakyEmbedder(), FlakyQdrant()
        ensure_default_sources(session)
        register_directory_source(session, "demo-inbox", inbox, name="Demo inbox (stands in for an official source)")
        session.commit()
        flow = UpdateWorkflow(
            session, RawStore(root / "raw"), qdrant, embedder, demo_settings, today=TODAY, regression_queries=[],
            agent_cases=[], retry=RetryPolicy(max_attempts=3, base_delay=0.0), sleep=lambda _s: None,
        )  # fmt: skip
        adapter = DirectoryAdapter("demo-inbox", inbox)

        def check(label: str) -> monitor.SourceRunReport:
            report = monitor.run_source(session, adapter, flow, actor="demo", limit=5)
            echo(f"   source check ({label}): listed={report.listed} already_known={report.already_known} "
                 f"new_jobs={len(report.submitted)} removed_from_source={report.removed_from_source} "
                 f"outcomes={list(report.outcomes.values())}")  # fmt: skip
            return report

        echo("1. A first law appears at the source; the workflow stages it, a reviewer approves it.")
        (inbox / "luat-1-2010.txt").write_text(LAW_OLD, encoding="utf-8")
        first = _job(session, check("first law"))
        passed = (first.validation_report or {}).get("passed")
        echo(f"   staged {first.status.value}; gates passed={passed}")
        first = flow.approve(first.id, actor="reviewer", note="matches the gazette")
        clear_stats_cache()
        echo(f"   approved -> {first.status.value}; index {first.staged_index_version_id}; "
             f"encoded {embedder.encoded_texts} chunks")  # fmt: skip

        echo("\n2. The same source is checked again: every record maps to a known event, nothing is re-processed.")
        check("unchanged")

        echo("\n3. The source page's metadata changes, the text does not: recorded, nothing re-embedded.")
        (inbox / "luat-1-2010.txt.meta.json").write_text('{"title": "Luật Thử nghiệm (cập nhật)"}', encoding="utf-8")
        before = embedder.encoded_texts
        meta = _job(session, check("metadata only"))
        echo(f"   {meta.status.value} / {meta.change_kind.value if meta.change_kind else '-'}; "
             f"metadata diff={json.dumps((meta.diff or {}).get('metadata'), ensure_ascii=False)}; "
             f"new embeddings={embedder.encoded_texts - before}")  # fmt: skip

        echo("\n4. A replacing law arrives while the embedding service has a hiccup (one injected failure).")
        embedder.fail_times = 1
        (inbox / "luat-2-2020.txt").write_text(LAW_REPLACING, encoding="utf-8")
        before = embedder.encoded_texts
        job = _job(session, check("replacing law"))
        diff, impact = job.diff or {}, job.impact_report or {}
        echo(f"   change levels: {diff.get('levels')}")
        echo(f"   versions: {[(v['version_id'], v['class']) for v in diff.get('versions', [])]}")
        echo(f"   incremental index: {impact.get('index', {}).get('changes')} "
             f"(encoded now: {embedder.encoded_texts - before})")  # fmt: skip
        echo(f"   gates: {[(g['name'], g['status']) for g in (job.validation_report or {}).get('gates', [])]}")
        echo("   trace:")
        _show_trace(session, job, echo)
        job = flow.approve(job.id, actor="reviewer", note="replacement checked")
        clear_stats_cache()
        old = session.get_one(m.LegalVersion, "ver:1-2010-qh12:2011-01-01")
        new = session.get_one(m.LegalVersion, str(job.proposed_version_id))
        in_force = version_in_force(session, new.legal_work_id, TODAY)
        echo(f"   approved -> {job.status.value}; old law ends {old.valid_to}; "
             f"in force today: {in_force.id if in_force else None}")  # fmt: skip

        echo("\n5. The old file disappears from the source: REMOVED_FROM_SOURCE, never read as a repeal.")
        (inbox / "luat-1-2010.txt").unlink()
        (inbox / "luat-1-2010.txt.meta.json").unlink()
        removed = check("record removed")
        echo(f"   versions touched: none (old law still ends {old.valid_to}, as its replacement says)")

        echo("\n6. A problem is found after publication: roll the replacement back.")
        flow.rollback(job.id, actor="reviewer", note="demo rollback")
        current = released_index(session)
        echo(f"   production index back to {current.id if current else None}; old law valid_to={old.valid_to}")
        echo(f"   publication history: {[(p['kind'], p['index_version_id']) for p in publication_history(session)]}")
        summary = {
            "first_job": str(first.id), "replacement_job": str(job.id),
            "removed_from_source": removed.removed_from_source, "encoded_total": embedder.encoded_texts,
            "publications": [p["kind"] for p in publication_history(session)],
        }  # fmt: skip
    return summary
