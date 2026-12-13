"""Release gates for a staged update (AC-5, M6).

| Gate                   | Checks                                                                             |
| ---------------------- | ---------------------------------------------------------------------------------- |
| parsing                | the parse kept the whole text (coverage) and found articles                       |
| ontology_validation    | no new blocking violation of the ontology rules (V-*) after staging                |
| grounding              | no blocking grounding / layered-validation issue                                   |
| citation_validation    | share of the new version's citation mentions that are structurally invalid         |
| citation_lookup        | "Điều n của văn bản số X" resolves to the new article                              |
| temporal               | the new version applies from its start date; replaced versions end correctly       |
| change_review          | always passes; lists what a reviewer must read (unknown or flagged changes)        |
| consistency            | Postgres membership and the Qdrant collection agree (``retrieval/incremental.py``) |
| smoke_retrieval        | lexical search finds the new document's first article                             |
| retrieval_regression   | hit@5 / MRR@10 on the regression queries do not drop beyond the tolerance          |
| agent_regression       | evidence the agent eval cases expect still resolves (the LLM agent is not re-run)  |

Every gate reports passed / failed / skipped with a detail line. A skipped gate (nothing to compare against,
no query file) never counts as passed silently: it is listed as skipped in the validation report.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import sqlalchemy as sa
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, ProvisionType
from vietlaw.eval.retrieval import EvalQuery, run_mode, summarize
from vietlaw.legal.citations import CitationStatus, resolve_citations
from vietlaw.legal.temporal import provision_applies, version_in_force
from vietlaw.ontology.validation import Severity as RuleSeverity
from vietlaw.ontology.validation import run_validation
from vietlaw.retrieval.incremental import check_consistency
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


# -- store-level gates -------------------------------------------------------------------------------------


def _parsing(report: dict[str, Any]) -> GateResult:
    if not report:
        return GateResult("parsing", "skipped", "no parse report")
    detail = f"coverage {report.get('coverage', 0):.1%}, structure {report.get('structure')}"
    data = {"article_gaps": report.get("article_gaps", [])}
    return GateResult("parsing", "passed" if report.get("ok") else "failed", detail, data)


def ontology_counts(session: Session) -> dict[str, dict[str, Any]]:
    """Violations per ontology rule, to compare before and after staging."""
    report = run_validation(session, limit=5)
    return {r.rule_id: {"count": r.count, "block": r.severity is RuleSeverity.BLOCK} for r in report.rules}


def _ontology(before: dict[str, dict[str, Any]] | None, after: dict[str, dict[str, Any]] | None) -> GateResult:
    if before is None or after is None:
        return GateResult("ontology_validation", "skipped", "no baseline was measured")
    new = {
        rule: after[rule]["count"] - before.get(rule, {"count": 0})["count"]
        for rule in after
        if after[rule]["count"] > before.get(rule, {"count": 0})["count"]
    }
    blocking = {rule: n for rule, n in new.items() if after[rule]["block"]}
    warnings = {rule: n for rule, n in new.items() if not after[rule]["block"]}
    data: dict[str, Any] = {"new_blocking": blocking, "new_warnings": warnings}
    if blocking:
        listed = ", ".join(f"{rule} +{n}" for rule, n in sorted(blocking.items()))
        return GateResult("ontology_validation", "failed", f"new blocking violations: {listed}", data)
    return GateResult(
        "ontology_validation", "passed", f"no new blocking violation; {sum(warnings.values())} new warnings", data
    )


def _grounding(issues: list[dict[str, Any]]) -> GateResult:
    blocking = [i for i in issues if i.get("severity") == "block"]
    warnings = [i for i in issues if i.get("severity") == "warn"]
    detail = f"{len(blocking)} blocking, {len(warnings)} warning issues"
    if blocking:
        return GateResult("grounding", "failed", f"{detail}: {blocking[0].get('message', '')}", {"blocking": blocking})
    return GateResult("grounding", "passed", detail, {"warnings": [w.get("code") for w in warnings][:20]})


def _citation_validation(session: Session, version_id: str, max_invalid_share: float) -> GateResult:
    rows = session.execute(
        sa.select(m.CitationMention.outcome, sa.func.count())
        .where(m.CitationMention.from_provision_id.like(f"{version_id}#%"))
        .group_by(m.CitationMention.outcome)
    ).all()
    counts: dict[str, int] = {(outcome.value if outcome else "pending"): int(n) for outcome, n in rows}
    total = sum(counts.values())
    if not total:
        return GateResult("citation_validation", "passed", "the new version cites nothing", counts)
    share = counts.get(CitationOutcome.INVALID.value, 0) / total
    detail = f"{total} citation mentions {counts}; invalid share {share:.0%} (limit {max_invalid_share:.0%})"
    return GateResult("citation_validation", "failed" if share > max_invalid_share else "passed", detail, counts)


def _first_article(session: Session, version_id: str) -> m.LegalProvision | None:
    return session.scalars(
        sa.select(m.LegalProvision)
        .where(
            m.LegalProvision.legal_version_id == version_id,
            m.LegalProvision.provision_type == ProvisionType.ARTICLE,
        )
        .order_by(m.LegalProvision.ordinal)
    ).first()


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


def _change_review(change_set: dict[str, Any], impact: dict[str, Any]) -> GateResult:
    """Never fails: names what a reviewer should read before approving."""
    flagged: list[str] = []
    for version in change_set.get("versions", []):
        if version.get("class") == "unknown":
            flagged.append(f"version {version.get('version_id') or version.get('work_id')}: unknown change")
    for diff in change_set.get("provision_changes", []):
        for item in diff.get("items", []):
            if item.get("class") == "unknown" or (item.get("text") or {}).get("needs_review"):
                flagged.append(f"provision {diff.get('new_version')}#{item['path']}: {item['class']}")
    for diff in impact.get("provision_diff", []):
        flagged += [f"alignment {p['old']} -> {p['new']} (score {p['score']})" for p in diff.get("needs_review", [])]
    for partial in impact.get("partial_changes_not_consolidated", []):
        flagged.append(f"{partial['relationship']} {partial['target']} ({partial['scope']}) not consolidated")
    detail = f"{len(flagged)} item(s) for the reviewer" if flagged else "nothing flagged for the reviewer"
    return GateResult("change_review", "passed", detail, {"flagged": flagged[:50]} if flagged else {})


# -- index-level gates -------------------------------------------------------------------------------------


def _consistency(session: Session, qdrant: QdrantClient, index: m.IndexVersion) -> GateResult:
    report = check_consistency(session, qdrant, index)
    detail = f"{report['members']} index members, {report['vectors']} vectors"
    if report["problems"]:
        return GateResult("consistency", "failed", detail + "; " + "; ".join(report["problems"][:5]), report)
    return GateResult("consistency", "passed", detail + "; payload hashes and versions agree")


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


# -- agent regression (deterministic) ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AgentCase:
    id: str
    cited: list[str]
    as_of: dt.date | None


def load_agent_cases(path: Path) -> list[AgentCase]:
    if not path.is_file():
        return []
    cases: list[AgentCase] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = cast(dict[str, Any], json.loads(line))
        cited = [str(c) for c in row.get("expect_cited", [])]
        if cited:
            as_of = dt.date.fromisoformat(str(row["as_of"])) if row.get("as_of") else None
            cases.append(AgentCase(str(row.get("id")), cited, as_of))
    return cases


def agent_evidence(session: Session, cases: list[AgentCase], today: dt.date) -> dict[str, bool]:
    """Per case: does every provision the case expects the agent to cite exist and apply on the case's date?"""
    results: dict[str, bool] = {}
    for case in cases:
        ok = True
        for provision_id in case.cited:
            provision = session.get(m.LegalProvision, provision_id)
            version = session.get(m.LegalVersion, provision.legal_version_id) if provision else None
            if provision is None or version is None or not provision_applies(provision, version, case.as_of or today):
                ok = False
                break
        results[case.id] = ok
    return results


