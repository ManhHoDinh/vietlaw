"""Pieces of the M5 research workflow that need no database: reading dates, planning, tool selection, the tool
registry, number checks, and what survives when an answer cannot be repaired."""

from __future__ import annotations

import datetime as dt

import pytest

from vietlaw.agent.deps import Permission
from vietlaw.agent.plan import (
    COMPLETION,
    DateBasis,
    Intent,
    PlanDraft,
    QuestionAnalysis,
    TemporalScope,
    fallback_plan,
    merge_plan,
    question_date,
)
from vietlaw.agent.schemas import AnswerStatus, KeyPoint, LegalAnswer, LegalBasis
from vietlaw.agent.sufficiency import CRITERIA, criteria, salvage
from vietlaw.agent.tools import ALL_TOOLS, SPECS, TOOL_NAMES, tool_catalogue, tools_for
from vietlaw.agent.verifier import IssueCode, VerificationIssue, digit_figures, figures

TODAY = dt.date(2026, 11, 28)
BRIEF_TOOLS = {
    "search_legal_terms", "hybrid_search_legal", "get_legal_work", "get_document_versions", "get_version_as_of_date",
    "get_provision", "resolve_citation", "get_legal_status", "get_amendment_history", "get_replacement_chain",
    "compare_provisions", "verify_claim_against_provision", "search_latest_documents", "get_update_impact",
}  # fmt: skip


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Vào năm 2019, người lao động được nghỉ bao nhiêu ngày?", dt.date(2019, 12, 31)),
        ("Quy định áp dụng vào ngày 30/6/2025 là gì?", dt.date(2025, 6, 30)),
        ("Tính đến ngày 01 tháng 7 năm 2025 thì điều kiện hưởng lương hưu ra sao?", dt.date(2025, 7, 1)),
        ("Luật áp dụng ngày 2020-01-15?", dt.date(2020, 1, 15)),
        ("Trong tháng 3 năm 2021 mức đóng là bao nhiêu?", dt.date(2021, 3, 1)),
        # A year that names a law is not a moment in time.
        ("Điều 113 Bộ luật Lao động năm 2019 quy định gì?", None),
        ("Bộ luật Lao động 2019 quy định gì về nghỉ hằng năm?", None),
        ("Người lao động được nghỉ bao nhiêu ngày?", None),
        ("Quy định ngày 31/02/2024?", None),  # not a real date
    ],
)
def test_question_date(question: str, expected: dt.date | None) -> None:
    assert question_date(question)[0] == expected


def _analysis(intent: Intent = Intent.GENERAL_RESEARCH, basis: DateBasis = DateBasis.TODAY) -> QuestionAnalysis:
    return QuestionAnalysis(intent_hint=intent, temporal=TemporalScope(date=TODAY, basis=basis))


def test_fallback_plan_is_complete_without_a_model() -> None:
    plan = fallback_plan(" Người lao động được nghỉ bao nhiêu ngày? ", _analysis(Intent.CURRENT_LAW))
    assert plan.source == "rules" and plan.intent is Intent.CURRENT_LAW
    assert plan.questions == ["Người lao động được nghỉ bao nhiêu ngày?"]
    assert plan.completion == COMPLETION[Intent.CURRENT_LAW] and plan.tools


def test_merge_plan_lets_code_keep_the_facts() -> None:
    draft = PlanDraft(
        intent=Intent.HISTORICAL_LAW,
        applicable_date=dt.date(2019, 6, 1),
        questions=[" "],
        tools=["nope", "get_provision"],
    )
    # A date from the question's wording is the planner's to read.
    plan = merge_plan("câu hỏi", _analysis(), draft, set(TOOL_NAMES))
    assert plan.temporal.date == dt.date(2019, 6, 1) and plan.temporal.basis is DateBasis.QUESTION
    assert plan.questions == ["câu hỏi"] and plan.tools == ["get_provision"] and plan.source == "model"
    # A date passed with the request is not.
    fixed = merge_plan("câu hỏi", _analysis(basis=DateBasis.REQUEST), draft, set(TOOL_NAMES))
    assert fixed.temporal.date == TODAY and fixed.temporal.basis is DateBasis.REQUEST


def test_plan_decides_which_tools_are_offered() -> None:
    def offered(intent: Intent, question: str = "câu hỏi", tools: list[str] | None = None) -> frozenset[str]:
        plan = fallback_plan(question, _analysis(intent))
        return tools_for(plan.model_copy(update={"tools": tools or plan.tools}))

    current = offered(Intent.CURRENT_LAW)
    assert "hybrid_search_legal" in current and "get_provision" in current
    assert "compare_provisions" not in current and "get_update_impact" not in current
    assert "compare_provisions" in offered(Intent.COMPARISON)
    assert len(offered(Intent.CITATION_LOOKUP)) == 6
    assert "get_legal_status" not in current and "get_legal_status" in offered(
        Intent.CURRENT_LAW, "Luật này còn hiệu lực không?"
    )
    # The question's own words, and the plan, can add a tool.
    assert "search_latest_documents" in offered(Intent.CURRENT_LAW, "Quy định mới nhất về lương hưu?")
    assert "search_legal_terms" in offered(Intent.CURRENT_LAW, "Người lao động là gì?")
    assert "get_update_impact" in offered(Intent.CURRENT_LAW, tools=["get_update_impact", "not_a_tool"])
    assert all(offered(intent) <= TOOL_NAMES for intent in Intent)


