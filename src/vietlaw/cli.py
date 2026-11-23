"""Command-line entry point: ``vietlaw sources init``, ``vietlaw ingest url|file``, ``vietlaw seed``."""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from vietlaw.agent.official import congbao_official_search
from vietlaw.agent.research import run_research
from vietlaw.config import Settings, get_settings
from vietlaw.db import models as m
from vietlaw.db.session import session_scope
from vietlaw.eval.agent import load_cases, run_cases
from vietlaw.eval.retrieval import load_queries, run_mode, summarize
from vietlaw.ingest.extract import media_type_for
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestResult, RawInput, RawPart
from vietlaw.logs import configure_logging
from vietlaw.retrieval.embedding import Embedder
from vietlaw.retrieval.index import build_index, release_index, released_index
from vietlaw.retrieval.runtime import get_embedder, get_qdrant
from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest
from vietlaw.sources import congbao
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

CLI_ACTOR = "cli"


def _service_run(raw: RawInput) -> IngestResult:
    settings = get_settings()
    with session_scope() as session:
        ensure_default_sources(session)
        return IngestionService(session, RawStore(settings.raw_store_dir)).ingest(raw, actor=CLI_ACTOR)


def fetch_congbao(url: str, client: congbao.CongBaoClient) -> RawInput:
    page = client.document_page(url)
    files = page.best_files()
    if not files:
        raise SystemExit(f"no parseable file (DOCX/PDF) on {url}")
    parts: list[RawPart] = []
    for file in files:
        if file.media_type is None:  # best_files() only returns parseable formats; be defensive anyway
            continue
        resource = client.download(file)
        parts.append(RawPart(resource.content, file.media_type, file.filename, file.url))
    return RawInput(congbao.SOURCE_ID, parts, source_url=page.url, hints=page.hints)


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
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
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

    ask = commands.add_parser("ask", help="ask the research agent a legal question")
    ask.add_argument("question")
    ask.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    ask.add_argument("--json", action="store_true", help="print the full structured answer")

    evaluate = commands.add_parser("eval", help="run evaluations")
    evaluate.add_argument("kind", choices=["retrieval", "agent"])
    evaluate.add_argument("--queries", type=Path, default=None, help="query/case file (default per kind)")
    evaluate.add_argument("--index", default=None)
    evaluate.add_argument("--out", type=Path, default=Path("eval/results"))
    evaluate.add_argument(
        "--min-hit-at-5", type=float, default=None, help="exit non-zero if hybrid+citations hit@5 is below this"
    )

    args = parser.parse_args(argv)
    if args.command == "index":
        return _index_command(args, settings)
    if args.command == "search":
        return _search_command(args, settings)
    if args.command == "eval":
        return _eval_command(args, settings)
    if args.command == "ask":
        return _ask_command(args, settings)
    if args.command == "sources":
        with session_scope() as session:
            print("registered:", ensure_default_sources(session) or "nothing new")
        return 0
    if args.command == "ingest" and args.kind == "url":
        with congbao.CongBaoClient() as client:
            _print(_service_run(fetch_congbao(args.url, client)))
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
        print(f"\n{answer.conclusion}\n")
        for point in answer.key_points:
            marker = " (diễn giải)" if point.is_interpretation else ""
            cited = [answer.legal_basis[i].citation for i in point.basis if i < len(answer.legal_basis)]
            print(f"- {point.statement}{marker} {cited}")
        if answer.legal_basis:
            print("\nCăn cứ:")
            for basis in answer.legal_basis:
                print(f"  • {basis.citation} [{basis.role.value}]: “{basis.evidence_text[:160]}”")
        for label, items in (("Giả định", answer.assumptions), ("Chưa chắc chắn", answer.uncertainties)):
            if items:
                print(f"\n{label}: " + "; ".join(items))
        if outcome.error:
            print(f"\n! {outcome.error[:300]}")
    return 0 if outcome.status not in {"error"} else 1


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


def _eval_command(args: argparse.Namespace, settings: Settings) -> int:
    if args.kind == "agent":
        return _eval_agent(args, settings)
    queries = load_queries(args.queries or Path("eval/retrieval_smoke_v0.jsonl"))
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
                "chunking_version": index.chunking_version, "queries": str(args.queries), "query_count": len(queries),
                "evaluated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"retrieval_{index.id}.json"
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
