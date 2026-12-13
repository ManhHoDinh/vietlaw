"""Command-line entry point: sources, ingestion, index, search, ask, resolve, compare, and evaluations."""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
import sys
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.agent.official import congbao_official_search
from vietlaw.agent.research import run_research
from vietlaw.config import Settings, get_settings
from vietlaw.db import models as m
from vietlaw.db.enums import UpdateJobStatus
from vietlaw.db.session import session_scope
from vietlaw.eval import research as research_eval
from vietlaw.eval.agent import load_cases, run_cases
from vietlaw.eval.alignment import evaluate, load_gold
from vietlaw.eval.framework import add_quality_parser, quality_command
from vietlaw.eval.retrieval import load_queries, run_mode, summarize
from vietlaw.eval.update import run_update_benchmark
from vietlaw.feedback.cli import add_feedback_parser, feedback_command
from vietlaw.ingest.effective import apply_split_dates
from vietlaw.ingest.extract import media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestResult, RawInput, RawPart
from vietlaw.legal import compare as comparison
from vietlaw.legal.versions import find_work, resolve_version
from vietlaw.logs import configure_logging
from vietlaw.observability import setup_tracing
from vietlaw.retrieval.commands import ablation_command, add_retrieve_parser, retrieve_command
from vietlaw.retrieval.embedding import Embedder
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest
from vietlaw.sources import congbao
from vietlaw.sources.fetch import NoParseableFileError, fetch_congbao
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources
from vietlaw.traces_cli import add_trace_parser, trace_command
from vietlaw.update import cli as update_cli
from vietlaw.update import monitor, scheduler
from vietlaw.update.service import UpdateError, UpdateService

CLI_ACTOR = "cli"


def _service_run(raw: RawInput) -> IngestResult:
    settings = get_settings()
    with session_scope() as session:
        ensure_default_sources(session)
        return IngestionService(session, RawStore(settings.raw_store_dir)).ingest(raw, actor=CLI_ACTOR)