def test_tool_registry_matches_the_brief() -> None:
    assert TOOL_NAMES == BRIEF_TOOLS and set(SPECS) == BRIEF_TOOLS
    assert {spec.permission for spec in SPECS.values()} == {Permission.READ_STORE, Permission.READ_UPDATES}
    assert len(tool_catalogue()) == 14
    for tool in ALL_TOOLS:
        definition = tool.tool_def
        description = definition.description or ""
        assert len(description) > 80, f"{tool.name}: the description must say when to use the tool"
        assert "NOT" in description, f"{tool.name}: the description must also say when not to use the tool"
        schema = definition.parameters_json_schema
        assert schema["type"] == "object" and schema["properties"], tool.name
        assert schema.get("additionalProperties") is False, f"{tool.name}: unknown arguments must be rejected"
        for name, parameter in schema["properties"].items():
            assert "description" in parameter, f"{tool.name}.{name} has no description"
        assert tool.prepare is not None  # offered only while the run allows it


def test_tool_arguments_are_bounded_in_the_schema() -> None:
    schemas = {tool.name: tool.tool_def.parameters_json_schema["properties"] for tool in ALL_TOOLS}
    assert schemas["hybrid_search_legal"]["top_k"]["maximum"] == 10
    assert schemas["hybrid_search_legal"]["query"]["maxLength"] == 400
    assert schemas["get_provision"]["provision_id"]["pattern"].startswith("^ver:")
    assert schemas["search_latest_documents"]["keywords"]["maxItems"] == 6


def test_figures_reads_digits_and_spelled_numbers() -> None:
    law = "được nghỉ mười hai ngày; tăng hai mươi lăm phần trăm; mức 1.000.000 đồng; ba mươi mốt ngày; 14 ngày"
    assert {"12", "25", "1000000", "31", "14"} <= figures(law)
    assert digit_figures("Được nghỉ 12 ngày và 1.000.000 đồng theo khoản 1") == {"12", "1000000", "1"}
    assert digit_figures("Được nghỉ 45 ngày") - figures(law) == {"45"}


def _basis(provision: str, role: str = "applicable") -> LegalBasis:
    return LegalBasis.model_validate(
        {"provision_id": provision, "citation": "Điều 1", "evidence_text": "x" * 40, "role": role}
    )


def _draft() -> LegalAnswer:
    return LegalAnswer(
        status=AnswerStatus.ANSWERED,
        conclusion="Được nghỉ 14 ngày và thưởng 30 ngày lương.",
        applicable_date=TODAY,
        key_points=[
            KeyPoint(statement="Được nghỉ 14 ngày.", basis=[0]),
            KeyPoint(statement="Được thưởng 30 ngày lương.", basis=[0]),
            KeyPoint(statement="Theo luật khác thì khác.", basis=[1]),
        ],
        legal_basis=[_basis("ver:a#dieu-1"), _basis("ver:b#dieu-9")],
        analysis="Phân tích dựa trên cả ba điểm.",
    )


def test_salvage_keeps_only_what_passed() -> None:
    issues = [
        VerificationIssue(IssueCode.UNSUPPORTED_FIGURE, "30 is not in the text", point_index=1),
        VerificationIssue(IssueCode.UNKNOWN_PROVISION, "no provision ver:b#dieu-9", basis_index=1),
    ]
    saved = salvage(_draft(), issues, TODAY)
    kept = saved.answer
    assert kept.status is AnswerStatus.PARTIAL
    assert [p.statement for p in kept.key_points] == ["Được nghỉ 14 ngày."] and kept.key_points[0].basis == [0]
    assert [b.provision_id for b in kept.legal_basis] == ["ver:a#dieu-1"]
    assert "30" not in kept.conclusion and kept.analysis == ""  # the model's own summary is not trusted any more
    assert saved.removed_points == ["Được thưởng 30 ngày lương.", "Theo luật khác thì khác."]
    assert saved.removed_basis == ["ver:b#dieu-9"] and len(kept.missing_evidence) == 2
    assert kept.needs_professional_review is True


def test_salvage_abstains_when_nothing_applicable_is_left() -> None:
    everything = [VerificationIssue(IssueCode.QUOTE_NOT_FOUND, "not verbatim", basis_index=0)]
    saved = salvage(_draft(), everything, TODAY)
    assert saved.answer.status is AnswerStatus.PARTIAL or saved.answer.status is AnswerStatus.ABSTAINED
    only_history = _draft().model_copy(update={"legal_basis": [_basis("ver:a#dieu-1", "historical")]})
    saved = salvage(only_history, [], TODAY)
    assert saved.answer.status is AnswerStatus.ABSTAINED and saved.answer.legal_basis == []
    # An answer about the wrong date cannot be partly kept: every point is about the wrong day.
    wrong_day = salvage(_draft(), [VerificationIssue(IssueCode.WRONG_DATE, "wrong date")], TODAY)
    assert wrong_day.answer.status is AnswerStatus.ABSTAINED and len(wrong_day.removed_points) == 3


def test_criteria_name_what_each_issue_breaks() -> None:
    clean = criteria([], _draft())
    assert list(clean) == list(CRITERIA) and all(clean.values())
    broken = criteria(
        [
            VerificationIssue(IssueCode.NOT_IN_FORCE, "", basis_index=0),
            VerificationIssue(IssueCode.WRONG_DATE, ""),
            VerificationIssue(IssueCode.UNDECLARED_CONFLICT, "", basis_index=0),
        ],
        _draft(),
    )
    assert [name for name, ok in broken.items() if not ok] == [
        "correct_version", "temporal_correctness", "no_unresolved_contradiction",
    ]  # fmt: skip
    abstained = _draft().model_copy(update={"status": AnswerStatus.ABSTAINED, "legal_basis": [], "key_points": []})
    assert criteria([], abstained)["relevant_evidence"] is False