def _agent_regression(
    baseline: dict[str, bool] | None, staged: dict[str, bool] | None, cases: list[AgentCase], closed: list[str]
) -> GateResult:
    if not cases or baseline is None or staged is None:
        return GateResult("agent_regression", "skipped", "no agent evaluation cases with expected citations")
    expected_change = sorted(
        c.id for c in cases if c.as_of is None and any(p.startswith(f"{v}#") for p in c.cited for v in closed)
    )
    compared = [c.id for c in cases if baseline.get(c.id) and c.id not in expected_change]
    regressions = [case_id for case_id in compared if not staged.get(case_id)]
    data: dict[str, Any] = {
        "compared": len(compared), "expected_to_change": expected_change, "regressions": regressions,
        "already_failing": sorted(c.id for c in cases if not baseline.get(c.id)),
    }  # fmt: skip
    if not compared:
        return GateResult("agent_regression", "skipped", "no case passed before the update; nothing to compare", data)
    detail = (
        f"{len(compared)} cases compared (cited provisions exist and apply); {len(expected_change)} expected to "
        "change; the LLM agent itself is not re-run"
    )
    if regressions:
        return GateResult("agent_regression", "failed", detail + "; regressed: " + ", ".join(regressions), data)
    return GateResult("agent_regression", "passed", detail, data)


