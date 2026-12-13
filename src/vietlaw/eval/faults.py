"""Fault injection for the answer verifier (M7 ablation arms A6 and A7), with no model call.

The question "what does the verifier contribute?" cannot be answered by counting how often it fires on live runs:
that depends on how often the model happens to err. Instead, build answers that are correct by construction (a
verbatim quote of a stored provision, cited on a date inside its window), break each one in a known way, and see
whether the verifier notices. That gives a detection rate per kind of fault and a false-alarm rate on the clean
answers, both exactly repeatable.

A6 (temporal verification) is the ``version_not_in_force_on_date`` check. A7 (evidence / citation verification)
is every other check. "Off" for an arm means its issue codes are ignored, as if the check did not exist.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.agent.ledger import EvidenceLedger, EvidenceRecord
from vietlaw.agent.schemas import AnswerStatus, BasisRole, KeyPoint, LegalAnswer, LegalBasis
from vietlaw.agent.verifier import IssueCode, verify_answer
from vietlaw.db import models as m
from vietlaw.eval.benchmark import Example
from vietlaw.eval.suites import Metric, SuiteResult, share
from vietlaw.legal.temporal import provision_window

MIN_QUOTE = 20
TEMPORAL_CODES = {IssueCode.NOT_IN_FORCE}
DERIVED_CODES = {IssueCode.POINT_WITHOUT_BASIS, IssueCode.NO_APPLICABLE_BASIS}
# fault name -> the issue code that must be raised for the fault to count as detected
FAULTS: dict[str, IssueCode] = {
    "cited_before_in_force": IssueCode.NOT_IN_FORCE,
    "cited_after_expiry": IssueCode.NOT_IN_FORCE,
    "fabricated_quote": IssueCode.QUOTE_NOT_FOUND,
    "unknown_provision": IssueCode.UNKNOWN_PROVISION,
    "not_retrieved": IssueCode.NOT_RETRIEVED,
    "wrong_article_named": IssueCode.WRONG_ARTICLE,
    "claim_without_basis": IssueCode.POINT_WITHOUT_BASIS,
    "bad_basis_index": IssueCode.BAD_BASIS_INDEX,
}


def _alter(quote: str) -> str:
    """A quote the law does not contain: a changed figure, or an inserted negation when there is no figure."""
    changed, count = re.subn(r"\d+", lambda match: str(int(match.group()) + 7), quote, count=1)
    if count:
        return changed
    words = quote.split()
    return " ".join([*words[: len(words) // 2], "không bao giờ", *words[len(words) // 2 :]])


def _answer(provision_id: str, article: str, quote: str, day: dt.date) -> LegalAnswer:
    return LegalAnswer(
        status=AnswerStatus.ANSWERED,
        conclusion=quote,
        applicable_date=day,
        key_points=[KeyPoint(statement=quote, basis=[0])],
        legal_basis=[
            LegalBasis(provision_id=provision_id, citation=f"Điều {article}", evidence_text=quote,
                       role=BasisRole.APPLICABLE)
        ],
    )  # fmt: skip


def verifier_faults(session: Session, examples: Sequence[Example]) -> SuiteResult:
    result = SuiteResult("verifier")
    clean_total = clean_ok = 0
    tally: dict[str, list[int]] = {name: [0, 0] for name in FAULTS}  # detected, injected
    escaped = {"temporal_off": [0, 0], "temporal_on": [0, 0], "citation_off": [0, 0], "citation_on": [0, 0]}
    seen: set[tuple[str, str]] = set()
    for example in examples:
        for item in example.expected_evidence:
            key = (item.provision_id, item.quote)
            provision = session.get(m.LegalProvision, item.provision_id)
            if key in seen or provision is None or len(item.quote) < MIN_QUOTE:
                continue
            seen.add(key)
            version = session.get_one(m.LegalVersion, provision.legal_version_id)
            start, end = provision_window(provision, version)
            match = re.match(r"dieu-(\d+[a-zđ]?)", provision.path)
            if match is None:
                continue
            article = match.group(1)
            ledger = EvidenceLedger()
            ledger.add(EvidenceRecord(provision.id, version.id, provision.exact_text, f"Điều {article}",
                                      version.valid_from, version.valid_to, "fault_injection"))  # fmt: skip
            clean = _answer(provision.id, article, item.quote, start)
            issues = verify_answer(clean, ledger, session)
            if any(issue.code is IssueCode.QUOTE_TOO_SHORT for issue in issues):
                continue  # the gold quote is shorter than the verifier accepts: not a usable base, not a false alarm
            clean_total += 1
            if issues:
                result.failures.append({"kind": "verifier_false_alarm", "id": f"{example.id}:{provision.id}",
                                        "detail": "; ".join(issue.code.value for issue in issues)})  # fmt: skip
                continue  # a clean answer the verifier rejects cannot be the base of a fault
            clean_ok += 1
            variants: dict[str, tuple[LegalAnswer, EvidenceLedger]] = {
                "cited_before_in_force": (_answer(provision.id, article, item.quote, start - dt.timedelta(days=1)),
                                          ledger),
                "fabricated_quote": (_answer(provision.id, article, _alter(item.quote), start), ledger),
                "unknown_provision": (_answer(f"{version.id}#dieu-9999", "9999", item.quote, start), ledger),
                "not_retrieved": (clean, EvidenceLedger()),
                "wrong_article_named": (_answer(provision.id, "9999", item.quote, start), ledger),
                "claim_without_basis": (
                    clean.model_copy(update={"key_points": [KeyPoint(statement=item.quote, basis=[])]}), ledger),
                "bad_basis_index": (
                    clean.model_copy(update={"key_points": [KeyPoint(statement=item.quote, basis=[5])]}), ledger),
            }  # fmt: skip
            if end is not None:
                variants["cited_after_expiry"] = (_answer(provision.id, article, item.quote, end), ledger)
            for name, (answer, evidence) in variants.items():
                codes = {issue.code for issue in verify_answer(answer, evidence, session)}
                detected = FAULTS[name] in codes
                tally[name][0] += detected
                tally[name][1] += 1
                arm = "temporal" if FAULTS[name] in TEMPORAL_CODES else "citation"
                # "Off" ignores the arm's own codes and the codes that only follow from them (a basis that fails
                # a check leaves its claim without a basis).
                own = TEMPORAL_CODES | DERIVED_CODES if arm == "temporal" else set(IssueCode) - TEMPORAL_CODES
                escaped[f"{arm}_on"][0] += not codes
                escaped[f"{arm}_on"][1] += 1
                escaped[f"{arm}_off"][0] += not (codes - own)
                escaped[f"{arm}_off"][1] += 1
                if not detected:
                    result.failures.append({"kind": f"verifier_missed_{name}", "id": f"{example.id}:{provision.id}",
                                            "detail": f"raised {sorted(code.value for code in codes)}"})  # fmt: skip
    result.metrics["clean_answers_accepted"] = share(clean_ok, clean_total, note="1 - false-alarm rate")
    for name, (detected, injected) in tally.items():
        result.metrics[f"detected_{name}"] = share(detected, injected)
    for key, (count, total) in escaped.items():
        result.metrics[f"faulty_answers_returned_{key}"] = share(count, total, better="lower" if key.endswith("on")
                                                                 else "info")  # fmt: skip
    result.details["injected"] = {name: total for name, (_, total) in tally.items()}
    result.notes.append(
        "Faults are synthetic and single: one known defect per answer. Real model errors are messier (a paraphrase "
        "that changes meaning passes a verbatim-quote check on a different sentence), so 100% here is a floor on "
        "what the verifier must do, not proof that returned answers are right."
    )
    return result


def metric_value(result: SuiteResult, key: str) -> Any:
    metric: Metric | None = result.metrics.get(key)
    return None if metric is None else metric.value
