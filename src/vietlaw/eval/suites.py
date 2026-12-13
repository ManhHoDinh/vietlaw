"""The unified evaluation framework (M7): eight suites, one result shape.

    data_quality     is the stored corpus complete and indexable?
    ontology         are identities, relationships, hierarchy, time and provenance right? (not: how many entities)
    citation         are citations in the legal text resolved to the right target?
    retrieval        does the right provision, in the right version, come back near the top?
    temporal         does (work, date) resolve to the right version and status?
    update           does the update pipeline detect, stage, retry, publish and roll back correctly?
    agent            are the agent's answers cited, current, sufficient and efficient?
    end_to_end       does a whole answer satisfy everything its benchmark example demands?

Every suite returns a ``SuiteResult``: named metrics (value, how many cases, which direction is better), the
failing cases for error analysis, and notes that say what the suite did *not* measure. Suites take the session and
their gold data as arguments, so the same code runs on the real corpus and on the small synthetic corpus in tests.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import IndexStatus
from vietlaw.eval import metrics as mx
from vietlaw.eval.benchmark import REFERENCE_DATE, Example
from vietlaw.legal.versions import find_work, resolve_version

Better = Literal["higher", "lower", "info"]


@dataclass(slots=True)
class Metric:
    value: float | None
    n: int | None = None  # cases behind the value
    better: Better = "higher"  # "info": context only, never gated
    unit: str = "share"  # share | count | ms | s | usd | tokens
    interval: tuple[float, float] | None = None  # 95% interval when one was computed
    note: str | None = None


@dataclass(slots=True)
class SuiteResult:
    name: str
    metrics: dict[str, Metric] = field(default_factory=dict[str, Metric])
    failures: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    notes: list[str] = field(default_factory=list[str])
    details: dict[str, Any] = field(default_factory=dict[str, Any])
    duration_s: float = 0.0
    skipped: str | None = None  # why the suite did not run, when it did not

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "skipped": self.skipped, "duration_s": round(self.duration_s, 2),
            "metrics": {key: _metric_dict(metric) for key, metric in self.metrics.items()},
            "failures": self.failures, "notes": self.notes, "details": self.details,
        }  # fmt: skip


def _metric_dict(metric: Metric) -> dict[str, Any]:
    row = asdict(metric)
    if metric.value is not None:
        row["value"] = round(metric.value, 4)
    if metric.interval is not None:
        row["interval"] = [round(metric.interval[0], 4), round(metric.interval[1], 4)]
    return row


def share(hits: int, total: int, *, better: Better = "higher", note: str | None = None) -> Metric:
    """A proportion with its Wilson interval; None when there is nothing to count."""
    if total <= 0:
        return Metric(None, 0, better, note=note)
    return Metric(hits / total, total, better, interval=mx.wilson_interval(hits, total), note=note)


def mean_metric(values: Sequence[float | bool | None], *, better: Better = "higher", unit: str = "share") -> Metric:
    value, n = mx.mean(values)
    return Metric(value, n, better, unit)


def timed(name: str, run: Callable[[], SuiteResult]) -> SuiteResult:
    """Run a suite; a crash becomes a skipped suite with the error, so one broken suite does not hide the rest."""
    started = time.perf_counter()
    try:
        result = run()
    except Exception as exc:
        result = SuiteResult(name, skipped=f"{type(exc).__name__}: {exc}"[:400])
    result.duration_s = time.perf_counter() - started
    return result


def _count(session: Session, statement: sa.Select[Any]) -> int:
    return int(session.scalar(statement) or 0)


# --- 1. data quality ------------------------------------------------------------------------------------------


def data_quality(session: Session, *, max_tokens: int = 1024) -> SuiteResult:
    """Completeness of what is stored and indexed. Counts are context ('info'), shares are the quality signal."""
    result = SuiteResult("data_quality")
    provision, version, document, chunk = m.LegalProvision, m.LegalVersion, m.LegalDocument, m.LegalChunk
    total = _count(session, sa.select(sa.func.count()).select_from(provision))
    with_text = _count(
        session, sa.select(sa.func.count()).select_from(provision).where(sa.func.length(provision.exact_text) > 0)
    )
    result.metrics["provisions_with_text"] = share(with_text, total)
    versions = _count(session, sa.select(sa.func.count()).select_from(version))
    sourced = _count(session, sa.select(sa.func.count(sa.distinct(m.LegalVersionDocument.legal_version_id))))
    result.metrics["versions_with_source_document"] = share(sourced, versions)
    documents = _count(session, sa.select(sa.func.count()).select_from(document))
    raw = _count(session, sa.select(sa.func.count()).select_from(document).where(document.raw_hash.is_not(None)))
    result.metrics["documents_with_raw_copy"] = share(raw, documents)
    identified = _count(
        session,
        sa.select(sa.func.count())
        .select_from(document)
        .where(document.legal_work_id.is_not(None), document.needs_review.is_(False)),
    )
    result.metrics["documents_identified"] = share(identified, documents)
    dated = _count(
        session, sa.select(sa.func.count()).select_from(document).where(document.effective_date.is_not(None))
    )
    result.metrics["documents_with_effective_date"] = share(dated, documents)

    index = session.scalars(sa.select(m.IndexVersion).where(m.IndexVersion.status == IndexStatus.RELEASED)).first()
    if index is None:
        result.notes.append("No released index: index coverage was not measured.")
    else:
        member = m.IndexVersionChunk
        in_index = sa.select(chunk.provision_id, chunk.legal_version_id).join(member, member.chunk_id == chunk.id)
        in_index = in_index.where(member.index_version_id == index.id).subquery()
        articles = sa.select(provision.id).where(provision.path.regexp_match(r"^dieu-[0-9]+[a-zđ]?$")).subquery()
        article_total = _count(session, sa.select(sa.func.count()).select_from(articles))
        covered = _count(
            session,
            sa.select(sa.func.count()).select_from(articles).where(
                sa.exists().where(
                    sa.or_(in_index.c.provision_id == articles.c.id,
                           in_index.c.provision_id.like(sa.func.concat(articles.c.id, "/%")))
                )
            ),
        )  # fmt: skip
        result.metrics["articles_in_released_index"] = share(covered, article_total)
        chunks = _count(
            session, sa.select(sa.func.count()).select_from(member).where(member.index_version_id == index.id)
        )
        too_long = _count(
            session,
            sa.select(sa.func.count()).select_from(chunk).join(member, member.chunk_id == chunk.id)
            .where(member.index_version_id == index.id, chunk.token_count > max_tokens),
        )  # fmt: skip
        result.metrics["chunks_over_model_window"] = share(
            too_long, chunks, better="lower", note=f"token_count > {max_tokens}: the embedding saw a truncated text"
        )
        distinct = _count(
            session,
            sa.select(sa.func.count(sa.distinct(chunk.content_hash))).select_from(chunk)
            .join(member, member.chunk_id == chunk.id).where(member.index_version_id == index.id),
        )  # fmt: skip
        result.metrics["duplicate_chunks"] = share(chunks - distinct, chunks, better="lower")
        result.details["index_version_id"] = index.id
        result.metrics["chunks_in_released_index"] = Metric(float(chunks), None, "info", "count")
    result.metrics["provisions"] = Metric(float(total), None, "info", "count")
    result.metrics["documents"] = Metric(float(documents), None, "info", "count")
    result.notes.append(
        "Not measured: OCR/extraction fidelity against the printed gazette (needs a human-checked sample)."
    )
    return result


# --- 2. ontology quality ----------------------------------------------------------------------------------------

_STRUCTURAL_EDGES = ("has_version", "issued_by")


def ontology_quality(
    session: Session,
    *,
    relationships_gold: Sequence[dict[str, Any]] = (),
    entity_rows: Sequence[tuple[str, bool, bool]] = (),
    citation_gold: Path | None = None,
) -> SuiteResult:
    """Correctness and consistency of the ontology. Entity count is reported as context and never as quality.

    ``entity_rows``: (query id, resolved set equals gold set, a mention was ambiguous), from the retrieval pass.
    """
    from vietlaw.grounding import metrics as grounding
    from vietlaw.ontology.validation import run_validation

    result = SuiteResult("ontology")
    report = run_validation(session, limit=3)
    by_layer: dict[str, list[bool]] = defaultdict(list)
    for rule in report.rules:
        by_layer[rule.layer].append(rule.count == 0)
        if rule.count:
            result.failures.append({
                "kind": f"validation:{rule.layer}", "id": rule.rule_id, "severity": rule.severity.value,
                "count": rule.count, "detail": rule.title,
                "examples": [violation.entity_id for violation in rule.violations],
            })  # fmt: skip
    clean = sum(rule.count == 0 for rule in report.rules)
    result.metrics["validation_pass_rate"] = share(clean, len(report.rules), note="rules with zero violations")
    result.metrics["blocking_violations"] = Metric(float(report.blocking), None, "lower", "count")
    result.metrics["warnings"] = Metric(float(report.warnings), None, "lower", "count")
    names = {"referential": "ontology_consistency", "structural": "structural_completeness",
             "temporal": "temporal_consistency", "provenance": "provenance_rules_clean",
             "citation": "citation_rules_clean"}  # fmt: skip
    for layer, flags in sorted(by_layer.items()):
        result.metrics[names.get(layer, f"{layer}_rules_clean")] = share(sum(flags), len(flags))

    # Hierarchy: every nested provision hangs under the provision its path says it does, in the same version.
    child, parent = aliased(m.LegalProvision), aliased(m.LegalProvision)
    nested = _count(session, sa.select(sa.func.count()).select_from(child).where(child.path.like("%/%")))
    consistent = _count(
        session,
        sa.select(sa.func.count()).select_from(child).join(parent, parent.id == child.parent_provision_id)
        .where(child.path.like("%/%"), parent.legal_version_id == child.legal_version_id,
               parent.path == sa.func.regexp_replace(child.path, "/[^/]+$", "")),
    )  # fmt: skip
    result.metrics["provision_hierarchy_consistency"] = share(
        consistent, nested, note="parent link agrees with the path; checked on every nested provision"
    )

    # Relationships against the labelled list: are the stated ones recorded, and the traps absent?
    edge = m.LegalRelationship
    stored = {
        (source, kind.value, target): status.value
        for source, kind, target, status in session.execute(
            sa.select(edge.source_entity_id, edge.relationship_type, edge.target_entity_id, edge.status)
        )
        if kind.value not in _STRUCTURAL_EDGES
    }
    positives = [row for row in relationships_gold if row["present"]]
    traps = [row for row in relationships_gold if not row["present"]]
    found = [row for row in positives if (row["source"], row["type"], row["target"]) in stored]
    for row in positives:
        if row not in found:
            result.failures.append({"kind": "relationship_missing", "id": row["id"],
                                    "detail": f"{row['source']} {row['type']} {row['target']} ({row['where']})"})  # fmt: skip  # noqa: E501
    wrong = [row for row in traps if (row["source"], row["type"], row["target"]) in stored]
    for row in wrong:
        result.failures.append({"kind": "relationship_wrong", "id": row["id"],
                                "detail": f"{row['source']} {row['type']} {row['target']} must not exist"})  # fmt: skip
    if relationships_gold:
        result.metrics["relationship_recall"] = share(len(found), len(positives))
        result.metrics["relationship_traps_avoided"] = share(len(traps) - len(wrong), len(traps))
        gold_keys = {(row["source"], row["type"], row["target"]) for row in positives}
        judged = [key for key in stored if key in gold_keys]
        result.metrics["relationship_precision_on_judged"] = share(
            len(judged), len(judged) + len(wrong), note="stored edges that the gold list judges; others are unjudged"
        )
        result.details["relationships_unjudged"] = sorted(" ".join(key) for key in stored if key not in gold_keys)
        validated = sum(stored[(r["source"], r["type"], r["target"])] in {"validated", "structural"} for r in found)
        result.metrics["relationships_validated_share"] = share(validated, len(found), better="info")
    total_edges = _count(session, sa.select(sa.func.count()).select_from(edge))
    with_source = _count(
        session, sa.select(sa.func.count()).select_from(edge).where(edge.source_document_id.is_not(None))
    )
    result.metrics["provenance_completeness"] = share(
        with_source, total_edges, note="relationships that name the document they were read from"
    )

    if entity_rows:
        result.metrics["entity_resolution_accuracy"] = share(sum(ok for _, ok, _ in entity_rows), len(entity_rows))
        result.metrics["entity_ambiguity_rate"] = share(
            sum(ambiguous for _, _, ambiguous in entity_rows), len(entity_rows), better="info"
        )
    corpus = grounding.corpus_metrics(session)
    mentions = int(corpus["mentions"])
    ambiguous_mentions = int(corpus["by_outcome"].get("ambiguous", 0))
    result.metrics["citation_ambiguity_rate"] = share(ambiguous_mentions, mentions, better="info")
    gold_path = citation_gold or grounding.GOLD_PATH
    if gold_path.is_file() and mentions:
        gold = grounding.gold_metrics(session, gold_path).summary()
        result.metrics["citation_resolution_accuracy"] = Metric(gold["target_accuracy"], gold["items"])
    result.metrics["works"] = Metric(float(_count(session, sa.select(sa.func.count()).select_from(m.LegalWork))),
                                     None, "info", "count")  # fmt: skip
    result.metrics["relationships"] = Metric(float(total_edges), None, "info", "count")
    result.notes.append("Entity and relationship counts are context. A larger ontology is not a better one.")
    return result


# --- 3. citation grounding --------------------------------------------------------------------------------------


def citation_grounding(session: Session, *, gold_path: Path | None = None) -> SuiteResult:
    from vietlaw.grounding import metrics as grounding

    result = SuiteResult("citation")
    corpus = grounding.corpus_metrics(session)
    if not corpus["mentions"]:
        result.skipped = "no citation mentions stored (run grounding first)"
        return result
    gold = grounding.gold_metrics(session, gold_path or grounding.GOLD_PATH).summary()
    n = int(gold["items"])
    result.metrics["parsed"] = Metric(gold["parsed"], n, note="gold citations the parser found at all")
    result.metrics["outcome_accuracy"] = Metric(gold["outcome_accuracy"], n)
    result.metrics["target_accuracy"] = Metric(gold["target_accuracy"], n, note="resolved to the labelled provision")
    result.metrics["resolved_precision"] = Metric(gold["resolved_precision"], n, note="of those it called resolved")
    result.metrics["corpus_resolved_share"] = Metric(corpus["resolved_share"], corpus["mentions"], "info",
                                                     note="coverage, not correctness")  # fmt: skip
    result.metrics["corpus_certified"] = Metric(float(corpus["certified"]), None, "info", "count")
    result.details["confidence_buckets"] = gold["confidence_buckets"]
    result.details["by_outcome"] = corpus["by_outcome"]
    for miss in gold["misses"]:
        result.failures.append({"kind": "citation_" + str(miss.get("error") or "wrong_target").replace(" ", "_"),
                                "id": f"{miss['provision_id']} · {miss['raw']}",
                                "detail": f"expected {miss.get('expected_target')}, got {miss.get('got_target')}"})  # fmt: skip  # noqa: E501
    return result


# --- 4. retrieval -------------------------------------------------------------------------------------------------

_CATEGORY_FOR_SCORING = {"historical_as_of": "temporal_historical", "version_comparison": "temporal_change"}
RETRIEVAL_KEYS = ("recall@5", "recall@10", "mrr@10", "ndcg@10", "hit@1", "provision_recall@5", "citation_acc",
                  "temporal_acc", "leakage@5", "entity_acc")  # fmt: skip


def _failure_kind(example: Example, ranking: list[str], resolved: list[str]) -> str | None:
    """Why a query failed, read off the ranking. None: every answering article is in the top 5."""
    primary = [pid for pid, grade in example.expected_provisions.items() if grade >= 2]
    if not primary:
        return None
    top5, top10 = ranking[:5], ranking[:10]
    hit = [pid for pid in primary if pid in top5]
    if len(hit) == len(primary):
        return None
    if hit:
        return "incomplete"  # some, not all, of the provisions the answer needs
    if any(pid in top10 for pid in primary):
        return "ranked_low"
    paths = {pid.split("#")[1] for pid in primary}
    if any(item.split("#")[1] in paths for item in top10):
        return "wrong_version"  # the right article number, from a version the question is not about
    if example.expected_entities and set(resolved) != set(example.expected_entities):
        return "entity_unresolved"
    return "not_retrieved"


def retrieval_quality(
    session: Session,
    examples: Sequence[Example],
    pipeline: Any,
    *,
    index_version_id: str | None = None,
    name: str = "retrieval",
) -> SuiteResult:
    """Run one pipeline configuration over the examples. ``pipeline`` is a ``RetrievalPipeline``."""
    from vietlaw.eval import retrieval_ablation as ablation
    from vietlaw.retrieval.pipeline import RetrievalRequest

    result = SuiteResult(name)
    versions = ablation._Versions(session)  # pyright: ignore[reportPrivateUsage]
    per_query: dict[str, dict[str, float]] = {}
    latencies: list[float] = []
    entity_rows: list[tuple[str, bool, bool]] = []
    kinds: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    for example in examples:
        item = ablation.AblationQuery(
            id=example.id,
            category=_CATEGORY_FOR_SCORING.get(example.category, example.category),
            query=example.query,
            relevant=dict(example.expected_provisions),
            as_of=example.as_of,
            text_date=example.text_date,
            gold_provisions=tuple(example.expected_clauses),
            gold_works=None if example.expected_clarification else tuple(example.expected_entities),
            expect_status=example.expected_temporal_scope.top_status,
        )
        started = time.perf_counter()
        found = pipeline.retrieve(
            RetrievalRequest(example.query, as_of=example.as_of, top_k=10, index_version_id=index_version_id)
        )
        latency = (time.perf_counter() - started) * 1000
        latencies.append(latency)
        scores = ablation.score_query(item, found, versions)
        per_query[example.id] = scores
        ranking = list(found.ranking)
        resolved = list(found.entities.works)
        if item.gold_works is not None:
            entity_rows.append((example.id, set(resolved) == set(item.gold_works), found.entities.ambiguous))
        kind = _failure_kind(example, ranking, resolved)
        row = {"id": example.id, "category": example.category, "metrics": scores, "top": ranking[:5],
               "latency_ms": round(latency, 1), "failure": kind, "resolved_works": resolved}  # fmt: skip
        rows.append(row)
        if kind:
            kinds[kind] += 1
            result.failures.append({
                "kind": f"retrieval_{kind}", "id": example.id, "category": example.category, "query": example.query,
                "detail": f"gold {sorted(p for p, g in example.expected_provisions.items() if g >= 2)}; "
                          f"top 5 {ranking[:5]}",
            })  # fmt: skip
        if item.gold_works is not None and set(resolved) != set(item.gold_works):
            result.failures.append({
                "kind": "entity_resolution", "id": example.id, "category": example.category, "query": example.query,
                "detail": f"expected works {sorted(item.gold_works)}, resolved {sorted(resolved)}",
            })  # fmt: skip
    for key in RETRIEVAL_KEYS:
        values = [scores[key] for scores in per_query.values() if key in scores]
        if values:
            metric = mean_metric(values, better="lower" if key.startswith("leakage") else "higher")
            metric.interval = mx.bootstrap_mean_interval(values, samples=2000)
            result.metrics[key] = metric
    result.metrics["latency_p50_ms"] = Metric(mx.percentile(latencies, 0.5), len(latencies), "lower", "ms")
    result.metrics["latency_p95_ms"] = Metric(mx.percentile(latencies, 0.95), len(latencies), "lower", "ms")
    by_category: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = by_category.setdefault(row["category"], {"n": 0, "failed": 0})
        bucket["n"] += 1
        bucket["failed"] += bool(row["failure"])
    result.details.update(per_query=per_query, rows=rows, by_category=by_category, failure_kinds=dict(kinds),
                          entity_rows=entity_rows, config=getattr(pipeline.config, "name", "?"))  # fmt: skip
    return result


# --- 5. temporal reasoning ----------------------------------------------------------------------------------------


def temporal_reasoning(session: Session, cases: Sequence[dict[str, Any]]) -> SuiteResult:
    """(work, date) -> status and version, on and around every boundary. No retrieval, no model."""
    result = SuiteResult("temporal")
    status_ok = version_ok = 0
    boundary: list[bool] = []
    for case in cases:
        work = find_work(session, case["work_id"])
        if work is None:
            result.failures.append({"kind": "temporal_unknown_work", "id": case["id"], "detail": case["work_id"]})
            continue
        day = dt.date.fromisoformat(case["date"])
        resolution = resolve_version(session, work, day)
        got_version = resolution.version.id if resolution.version is not None else None
        right_status = resolution.status.value == case["expected_status"]
        right_version = got_version == case["expected_version"]
        status_ok += right_status
        version_ok += right_version
        if case["expected_version"] is not None or case["expected_status"] != "in_force":
            boundary.append(right_status and right_version)
        if not (right_status and right_version):
            result.failures.append({
                "kind": "temporal_wrong_status" if not right_status else "temporal_wrong_version", "id": case["id"],
                "detail": f"{case['work_id']} on {case['date']}: expected {case['expected_status']} / "
                          f"{case['expected_version']}, got {resolution.status.value} / {got_version}",
            })  # fmt: skip
    result.metrics["status_accuracy"] = share(status_ok, len(cases))
    result.metrics["version_accuracy"] = share(version_ok, len(cases))
    result.notes.append("Retrieval-level temporal accuracy and leakage are in the retrieval suite.")
    return result


# --- 6. update pipeline ---------------------------------------------------------------------------------------------

# Which benchmark scenarios stand behind each update metric of the M7 brief.
UPDATE_METRICS: dict[str, tuple[str, ...]] = {
    "discovery_success": ("removed_from_source_not_repeal", "new_document_staged_and_published"),
    "parser_completeness": ("parsing_failure_permanent", "new_document_staged_and_published"),
    "grounding_success": ("grounding_failure_held",),
    "change_detection_accuracy": ("changed_provision_detected", "partial_amendment_amended", "repeal_repealed",
                                  "replacement_incremental_index", "metadata_only_zero_reembed",
                                  "duplicate_source_unchanged_text"),
    "impact_analysis_accuracy": ("replacement_incremental_index", "partial_amendment_amended"),
    "embedding_reuse": ("metadata_only_zero_reembed", "duplicate_source_unchanged_text",
                        "replacement_incremental_index"),
    "idempotency": ("duplicate_event_same_job", "duplicate_source_unchanged_text"),
    "retry_recovery": ("embedding_failure_retried", "index_failure_dead_letter_and_resume"),
    "rollback_correctness": ("rollback_restores_state",),
    "publication_validation": ("stale_plan_restaged_before_publish", "new_document_staged_and_published"),
}  # fmt: skip


def update_pipeline(settings: Settings, *, report: dict[str, Any] | None = None) -> SuiteResult:
    """The M6 scenarios, regrouped under the M7 metric names. ``report`` lets a stored run be re-read."""
    from vietlaw.eval.update import run_update_benchmark

    result = SuiteResult("update")
    report = report or run_update_benchmark(settings)
    passed = {case["name"]: bool(case["passed"]) for case in report["cases"]}
    for name, scenarios in UPDATE_METRICS.items():
        known = [s for s in scenarios if s in passed]
        result.metrics[name] = share(sum(passed[s] for s in known), len(known))
    result.metrics["scenario_pass_rate"] = share(sum(passed.values()), len(passed))
    replacement: dict[str, Any] = report.get("efficiency", {}).get("replacement") or {}
    total = int(replacement.get("chunks_in_index") or 0)
    generated = int(replacement.get("embeddings_generated") or 0)
    if total:
        result.metrics["incremental_processing_efficiency"] = Metric(
            1 - generated / total, total, note="share of the index NOT re-embedded when a law is replaced"
        )
    for case in report["cases"]:
        if not case["passed"]:
            result.failures.append({"kind": "update_scenario", "id": case["name"], "detail": case["detail"]})
    result.details["cases"] = report["cases"]
    result.notes.append(
        "Source fetch over the network is not exercised here: discovery runs against a local directory source. "
        "Live fetching from the gazette is covered by `vietlaw sources` and was last checked by hand."
    )
    return result


# --- 7 and 8. agent quality and end-to-end --------------------------------------------------------------------------

_RESEARCH_CATEGORY = {
    "version_comparison": "comparison", "historical_as_of": "historical", "repeal_replacement": "repeal_detection",
    "semantic_search": "simple_lookup", "out_of_scope": "insufficient_evidence",
}  # fmt: skip
_ANSWERED = {"answered", "partial"}
_SUM_KEYS = ("answer_correct", "citation_accuracy", "provision_accuracy", "version_accuracy", "temporal_accuracy",
             "evidence_sufficiency", "tool_selection", "tool_argument_ok")  # fmt: skip


def _answer_text(answer: Any) -> str:
    points = " ".join(point.statement for point in answer.key_points)
    quotes = " ".join(basis.evidence_text for basis in answer.legal_basis)
    return " ".join([answer.conclusion, points, answer.analysis, answer.effectivity, quotes])


def _seen_evidence(session: Session, run_id: str | None, retrieved: Sequence[str]) -> str:
    """Everything the system looked at, as one string: tool arguments and results (agent) or the retrieved ids."""
    if retrieved:
        return " ".join(retrieved)
    if not run_id:
        return ""
    steps = session.execute(sa.select(m.AgentStep.args, m.AgentStep.summary).where(m.AgentStep.run_id == run_id)).all()
    return json.dumps([[args, summary] for args, summary in steps], ensure_ascii=False, default=str)


def score_answer(example: Example, seen: Any, base: dict[str, Any], evidence_seen: str) -> dict[str, Any]:
    """The M7 additions to the M5 per-case metrics. ``seen`` is an ``eval.research.Observation``."""
    answer = seen.answer
    answered = seen.status in _ANSWERED
    cited = [basis.provision_id for basis in answer.legal_basis]
    applicable = [basis.provision_id for basis in answer.legal_basis if basis.role.value == "applicable"]
    requirements = example.citation_requirements
    precision, recall = mx.citation_scores(cited, example.expected_provisions, requirements.must_cite)
    if requirements.must_cite and not answered:
        recall = 0.0
    facts = mx.facts_found(_answer_text(answer), example.expected_answer_facts) if answered else []
    fact_recall: float | None = None
    if example.expected_answer_facts:
        fact_recall = sum(facts) / len(example.expected_answer_facts) if answered else 0.0
    forbidden = any(a.startswith(v) for a in applicable for v in requirements.must_not_cite_as_applicable)
    primary = [pid for pid, grade in example.expected_provisions.items() if grade >= 2]
    reached = [bool(re.search(re.escape(pid) + r"(?![0-9a-zđ])", evidence_seen)) for pid in primary]
    clarified: bool | None = None
    if example.expected_clarification:
        clarified = (
            seen.status == "needs_clarification" or not answered or bool(answer.assumptions or answer.uncertainties)
            or len({pid.split("#")[0] for pid in cited}) >= 2
        )  # fmt: skip
    failed = bool(base.get("failed_run"))
    if failed:
        passed = False
    elif example.expected_abstention:
        passed = not answered
    elif example.expected_clarification:
        passed = bool(clarified)
    else:
        passed = (
            seen.status in example.expect_status and recall in (None, 1.0) and not forbidden
            and fact_recall in (None, 1.0) and not seen.open_issues
        )  # fmt: skip
    return {
        "e2e_pass": passed,
        "fact_recall": None if failed else fact_recall,
        "citation_precision": None if failed else precision,
        "citation_recall": None if failed else recall,
        "forbidden_version_cited": None if failed or not requirements.must_not_cite_as_applicable else forbidden,
        "research_completeness": None if failed or not primary else sum(reached) / len(primary),
        "clarification_handled": None if failed else clarified,
        "abstained": None if failed else not answered,
    }


def agent_quality(
    session: Session,
    examples: Sequence[Example],
    *,
    settings: Settings,
    retriever: Any,
    systems: Sequence[str] = ("agent",),
    today: dt.date = REFERENCE_DATE,
    model: Any = None,
    on_case: Callable[[str, Example, dict[str, Any]], None] | None = None,
) -> dict[str, SuiteResult]:
    """Run every example through each system. Returns ``agent[:system]`` and ``end_to_end[:system]`` suites."""
    from vietlaw.eval import research

    out: dict[str, SuiteResult] = {}
    for system in systems:
        rows: list[dict[str, Any]] = []
        for example in examples:
            case = research.ResearchCase(
                id=example.id,
                category=_RESEARCH_CATEGORY.get(example.category, example.category),
                question=example.query,
                expect_status=list(example.expect_status),
                expect_cited=list(example.citation_requirements.must_cite),
                expect_not_cited_as_applicable=list(example.citation_requirements.must_not_cite_as_applicable),
                as_of=example.as_of,
            )
            seen = research.SYSTEMS[system](
                session, case, settings=settings, retriever=retriever, today=today, model=model
            )
            base = research.score(case, seen, example.as_of or today)
            evidence_seen = _seen_evidence(session, seen.extra.get("run_id"), seen.extra.get("retrieved") or [])
            row = {
                "id": example.id, "category": example.category, "status": seen.status,
                "metrics": {**base, **score_answer(example, seen, base, evidence_seen)},
                "cited": [basis.provision_id for basis in seen.answer.legal_basis],
                "conclusion": seen.answer.conclusion, "tools": seen.tools,
                "open_issues": [issue.code.value for issue in seen.open_issues], "caught_issues": seen.caught,
                "error": seen.error, "stop_reason": seen.extra.get("stop_reason"),
                "run_id": seen.extra.get("run_id"), "intent": seen.extra.get("intent"),
            }  # fmt: skip
            rows.append(row)
            if on_case is not None:
                on_case(system, example, row)
        suffix = "" if len(systems) == 1 and system == "agent" else f":{system}"
        out[f"agent{suffix}"], out[f"end_to_end{suffix}"] = summarize_answers(rows, examples, system)
    return out


def failure_kind(row: dict[str, Any], example: Example) -> str | None:
    """One label per failed case, most specific first: the taxonomy used in the error analysis."""
    scores = row["metrics"]
    if scores["e2e_pass"]:
        return None
    if scores.get("failed_run"):
        return f"run_{row['status']}"
    answered = row["status"] in _ANSWERED
    if example.expected_abstention:
        return "answered_unanswerable"
    if example.expected_clarification:
        return "ambiguity_not_flagged"
    if not answered:
        reason = row.get("stop_reason") or (row.get("caught_issues") or ["no_evidence"])[-1]
        return f"abstained_wrongly:{reason}"
    if scores.get("forbidden_version_cited"):
        return "wrong_version_cited"
    if scores.get("citation_recall") not in (None, 1.0):
        return "missing_required_citation"
    if scores.get("fact_recall") not in (None, 1.0):
        return "missing_fact"
    if row.get("open_issues"):
        return f"unverified:{row['open_issues'][0]}"
    return "status_not_accepted"


def summarize_answers(
    rows: Sequence[dict[str, Any]], examples: Sequence[Example], system: str
) -> tuple[SuiteResult, SuiteResult]:
    by_id = {example.id: example for example in examples}
    agent, e2e = SuiteResult(f"agent:{system}"), SuiteResult(f"end_to_end:{system}")
    scores = [row["metrics"] for row in rows]

    def column(key: str) -> list[Any]:
        return [score.get(key) for score in scores]

    agent.metrics["answer_correctness"] = mean_metric(column("fact_recall"))
    agent.metrics["answer_correctness"].note = "share of the expected facts stated, over answerable cases"
    agent.metrics["citation_precision"] = mean_metric(column("citation_precision"))
    agent.metrics["citation_recall"] = mean_metric(column("citation_recall"))
    agent.metrics["provision_accuracy"] = mean_metric(column("provision_accuracy"))
    agent.metrics["legal_version_accuracy"] = mean_metric(column("version_accuracy"))
    agent.metrics["temporal_accuracy"] = mean_metric(column("temporal_accuracy"))
    agent.metrics["evidence_sufficiency"] = mean_metric(column("evidence_sufficiency"))
    agent.metrics["unsupported_claims_per_case"] = mean_metric(column("unsupported_claims"), better="lower",
                                                               unit="count")  # fmt: skip
    verified = [value for value in column("citation_accuracy") if value is not None]
    agent.metrics["hallucinated_citation_rate"] = Metric(
        1 - sum(verified) / len(verified) if verified else None,
        len(verified),
        "lower",
        note="returned citations that fail verification (unknown id, text not retrieved, quote not in the text)",
    )
    pairs = [(bool(score["abstained"]), by_id[row["id"]].expected_abstention)
             for row, score in zip(rows, scores, strict=True) if score.get("abstained") is not None]  # fmt: skip
    abstention = mx.binary_scores(pairs)
    for key in ("precision", "recall", "f1"):
        value = abstention[key]
        agent.metrics[f"abstention_{key}"] = Metric(None if value is None else float(value), len(pairs))
    unanswerable = [not score["abstained"] for row, score in zip(rows, scores, strict=True)
                    if by_id[row["id"]].expected_abstention and score.get("abstained") is not None]  # fmt: skip
    agent.metrics["answered_unanswerable_rate"] = mean_metric(unanswerable, better="lower")
    agent.metrics["clarification_handled"] = mean_metric(column("clarification_handled"))
    agent.metrics["research_completeness"] = mean_metric(column("research_completeness"))
    agent.metrics["research_completeness"].note = "answering provisions that some tool call actually returned"
    agent.metrics["tool_selection_accuracy"] = mean_metric(column("tool_selection"))
    agent.metrics["tool_argument_correctness"] = mean_metric(column("tool_argument_ok"))
    agent.metrics["tool_calls_per_case"] = mean_metric(column("tool_calls"), better="lower", unit="count")
    agent.metrics["repeated_calls_per_case"] = mean_metric(column("repeated_calls"), better="lower", unit="count")
    agent.metrics["failed_runs"] = mean_metric(column("failed_run"), better="lower")
    latencies = [float(value) for value in column("latency_ms") if value is not None]
    agent.metrics["latency_p50_s"] = Metric(_scale(mx.percentile(latencies, 0.5)), len(latencies), "lower", "s")
    agent.metrics["latency_p95_s"] = Metric(_scale(mx.percentile(latencies, 0.95)), len(latencies), "lower", "s")
    agent.metrics["input_tokens_per_case"] = mean_metric(column("input_tokens"), better="lower", unit="tokens")
    agent.metrics["output_tokens_per_case"] = mean_metric(column("output_tokens"), better="lower", unit="tokens")
    agent.metrics["cost_usd_per_case"] = mean_metric(column("cost_usd"), better="lower", unit="usd")
    agent.details["rows"] = list(rows)

    passed = [bool(score["e2e_pass"]) for score in scores]
    e2e.metrics["pass_rate"] = share(sum(passed), len(passed))
    by_category: dict[str, list[bool]] = defaultdict(list)
    kinds: Counter[str] = Counter()
    for row in rows:
        example = by_id[row["id"]]
        by_category[example.category].append(bool(row["metrics"]["e2e_pass"]))
        kind = failure_kind(row, example)
        if kind:
            kinds[kind] += 1
            e2e.failures.append({"kind": kind, "id": row["id"], "category": example.category,
                                 "query": example.query, "detail": (row.get("error") or row["conclusion"])[:300]})  # fmt: skip  # noqa: E501
    e2e.details["by_category"] = {key: {"n": len(flags), "passed": sum(flags)} for key, flags in by_category.items()}
    e2e.details["failure_kinds"] = dict(kinds)
    e2e.notes.append(
        "A pass means: accepted status, every required provision cited, no forbidden version cited as applicable, "
        "every expected fact stated, nothing unverified; or an abstention / a flagged ambiguity where one is "
        "expected. It is still a proxy: no lawyer has read these answers."
    )
    return agent, e2e


def _scale(value: float | None) -> float | None:
    return None if value is None else value / 1000