# -- the gate run ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class GateInputs:
    index: m.IndexVersion
    version: m.LegalVersion
    document_number: str
    closed_versions: list[m.LegalVersion]
    today: dt.date
    baseline: dict[str, dict[str, float]] | None = None
    regression_queries: list[EvalQuery] = field(default_factory=list[EvalQuery])
    excluded_queries: list[str] = field(default_factory=list[str])
    tolerance: float = 0.02
    parse_report: dict[str, Any] = field(default_factory=dict[str, Any])
    grounding_issues: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    ontology_before: dict[str, dict[str, Any]] | None = None
    change_set: dict[str, Any] = field(default_factory=dict[str, Any])
    impact: dict[str, Any] = field(default_factory=dict[str, Any])
    agent_cases: list[AgentCase] = field(default_factory=list[AgentCase])
    agent_baseline: dict[str, bool] | None = None
    max_invalid_citation_share: float = 0.2


def run_gates(session: Session, qdrant: QdrantClient, retriever: Retriever, inputs: GateInputs) -> ValidationReport:
    version, index = inputs.version, inputs.index
    ontology_after = ontology_counts(session) if inputs.ontology_before is not None else None
    gates = [
        _parsing(inputs.parse_report),
        _ontology(inputs.ontology_before, ontology_after),
        _grounding(inputs.grounding_issues),
        _citation_validation(session, version.id, inputs.max_invalid_citation_share),
    ]
    article = _first_article(session, version.id)
    if article is None:
        gates.append(GateResult("citation_lookup", "failed", "the new version has no article to cite"))
    else:
        gates.append(_citation(session, article, inputs.document_number, version.valid_from))
    gates.append(_temporal(session, version, inputs.closed_versions, inputs.today))
    gates.append(_change_review(inputs.change_set, inputs.impact))
    gates.append(_consistency(session, qdrant, index))
    if article is None:
        gates.append(GateResult("smoke_retrieval", "failed", "the new version has no article to search for"))
    else:
        gates.append(_smoke(retriever, index, article, version.valid_from))
    staged = (
        regression_metrics(retriever, inputs.regression_queries, index.id)
        if inputs.baseline and inputs.regression_queries
        else None
    )
    gates.append(_regression(inputs.baseline, staged, inputs.excluded_queries, inputs.tolerance))
    agent_after = (
        agent_evidence(session, inputs.agent_cases, inputs.today) if inputs.agent_baseline is not None else None
    )
    closed_ids = [v.id for v in inputs.closed_versions]
    gates.append(_agent_regression(inputs.agent_baseline, agent_after, inputs.agent_cases, closed_ids))
    return ValidationReport(gates)
