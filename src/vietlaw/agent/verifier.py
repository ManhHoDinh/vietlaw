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


@dataclass(frozen=True, slots=True)
class VerificationIssue:
    code: IssueCode
    message: str
    basis_index: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {"code": self.code.value, "message": self.message, "basis_index": self.basis_index}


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
    for point in answer.key_points:
        bad = [i for i in point.basis if i < 0 or i >= len(answer.legal_basis)]
        if bad:
            valid = f"0-{len(answer.legal_basis) - 1}" if answer.legal_basis else "none: legal_basis is empty"
            issues.append(
                VerificationIssue(
                    IssueCode.BAD_BASIS_INDEX,
                    f"key point cites basis index {bad}, but legal_basis indexes are 0-based (valid: {valid})",
                )
            )
        elif not point.basis:
            issues.append(
                VerificationIssue(
                    IssueCode.POINT_WITHOUT_BASIS,
                    f"key point has no basis: {point.statement[:80]!r}. Statements about what is unknown or missing "
                    "belong in uncertainties, not key_points",
                )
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
