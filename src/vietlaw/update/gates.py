"""Release gates for a staged index (AC-5): consistency, smoke retrieval, citation lookup, temporal checks,
and a retrieval regression comparison against the released index.

Every gate reports passed / failed / skipped with a detail line. A skipped gate (nothing to compare against,
no query file) never counts as passed silently: it is listed as skipped in the validation report.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Literal

import sqlalchemy as sa
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType
from vietlaw.eval.retrieval import EvalQuery, run_mode, summarize
from vietlaw.legal.citations import CitationStatus, resolve_citations
from vietlaw.legal.temporal import version_in_force
from vietlaw.retrieval.chunking import CHUNKING_VERSION
from vietlaw.retrieval.search import Retriever, SearchMode, SearchRequest

GateStatus = Literal["passed", "failed", "skipped"]
REGRESSION_METRICS = ("hit@5", "mrr@10")


@dataclass(frozen=True, slots=True)
class GateResult:
    name: str
    status: GateStatus
    detail: str
    data: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(slots=True)
class ValidationReport:
    gates: list[GateResult]

    @property
    def passed(self) -> bool:
        return not any(gate.status == "failed" for gate in self.gates)

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "gates": [
                {"name": g.name, "status": g.status, "detail": g.detail, **({"data": g.data} if g.data else {})}
                for g in self.gates
            ],
        }


def regression_metrics(
    retriever: Retriever, queries: list[EvalQuery], index_version_id: str
) -> dict[str, dict[str, float]]:
    """Per-query metrics of hybrid search with citation pinning on one index."""
    result = run_mode(
        retriever, queries, name="hybrid+citations", mode=SearchMode.HYBRID, use_citations=True,
        index_version_id=index_version_id,
    )  # fmt: skip
    return summarize(result, queries)["per_query"]


def _consistency(session: Session, qdrant: QdrantClient, index: m.IndexVersion) -> GateResult:
    chunks = session.scalar(
        sa.select(sa.func.count()).select_from(m.LegalChunk).where(m.LegalChunk.chunking_version == CHUNKING_VERSION)
    )
    members = session.scalar(
        sa.select(sa.func.count())
        .select_from(m.IndexVersionChunk)
        .where(m.IndexVersionChunk.index_version_id == index.id)
    )
    points = qdrant.count(index.collection_name, exact=True).count
    orphans = session.scalar(
        sa.select(sa.func.count())
        .select_from(m.LegalVersion)
        .where(
            ~sa.exists().where(m.LegalChunk.legal_version_id == m.LegalVersion.id),
            sa.exists().where(
                m.LegalProvision.legal_version_id == m.LegalVersion.id,
                m.LegalProvision.provision_type == ProvisionType.ARTICLE,
            ),
        )
    )
    detail = f"{chunks} chunks, {members} index members, {points} vectors, {orphans} versions without chunks"
    ok = chunks == members == points and orphans == 0
    return GateResult("consistency", "passed" if ok else "failed", detail)


def _first_article(session: Session, version_id: str) -> m.LegalProvision | None:
    return session.scalars(
        sa.select(m.LegalProvision)
        .where(
            m.LegalProvision.legal_version_id == version_id,
            m.LegalProvision.provision_type == ProvisionType.ARTICLE,
        )
        .order_by(m.LegalProvision.ordinal)
    ).first()


def _smoke(retriever: Retriever, index: m.IndexVersion, article: m.LegalProvision, day: dt.date) -> GateResult:
    query = " ".join(article.exact_text.split()[:25])
    response = retriever.search(
        SearchRequest(
            query, as_of=day, top_k=5, mode=SearchMode.LEXICAL, use_citations=False, index_version_id=index.id
        )
    )
    found = any(hit.version_id == article.legal_version_id for hit in response.hits)
    detail = f"searching the new document's first article on {day} returned {len(response.hits)} hits"
    return GateResult("smoke_retrieval", "passed" if found else "failed", detail + ("" if found else ", none from it"))


def _citation(session: Session, article: m.LegalProvision, number: str, day: dt.date) -> GateResult:
    text = f"Điều {article.provision_number} của văn bản số {number}"
    resolved = resolve_citations(session, text, as_of=day)
    ok = bool(resolved) and resolved[0].status is CitationStatus.RESOLVED
    ok = ok and resolved[0].candidates[0].provision_id == article.id
    status = resolved[0].status.value if resolved else "no citation found"
    return GateResult("citation_lookup", "passed" if ok else "failed", f"{text!r} on {day}: {status}")


def _temporal(session: Session, version: m.LegalVersion, closed: list[m.LegalVersion], today: dt.date) -> GateResult:
    problems: list[str] = []
    start = version.valid_from
    day_before = start - dt.timedelta(days=1)
    current = version_in_force(session, version.legal_work_id, start)
    if current is None or current.id != version.id:
        problems.append(f"{version.id} does not apply on its own effective date {start}")
    earlier = version_in_force(session, version.legal_work_id, day_before)
    if earlier is not None and earlier.id == version.id:
        problems.append(f"{version.id} applies on {day_before}, before its effective date")
    if start > today:
        now = version_in_force(session, version.legal_work_id, today)
        if now is not None and now.id == version.id:
            problems.append(f"{version.id} is not yet effective but resolves as current law today")
    for old in closed:
        if old.valid_to is None:
            problems.append(f"{old.id} was reported closed but has no end date")
            continue
        last_day = old.valid_to - dt.timedelta(days=1)
        before = version_in_force(session, old.legal_work_id, last_day)
        after = version_in_force(session, old.legal_work_id, old.valid_to)
        if before is None or before.id != old.id:
            problems.append(f"{old.id} does not apply on its last day {last_day}")
        if after is not None and after.id == old.id:
            problems.append(f"{old.id} still applies on {old.valid_to}, the day it was replaced")
    detail = (
        "; ".join(problems) or f"{version.id} applies from {start}; {len(closed)} replaced version(s) end correctly"
    )
    return GateResult("temporal", "failed" if problems else "passed", detail)


def _regression(
    baseline: dict[str, dict[str, float]] | None,
    staged: dict[str, dict[str, float]] | None,
    excluded: list[str],
    tolerance: float,
) -> GateResult:
    if baseline is None or staged is None:
        return GateResult("retrieval_regression", "skipped", "no released index or no regression queries to compare")
    compared = [query_id for query_id in baseline if query_id in staged and query_id not in excluded]
    if not compared:
        return GateResult("retrieval_regression", "skipped", "every regression query is affected by this update")
    data: dict[str, Any] = {"queries": len(compared), "excluded": excluded}
    failed: list[str] = []
    for metric in REGRESSION_METRICS:
        before = sum(baseline[q][metric] for q in compared) / len(compared)
        after = sum(staged[q][metric] for q in compared) / len(compared)
        data[metric] = {"released": round(before, 4), "staged": round(after, 4)}
        if after < before - tolerance:
            failed.append(f"{metric} {before:.3f} → {after:.3f}")
    detail = f"{len(compared)} queries compared, {len(excluded)} excluded as affected by the update"
    if failed:
        return GateResult("retrieval_regression", "failed", detail + "; dropped: " + ", ".join(failed), data)
    return GateResult("retrieval_regression", "passed", detail, data)


def run_gates(
    session: Session,
    qdrant: QdrantClient,
    retriever: Retriever,
    *,
    index: m.IndexVersion,
    version: m.LegalVersion,
    document_number: str,
    closed_versions: list[m.LegalVersion],
    baseline: dict[str, dict[str, float]] | None,
    regression_queries: list[EvalQuery],
    excluded_queries: list[str],
    tolerance: float,
    today: dt.date,
) -> ValidationReport:
    gates = [_consistency(session, qdrant, index)]
    article = _first_article(session, version.id)
    if article is None:
        gates.append(GateResult("smoke_retrieval", "failed", "the new version has no article to search for"))
        gates.append(GateResult("citation_lookup", "failed", "the new version has no article to cite"))
    else:
        gates.append(_smoke(retriever, index, article, version.valid_from))
        gates.append(_citation(session, article, document_number, version.valid_from))
    gates.append(_temporal(session, version, closed_versions, today))
    staged = regression_metrics(retriever, regression_queries, index.id) if baseline and regression_queries else None
    gates.append(_regression(baseline, staged, excluded_queries, tolerance))
    return ValidationReport(gates)
