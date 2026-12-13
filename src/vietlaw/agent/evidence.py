"""How well an answer is supported: CONFIRMED / INFERRED / CONFLICTING / UNKNOWN (master prompt §12, D-012).

Computed by code from an answer that already passed the verifier, never chosen by the model: a model asked to
grade its own answer tends to grade it CONFIRMED. The inputs are facts the verifier has checked (which basis items
are verified, their roles) plus two things the model declares and the classification takes at its word, because
being honest about them can only lower the grade: `is_interpretation` on a key point, and the `conflicts` list.

- UNKNOWN: the run abstained (or failed and was turned into an abstention).
- CONFLICTING: the answer reports conflicting sources. Conflicts outrank everything else: a reader must see them.
- CONFIRMED: a full answer in which every key point restates law in force on the answer's date (cites a verified
  applicable basis and is not marked as interpretation).
- INFERRED: everything else: a partial answer, or one with at least one interpreting point, or a point resting
  only on historical or context provisions.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from vietlaw.agent.schemas import AnswerStatus, BasisRole, LegalAnswer


class EvidenceStatus(StrEnum):
    CONFIRMED = "confirmed"
    INFERRED = "inferred"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"


class ClaimSupport(StrEnum):
    CONFIRMED = "confirmed"  # restates a verified provision in force on the answer's date
    INFERRED = "inferred"  # interprets or applies the law, or rests only on historical/context provisions
    CONFLICTING = "conflicting"  # the model marked the point disputed: retrieved sources disagree on it
    UNKNOWN = "unknown"  # could not be established; used for what the answer lists as missing


class ClaimAssessment(BaseModel):
    statement: str
    support: ClaimSupport
    basis: list[int]


class EvidenceAssessment(BaseModel):
    status: EvidenceStatus
    claims: list[ClaimAssessment] = Field(default_factory=list[ClaimAssessment])
    conflicts: list[str] = Field(default_factory=list[str])
    assumptions: list[str] = Field(default_factory=list[str])
    reason: str


def assess(answer: LegalAnswer) -> EvidenceAssessment:
    """Classify an answer that passed verification (or an abstention). See the module docstring for the rules."""
    applicable = {i for i, basis in enumerate(answer.legal_basis) if basis.role is BasisRole.APPLICABLE}
    claims = [
        ClaimAssessment(
            statement=point.statement,
            support=(
                ClaimSupport.CONFLICTING
                if point.disputed
                else ClaimSupport.CONFIRMED
                if not point.is_interpretation and set(point.basis) & applicable
                else ClaimSupport.INFERRED
            ),
            basis=list(point.basis),
        )
        for point in answer.key_points
    ]
    status, reason = _classify(answer, claims)
    return EvidenceAssessment(
        status=status,
        claims=claims,
        conflicts=list(answer.conflicts),
        assumptions=list(answer.assumptions),
        reason=reason,
    )


def _classify(answer: LegalAnswer, claims: list[ClaimAssessment]) -> tuple[EvidenceStatus, str]:
    if answer.status is AnswerStatus.ABSTAINED:
        return EvidenceStatus.UNKNOWN, "no verified answer"
    disputed = sum(claim.support is ClaimSupport.CONFLICTING for claim in claims)
    if answer.conflicts or disputed:
        return EvidenceStatus.CONFLICTING, f"{max(len(answer.conflicts), disputed)} conflicting source(s)"
    inferred = sum(claim.support is ClaimSupport.INFERRED for claim in claims)
    if answer.status is AnswerStatus.ANSWERED and claims and not inferred:
        return EvidenceStatus.CONFIRMED, "every point restates verified law in force"
    if answer.status is AnswerStatus.PARTIAL:
        return EvidenceStatus.INFERRED, "only part of the question is answered"
    if not claims:
        return EvidenceStatus.INFERRED, "no key points to check against the law"
    return (
        EvidenceStatus.INFERRED,
        f"{inferred} of {len(claims)} point(s) interpret the law or rest on non-applicable provisions",
    )
