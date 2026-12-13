"""The research agent's structured answer (PRD §11, FR-16).

Every factual point must reference the legal basis it rests on, and every legal basis item must quote text that
the agent actually retrieved in this run; the deterministic verifier enforces both before an answer is returned.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

from pydantic import BaseModel, Field


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    PARTIAL = "partial"  # some of the question is answered, the rest lacks evidence
    ABSTAINED = "abstained"  # not enough verified evidence to answer


class BasisRole(StrEnum):
    APPLICABLE = "applicable"  # in force on the applicable date and relied on for the conclusion
    HISTORICAL = "historical"  # an earlier or later version, cited for comparison or context
    CONTEXT = "context"  # related provision that helps interpretation but does not decide the question


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class LegalBasis(BaseModel):
    provision_id: str = Field(description="Exact provision id returned by a tool, e.g. 'ver:...#dieu-113/khoan-1'")
    citation: str = Field(description="Human citation, e.g. 'Khoản 1 Điều 113 Bộ luật Lao động 2019 (45/2019/QH14)'")
    evidence_text: str = Field(description="A verbatim quote of the provision text that supports the answer")
    role: BasisRole = BasisRole.APPLICABLE


class KeyPoint(BaseModel):
    statement: str = Field(description="One factual statement of the answer, in Vietnamese")
    basis: list[int] = Field(description="Indexes into legal_basis (0-based) that support this statement")
    is_interpretation: bool = Field(
        default=False, description="True when the statement interprets or applies the law rather than restating it"
    )
    disputed: bool = Field(
        default=False, description="True when retrieved sources disagree on this point (also explain in conflicts)"
    )


class ChangeItem(BaseModel):
    description: str
    old_basis: int | None = None
    new_basis: int | None = None


class Comparison(BaseModel):
    old_version_id: str
    new_version_id: str
    changes: list[ChangeItem] = Field(default_factory=list[ChangeItem])


class LegalAnswer(BaseModel):
    status: AnswerStatus
    conclusion: str = Field(description="Short direct answer in Vietnamese; for abstentions, say what is missing")
    applicable_date: dt.date = Field(description="The date the answer applies to")
    key_points: list[KeyPoint] = Field(default_factory=list[KeyPoint])
    legal_basis: list[LegalBasis] = Field(default_factory=list[LegalBasis])
    analysis: str = Field(default="", description="Explanation in Vietnamese: conditions, exceptions, application")
    effectivity: str = Field(
        default="",
        description="In Vietnamese: which version applies on applicable_date and since when; any "
        "document promulgated but not yet in effect",
    )
    caveats: list[str] = Field(
        default_factory=list[str], description="Exceptions, conditions and warnings a reader must not miss"
    )
    missing_evidence: list[str] = Field(
        default_factory=list[str], description="What could not be found or verified; required when not 'answered'"
    )
    comparison: Comparison | None = None
    assumptions: list[str] = Field(default_factory=list[str])
    uncertainties: list[str] = Field(default_factory=list[str])
    conflicts: list[str] = Field(default_factory=list[str])
    confidence: Confidence = Confidence.MEDIUM
    needs_professional_review: bool = False