def _print(result: IngestResult) -> None:
    print(
        json.dumps(
            {
                "outcome": result.outcome.value,
                "document_id": result.document_id,
                "work_id": result.legal_work_id,
                "version_id": result.version_id,
                "provisions": result.provisions,
                "relationships": result.relationships,
                "citations": result.citations,
                "closed_versions": result.closed_versions,
                "issues": result.issues,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def main(argv: list[str] | None = None) -> int:
    # Vietnamese output must not depend on the console code page (Windows defaults to cp1252).
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    # PydanticAI prints a promotional banner when no tracing is configured; it would land in command output.
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    setup_tracing(settings)
    parser = argparse.ArgumentParser(prog="vietlaw")
    commands = parser.add_subparsers(dest="command", required=True)

    sources = commands.add_parser("sources", help="manage legal sources")
    sources.add_argument("action", choices=["init"])

    ingest = commands.add_parser("ingest", help="ingest one document")
    kind = ingest.add_subparsers(dest="kind", required=True)
    from_url = kind.add_parser("url", help="a congbao.chinhphu.vn document page")
    from_url.add_argument("url")
    from_file = kind.add_parser("file", help="a local PDF/DOCX/HTML/TXT file")
    from_file.add_argument("path", type=Path)
    from_file.add_argument("--source", default=MANUAL_SOURCE_ID)
    from_file.add_argument("--url", default=None, help="where the file came from, for provenance")

    seed = commands.add_parser("seed", help="ingest the seed corpus")
    seed.add_argument("--file", type=Path, default=Path("data/seed/congbao_seed.json"))

    index = commands.add_parser("index", help="build, release, or list retrieval indexes")
    index_actions = index.add_subparsers(dest="action", required=True)
    index_actions.add_parser("build", help="build a new staged index from every stored version")
    release = index_actions.add_parser("release", help="point the production alias at an index")
    release.add_argument("index_version_id")
    index_actions.add_parser("list")

    search = commands.add_parser("search", help="search the released (or given) index")
    search.add_argument("query")
    search.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    search.add_argument("--history", action="store_true", help="search every version")
    search.add_argument("--mode", choices=[m.value for m in SearchMode], default=SearchMode.HYBRID.value)
    search.add_argument("--top-k", type=int, default=5)
    search.add_argument("--index", default=None)
    add_retrieve_parser(commands)

    ask = commands.add_parser("ask", help="ask the research agent a legal question")
    ask.add_argument("question")
    ask.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    ask.add_argument("--json", action="store_true", help="print the full structured answer")

    research = commands.add_parser("research", help="research a legal question: sectioned answer and its trace")
    research.add_argument("question")
    research.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    research.add_argument("--trace", action="store_true", help="also print the workflow stages and tool calls")
    research.add_argument("--json", action="store_true", help="print the full structured report as JSON")

    provisions_cmd = commands.add_parser("provisions", help="maintenance of stored provisions")
    provisions_cmd.add_argument(
        "action", choices=["backfill-effective"], help="date provisions that their law puts in force on a different day"
    )
    resolve = commands.add_parser("resolve", help="which version of a law applied on a date, with evidence")
    resolve.add_argument("work", help="work id, document id, or document number such as 45/2019/QH14")
    resolve.add_argument("--as-of", type=dt.date.fromisoformat, default=None)

    compare = commands.add_parser("compare", help="compare provisions or versions")
    compare_actions = compare.add_subparsers(dest="action", required=True)
    counterpart = compare_actions.add_parser("counterpart", help="the same provision in the previous/next version")
    counterpart.add_argument("provision_id")
    counterpart.add_argument("--direction", choices=["previous", "next"], default="previous")
    provisions = compare_actions.add_parser("provisions", help="diff two provisions, clause by clause")
    provisions.add_argument("old")
    provisions.add_argument("new")
    versions = compare_actions.add_parser("versions", help="pair every article of two versions")
    versions.add_argument("old")
    versions.add_argument("new")

    update = commands.add_parser("update", help="monitor sources and review update proposals")
    update_actions = update.add_subparsers(dest="action", required=True)
    check = update_actions.add_parser("check", help="look for new documents on a source and propose them")
    check.add_argument("--source", default=congbao.SOURCE_ID)
    check.add_argument("--limit", type=int, default=None, help="new documents to fetch this pass")
    propose = update_actions.add_parser("propose", help="propose an update from a local file or a gazette URL")
    propose.add_argument("target", help="a file path, or a congbao.chinhphu.vn document page URL")
    update_actions.add_parser("list", help="recent update jobs")
    schedule = update_actions.add_parser("schedule", help="check due sources on a schedule (proposals only)")
    schedule.add_argument("--every", default="6h", help="interval per source, e.g. 30m, 6h, 1d (default 6h)")
    schedule.add_argument("--tick", default="5m", help="how often to look for due sources (default 5m)")
    schedule.add_argument("--once", action="store_true", help="run one pass and exit (for cron)")
    show = update_actions.add_parser("show", help="a proposal's diff, impact and gate results")
    show.add_argument("job_id", type=uuid.UUID)
    for name in ("approve", "reject", "rollback"):
        decision = update_actions.add_parser(name)
        decision.add_argument("job_id", type=uuid.UUID)
        decision.add_argument("--note", default=None)
    update_cli.add_parsers(update_actions)  # M6: run, process, resume, trace, preview, publications, demo

    evaluation = commands.add_parser("eval", help="run evaluations")
    evaluation.add_argument("kind", choices=["retrieval", "agent", "alignment", "update", "research", "ablation"])
    evaluation.add_argument("--configs", default=None, help="ablation: comma-separated presets/variants (R0..R5)")
    evaluation.add_argument("--systems", default="agent,baseline", help="research: agent, baseline or both")
    evaluation.add_argument("--limit", type=int, default=None, help="research: only the first N cases")
    evaluation.add_argument("--categories", default=None, help="research: comma-separated categories to run")
    evaluation.add_argument("--queries", type=Path, default=None, help="query/case file (default per kind)")
    evaluation.add_argument("--index", default=None)
    evaluation.add_argument("--out", type=Path, default=Path("eval/results"))
    evaluation.add_argument(
        "--min-hit-at-5", type=float, default=None, help="exit non-zero if hybrid+citations hit@5 is below this"
    )

    add_quality_parser(commands)  # M7: benchmark, suites, ablation ladder, regression gate, report
    add_trace_parser(commands)  # M7: readable trace export of one agent run
    add_feedback_parser(commands)  # M7: feedback and reviewable improvement proposals

    validate = commands.add_parser("validate", help="run the ontology integrity rules (exit 1 on blocking ones)")
    validate.add_argument("--rule", action="append", default=None, help="run only this rule (repeatable)")
    validate.add_argument("--json", action="store_true", help="print the full report as JSON")
    validate.add_argument("--limit", type=int, default=20, help="violations shown per rule")

    sample = commands.add_parser("sample", help="the synthetic ontology sample (development data, not law)")
    sample.add_argument("action", choices=["load"])
    sample.add_argument("--force", action="store_true", help="load even if real documents are stored")

    ground = commands.add_parser("ground", help="run the grounding pipeline on a file (dry run unless --store)")
    ground.add_argument("path", type=Path)
    ground.add_argument("--source", default=MANUAL_SOURCE_ID)
    ground.add_argument("--url", default=None, help="where the file came from, for provenance")
    ground.add_argument("--store", action="store_true", help="store the document (default: dry run)")
    ground.add_argument("--json", action="store_true")

    citations_cmd = commands.add_parser("citations", help="parse, resolve and measure citations")
    citation_actions = citations_cmd.add_subparsers(dest="action", required=True)
    resolve_citations = citation_actions.add_parser("resolve", help="resolve and store citations of stored versions")
    resolve_citations.add_argument("--version", default=None, help="one version id (default: every released version)")
    metrics = citation_actions.add_parser("metrics", help="coverage over stored mentions, accuracy on the gold set")
    metrics.add_argument("--gold", type=Path, default=None, help="gold file (default eval/citations/gold.jsonl)")
    assist = citation_actions.add_parser("assist", help="advisory LLM verdicts on uncertain candidates")
    assist.add_argument("--limit", type=int, default=10)

    review_cmd = commands.add_parser("review", help="review citation resolutions")
    review_actions = review_cmd.add_subparsers(dest="action", required=True)
    review_list = review_actions.add_parser("list")
    review_list.add_argument("--limit", type=int, default=20)
    for name in ("approve", "reject"):
        decision_cmd = review_actions.add_parser(name)
        decision_cmd.add_argument("resolution_id")
        decision_cmd.add_argument("--note", default=None)
    correct_cmd = review_actions.add_parser("correct")
    correct_cmd.add_argument("mention_id")
    correct_cmd.add_argument("--target", required=True, help="provision id (or work id with --type work)")
    correct_cmd.add_argument("--type", default="provision", choices=["provision", "work", "version", "document"])
    correct_cmd.add_argument("--path", default=None)
    correct_cmd.add_argument("--note", required=True)
    group_cmd = review_actions.add_parser("approve-group", help="approve one instrument's candidates in one work")
    group_cmd.add_argument("group_key", help="e.g. 'title:bo luat lao dong'")
    group_cmd.add_argument("work_id")
    group_cmd.add_argument("--note", required=True)

    args = parser.parse_args(argv)
    if args.command == "ground":
        return _ground_command(args, settings)
    if args.command == "citations":
        return _citations_command(args, settings)
    if args.command == "review":
        return _review_command(args)
    if args.command == "validate":
        return _validate_command(args)
    if args.command == "sample":
        return _sample_command(args)
    if args.command == "index":
        return _index_command(args, settings)
    if args.command == "search":
        return _search_command(args, settings)
    if args.command == "retrieve":
        return retrieve_command(args, settings)
    if args.command == "quality":
        return quality_command(args, settings)
    if args.command == "trace":
        return trace_command(args, settings)
    if args.command == "feedback":
        return feedback_command(args, settings)
    if args.command == "eval":
        return _eval_command(args, settings)
    if args.command == "ask":
        return _ask_command(args, settings)
    if args.command == "research":
        return _research_command(args, settings)
    if args.command == "update":
        return _update_command(args, settings)
    if args.command == "provisions":
        return _backfill_effective()
    if args.command == "resolve":
        return _resolve_command(args)
    if args.command == "compare":
        return _compare_command(args)
    if args.command == "sources":
        with session_scope() as session:
            print("registered:", ensure_default_sources(session) or "nothing new")
        return 0
    if args.command == "ingest" and args.kind == "url":
        with congbao.CongBaoClient() as client:
            try:
                _print(_service_run(fetch_congbao(args.url, client)))
            except NoParseableFileError as exc:
                raise SystemExit(str(exc)) from exc
        return 0
    if args.command == "ingest" and args.kind == "file":
        path: Path = args.path
        part = RawPart(path.read_bytes(), media_type_for(path.name), path.name, args.url)
        _print(_service_run(RawInput(args.source, [part], source_url=args.url)))
        return 0
    if args.command == "seed":
        spec = json.loads(args.file.read_text(encoding="utf-8"))
        failures = 0
        with congbao.CongBaoClient() as client:
            for item in spec["documents"]:
                result = _service_run(fetch_congbao(item["url"], client))
                _print(result)
                failures += result.outcome.value in {"conflict"}
        return 1 if failures else 0
    parser.error("unknown command")
    return 2


def _validate_command(args: argparse.Namespace) -> int:
    from vietlaw.ontology.validation import run_validation

    with session_scope() as session:
        report = run_validation(session, args.rule, limit=args.limit)
    if args.json:
        print(report.model_dump_json(indent=2))
        return 0 if report.ok else 1
    for result in report.rules:
        mark = "ok " if result.count == 0 else ("BLOCK" if result.severity.value == "block" else "warn")
        print(f"{mark:5} {result.rule_id:7} {result.count:5}  {result.title}")
        for violation in result.violations:
            print(f"        - {violation.message}")
        if result.count:
            print(f"        fix: {result.violations[0].hint}")
    print(f"\n{report.blocking} blocking, {report.warnings} warnings")
    return 0 if report.ok else 1


def _ground_command(args: argparse.Namespace, settings: Settings) -> int:
    from vietlaw.grounding.pipeline import GroundingPipeline

    path: Path = args.path
    part = RawPart(path.read_bytes(), media_type_for(path.name), path.name, args.url)
    with session_scope() as session:
        ensure_default_sources(session)
        report = GroundingPipeline(session, RawStore(settings.raw_store_dir)).run(
            RawInput(args.source, [part], source_url=args.url), actor="cli", dry_run=not args.store
        )
        if not args.store:
            session.rollback()
    if args.json:
        print(json.dumps(report.summary(), ensure_ascii=False, indent=2, default=str))
        return 1 if report.blocked else 0
    for stage in report.stages:
        counts = ", ".join(f"{k}={v}" for k, v in stage.counts.items())
        print(f"{stage.stage.value:10} {stage.status:8} {stage.duration_ms:8.1f} ms  {counts}")
        for issue in stage.issues:
            layer = f"[{issue.layer}] " if issue.layer else ""
            print(f"           {issue.severity.value:5} {layer}{issue.code}: {issue.message}")
    for decision in report.decisions:
        print(
            f"decision   {decision.entity:12} {decision.decision.value:10} {decision.canonical_id}  ({decision.reason})"
        )
    print("citations ", report.citation_outcomes, "(dry run: nothing stored)" if not args.store else "")
    return 1 if report.blocked else 0


def _citations_command(args: argparse.Namespace, settings: Settings) -> int:
    from vietlaw.grounding.citation_resolver import CitationResolver, resolve_version
    from vietlaw.grounding.metrics import GOLD_PATH, corpus_metrics, gold_metrics

    if args.action == "resolve":
        with session_scope() as session:
            resolver = CitationResolver(session)
            versions = (
                [args.version]
                if args.version
                else list(
                    session.scalars(
                        sa.select(m.LegalVersion.id).where(m.LegalVersion.status != "draft").order_by(m.LegalVersion.id)
                    )
                )
            )
            for version_id in versions:
                stats = resolve_version(session, version_id, resolver=resolver)
                print(
                    f"{version_id}: {stats.mentions} mentions {stats.by_outcome}"
                    + (f", {stats.skipped_reviewed} reviewed kept" if stats.skipped_reviewed else "")
                )
        return 0
    if args.action == "metrics":
        with session_scope() as session:
            corpus = corpus_metrics(session)
            gold = gold_metrics(session, args.gold or GOLD_PATH).summary()
        print(json.dumps({"corpus": corpus, "gold": gold}, ensure_ascii=False, indent=2, default=str))
        return 0
    from vietlaw.agent.research import resolve_model
    from vietlaw.grounding.semantic import LLMSemanticJudge, advise_sync

    with session_scope() as session:
        judge = LLMSemanticJudge(resolve_model(settings, settings.llm_fast_model))
        done = advise_sync(session, judge, limit=args.limit, model_name=settings.llm_fast_model or "llm")
    print(f"advisory verdicts added to {done} candidate resolutions (nothing was approved)")
    return 0


def _review_command(args: argparse.Namespace) -> int:
    from vietlaw.db.enums import EntityType
    from vietlaw.grounding import review

    with session_scope() as session:
        try:
            if args.action == "list":
                for item in review.queue(session, limit=args.limit):
                    print(
                        f"{item.outcome:18} [{item.group_key} x{item.group_size}] {item.raw_text!r}  {item.mention_id}"
                    )
                    for c in item.candidates:
                        mark = "*" if c["selected"] else " "
                        print(f"     {mark} {c['confidence']:.2f} {c['method']:14} {c['target']}  {c['resolution_id']}")
                return 0
            if args.action in {"approve", "reject"}:
                done = getattr(review, args.action)(session, args.resolution_id, actor="cli", note=args.note)
                print(f"{args.action}d {done.id}")
            elif args.action == "correct":
                done = review.correct(
                    session,
                    args.mention_id,
                    target_type=EntityType(args.type),
                    target_id=args.target,
                    target_path=args.path,
                    actor="cli",
                    note=args.note,
                )
                print(f"corrected {args.mention_id} -> {done.target_entity_id}")
            else:
                count = review.approve_group(session, args.group_key, args.work_id, actor="cli", note=args.note)
                print(f"approved {count} mentions of {args.group_key} in {args.work_id}")
        except review.ReviewError as exc:
            session.rollback()
            print(f"error: {exc}")
            return 1
    return 0


def _sample_command(args: argparse.Namespace) -> int:
    from vietlaw.ontology.sample import SampleError, load_sample

    with session_scope() as session:
        real = session.scalar(
            sa.select(sa.func.count())
            .select_from(m.LegalDocument)
            .where(m.LegalDocument.source_id != "synthetic-sample")
        )
        if real and not args.force:
            print(f"refusing: {real} real documents are stored here; the sample is invented data and would sit next")
            print("to them. Use a separate database (VIETLAW_DATABASE_URL), or pass --force.")
            return 1
        try:
            summary = load_sample(session)
        except SampleError as exc:
            session.rollback()  # nothing of a half-loaded sample is kept
            print(f"error: {exc}")
            return 1
    print(
        f"loaded synthetic sample: {summary.works} works, {summary.documents} documents, {summary.versions} versions,"
    )
    print(f"{summary.provisions} provisions, {summary.relationships} relationships, {summary.terms} terms, "
          f"{summary.citations} citations, {summary.rules} transition rule(s)")  # fmt: skip
    return 0


def _require_embedder(settings: Settings) -> Embedder:
    embedder = get_embedder(settings)
    if embedder is None:
        raise SystemExit("the embedding model needs the 'embed' extra: uv sync --extra embed")
    return embedder


def _index_command(args: argparse.Namespace, settings: Settings) -> int:
    client = get_qdrant(settings)
    if args.action == "build":
        embedder = _require_embedder(settings)
        with session_scope() as session:
            parent = released_index(session)
            report = build_index(session, client, embedder, settings, actor=CLI_ACTOR,
                                 parent_index_version_id=parent.id if parent else None)  # fmt: skip
        print(json.dumps(asdict(report), indent=2))
        return 0
    if args.action == "release":
        with session_scope() as session:
            index = release_index(session, client, settings, args.index_version_id, actor=CLI_ACTOR)
            print(f"released {index.id} -> alias {settings.qdrant_production_alias}")
        return 0
    with session_scope() as session:
        for row in session.scalars(sa.select(m.IndexVersion).order_by(m.IndexVersion.created_at)).all():
            print(row.id, row.status.value, row.embedding_model_version, json.dumps(row.build_stats))
    return 0


def _search_command(args: argparse.Namespace, settings: Settings) -> int:
    with session_scope() as session:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        response = retriever.search(
            SearchRequest(args.query, as_of=args.as_of, include_history=args.history, top_k=args.top_k,
                          mode=SearchMode(args.mode), index_version_id=args.index)
        )  # fmt: skip
    print(f"index {response.index_version_id} | as of {response.as_of or 'any date'} | {response.mode.value}")
    for note in response.degraded:
        print(f"  ! {note}")
    for citation in response.citations:
        print(f"  citation {citation.raw!r}: {citation.status.value} {[c.label for c in citation.candidates]}")
    for hit in response.hits:
        validity = f"{hit.valid_from} → {hit.valid_to or 'nay'}"
        print(f"{hit.rank:>2}. {hit.label}  [{validity}]  {sorted(hit.sources)}")
        print("    " + hit.text.replace("\n", " ")[:220])
    return 0


def _ask_command(args: argparse.Namespace, settings: Settings) -> int:
    with session_scope() as session, congbao.CongBaoClient() as gazette:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        outcome = run_research(
            session, args.question, settings=settings, retriever=retriever, actor=CLI_ACTOR, as_of=args.as_of,
            official_search=congbao_official_search(session, gazette),
        )  # fmt: skip
    answer = outcome.answer
    if args.json:
        print(answer.model_dump_json(indent=2))
    else:
        print(f"[{outcome.status}] run {outcome.run_id} · {outcome.duration_ms / 1000:.1f}s · {outcome.usage}")
        print(f"evidence: {outcome.evidence.status.value.upper()} ({outcome.evidence.reason})")
        print(f"\n{answer.conclusion}\n")
        for point in answer.key_points:
            marker = " (diễn giải)" if point.is_interpretation else ""
            cited = [answer.legal_basis[i].citation for i in point.basis if i < len(answer.legal_basis)]
            print(f"- {point.statement}{marker} {cited}")
        if answer.legal_basis:
            print("\nCăn cứ:")
            for basis in answer.legal_basis:
                print(f"  • {basis.citation} [{basis.role.value}]: “{basis.evidence_text[:160]}”")
        for label, items in (
            ("Giả định", answer.assumptions), ("Chưa chắc chắn", answer.uncertainties), ("Mâu thuẫn", answer.conflicts),
        ):  # fmt: skip
            if items:
                print(f"\n{label}: " + "; ".join(items))
        if outcome.error:
            print(f"\n! {outcome.error[:300]}")
    return 0 if outcome.status not in {"error"} else 1


def _research_command(args: argparse.Namespace, settings: Settings) -> int:
    with session_scope() as session:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        outcome = run_research(
            session, args.question, settings=settings, retriever=retriever, actor=CLI_ACTOR, as_of=args.as_of
        )
    if args.json:
        print(outcome.report.model_dump_json(indent=2) if outcome.report else outcome.answer.model_dump_json(indent=2))
        return 0 if outcome.status != "error" else 1
    print(f"[{outcome.status}] run {outcome.run_id} · {outcome.duration_ms / 1000:.1f}s · {outcome.usage}")
    if outcome.report is not None:
        print("\n" + outcome.report.markdown)
    if args.trace:
        print("\n--- workflow ---")
        for stage in outcome.stages:
            print(f"{stage.name:<18} {stage.status:<8} {stage.duration_ms:>8.0f} ms")
        print("--- tool calls ---")
        for step in outcome.steps:
            note = f"  ! {step.error[:80]}" if step.error else ""
            arguments = json.dumps(step.args, ensure_ascii=False, default=str)[:90]
            print(f"{step.seq:>2}. {step.tool:<32} {step.duration_ms:>7.0f} ms  {arguments}{note}")
        print(f"stopped because: {outcome.stop_reason or 'the model answered'}")
    if outcome.error:
        print(f"\n! {outcome.error[:300]}")
    return 0 if outcome.status != "error" else 1


def _eval_research(args: argparse.Namespace, settings: Settings) -> int:
    """Agent and non-agentic RAG baseline on the same cases; one JSON result file and a summary table."""
    path = args.queries or Path("eval/benchmark_v1_dev.jsonl")
    cases = research_eval.load_cases(path)
    if args.categories:
        wanted = {c.strip() for c in args.categories.split(",")}
        cases = [case for case in cases if case.category in wanted]
    if args.limit:
        cases = cases[: args.limit]
    systems = [name.strip() for name in args.systems.split(",") if name.strip() in research_eval.SYSTEMS]

    def progress(system: str, case: research_eval.ResearchCase, row: dict[str, Any]) -> None:
        metrics = row["metrics"]
        mark = "ok  " if metrics["answer_correct"] else "MISS"
        print(f"{system:<9}{case.id:<20}{row['status']:<22}{metrics['latency_ms'] / 1000:>6.1f}s  "
              f"tools={len(row['tools']):<2} {mark}", flush=True)  # fmt: skip

    with session_scope() as session:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        report = research_eval.run_benchmark(
            session, cases, settings=settings, retriever=retriever, systems=systems, on_case=progress
        )
    report["meta"]["cases_file"] = str(path)
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    out = args.out / f"research_{stamp}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print()
    print(research_eval.markdown_table(report))
    print(f"\nwritten {out}")
    return 0


def _eval_agent(args: argparse.Namespace, settings: Settings) -> int:
    cases = load_cases(args.queries or Path("eval/agent_demo_v0.jsonl"))
    with session_scope() as session, congbao.CongBaoClient() as gazette:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        results = run_cases(session, cases, settings=settings, retriever=retriever,
                            official_search=congbao_official_search(session, gazette))  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    out = args.out / f"agent_{stamp}.json"
    meta = {"model": settings.llm_model, "effort": settings.agent_effort, "evaluated_at": stamp}
    out.write_text(json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    for result in results:
        failed = [name for name, ok in result["checks"].items() if not ok]
        mark = "PASS" if result["passed"] else "FAIL " + ",".join(failed)
        seconds = result["duration_ms"] / 1000
        print(f"{result['id']:<24} {result['status']:<22} {seconds:>6.1f}s  {mark}")
    passed = sum(r["passed"] for r in results)
    print(f"{passed}/{len(results)} passed; written {out}")
    return 0 if passed == len(results) else 1


def _update_service(session: Session, settings: Settings) -> UpdateService:
    return UpdateService(session, RawStore(settings.raw_store_dir), get_qdrant(settings), _require_embedder(settings),
                         settings)  # fmt: skip


def _print_job(job: m.UpdateJob) -> None:
    kind = job.change_kind.value if job.change_kind else "-"
    print(f"update {job.id}: {job.status.value} ({kind})")
    if job.error:
        print(f"  ! {job.error[:300]}")
    impact = job.impact_report or {}
    if "index" in impact:
        print(f"  index: {json.dumps(impact['index'])}")
    for closed in impact.get("closed_versions", []):
        print(f"  ends {closed['version_id']} on {closed['valid_to']} ({closed['provisions']} provisions)")
    for diff in impact.get("provision_diff", []):
        print(f"  articles {diff.get('old_version')} → {diff.get('new_version')}: {diff.get('counts')}")
    if job.diff and "counts" in job.diff:
        print(f"  provisions changed/added/removed: {job.diff['counts']}")
    for name, value in (
        ("evaluation queries to update", impact.get("evaluation_queries_to_update")),
        ("answers possibly outdated", impact.get("saved_answers_possibly_outdated")),
        ("consolidated versions", impact.get("consolidated_versions")),
        ("partial changes not consolidated", impact.get("partial_changes_not_consolidated")),
    ):
        if value:
            print(f"  {name}: {json.dumps(value, ensure_ascii=False)[:300]}")
    for gate in (job.validation_report or {}).get("gates", []):
        print(f"  gate {gate['name']:<22} {gate['status']:<8} {gate['detail'][:160]}")
    if job.validation_report and "note" in job.validation_report:
        print(f"  {job.validation_report['note']}")


def _schedule_command(args: argparse.Namespace, settings: Settings) -> int:
    try:
        interval, tick = scheduler.parse_duration(args.every), scheduler.parse_duration(args.tick)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    embedder = _require_embedder(settings)
    qdrant = get_qdrant(settings)
    with session_scope() as session:
        ensure_default_sources(session)

    def check(session: Session, source_id: str) -> monitor.CheckReport:
        service = UpdateService(session, RawStore(settings.raw_store_dir), qdrant, embedder, settings)
        with congbao.CongBaoClient() as client:
            return monitor.check_source(session, source_id, client, service, actor="scheduler",
                                        limit=settings.update_max_new_per_check)  # fmt: skip

    if args.once:
        report = scheduler.run_pass(session_scope, check, interval=interval)
        print(json.dumps(asdict(report), indent=2, default=str))
        return 1 if report.errors else 0
    scheduler.run_forever(session_scope, check, interval=interval, tick=tick)
    return 0


def _update_command(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "schedule":
        return _schedule_command(args, settings)
    if args.action in update_cli.ACTIONS:
        return update_cli.handle(args, settings, lambda session: _update_service(session, settings), _print_job)
    with session_scope() as session:
        if args.action == "list":
            jobs = session.scalars(sa.select(m.UpdateJob).order_by(m.UpdateJob.discovered_at.desc()).limit(30)).all()
            for job in jobs:
                kind = job.change_kind.value if job.change_kind else "-"
                print(f"{job.id}  {job.discovered_at:%Y-%m-%d %H:%M}  {job.status.value:<18} {kind:<20} "
                      f"{job.discovered_url or ''}")  # fmt: skip
            return 0
        if args.action == "show":
            job = session.get(m.UpdateJob, args.job_id)
            if job is None:
                raise SystemExit(f"no update job {args.job_id}")
            _print_job(job)
            return 0
        service = _update_service(session, settings)
        ensure_default_sources(session)
        try:
            if args.action == "check":
                limit = args.limit or settings.update_max_new_per_check
                with congbao.CongBaoClient() as client:
                    report = monitor.check_source(session, args.source, client, service, actor=CLI_ACTOR,
                                                  limit=limit)  # fmt: skip
                print(json.dumps(asdict(report), indent=2))
                return 1 if report.errors and not report.proposed else 0
            if args.action == "propose":
                target: str = args.target
                if target.startswith(("http://", "https://")):
                    with congbao.CongBaoClient() as client:
                        raw = fetch_congbao(target, client)
                else:
                    path = Path(target)
                    raw = RawInput(MANUAL_SOURCE_ID, [RawPart(path.read_bytes(), media_type_for(path.name), path.name)])
                job = service.propose(raw, actor=CLI_ACTOR, discovered_url=target)
            elif args.action == "approve":
                job = service.approve(args.job_id, actor=CLI_ACTOR, note=args.note)
            elif args.action == "reject":
                job = service.reject(args.job_id, actor=CLI_ACTOR, note=args.note)
            else:
                job = service.rollback(args.job_id, actor=CLI_ACTOR, note=args.note)
        except (UpdateError, monitor.MonitorError, NoParseableFileError) as exc:
            raise SystemExit(str(exc)) from exc
        _print_job(job)
        return 0 if job.status not in {UpdateJobStatus.FAILED, UpdateJobStatus.REJECTED} else 1


def _backfill_effective() -> int:
    """Apply provision-level effective dates to documents stored before ingestion did it. Idempotent."""
    with session_scope() as session:
        pairs = session.execute(
            sa.select(m.LegalVersion, m.LegalDocument)
            .join(m.LegalVersionDocument, m.LegalVersionDocument.legal_version_id == m.LegalVersion.id)
            .join(m.LegalDocument, m.LegalDocument.id == m.LegalVersionDocument.legal_document_id)
            .order_by(m.LegalVersion.id)
        ).all()
        for version, document in pairs:
            for split in apply_split_dates(session, version, document):
                placed = ", ".join(split.paths) or "none identified"
                missing = f" (not found: {', '.join(split.missing)})" if split.missing else ""
                print(f"{version.id}: {split.date} -> {placed}{missing}")
            if document.extra.get("partial_effective_dates"):
                session.add(m.AuditLog(actor=CLI_ACTOR, action="provisions.effective_dated", entity_type="version",
                                       entity_id=version.id, details={"document": document.id}))  # fmt: skip
    return 0


def _resolve_command(args: argparse.Namespace) -> int:
    day = args.as_of or dt.date.today()
    with session_scope() as session:
        work = find_work(session, args.work)
        if work is None:
            raise SystemExit(f"no legal work {args.work!r} in the store")
        resolution = resolve_version(session, work, day)
        print(f"{work.canonical_title} ({work.id}) on {day}: {resolution.status.value}")
        print(f"  {resolution.explanation}")
        for item in resolution.evidence:
            print(f"  evidence [{item.kind}] {item.document_id} {item.location or ''}: {item.text[:200]}")
        for related in resolution.related:
            applied = related.version_in_force.id if related.version_in_force else "nothing stored"
            print(
                f"  {related.relation}: {related.work_id} ({related.relationship} from {related.effective_date});"
                f" applied on {day}: {applied}"
            )
        for note in resolution.uncertainties:
            print(f"  ! {note}")
    return 0


def _print_comparison(item: comparison.ProvisionComparison, indent: int = 0) -> None:
    pad = " " * indent
    old = item.old.citation if item.old else "—"
    new = item.new.citation if item.new else "—"
    pairing = ""
    if item.pairing:
        review = ", CHECK" if item.pairing.needs_review else ""
        pairing = f"  [{item.pairing.method.value} {item.pairing.score:.2f}{review}]"
    print(f"{pad}{item.status.value.upper()}: {old}  →  {new}{pairing}")
    for signal in item.classification.signals:
        print(f"{pad}  signal {signal.category.value}: {signal.basis}")
    if item.closest:
        print(f"{pad}  closest candidate: {item.closest[0].citation} ({item.closest[1]:.2f})")
    if indent == 0 or not item.children:  # the full diff for what was asked and for each leaf
        for segment in item.segments:
            if segment.kind.value == "unchanged":
                continue
            print(f"{pad}  - {segment.old}" if segment.old else f"{pad}  -")
            print(f"{pad}  + {segment.new}" if segment.new else f"{pad}  +")
    for child in item.children:
        _print_comparison(child, indent + 2)


def _compare_command(args: argparse.Namespace) -> int:
    with session_scope() as session:
        try:
            if args.action == "counterpart":
                found = comparison.find_counterpart(session, args.provision_id, args.direction)
                print(f"{found.source.citation} [{found.source.provision_id}]")
                target = found.target_version.id if found.target_version else "none"
                print(f"  {found.direction} version: {target}")
                if found.match and found.pairing:
                    review = ", CHECK" if found.pairing.needs_review else ""
                    print(f"  match: {found.match.citation} [{found.match.provision_id}]")
                    print(f"         {found.pairing.method.value} {found.pairing.score:.2f}{review}")
                for ref, score in found.alternatives:
                    print(f"  candidate: {ref.citation} [{ref.provision_id}] ({score:.2f})")
                for note in found.notes:
                    print(f"  ! {note}")
            elif args.action == "provisions":
                _print_comparison(comparison.compare_provisions(session, args.old, args.new))
                print("Signals are keyword hints about the kind of change, not legal conclusions.")
            else:
                alignment = comparison.align_versions(session, args.old, args.new)
                print(f"{alignment.old_version.id} → {alignment.new_version.id}: {alignment.counts()}")
                for pair in alignment.pairs:
                    old = pair.old.path if pair.old else "—"
                    new = pair.new.path if pair.new else "—"
                    detail = ""
                    if pair.pairing:
                        review = " CHECK" if pair.pairing.needs_review else ""
                        detail = f"{pair.pairing.method.value} {pair.pairing.score:.2f}{review}"
                    elif pair.closest:
                        detail = f"closest {pair.closest[0].path} {pair.closest[1]:.2f}"
                    print(f"  {pair.status.value:<9} {old:<10} → {new:<10} {detail}")
        except comparison.ComparisonError as exc:
            raise SystemExit(str(exc)) from exc
    return 0


def _eval_alignment(args: argparse.Namespace) -> int:
    gold_path = args.queries or Path("eval/alignment_gold_v0.jsonl")
    with session_scope() as session:
        report = evaluate(session, load_gold(gold_path))
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    out = args.out / f"alignment_{stamp}.json"
    report["meta"] = {"gold": str(gold_path), "evaluated_at": stamp}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, tally in report["by_category"].items():
        print(f"{name:<16} {tally['correct']}/{tally['total']}")
    for row in report["rows"]:
        if not row["correct"]:
            flag = "flagged for review" if row.get("needs_review") else "not flagged"
            print(f"  WRONG {row['id']}: expected {row.get('expected')}, got {row.get('predicted')} ({flag})")
    print(f"{report['correct']}/{report['total']} correct; written {out}")
    return 0 if report["wrong_silent"] == 0 else 1


def _eval_update(args: argparse.Namespace, settings: Settings) -> int:
    report = run_update_benchmark(settings)  # on a throwaway database: the configured corpus is never touched
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    out = args.out / f"update_{stamp}.json"
    report["meta"] = {"evaluated_at": stamp}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for case in report["cases"]:
        mark = "PASS" if case["passed"] else "FAIL"
        print(f"  {mark} {case['name']}: {case['detail']}")
    s = report["summary"]
    print(f"{s['passed']}/{s['total']} passed; written {out}")
    return 0 if s["passed"] == s["total"] else 1


def _eval_command(args: argparse.Namespace, settings: Settings) -> int:
    if args.kind == "agent":
        return _eval_agent(args, settings)
    if args.kind == "research":
        return _eval_research(args, settings)
    if args.kind == "alignment":
        return _eval_alignment(args)
    if args.kind == "update":
        return _eval_update(args, settings)
    if args.kind == "ablation":
        return ablation_command(args)
    query_path = args.queries or Path("eval/retrieval_smoke_v0.jsonl")
    queries = load_queries(query_path)
    runs = [
        ("lexical", SearchMode.LEXICAL, False),
        ("vector", SearchMode.VECTOR, False),
        ("hybrid", SearchMode.HYBRID, False),
        ("hybrid+citations", SearchMode.HYBRID, True),
    ]
    summaries: list[dict[str, Any]] = []
    with session_scope() as session:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        index = retriever.resolve_index(args.index)
        retriever.search(SearchRequest("khởi động", top_k=1, index_version_id=index.id))  # warm-up: model load
        for name, mode, citations in runs:
            result = run_mode(retriever, queries, name=name, mode=mode, use_citations=citations,
                              index_version_id=index.id)  # fmt: skip
            summaries.append(summarize(result, queries))
        meta = {"index_version_id": index.id, "embedding_model_version": index.embedding_model_version,
                "chunking_version": index.chunking_version, "queries": str(query_path), "query_count": len(queries),
                "evaluated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    stem = f"{query_path.stem}_" if args.queries else ""
    out = args.out / f"retrieval_{stem}{index.id}.json"
    out.write_text(json.dumps({"meta": meta, "runs": summaries}, ensure_ascii=False, indent=2), encoding="utf-8")
    keys = ["hit@1", "hit@5", "recall@10", "mrr@10", "ndcg@10", "version@1"]
    print(f"{'mode':<18}" + "".join(f"{k:>11}" for k in keys) + f"{'p95 ms':>9}")
    for summary in summaries:
        overall = summary["overall"]
        latency = summary["latency_ms"]
        print(f"{summary['mode']!s:<18}" + "".join(f"{overall[k]:>11.3f}" for k in keys) + f"{latency['p95']:>9.0f}")
    print(f"written {out}")
    if args.min_hit_at_5 is not None:
        gated = next(s for s in summaries if s["mode"] == "hybrid+citations")["overall"]["hit@5"]
        if gated < args.min_hit_at_5:
            print(f"FAIL: hybrid+citations hit@5 {gated:.3f} < {args.min_hit_at_5:.3f}")
            return 1
        print(f"PASS: hybrid+citations hit@5 {gated:.3f} >= {args.min_hit_at_5:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
