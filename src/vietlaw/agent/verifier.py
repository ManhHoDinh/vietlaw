"""Deterministic answer verification (§10.3). No model is involved: every check is a lookup or a string match.

Checks, per legal basis item: the provision exists; the agent retrieved it (or an ancestor/descendant of it) in
this run; the quoted evidence occurs verbatim (whitespace-insensitive) in the provision's stored text; the citation
names the right article; an 'applicable' provision's version is in force on the answer's date. Per key point: it
references at least one valid legal basis item. An answered status needs at least one applicable basis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from vietlaw.agent.ledger import EvidenceLedger
from vietlaw.agent.schemas import AnswerStatus, BasisRole, LegalAnswer
from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents

# Long enough that boilerplate ("theo quy định tại") cannot pass as evidence; about one clause fragment.
_MIN_QUOTE_CHARS = 30


class IssueCode(StrEnum):
    UNKNOWN_PROVISION = "unknown_provision"
    NOT_RETRIEVED = "not_retrieved"
    QUOTE_NOT_FOUND = "quote_not_found"
    QUOTE_TOO_SHORT = "quote_too_short"
    WRONG_ARTICLE = "wrong_article_in_citation"
    NOT_IN_FORCE = "version_not_in_force_on_date"
    POINT_WITHOUT_BASIS = "key_point_without_basis"
    BAD_BASIS_INDEX = "bad_basis_index"
    NO_APPLICABLE_BASIS = "answered_without_applicable_basis"


@dataclass(frozen=True, slots=True)
class VerificationIssue:
    code: IssueCode
    message: str
    basis_index: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {"code": self.code.value, "message": self.message, "basis_index": self.basis_index}


def _squash(text: str) -> str:
    """Compare quotes ignoring whitespace, case, and quote/dash styling."""
    text = text.replace("“", '"').replace("”", '"').replace("–", "-").replace("…", "...")
    return " ".join(text.lower().split())


def verify_answer(answer: LegalAnswer, ledger: EvidenceLedger, session: Session) -> list[VerificationIssue]:
    if answer.status is AnswerStatus.ABSTAINED and not answer.legal_basis:
        return []
    issues: list[VerificationIssue] = []
    valid_basis: set[int] = set()
    for index, basis in enumerate(answer.legal_basis):
        provision = session.get(m.LegalProvision, basis.provision_id)
        if provision is None:
            issues.append(VerificationIssue(IssueCode.UNKNOWN_PROVISION, f"no provision {basis.provision_id!r}", index))
            continue
        ok = True
        if not ledger.covering(basis.provision_id):
            issues.append(
                VerificationIssue(
                    IssueCode.NOT_RETRIEVED, f"{basis.provision_id} was not retrieved by any tool in this run", index
                )
            )
            ok = False
        quote = _squash(basis.evidence_text)
        if len(quote) < _MIN_QUOTE_CHARS:
            issues.append(VerificationIssue(IssueCode.QUOTE_TOO_SHORT, "evidence_text is too short to verify", index))
            ok = False
        elif quote not in _squash(provision.exact_text):
            issues.append(
                VerificationIssue(
                    IssueCode.QUOTE_NOT_FOUND,
                    f"evidence_text is not a verbatim quote of {basis.provision_id}",
                    index,
                )
            )
            ok = False
        article = re.match(r"dieu-(\d+[a-zđ]?)", provision.path)
        article_number = strip_accents(article.group(1)) if article else None
        if article_number and not re.search(
            rf"\bdieu\s+{re.escape(article_number)}\b", strip_accents(basis.citation.lower())
        ):
            issues.append(
                VerificationIssue(
                    IssueCode.WRONG_ARTICLE,
                    f"citation {basis.citation!r} does not name Điều {article.group(1) if article else ''}",
                    index,
                )
            )
            ok = False
        if basis.role is BasisRole.APPLICABLE:
            version = session.get(m.LegalVersion, provision.legal_version_id)
            day = answer.applicable_date
            if version is None or not (
                version.valid_from <= day and (version.valid_to is None or version.valid_to > day)
            ):
                window = f"{version.valid_from} → {version.valid_to or 'open'}" if version else "unknown"
                issues.append(
                    VerificationIssue(
                        IssueCode.NOT_IN_FORCE,
                        f"{basis.provision_id} is marked applicable but its version ({window}) "
                        f"is not in force on {day}",
                        index,
                    )
                )
                ok = False
        if ok:
            valid_basis.add(index)

    applicable = {
        i for i, basis in enumerate(answer.legal_basis) if basis.role is BasisRole.APPLICABLE and i in valid_basis
    }
    for point in answer.key_points:
        bad = [i for i in point.basis if i < 0 or i >= len(answer.legal_basis)]
        if bad:
            issues.append(VerificationIssue(IssueCode.BAD_BASIS_INDEX, f"key point cites missing basis {bad}"))
        elif not point.basis:
            issues.append(
                VerificationIssue(IssueCode.POINT_WITHOUT_BASIS, f"key point has no basis: {point.statement[:80]!r}")
            )
        elif not any(i in valid_basis for i in point.basis):
            # Every basis this point cites failed verification: the point itself is unsupported.
            issues.append(
                VerificationIssue(
                    IssueCode.POINT_WITHOUT_BASIS, f"key point rests only on unverified basis: {point.statement[:80]!r}"
                )
            )

    # An answer (full or partial) must rest on law in force on its date: at least one key point has to cite a
    # verified applicable basis. Historical/context basis alone can support statements about the past, not a
    # conclusion about the applicable date.
    if answer.status in {AnswerStatus.ANSWERED, AnswerStatus.PARTIAL}:
        if not applicable:
            issues.append(
                VerificationIssue(
                    IssueCode.NO_APPLICABLE_BASIS, f"a {answer.status.value} answer needs a verified applicable basis"
                )
            )
        elif answer.key_points and not any(set(p.basis) & applicable for p in answer.key_points):
            issues.append(
                VerificationIssue(IssueCode.NO_APPLICABLE_BASIS, "no key point rests on a verified applicable basis")
            )
    return issues
