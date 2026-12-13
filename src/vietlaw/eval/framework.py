"""Runner and CLI for the M7 evaluation framework: ``vietlaw quality <action>``.

    freeze    pin the benchmark files in eval/benchmark_v3/manifest.json
    check     verify the pins, the gold against the store, and cross-file question overlap
    run       the deterministic suites (no model call): data, ontology, citation, temporal, verifier, retrieval, update
    answers   the live suites: agent quality and end-to-end, optionally against the plain-RAG baseline
    ladder    the ablation ladder A0-A7
    gate      compare the latest run with the baseline; exit 1 on a regression
    report    write the HTML dashboard and print the Markdown summary

Each action writes one JSON file under eval/results/ (``m7_<action>_<split>_<stamp>.json``) with the benchmark
digest, the index, the model and the commit in its ``meta``, so a number can always be traced to what produced it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vietlaw.config import Settings
from vietlaw.eval import benchmark, regression, suites
from vietlaw.eval.benchmark import REFERENCE_DATE, Example

RESULTS = Path("eval/results")
DETERMINISTIC = ("data_quality", "ontology", "citation", "temporal", "verifier", "retrieval", "update")
# The ablation ladder. Each arm adds one component to the arm before it (A5 and A6 both build on A4).
LADDER: list[tuple[str, str, dict[str, Any]]] = [
    ("A0", "Basic RAG: dense only, no date filter", {"preset": "R0", "temporal_filter": False}),
    ("A1", "+ lexical search (hybrid, RRF)", {"preset": "R1", "temporal_filter": False}),
    ("A2", "+ entity / citation resolution", {"preset": "R2", "temporal_filter": False}),
    ("A3", "+ ontology lists, concept expansion, definitions", {"preset": "R3", "temporal_filter": False}),
    ("A4", "+ graph expansion", {"preset": "R4", "temporal_filter": False}),
    ("A5", "A4 + cross-encoder reranking", {"preset": "R5", "temporal_filter": False}),
    ("A6", "A4 + temporal filter (the default pipeline)", {"preset": "R4", "temporal_filter": True}),
]
LADDER_METRICS = ("recall@5", "recall@10", "mrr@10", "ndcg@10", "provision_recall@5", "citation_acc", "entity_acc",
                  "temporal_acc", "leakage@5")  # fmt: skip


def _commit() -> str | None:
    try:
        done = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False)  # noqa: S607
    except OSError:
        return None
    return done.stdout.strip() or None


def _meta(action: str, split: str, **extra: Any) -> dict[str, Any]:
    manifest = benchmark.load_manifest()
    return {
        "action": action, "split": split,
        "benchmark": f"{manifest['name']} {manifest['version']}", "benchmark_digest": benchmark.manifest_digest(manifest),  # noqa: E501
        "reference_date": REFERENCE_DATE.isoformat(), "commit": _commit(),
        "evaluated_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **extra,
    }  # fmt: skip


def _write(report: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = report["meta"]
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S")
    path = out_dir / f"m7_{meta['action']}_{meta['split']}_{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def latest(action: str, out_dir: Path = RESULTS, *, split: str | None = None) -> Path | None:
    pattern = f"m7_{action}_{split or '*'}_*.json"
    found = sorted(out_dir.glob(pattern), key=lambda p: p.name.rsplit("_", 1)[-1])
    return found[-1] if found else None


def _examples(split: str) -> list[Example]:
    return benchmark.load_examples(None if split == "all" else split)


def _guard() -> None:
    problems = benchmark.verify()
    if problems:
        raise SystemExit("benchmark does not match its manifest:\n  " + "\n  ".join(problems))


def _warm_up(pipeline: Any) -> None:
    """Load the embedding model (and reranker) before timing starts, so latency is not the model load."""
    from vietlaw.retrieval.pipeline import RetrievalRequest

    pipeline.retrieve(RetrievalRequest("khởi động", top_k=1))


def run_deterministic(
    settings: Settings, *, split: str, names: list[str], preset: str, out_dir: Path,
    progress: Callable[[str], None] = print,
) -> tuple[Path, dict[str, Any]]:  # fmt: skip
    from vietlaw.db.session import session_scope
    from vietlaw.eval.faults import verifier_faults
    from vietlaw.retrieval.pipeline import PRESETS, RetrievalPipeline
    from vietlaw.retrieval.runtime import get_embedder, get_qdrant

    _guard()
    examples = _examples(split)
    everything = benchmark.load_examples()
    temporal_gold = benchmark.read_jsonl(benchmark.BENCHMARK_DIR / "temporal.jsonl")
    relationships = benchmark.read_jsonl(benchmark.BENCHMARK_DIR / "relationships.jsonl")
    results: dict[str, suites.SuiteResult] = {}
    index_id: str | None = None
    with session_scope() as session:
        entity_rows: list[tuple[str, bool, bool]] = []
        if "retrieval" in names:
            progress("retrieval ...")

            def retrieval() -> suites.SuiteResult:
                pipeline = RetrievalPipeline(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                                             config=PRESETS[preset], today=REFERENCE_DATE)  # fmt: skip
                _warm_up(pipeline)
                return suites.retrieval_quality(session, examples, pipeline)

            results["retrieval"] = suites.timed("retrieval", retrieval)
            entity_rows = results["retrieval"].details.pop("entity_rows", [])
        plain: dict[str, Callable[[], suites.SuiteResult]] = {
            "data_quality": lambda: suites.data_quality(session, max_tokens=settings.embedding_max_seq_length),
            "ontology": lambda: suites.ontology_quality(session, relationships_gold=relationships,
                                                        entity_rows=entity_rows),
            "citation": lambda: suites.citation_grounding(session),
            "temporal": lambda: suites.temporal_reasoning(session, temporal_gold),
            "verifier": lambda: verifier_faults(session, everything),
        }  # fmt: skip
        for name, run in plain.items():
            if name in names:
                progress(f"{name} ...")
                results[name] = suites.timed(name, run)
        index_id = results["data_quality"].details.get("index_version_id") if "data_quality" in results else None
    if "update" in names:
        progress("update (throwaway database) ...")
        results["update"] = suites.timed("update", lambda: suites.update_pipeline(settings))
    ordered = {name: results[name].as_dict() for name in DETERMINISTIC if name in results}
    report = {"meta": _meta("run", split, preset=preset, index_version_id=index_id,
                            embedding_model=settings.embedding_model_id), "suites": ordered}  # fmt: skip
    path = _write(report, out_dir)
    if split in {"test", "all"} and "retrieval" in names:
        benchmark.record_test_run(f"run:retrieval:{preset}", path.name)
    return path, report


def run_answers(
    settings: Settings, *, split: str, systems: list[str], limit: int | None, ids: list[str] | None, out_dir: Path,
    progress: Callable[[str], None] = print,
) -> tuple[Path, dict[str, Any]]:  # fmt: skip
    from vietlaw.db.session import session_scope
    from vietlaw.retrieval.runtime import get_embedder, get_qdrant
    from vietlaw.retrieval.search import Retriever

    _guard()
    examples = _examples(split)
    if ids:
        examples = [example for example in examples if example.id in ids]
    if limit:
        examples = examples[:limit]

    def on_case(system: str, example: Example, row: dict[str, Any]) -> None:
        mark = "ok  " if row["metrics"]["e2e_pass"] else "FAIL"
        progress(
            f"  {mark} {system:<8} {example.id:<8} {row['status']:<22} {row['metrics']['latency_ms'] / 1000:5.1f}s"
        )

    with session_scope() as session:
        retriever = Retriever(session, qdrant=get_qdrant(settings), embedder=get_embedder(settings),
                              rrf_k=settings.rrf_k, candidates=settings.retrieval_candidates)  # fmt: skip
        results = suites.agent_quality(session, examples, settings=settings, retriever=retriever, systems=systems,
                                       today=REFERENCE_DATE, on_case=on_case)  # fmt: skip
        session.commit()
    from vietlaw.agent.research import PROMPT_VERSION

    report: dict[str, Any] = {
        "meta": _meta("answers", split, model=settings.llm_model, prompt=PROMPT_VERSION, systems=systems,
                      cases=len(examples), planner=settings.agent_planner),
        "suites": {name: result.as_dict() for name, result in results.items()},
    }  # fmt: skip
    path = _write(report, out_dir)
    if split in {"test", "all"}:
        report["meta"]["test_runs_so_far"] = benchmark.record_test_run(f"answers:{','.join(systems)}", path.name)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path, report


def run_ladder(
    settings: Settings, *, split: str, rerank: bool, out_dir: Path, progress: Callable[[str], None] = print
) -> tuple[Path, dict[str, Any]]:
    """Arms A0-A6 on retrieval, arm A7 by fault injection. One query set, one index, one embedding model."""
    from vietlaw.db.session import session_scope
    from vietlaw.eval import metrics as mx
    from vietlaw.eval.faults import verifier_faults
    from vietlaw.retrieval.pipeline import PRESETS, RetrievalPipeline
    from vietlaw.retrieval.runtime import get_embedder, get_qdrant

    _guard()
    examples = _examples(split)
    arms: list[dict[str, Any]] = []
    per_query: dict[str, dict[str, dict[str, float]]] = {}
    with session_scope() as session:
        qdrant, embedder = get_qdrant(settings), get_embedder(settings)
        for arm, label, spec in LADDER:
            if arm == "A5" and not rerank:
                arms.append({"arm": arm, "label": label, "skipped": "reranking not requested (--rerank; ~30 s/query)"})
                continue
            progress(f"{arm} {label} ...")
            config = PRESETS[spec["preset"]].with_(temporal_filter=spec["temporal_filter"], name=f"{arm} {label}")
            pipeline = RetrievalPipeline(session, qdrant=qdrant, embedder=embedder, config=config, today=REFERENCE_DATE)
            _warm_up(pipeline)
            result = suites.timed(arm, lambda p=pipeline, a=arm: suites.retrieval_quality(session, examples, p, name=a))
            per_query[arm] = result.details.get("per_query", {})
            arms.append({
                "arm": arm, "label": label, "skipped": result.skipped,
                "metrics": {key: suites._metric_dict(metric) for key, metric in result.metrics.items()},  # pyright: ignore[reportPrivateUsage]
                "failure_kinds": result.details.get("failure_kinds", {}),
                "failed_ids": sorted({f["id"] for f in result.failures if f["kind"].startswith("retrieval_")}),
            })  # fmt: skip
        verifier = suites.timed("verifier", lambda: verifier_faults(session, benchmark.load_examples()))
    steps: list[dict[str, Any]] = []
    order = [row["arm"] for row in arms if not row.get("skipped")]
    pairs = [(a, b) for a, b in itertools.pairwise(order) if (a, b) != ("A5", "A6")]
    if "A5" in order and "A4" in order:
        pairs.append(("A4", "A6"))
    for before, after in pairs:
        row: dict[str, Any] = {"from": before, "to": after}
        for key in LADDER_METRICS:
            a = {qid: scores.get(key) for qid, scores in per_query[before].items()}
            b = {qid: scores.get(key) for qid, scores in per_query[after].items()}
            row[key] = mx.paired_difference(a, b)
        steps.append(row)
    report = {
        "meta": _meta("ladder", split, embedding_model=settings.embedding_model_id, rerank=rerank,
                      queries=len(examples)),
        "arms": arms, "steps": steps, "verifier": verifier.as_dict(), "per_query": per_query,
    }  # fmt: skip
    path = _write(report, out_dir)
    if split in {"test", "all"}:
        benchmark.record_test_run("ladder", path.name)
    return path, report


# --- CLI ----------------------------------------------------------------------------------------------------------


def add_quality_parser(commands: Any) -> None:
    quality = commands.add_parser("quality", help="M7 evaluation framework: benchmark, suites, ablation, gate, report")
    actions = quality.add_subparsers(dest="action", required=True)
    actions.add_parser("freeze", help="pin the benchmark files in the manifest")
    actions.add_parser("check", help="verify pins, gold ids/quotes and cross-file question overlap")
    run = actions.add_parser("run", help="deterministic suites (no model call)")
    run.add_argument("--suites", default=",".join(DETERMINISTIC))
    run.add_argument("--preset", default="R4", help="retrieval preset to evaluate")
    answers = actions.add_parser("answers", help="agent and end-to-end suites (live model, spends quota)")
    answers.add_argument("--systems", default="agent", help="agent, baseline or both (comma-separated)")
    answers.add_argument("--limit", type=int, default=None)
    answers.add_argument("--ids", default=None, help="only these example ids (comma-separated)")
    ladder = actions.add_parser("ladder", help="ablation ladder A0-A7")
    ladder.add_argument("--rerank", action="store_true", help="include A5 (cross-encoder; slow on CPU)")
    for sub in (run, answers, ladder):
        sub.add_argument("--split", choices=["dev", "test", "all"], default="dev")
        sub.add_argument("--out", type=Path, default=RESULTS)
    gate = actions.add_parser("gate", help="compare a run with the baseline; exit 1 on regression")
    gate.add_argument("--run", type=Path, default=None, help="result file (default: latest m7_run_*)")
    gate.add_argument("--answers", type=Path, default=None, help="also gate this answers file")
    gate.add_argument("--baseline", type=Path, default=regression.BASELINE_PATH)
    gate.add_argument("--update-baseline", action="store_true", help="accept the run as the new baseline")
    report = actions.add_parser("report", help="write the HTML dashboard and the Markdown summary")
    report.add_argument("--html", type=Path, default=Path("docs/eval/m7_dashboard.html"))
    report.add_argument("--results", type=Path, default=RESULTS)
    report.add_argument("--baseline", type=Path, default=regression.BASELINE_PATH)


def quality_command(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "freeze":
        manifest = benchmark.freeze()
        print(f"{manifest['name']} {manifest['version']} digest {benchmark.manifest_digest(manifest)}")
        for name, info in manifest["files"].items():
            print(f"  {info['rows']:>4} rows  {info['exposure']:<5} {name}")
        return 0
    if args.action == "check":
        return _check()
    if args.action == "run":
        names = [name.strip() for name in args.suites.split(",") if name.strip()]
        path, report = run_deterministic(settings, split=args.split, names=names, preset=args.preset, out_dir=args.out)
        _print_suites(report)
        print(f"written {path}")
        return 0
    if args.action == "answers":
        systems = [name.strip() for name in args.systems.split(",") if name.strip()]
        ids = [name.strip() for name in args.ids.split(",")] if args.ids else None
        path, report = run_answers(settings, split=args.split, systems=systems, limit=args.limit, ids=ids,
                                   out_dir=args.out)  # fmt: skip
        _print_suites(report)
        print(f"written {path}")
        return 0
    if args.action == "ladder":
        path, report = run_ladder(settings, split=args.split, rerank=args.rerank, out_dir=args.out)
        from vietlaw.eval.dashboard import ladder_markdown

        print(ladder_markdown(report))
        print(f"written {path}")
        return 0
    if args.action == "gate":
        return _gate(args)
    from vietlaw.eval.dashboard import build_report

    html, markdown = build_report(args.results, args.baseline)
    args.html.parent.mkdir(parents=True, exist_ok=True)
    args.html.write_text(html, encoding="utf-8")
    print(markdown)
    print(f"written {args.html}")
    return 0


def _check() -> int:
    from vietlaw.db.session import session_scope

    problems = benchmark.verify()
    with session_scope() as session:
        problems += benchmark.validate_against_store(session, benchmark.load_examples())
    clashes = benchmark.contamination_report()
    held_out = [c for c in clashes if "benchmark_v3/test" in c["a"] + c["b"]]
    for problem in problems:
        print(f"PROBLEM {problem}")
    for clash in clashes:
        print(f"{'LEAK   ' if clash in held_out else 'overlap'} {clash['a']} ~ {clash['b']} ({clash['jaccard']})")
    manifest = benchmark.load_manifest()
    print(f"{manifest['name']} {manifest['version']}: {len(problems)} problems, {len(held_out)} leaks into the "
          f"held-out split, {len(clashes) - len(held_out)} overlaps among older files, "
          f"{len(manifest['test_runs'])} runs on the test split so far")  # fmt: skip
    return 1 if problems or held_out else 0


def _gate(args: argparse.Namespace) -> int:
    path = args.run or latest("run", split="dev")
    if path is None:
        print("no m7_run_* result found; run `vietlaw quality run` first")
        return 2
    run = json.loads(path.read_text(encoding="utf-8"))
    if args.answers is not None:
        run["suites"].update(json.loads(args.answers.read_text(encoding="utf-8"))["suites"])
    if args.update_baseline or not args.baseline.is_file():
        previous = regression.load(args.baseline) if args.baseline.is_file() else None
        if previous is not None:  # suites not in this run keep their old entries
            merged = regression.make_baseline(run, previous=previous)
            ran = set(run["suites"])
            kept = {k: v for k, v in previous["metrics"].items() if k.split(".")[0] not in ran}
            merged["metrics"] = {**kept, **merged["metrics"]}
            regression.save(merged, args.baseline)
        else:
            regression.save(regression.make_baseline(run), args.baseline)
        print(f"baseline written to {args.baseline} from {path.name}")
        return 0
    baseline = regression.load(args.baseline)
    base_split, run_split = baseline.get("from_run", {}).get("split"), run.get("meta", {}).get("split")
    if base_split != run_split:
        print(f"{path.name} is a {run_split} run; the baseline was made from the {base_split} split. Not comparable.")
        return 2
    changes = regression.compare(run, baseline, suites=set(run["suites"]))
    print(f"{path.name} vs {args.baseline}")
    print(regression.render(changes))
    return 1 if regression.failed(changes) else 0


def _print_suites(report: dict[str, Any]) -> None:
    for name, suite in report["suites"].items():
        if suite.get("skipped"):
            print(f"\n[{name}] SKIPPED: {suite['skipped']}")
            continue
        print(f"\n[{name}] {suite['duration_s']}s, {len(suite['failures'])} failing cases")
        for key, metric in suite["metrics"].items():
            if metric["value"] is None:
                continue
            count = f" (n={metric['n']})" if metric.get("n") else ""
            print(f"  {key:<36} {metric['value']:>10.3f}{count}")
