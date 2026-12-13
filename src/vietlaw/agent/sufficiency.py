"""When is the evidence enough? (workflow steps 8, 10, 13, 14)

The model's confidence is not a criterion. An answer is accepted only when code can show, from the store and
from what this run retrieved, that six things hold:

1. relevant evidence: at least one key point rests on a provision that passed every check;
2. valid source: every cited provision exists in the verified store and was retrieved in this run;
3. correct version: every provision cited as applicable belongs to a version in force on the answer's date;
4. temporal correctness: the answer is about the date the research was planned for;
5. citation validation: quotes are verbatim, the citation names the right document, article and clause, and
   numbers stated as law appear in the cited text;
6. no unresolved contradiction: where the store itself disagrees (a provision's dates say "in force", its law's
   status says otherwise), the answer must report the conflict instead of silently picking a side.

``sufficiency_issues`` adds the checks the citation verifier does not do. ``criteria`` turns all issues into the
six verdicts above. ``salvage`` is the last step when repair rounds are spent: it removes what failed and keeps
what is verified, so a run ends with a smaller true answer or an abstention, never with an unverified claim.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vietlaw.agent.plan import Intent, ResearchPlan
from vietlaw.agent.schemas import AnswerStatus, BasisRole, Confidence, KeyPoint, LegalAnswer, LegalBasis
from vietlaw.agent.verifier import IssueCode, VerificationIssue, digit_figures, figures
from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents
from vietlaw.legal.temporal import provision_applies, provision_window
from vietlaw.legal.versions import ResolutionStatus, resolve_version
from vietlaw.retrieval.search import paths_overlap

_DOCUMENT_NUMBER = re.compile(r"\b\d{1,4}/\d{4}/[a-zđ][a-zđ0-9]*(?:-[a-zđ0-9]+)*", re.IGNORECASE)
_CLAUSE = re.compile(r"\bkhoan\s+(\d+[a-z]?)\b")
_POINT = re.compile(r"\bdiem\s+([a-z])\b")
_PATH_CLAUSE = re.compile(r"khoan-(\d+[a-z]?)")
_PATH_POINT = re.compile(r"diem-([a-z])")

# Which of the six criteria each issue code breaks.
_CRITERION: dict[IssueCode, str] = {
    IssueCode.UNKNOWN_PROVISION: "valid_source",
    IssueCode.NOT_RETRIEVED: "valid_source",
    IssueCode.QUOTE_NOT_FOUND: "citation_validation",
    IssueCode.QUOTE_TOO_SHORT: "citation_validation",
    IssueCode.QUOTE_FROM_INSTRUCTIONS: "citation_validation",
    IssueCode.WRONG_ARTICLE: "citation_validation",
    IssueCode.WRONG_CLAUSE: "citation_validation",
    IssueCode.WRONG_DOCUMENT: "citation_validation",
    IssueCode.UNSUPPORTED_FIGURE: "citation_validation",
    IssueCode.NOT_IN_FORCE: "correct_version",
    IssueCode.WRONG_DATE: "temporal_correctness",
    IssueCode.POINT_WITHOUT_BASIS: "relevant_evidence",
    IssueCode.BAD_BASIS_INDEX: "relevant_evidence",
    IssueCode.NO_APPLICABLE_BASIS: "relevant_evidence",
    IssueCode.MISSING_COMPARISON_SIDE: "relevant_evidence",
    IssueCode.CITED_TARGET_MISSING: "relevant_evidence",
    IssueCode.UNDECLARED_CONFLICT: "no_unresolved_contradiction",
}
CRITERIA = (
    "relevant_evidence", "valid_source", "correct_version", "temporal_correctness", "citation_validation",
    "no_unresolved_contradiction",
)  # fmt: skip


def _date_figures(*days: dt.date | None) -> set[str]:
    found: set[str] = set()
    for day in days:
        if day is not None:
            found |= {str(day.year), str(day.month), str(day.day)}
    return found


def sufficiency_issues(
    session: Session, answer: LegalAnswer, plan: ResearchPlan, question: str
) -> list[VerificationIssue]:
    """Checks beyond the citation verifier. Read-only; nothing here asks a model anything."""
    if answer.status is AnswerStatus.ABSTAINED and not answer.legal_basis:
        return []
    issues: list[VerificationIssue] = []
    day = plan.temporal.date
    if answer.applicable_date != day:
        issues.append(
            VerificationIssue(
                IssueCode.WRONG_DATE,
                f"applicable_date is {answer.applicable_date} but this research is about {day} "
                f"({plan.temporal.note or plan.temporal.basis.value}). Answer for {day}.",
            )
        )

    provisions: list[m.LegalProvision | None] = [
        session.get(m.LegalProvision, b.provision_id) for b in answer.legal_basis
    ]
    versions: list[m.LegalVersion | None] = [
        session.get(m.LegalVersion, p.legal_version_id) if p is not None else None for p in provisions
    ]
    for index, (basis, provision, version) in enumerate(zip(answer.legal_basis, provisions, versions, strict=True)):
        if provision is None or version is None:
            continue  # the verifier reports the unknown provision
        issues += _structure_issues(session, index, basis, provision, version)
        if basis.role is BasisRole.APPLICABLE and provision_applies(provision, version, answer.applicable_date):
            work = session.get(m.LegalWork, version.legal_work_id)
            if work is not None and not answer.conflicts:
                resolution = resolve_version(session, work, answer.applicable_date)
                if resolution.status in {ResolutionStatus.NO_LONGER_IN_FORCE, ResolutionStatus.NOT_YET_EFFECTIVE}:
                    issues.append(
                        VerificationIssue(
                            IssueCode.UNDECLARED_CONFLICT,
                            f"{basis.provision_id} applies on {answer.applicable_date} by its own dates, but its law "
                            f"resolves as '{resolution.status.value}': {resolution.explanation[:200]} "
                            "Report this in `conflicts` and mark the affected key points disputed.",
                            index,
                        )
                    )

    # Numbers stated as law must be in the cited text. Interpretations may compute; they are graded INFERRED.
    # Always allowed: numbers from the question, the dates involved, and how the cited laws are named and
    # dated (a point may say "Bộ luật Lao động 2012" or "từ 01/01/2021" without that being a legal figure).
    base_allowed = digit_figures(question) | _date_figures(answer.applicable_date, day)
    for basis, version in zip(answer.legal_basis, versions, strict=True):
        base_allowed |= figures(basis.citation)
        if version is None:
            continue
        base_allowed |= _date_figures(version.valid_from, version.valid_to)
        work = session.get(m.LegalWork, version.legal_work_id)
        if work is not None:
            base_allowed |= figures(" ".join([work.canonical_title, *map(str, work.aliases or [])]))
        for document in session.scalars(
            sa.select(m.LegalDocument).where(m.LegalDocument.legal_work_id == version.legal_work_id)
        ):
            base_allowed |= _date_figures(document.promulgation_date, document.effective_date)
    stated: set[str] = set()
    for point_index, point in enumerate(answer.key_points):
        stated |= digit_figures(point.statement)
        if point.is_interpretation:
            continue
        allowed = set(base_allowed)
        for i in point.basis:
            if 0 <= i < len(provisions) and (provision := provisions[i]) is not None:
                version = versions[i]
                allowed |= figures(provision.exact_text) | figures(answer.legal_basis[i].citation)
                allowed |= figures(provision.path.replace("-", " "))
                if version is not None:
                    allowed |= _date_figures(
                        version.valid_from, version.valid_to, *provision_window(provision, version)
                    )
        missing = sorted(digit_figures(point.statement) - allowed, key=lambda n: (len(n), n))
        if missing:
            issues.append(
                VerificationIssue(
                    IssueCode.UNSUPPORTED_FIGURE,
                    f"key point states {', '.join(missing)} but the provisions it cites do not contain "
                    f"{'that number' if len(missing) == 1 else 'those numbers'}: {point.statement[:80]!r}. Cite the "
                    "provision that states it, correct it, or mark the point is_interpretation if you derived it.",
                    point_index=point_index,
                )
            )
    cited_text: set[str] = set()
    for provision, basis in zip(provisions, answer.legal_basis, strict=True):
        if provision is not None:
            cited_text |= figures(provision.exact_text) | figures(basis.citation)
    loose = sorted(digit_figures(answer.conclusion) - stated - cited_text - base_allowed, key=lambda n: (len(n), n))
    if loose and answer.status is not AnswerStatus.ABSTAINED:
        issues.append(
            VerificationIssue(
                IssueCode.UNSUPPORTED_FIGURE,
                f"the conclusion states {', '.join(loose)}, which is in no key point and no cited provision. "
                "The conclusion may only repeat what the key points establish.",
            )
        )

    if answer.status is AnswerStatus.ANSWERED:
        issues += _intent_issues(answer, plan, provisions, versions)
    return issues


def _structure_issues(
    session: Session, index: int, basis: LegalBasis, provision: m.LegalProvision, version: m.LegalVersion
) -> list[VerificationIssue]:
    issues: list[VerificationIssue] = []
    plain = strip_accents(basis.citation.lower())
    numbers = {n.upper() for n in _DOCUMENT_NUMBER.findall(basis.citation)}
    if numbers:
        work = session.get(m.LegalWork, version.legal_work_id)
        own = {str(alias).upper() for alias in (work.aliases if work else [])}
        own |= {
            str(number).upper()
            for number in session.scalars(
                sa.select(m.LegalDocument.document_number).where(m.LegalDocument.legal_work_id == version.legal_work_id)
            )
            if number
        }
        if own and not numbers & own:
            issues.append(
                VerificationIssue(
                    IssueCode.WRONG_DOCUMENT,
                    f"citation {basis.citation!r} names {', '.join(sorted(numbers))}, but {basis.provision_id} "
                    f"belongs to {', '.join(sorted(own))}",
                    index,
                )
            )
    path_clause = _PATH_CLAUSE.search(provision.path)
    cited_clause = _CLAUSE.search(plain)
    if path_clause and cited_clause and path_clause.group(1) != cited_clause.group(1):
        issues.append(
            VerificationIssue(
                IssueCode.WRONG_CLAUSE,
                f"citation {basis.citation!r} names khoản {cited_clause.group(1)}, but {basis.provision_id} is "
                f"khoản {path_clause.group(1)}",
                index,
            )
        )
    path_point = _PATH_POINT.search(provision.path)
    cited_point = _POINT.search(plain)
    if path_point and cited_point and strip_accents(path_point.group(1)) != cited_point.group(1):
        issues.append(
            VerificationIssue(
                IssueCode.WRONG_CLAUSE,
                f"citation {basis.citation!r} names điểm {cited_point.group(1)}, but {basis.provision_id} is "
                f"điểm {path_point.group(1)}",
                index,
            )
        )
    return issues


def _intent_issues(
    answer: LegalAnswer,
    plan: ResearchPlan,
    provisions: Sequence[m.LegalProvision | None],
    versions: Sequence[m.LegalVersion | None],
) -> list[VerificationIssue]:
    issues: list[VerificationIssue] = []
    if plan.intent is Intent.COMPARISON:
        cited_versions = {v.id for v in versions if v is not None}
        if len(cited_versions) < 2:
            issues.append(
                VerificationIssue(
                    IssueCode.MISSING_COMPARISON_SIDE,
                    "a comparison must cite both sides (two different versions). Retrieve the counterpart with "
                    "compare_provisions and cite it as 'historical', or answer 'partial' and say which side is "
                    "missing in missing_evidence.",
                )
            )
    if plan.intent is Intent.CITATION_LOOKUP:
        wanted = [e.provision_id for e in plan.entities if e.kind == "provision" and e.provision_id]
        cited = [p.id for p in provisions if p is not None]
        for target in wanted:
            version_id, _, path = target.partition("#")
            if not any(c.partition("#")[0] == version_id and paths_overlap(c.partition("#")[2], path) for c in cited):
                issues.append(
                    VerificationIssue(
                        IssueCode.CITED_TARGET_MISSING,
                        f"the question asks about {target}, but the answer does not cite it. Cite it, or answer "
                        "'partial' and explain in missing_evidence why another provision is cited instead.",
                    )
                )
    return issues


def criteria(issues: Sequence[VerificationIssue], answer: LegalAnswer) -> dict[str, bool]:
    """The six sufficiency verdicts for an answer, given every issue found on it."""
    broken = {_CRITERION.get(issue.code, "citation_validation") for issue in issues}
    verdict = {name: name not in broken for name in CRITERIA}
    if answer.status is AnswerStatus.ABSTAINED or not answer.legal_basis:
        return dict.fromkeys(CRITERIA, False)  # nothing was established, so nothing was verified
    return verdict


class Salvage(BaseModel):
    answer: LegalAnswer
    removed_points: list[str] = Field(default_factory=list[str])
    removed_basis: list[str] = Field(default_factory=list[str])
    reasons: list[str] = Field(default_factory=list[str])


def salvage(answer: LegalAnswer, issues: Sequence[VerificationIssue], day: dt.date) -> Salvage:
    """Keep what is verified, drop what is not. Used when the model could not repair its answer.

    A basis item with any issue is removed, and so is a key point with an issue of its own or with no remaining
    basis. If a key point resting on applicable law survives, the result is a 'partial' answer whose conclusion
    is rebuilt from the surviving points (the model's own conclusion and analysis may lean on what was removed,
    so they are not kept). Otherwise the result is an abstention that lists what was missing.
    """
    reasons = list(dict.fromkeys(issue.message for issue in issues))
    bad_basis = {issue.basis_index for issue in issues if issue.basis_index is not None}
    bad_points = {issue.point_index for issue in issues if issue.point_index is not None}
    unfixable = any(issue.code is IssueCode.WRONG_DATE for issue in issues)
    keep_basis = [i for i in range(len(answer.legal_basis)) if i not in bad_basis]
    renumber = {old: new for new, old in enumerate(keep_basis)}
    points: list[KeyPoint] = []
    removed_points: list[str] = []
    for index, point in enumerate(answer.key_points):
        basis = [renumber[i] for i in point.basis if i in renumber]
        if index in bad_points or not basis or unfixable:
            removed_points.append(point.statement)
            continue
        points.append(point.model_copy(update={"basis": basis}))
    used = sorted({i for point in points for i in point.basis})
    final = {old: new for new, old in enumerate(used)}
    kept = [answer.legal_basis[keep_basis[i]] for i in used]
    points = [point.model_copy(update={"basis": [final[i] for i in point.basis]}) for point in points]
    removed_basis = [b.provision_id for i, b in enumerate(answer.legal_basis) if i in bad_basis]
    applicable = {i for i, basis in enumerate(kept) if basis.role is BasisRole.APPLICABLE}
    missing = list(dict.fromkeys([*answer.missing_evidence, *reasons]))[:10]
    if points and any(set(point.basis) & applicable for point in points):
        result = answer.model_copy(
            update={
                "status": AnswerStatus.PARTIAL,
                "conclusion": "Chỉ xác minh được một phần: " + " ".join(p.statement for p in points),
                "applicable_date": day,
                "key_points": points,
                "legal_basis": kept,
                "analysis": "",
                "comparison": None,
                "missing_evidence": missing,
                "confidence": Confidence.LOW,
                "needs_professional_review": True,
            }
        )
        return Salvage(answer=result, removed_points=removed_points, removed_basis=removed_basis, reasons=reasons)
    result = LegalAnswer(
        status=AnswerStatus.ABSTAINED,
        conclusion="Chưa thể trả lời có căn cứ: câu trả lời dự thảo không vượt qua kiểm tra căn cứ pháp lý.",
        applicable_date=day,
        uncertainties=list(answer.uncertainties),
        missing_evidence=missing,
        confidence=Confidence.LOW,
        needs_professional_review=True,
    )
    removed = [point.statement for point in answer.key_points]
    return Salvage(answer=result, removed_points=removed, removed_basis=removed_basis, reasons=reasons)
