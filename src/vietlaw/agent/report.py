"""The answer a reader sees: seven sections built by code from a verified ``LegalAnswer``.

The model writes the conclusion, the key points, the quotes and the analysis. Everything else here is looked up:
document numbers, source links, version windows, whether each citation passed which check, and the status of
every claim. A model cannot make a source look more official than the store says it is.

Sections (Vietnamese titles in ``render_markdown``): Kết luận ngắn · Căn cứ pháp lý · Phân tích ·
Hiệu lực/thời điểm áp dụng · Lưu ý hoặc ngoại lệ · Nguồn · Mức độ xác minh. Empty sections are left out.
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vietlaw.agent.evidence import ClaimSupport, EvidenceAssessment
from vietlaw.agent.plan import ResearchPlan
from vietlaw.agent.schemas import AnswerStatus, BasisRole, LegalAnswer
from vietlaw.db import models as m
from vietlaw.legal.temporal import provision_applies, provision_window


class ClaimKind(StrEnum):
    LEGAL_TEXT = "legal_text"  # restates a quoted provision
    INTERPRETATION = "interpretation"  # applies or interprets it
    INFERENCE = "inference"  # rests only on historical or context provisions
    UNRESOLVED = "unresolved"  # something the research could not establish


class ClaimOut(BaseModel):
    statement: str
    status: ClaimSupport
    kind: ClaimKind
    evidence: list[int] = Field(default_factory=list[int], description="Indexes into legal_basis")


class BasisOut(BaseModel):
    index: int
    provision_id: str
    citation: str
    quote: str
    role: BasisRole
    document_number: str | None
    version_id: str | None
    applies_from: dt.date | None
    applies_to: dt.date | None
    in_force_on_applicable_date: bool


class SourceOut(BaseModel):
    document_number: str | None
    title: str
    document_type: str
    source_url: str | None
    version_id: str
    valid_from: dt.date
    valid_to: dt.date | None


class Effectivity(BaseModel):
    applicable_date: dt.date
    date_basis: str
    date_note: str
    explanation: str
    versions: list[str]


class Verification(BaseModel):
    level: str  # confirmed | inferred | conflicting | unknown
    reason: str
    criteria: dict[str, bool]
    claims_by_status: dict[str, int]
    missing: list[str]


class ResearchReport(BaseModel):
    status: str
    conclusion: str
    legal_basis: list[BasisOut]
    claims: list[ClaimOut]
    analysis: str
    effectivity: Effectivity
    caveats: list[str]
    sources: list[SourceOut]
    verification: Verification
    needs_professional_review: bool
    markdown: str = ""


def build_report(
    session: Session,
    answer: LegalAnswer,
    evidence: EvidenceAssessment,
    plan: ResearchPlan,
    criteria: dict[str, bool],
    status: str,
) -> ResearchReport:
    day = answer.applicable_date
    basis_out: list[BasisOut] = []
    sources: dict[str, SourceOut] = {}
    version_lines: list[str] = []
    for index, basis in enumerate(answer.legal_basis):
        provision = session.get(m.LegalProvision, basis.provision_id)
        version = session.get(m.LegalVersion, provision.legal_version_id) if provision else None
        work = session.get(m.LegalWork, version.legal_work_id) if version else None
        start, end = provision_window(provision, version) if provision and version else (None, None)
        number = (work.aliases or [None])[0] if work else None
        basis_out.append(
            BasisOut(
                index=index,
                provision_id=basis.provision_id,
                citation=basis.citation,
                quote=basis.evidence_text,
                role=basis.role,
                document_number=number,
                version_id=version.id if version else None,
                applies_from=start,
                applies_to=end,
                in_force_on_applicable_date=bool(provision and version and provision_applies(provision, version, day)),
            )
        )
        if version is None or work is None or version.id in sources:
            continue
        row = session.scalars(
            sa.select(m.LegalDocument)
            .where(m.LegalDocument.legal_work_id == work.id)
            .order_by(m.LegalDocument.promulgation_date.nulls_last(), m.LegalDocument.id)
            .limit(1)
        ).first()
        sources[version.id] = SourceOut(
            document_number=number,
            title=work.canonical_title,
            document_type=work.document_type.value,
            source_url=row.source_url if row else None,
            version_id=version.id,
            valid_from=version.valid_from,
            valid_to=version.valid_to,
        )
        until = f"đến trước {version.valid_to.isoformat()}" if version.valid_to else "đến nay"
        version_lines.append(
            f"{work.canonical_title} ({number or work.id}): từ {version.valid_from.isoformat()} {until}"
        )

    claims: list[ClaimOut] = []
    applicable = {i for i, basis in enumerate(answer.legal_basis) if basis.role is BasisRole.APPLICABLE}
    for point, graded in zip(answer.key_points, evidence.claims, strict=False):
        if point.is_interpretation:
            kind = ClaimKind.INTERPRETATION
        elif set(point.basis) & applicable:
            kind = ClaimKind.LEGAL_TEXT
        else:
            kind = ClaimKind.INFERENCE
        claims.append(ClaimOut(statement=point.statement, status=graded.support, kind=kind, evidence=list(point.basis)))
    for unknown in dict.fromkeys([*answer.missing_evidence, *answer.uncertainties]):
        claims.append(ClaimOut(statement=unknown, status=ClaimSupport.UNKNOWN, kind=ClaimKind.UNRESOLVED))

    counts: dict[str, int] = {}
    for claim in claims:
        counts[claim.status.value] = counts.get(claim.status.value, 0) + 1
    report = ResearchReport(
        status=status,
        conclusion=answer.conclusion,
        legal_basis=basis_out,
        claims=claims,
        analysis=answer.analysis,
        effectivity=Effectivity(
            applicable_date=day,
            date_basis=plan.temporal.basis.value,
            date_note=plan.temporal.note,
            explanation=answer.effectivity,
            versions=version_lines,
        ),
        caveats=list(dict.fromkeys([*answer.caveats, *answer.assumptions, *answer.conflicts])),
        sources=list(sources.values()),
        verification=Verification(
            level=evidence.status.value,
            reason=evidence.reason,
            criteria=criteria,
            claims_by_status=counts,
            missing=list(answer.missing_evidence),
        ),
        needs_professional_review=answer.needs_professional_review,
    )
    report.markdown = render_markdown(report, answer)
    return report


_STATUS_VI = {
    ClaimSupport.CONFIRMED: "ĐÃ XÁC NHẬN",
    ClaimSupport.INFERRED: "SUY LUẬN",
    ClaimSupport.CONFLICTING: "CÓ MÂU THUẪN",
    ClaimSupport.UNKNOWN: "CHƯA RÕ",
}
_KIND_VI = {
    ClaimKind.LEGAL_TEXT: "nội dung văn bản",
    ClaimKind.INTERPRETATION: "diễn giải",
    ClaimKind.INFERENCE: "suy luận từ quy định khác thời điểm hoặc liên quan",
    ClaimKind.UNRESOLVED: "chưa xác định được",
}
_CRITERIA_VI = {
    "relevant_evidence": "Có căn cứ liên quan",
    "valid_source": "Nguồn hợp lệ, đã truy xuất",
    "correct_version": "Đúng phiên bản văn bản",
    "temporal_correctness": "Đúng thời điểm áp dụng",
    "citation_validation": "Trích dẫn khớp nguyên văn",
    "no_unresolved_contradiction": "Không còn mâu thuẫn chưa nêu",
}
_ROLE_VI = {BasisRole.APPLICABLE: "áp dụng", BasisRole.HISTORICAL: "đối chiếu lịch sử", BasisRole.CONTEXT: "bối cảnh"}


def render_markdown(report: ResearchReport, answer: LegalAnswer) -> str:
    lines = ["## Kết luận ngắn", report.conclusion]
    if report.legal_basis:
        lines += ["", "## Căn cứ pháp lý"]
        for basis in report.legal_basis:
            lines.append(f"[{basis.index + 1}] **{basis.citation}** ({_ROLE_VI[basis.role]})")
            lines.append(f"> {basis.quote}")
    body = [c for c in report.claims if c.kind is not ClaimKind.UNRESOLVED]
    if body or report.analysis:
        lines += ["", "## Phân tích"]
        for claim in body:
            refs = "".join(f"[{i + 1}]" for i in claim.evidence)
            lines.append(f"- {claim.statement} {refs} — *{_STATUS_VI[claim.status]}, {_KIND_VI[claim.kind]}*")
        if report.analysis:
            lines += ["", report.analysis]
    if answer.comparison and answer.comparison.changes:
        lines += ["", "## Thay đổi giữa hai phiên bản"]
        lines += [f"- {change.description}" for change in answer.comparison.changes]
    lines += ["", "## Hiệu lực và thời điểm áp dụng"]
    lines.append(
        f"Thời điểm áp dụng: {report.effectivity.applicable_date.isoformat()} ({report.effectivity.date_note})."
    )
    if report.effectivity.explanation:
        lines.append(report.effectivity.explanation)
    lines += [f"- {line}" for line in report.effectivity.versions]
    if report.caveats:
        lines += ["", "## Lưu ý hoặc ngoại lệ"] + [f"- {item}" for item in report.caveats]
    if report.sources:
        lines += ["", "## Nguồn"]
        for source in report.sources:
            link = f" — {source.source_url}" if source.source_url else ""
            lines.append(f"- {source.title} ({source.document_number or source.version_id}){link}")
    lines += ["", "## Mức độ xác minh"]
    lines.append(f"**{_STATUS_VI[ClaimSupport(report.verification.level)]}**: {report.verification.reason}.")
    lines += [
        f"- {'✓' if ok else '✗'} {_CRITERIA_VI.get(name, name)}" for name, ok in report.verification.criteria.items()
    ]
    unknown = [c for c in report.claims if c.kind is ClaimKind.UNRESOLVED]
    if unknown:
        lines.append("Chưa xác định được:")
        lines += [f"- {claim.statement}" for claim in unknown]
    if report.needs_professional_review or report.status != AnswerStatus.ANSWERED.value:
        lines.append("Nên tham khảo ý kiến chuyên gia pháp lý trước khi áp dụng.")
    return "\n".join(lines)
