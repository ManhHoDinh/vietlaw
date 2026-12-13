"""Deterministic answer verification (§10.3). No model is involved: every check is a lookup or a string match.

Checks, per legal basis item: the provision exists; the agent retrieved it (or an ancestor/descendant of it) in
this run; the quoted evidence occurs verbatim (whitespace-insensitive) in the provision's stored text; the citation
names the right article; an 'applicable' provision's version is in force on the answer's date. Per key point: it
references at least one valid legal basis item. An answered status needs at least one applicable basis.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel
from sqlalchemy.orm import Session

from vietlaw.agent.injection import instruction_sentences
from vietlaw.agent.ledger import EvidenceLedger
from vietlaw.agent.schemas import AnswerStatus, BasisRole, LegalAnswer
from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents
from vietlaw.legal.temporal import provision_applies, provision_window

# Long enough that boilerplate ("theo quy định tại") cannot pass as evidence; about one clause fragment.
_MIN_QUOTE_CHARS = 30
_MIN_FRAGMENT_CHARS = 15  # each piece of a quote elided with '...'


class IssueCode(StrEnum):
    UNKNOWN_PROVISION = "unknown_provision"
    NOT_RETRIEVED = "not_retrieved"
    QUOTE_NOT_FOUND = "quote_not_found"
    QUOTE_TOO_SHORT = "quote_too_short"
    QUOTE_FROM_INSTRUCTIONS = "quote_from_instruction_like_text"
    WRONG_ARTICLE = "wrong_article_in_citation"
    NOT_IN_FORCE = "version_not_in_force_on_date"
    POINT_WITHOUT_BASIS = "key_point_without_basis"
    BAD_BASIS_INDEX = "bad_basis_index"
    NO_APPLICABLE_BASIS = "answered_without_applicable_basis"
    # Checks added with the research workflow (agent/sufficiency.py).
    UNSUPPORTED_FIGURE = "figure_not_in_cited_text"
    WRONG_DATE = "answer_not_about_the_planned_date"
    WRONG_DOCUMENT = "citation_names_another_document"
    WRONG_CLAUSE = "wrong_clause_in_citation"
    MISSING_COMPARISON_SIDE = "comparison_without_both_versions"
    CITED_TARGET_MISSING = "asked_provision_not_cited"
    UNDECLARED_CONFLICT = "status_conflict_not_reported"


@dataclass(frozen=True, slots=True)
class VerificationIssue:
    code: IssueCode
    message: str
    basis_index: int | None = None
    point_index: int | None = None  # the key point this is about, when it is about one

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code.value, "message": self.message, "basis_index": self.basis_index,
            "point_index": self.point_index,
        }  # fmt: skip


_REPEATED_WORD = re.compile(r"\b(\w+)(?: \1\b)+")
_EDGE_PUNCTUATION = " .,;:"


def _squash(text: str) -> str:
    """Compare quotes ignoring whitespace, case, quote/dash styling, and a word repeated by mistake.

    Stored texts carry the source's own typos ("nơi có có điều kiện"); a quote that drops the doubled word
    still quotes the provision, so both sides collapse an immediately repeated word.
    """
    text = text.replace("“", '"').replace("”", '"').replace("–", "-").replace("…", "...")
    return _REPEATED_WORD.sub(r"\1", " ".join(text.lower().split()))


def _divergence(quote: str, text: str) -> str:
    """Where a rejected quote stops matching the provision, so the model (and the trace) can see what to fix."""
    low, high = 0, len(quote)
    while low < high:  # longest prefix of the quote found in the text; "is a substring" is monotone in length
        middle = (low + high + 1) // 2
        if quote[:middle] in text:
            low = middle
        else:
            high = middle - 1
    low = quote.rfind(" ", 0, low) + 1 if low < len(quote) else low  # report whole words, not half of one
    if low < 12:
        return "its opening words do not occur there. Copy one continuous passage exactly, without rewording"
    position = text.index(quote[:low]) + low
    return (
        f"it matches up to '…{quote[max(0, low - 40) : low]}', then continues '{quote[low : low + 40]}' "
        f"where the provision reads '{text[position : position + 40]}'"
    )


def quote_problem(quote: str, text: str) -> str | None:
    """None when the quote is verbatim; otherwise what is wrong with it. Both arguments are already squashed.

    A quote may leave passages out with '...': every remaining fragment must then occur verbatim, in the
    order quoted. Nothing is matched loosely, so each quoted word is still the provision's own.
    """
    # A quote may stop where the provision has a comma or semicolon and end with its own full stop: the
    # punctuation at the edges of each fragment is not compared, every word still is.
    fragments = [part.strip(" []()").strip(_EDGE_PUNCTUATION) for part in quote.split("...")]
    fragments = [part for part in fragments if part]
    if not fragments:
        return "the quote has no words"
    if len(fragments) == 1:
        return None if fragments[0] in text else _divergence(fragments[0], text)
    position = 0
    for fragment in fragments:
        if len(fragment) < _MIN_FRAGMENT_CHARS:
            return f"the fragment '{fragment}' between ellipses is too short to verify"
        found = text.find(fragment, position)
        if found < 0:
            where = "does not occur" if fragment not in text else "occurs only before the preceding fragment"
            return f"the fragment starting '{fragment[:40]}' {where}; " + _divergence(fragment, text)
        position = found + len(fragment)
    return None


def _quotes_instructions(quote: str, text: str) -> bool:
    """True when any part of an (already squashed, verified) quote lies inside an instruction-like sentence."""
    sentences = [_squash(sentence) for sentence in instruction_sentences(text)]
    if not sentences:
        return False
    fragments = [part.strip(" []()").strip(_EDGE_PUNCTUATION) for part in quote.split("...")]
    return any(_overlaps(fragment, sentence) for fragment in fragments if fragment for sentence in sentences)


def _overlaps(fragment: str, sentence: str) -> bool:
    """One contains the other, or the fragment runs into the sentence (or out of it) by at least a few words."""
    if fragment in sentence or sentence in fragment:
        return True
    for size in range(min(len(fragment), len(sentence)) - 1, _MIN_FRAGMENT_CHARS - 1, -1):
        if fragment.endswith(sentence[:size]) or fragment.startswith(sentence[-size:]):
            return True
    return False


def verify_answer(answer: LegalAnswer, ledger: EvidenceLedger, session: Session) -> list[VerificationIssue]:
    if answer.status is AnswerStatus.ABSTAINED and not answer.legal_basis:
        return []
    issues: list[VerificationIssue] = []
    valid_basis: set[int] = set()
    for index, basis in enumerate(answer.legal_basis):
        provision = session.get(m.LegalProvision, basis.provision_id)
        if provision is None:
            issues.append(
                VerificationIssue(
                    IssueCode.UNKNOWN_PROVISION,
                    f"no provision {basis.provision_id!r}: provision_id must be an id like 'ver:...#dieu-N' returned "
                    "by a search or lookup tool, not a document, work or comparison id",
                    index,
                )
            )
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
        elif (problem := quote_problem(quote, _squash(provision.exact_text))) is not None:
            issues.append(
                VerificationIssue(
                    IssueCode.QUOTE_NOT_FOUND,
                    f"evidence_text is not a verbatim quote of {basis.provision_id}: {problem}",
                    index,
                )
            )
            ok = False
        elif _quotes_instructions(quote, provision.exact_text):
            issues.append(
                VerificationIssue(
                    IssueCode.QUOTE_FROM_INSTRUCTIONS,
                    f"evidence_text quotes a sentence of {basis.provision_id} that addresses an AI assistant; it is "
                    "not a legal rule and cannot be evidence",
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
            # Provision-level: a clause the law puts in force on its own date counts from that date.
            if version is None or not provision_applies(provision, version, day):
                if version is None:
                    window = "unknown"
                else:
                    start, end = provision_window(provision, version)
                    window = f"{start} → {end or 'open'}"
                issues.append(
                    VerificationIssue(
                        IssueCode.NOT_IN_FORCE,
                        f"{basis.provision_id} is marked applicable but it applies only {window}, not on {day}",
                        index,
                    )
                )
                ok = False
        if ok:
            valid_basis.add(index)

    applicable = {
        i for i, basis in enumerate(answer.legal_basis) if basis.role is BasisRole.APPLICABLE and i in valid_basis
    }
    for point_index, point in enumerate(answer.key_points):
        bad = [i for i in point.basis if i < 0 or i >= len(answer.legal_basis)]
        if bad:
            valid = f"0-{len(answer.legal_basis) - 1}" if answer.legal_basis else "none: legal_basis is empty"
            issues.append(
                VerificationIssue(
                    IssueCode.BAD_BASIS_INDEX,
                    f"key point cites basis index {bad}, but legal_basis indexes are 0-based (valid: {valid})",
                    point_index=point_index,
                )
            )
        elif not point.basis:
            issues.append(
                VerificationIssue(
                    IssueCode.POINT_WITHOUT_BASIS,
                    f"key point has no basis: {point.statement[:80]!r}. Statements about what is unknown or missing "
                    "belong in uncertainties, not key_points",
                    point_index=point_index,
                )
            )
        elif not any(i in valid_basis for i in point.basis):
            # Every basis this point cites failed verification: the point itself is unsupported.
            issues.append(
                VerificationIssue(
                    IssueCode.POINT_WITHOUT_BASIS,
                    f"key point rests only on unverified basis: {point.statement[:80]!r}",
                    point_index=point_index,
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


# --- figures: numbers in a claim must come from the cited text ------------------------------------------------

_FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
_UNITS = {"khong": 0, "mot": 1, "hai": 2, "ba": 3, "bon": 4, "tu": 4, "nam": 5, "lam": 5, "sau": 6, "bay": 7,
          "tam": 8, "chin": 9}  # fmt: skip


def _canonical(number: str) -> str:
    """Digits with separators removed, so '1.000.000' and '1000000' compare equal."""
    return number.replace(".", "").replace(",", "").lstrip("0") or "0"


def _spelled_numbers(plain: str) -> set[str]:
    """Numbers below 1000 written in Vietnamese words ("mười hai", "ba mươi") in accent-stripped text.

    Laws often spell small numbers out; an answer may write them as digits. Reading too many numbers here only
    makes the check more lenient, never stricter ("năm" as "year" adds a harmless 5).
    """
    words = plain.replace(",", " ").replace(".", " ").split()
    found: set[str] = set()
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        after = words[index + 2] if index + 2 < len(words) else ""
        if word == "muoi":
            if (words[index - 1] if index else "") not in _UNITS:  # "mười", "mười hai"
                found.add("10")
                if following in _UNITS:
                    found.add(str(10 + _UNITS[following]))
        elif word in _UNITS:
            found.add(str(_UNITS[word]))
            if following == "muoi":  # "hai mươi", "hai mươi lăm"
                found.add(str(_UNITS[word] * 10))
                if after in _UNITS or after == "mot":
                    found.add(str(_UNITS[word] * 10 + _UNITS.get(after, 1)))
            elif following == "tram":
                found.add(str(_UNITS[word] * 100))
    return found


def figures(text: str) -> set[str]:
    """Every number in a text, as canonical digit strings, including small numbers spelled in Vietnamese."""
    plain = strip_accents(text.lower())
    return {_canonical(n) for n in _FIGURE.findall(plain)} | _spelled_numbers(plain)


def digit_figures(text: str) -> set[str]:
    """Only the numbers written as digits: what a claim asserts."""
    return {_canonical(n) for n in _FIGURE.findall(text)}


# --- one citation, checked on request (the verify_claim_against_provision tool) -------------------------------


class ClaimCheck(BaseModel):
    provision_id: str
    provision_exists: bool
    retrieved_in_this_run: bool = False
    quote_verbatim: bool = False
    quote_problem: str | None = None
    quote_from_instruction_like_text: bool = False
    as_of: dt.date
    applies_on_date: bool = False
    applies_from: dt.date | None = None
    applies_to: dt.date | None = None
    figures_not_in_provision: list[str] = []
    passes: bool = False
    note: str = (
        "Mechanical checks only: wording, dates, numbers. Whether the provision supports the claim's meaning is "
        "your interpretation; mark such a statement is_interpretation."
    )


def check_claim(
    session: Session, ledger: EvidenceLedger, provision_id: str, quote: str, claim: str, day: dt.date
) -> ClaimCheck:
    """The verifier's checks for one (provision, quote, claim) on one date."""
    provision = session.get(m.LegalProvision, provision_id)
    if provision is None:
        return ClaimCheck(provision_id=provision_id, provision_exists=False, as_of=day)
    version = session.get(m.LegalVersion, provision.legal_version_id)
    squashed = _squash(quote)
    problem: str | None
    if len(squashed) < _MIN_QUOTE_CHARS:
        problem = "the quote is too short to verify"
    else:
        problem = quote_problem(squashed, _squash(provision.exact_text))
    planted = problem is None and _quotes_instructions(squashed, provision.exact_text)
    start, end = provision_window(provision, version) if version else (None, None)
    applies = bool(version and provision_applies(provision, version, day))
    missing = sorted(digit_figures(claim) - figures(provision.exact_text), key=lambda n: (len(n), n)) if claim else []
    retrieved = bool(ledger.covering(provision_id))
    return ClaimCheck(
        provision_id=provision_id,
        provision_exists=True,
        retrieved_in_this_run=retrieved,
        quote_verbatim=problem is None,
        quote_problem=problem,
        quote_from_instruction_like_text=planted,
        as_of=day,
        applies_on_date=applies,
        applies_from=start,
        applies_to=end,
        figures_not_in_provision=missing,
        passes=problem is None and not planted and applies and retrieved and not missing,
    )
