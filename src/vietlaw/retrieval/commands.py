"""CLI commands for the M4 pipeline: ``vietlaw retrieve`` and ``vietlaw eval ablation`` (wired in vietlaw.cli)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

from vietlaw.config import Settings


def add_retrieve_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    from vietlaw.retrieval.pipeline import DEFAULT_PRESET, PRESETS

    retrieve = commands.add_parser("retrieve", help="ontology-grounded retrieval (M4) with evidence and a trace")
    retrieve.add_argument("query")
    retrieve.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    retrieve.add_argument("--fact-date", type=dt.date.fromisoformat, default=None)
    retrieve.add_argument("--history", action="store_true", help="search every version")
    retrieve.add_argument("--preset", choices=list(PRESETS), default=DEFAULT_PRESET)
    retrieve.add_argument("--rerank", action="store_true", help="add the cross-encoder reranker")
    retrieve.add_argument("--top-k", type=int, default=5)
    retrieve.add_argument("--index", default=None)
    retrieve.add_argument("--trace", action="store_true", help="print every stage of the trace")
    retrieve.add_argument("--json", action="store_true", help="print the full result as JSON")


def retrieve_command(args: argparse.Namespace, settings: Settings) -> int:
    from dataclasses import asdict

    from vietlaw.db.session import session_scope
    from vietlaw.retrieval.pipeline import PRESETS, RetrievalPipeline, RetrievalRequest
    from vietlaw.retrieval.runtime import get_embedder, get_qdrant

    config = PRESETS[args.preset]
    if args.rerank:
        config = config.with_(rerank=True, name=f"{config.name} +rerank")
    with session_scope() as session:
        pipeline = RetrievalPipeline(
            session, qdrant=get_qdrant(settings), embedder=get_embedder(settings), config=config
        )
        result = pipeline.retrieve(
            RetrievalRequest(
                args.query,
                as_of=args.as_of,
                fact_date=args.fact_date,
                include_history=args.history,
                top_k=args.top_k,
                index_version_id=args.index,
            )
        )
    if args.json:
        payload = {
            "query": result.query,
            "config": result.config,
            "scope": asdict(result.scope),
            "evidence": [e.to_dict() for e in result.evidence],
            "trace": [asdict(t) for t in result.trace],
            "degraded": result.degraded,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    scope = result.scope
    print(
        f"{result.config} | index {result.index_version_id} | {scope.mode} on {scope.date or 'any date'}"
        f" ({scope.basis}: {scope.note})"
    )
    for note in result.degraded:
        print(f"  ! {note}")
    for mention in result.entities.mentions:
        works = ", ".join(f"{c.work_id} [{c.method.value} {c.confidence:.2f}]" for c in mention.candidates) or "-"
        print(f"  entity {mention.text!r}: {works}" + (" (ambiguous)" if mention.ambiguous else ""))
    for evidence in result.evidence:
        print(
            f"{evidence.rank:>2}. {evidence.label}  [{evidence.temporal.status.value}]  "
            f"{', '.join(evidence.retrieval.methods)}"
        )
        print(f"    {evidence.temporal.explanation}")
        for passage in evidence.passages:
            print(f"    · {passage.label} ({passage.reason}): " + passage.text.replace("\n", " ")[:200])
    if args.trace:
        for stage in result.trace:
            state = "" if stage.enabled else " (off)"
            print(
                f"  trace {stage.stage}{state} {stage.duration_ms:.0f} ms "
                + json.dumps(stage.details, ensure_ascii=False, default=str)[:600]
            )
    return 0


def ablation_command(args: argparse.Namespace) -> int:
    from vietlaw.eval.retrieval_ablation import markdown_table, run_ablation

    names = [n.strip() for n in (args.configs or "R0,R1,R2,R3,R4,R5").split(",") if n.strip()]
    queries: Path = args.queries or Path("eval/retrieval_v2/dev.jsonl")
    path, summaries = run_ablation(queries_path=queries, names=names, index_version_id=args.index, out_dir=args.out)
    print(markdown_table(summaries))
    report = json.loads(path.read_text(encoding="utf-8"))
    for row in report["ladder"]:
        parts = [
            f"{metric} {ci['diff']:+.3f} [{ci['low']:+.3f}, {ci['high']:+.3f}]"
            for metric in ("recall@10", "mrr@10", "ndcg@10")
            if (ci := row.get(metric))
        ]
        print(f"{row['from']} → {row['to']}: " + "; ".join(parts))
    print(f"written {path}")
    return 0
