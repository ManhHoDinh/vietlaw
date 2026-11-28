"""Reading amendment instructions (legal/amendments.py). Texts follow Luật 24/2026/QH16 as published."""

from __future__ import annotations

from vietlaw.db.enums import ProvisionType
from vietlaw.legal.amendments import OpKind, SourceNode, amended_number, read_instructions, unquote

A, C, P = ProvisionType.ARTICLE, ProvisionType.CLAUSE, ProvisionType.POINT

POINT_M = (
    "a) Bổ sung điểm m vào sau điểm l khoản 1 như sau:\n"
    "“m) Kinh doanh khí N2O để sử dụng cho con người qua đường hô hấp.”;"
)
CLAUSE_2A = "b) Bổ sung khoản 2a vào sau khoản 2 như sau:\n“2a. Chính phủ quy định chi tiết điểm m khoản 1 Điều này.”."
AMEND_88 = (
    "4. Sửa đổi, bổ sung khoản 1 và khoản 2 Điều 88 của Luật Xây dựng số 135/2025/QH15 như sau:\n"
    "“1. Cá nhân đảm nhận chức danh phải có chứng chỉ hành nghề.\n"
    "2. Tổ chức tham gia hoạt động xây dựng phải có đủ điều kiện năng lực.”."
)
REPEAL = (
    "5. Bãi bỏ khoản 6 Điều 29 của Luật Đường bộ số 35/2024/QH15 đã được sửa đổi, bổ sung theo Luật số 118/2025/QH15."
)


def _law() -> list[SourceNode]:
    points = [
        SourceNode("dieu-1/khoan-1/diem-a", P, None, POINT_M),
        SourceNode("dieu-1/khoan-1/diem-b", P, None, CLAUSE_2A),
    ]
    intro = f"1. Bổ sung một số điểm, khoản của Điều 6 như sau:\n{POINT_M}\n{CLAUSE_2A}"
    context = SourceNode("dieu-1/khoan-1", C, None, intro, points)
    appendix = SourceNode("dieu-1/khoan-2", C, None, "2. Thay thế Phụ lục IV bằng Phụ lục ban hành kèm theo Luật này.")
    effect = SourceNode("dieu-2/khoan-1", C, None, "1. Luật này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2027.")
    return [
        SourceNode("dieu-1", A, "Sửa đổi, bổ sung một số điều của Luật Đầu tư", "", [context, appendix]),
        SourceNode(
            "dieu-2",
            A,
            "Điều khoản thi hành",
            "",
            [effect, SourceNode("dieu-2/khoan-4", C, None, AMEND_88), SourceNode("dieu-2/khoan-5", C, None, REPEAL)],
        ),
    ]


def test_instructions_of_a_real_amending_law() -> None:
    preamble = (
        "Căn cứ Hiến pháp nước Cộng hòa xã hội chủ nghĩa Việt Nam đã được sửa đổi, bổ sung một số điều theo "
        "Nghị quyết số 203/2025/QH15;\nQuốc hội ban hành Luật sửa đổi, bổ sung một số điều của Luật Đầu tư số "
        "143/2025/QH15."
    )
    default = amended_number(preamble)
    assert default == "143/2025/QH15"  # not the Constitution's amending resolution

    found = {item.source_path: item for item in read_instructions(_law(), default)}
    assert set(found) == {"dieu-1/khoan-1/diem-a", "dieu-1/khoan-1/diem-b", "dieu-1/khoan-2", "dieu-2/khoan-4",
                          "dieu-2/khoan-5"}  # fmt: skip

    point = found["dieu-1/khoan-1/diem-a"]
    assert (point.kind, point.target_number) == (OpKind.INSERT, "143/2025/QH15")
    assert (point.targets, point.anchor) == (["dieu-6/khoan-1/diem-m"], "dieu-6/khoan-1/diem-l")
    assert point.content == "m) Kinh doanh khí N2O để sử dụng cho con người qua đường hô hấp."

    clause = found["dieu-1/khoan-1/diem-b"]
    assert (clause.targets, clause.anchor) == (["dieu-6/khoan-2a"], "dieu-6/khoan-2")

    appendix = found["dieu-1/khoan-2"]
    assert appendix.kind is OpKind.UNSUPPORTED and appendix.problem

    amend = found["dieu-2/khoan-4"]
    assert (amend.kind, amend.target_number) == (OpKind.AMEND, "135/2025/QH15")
    assert amend.targets == ["dieu-88/khoan-1", "dieu-88/khoan-2"]
    assert amend.content.splitlines()[1].startswith("2. Tổ chức")

    repeal = found["dieu-2/khoan-5"]
    assert (repeal.kind, repeal.target_number, repeal.targets) == (OpKind.REPEAL, "35/2024/QH15", ["dieu-29/khoan-6"])


def test_references_and_phrases() -> None:
    def one(text: str) -> tuple[OpKind, list[str], str | None, str | None]:
        node = SourceNode("dieu-1/khoan-1", C, None, text)
        article = SourceNode("dieu-1", A, "Sửa đổi, bổ sung một số điều", "", [node])
        [item] = read_instructions([article], "1/2020/QH14")
        return item.kind, item.targets, item.old_phrase, item.new_phrase

    assert one("1. Bãi bỏ điểm a, điểm b khoản 1 và khoản 3 Điều 5.") == (
        OpKind.REPEAL, ["dieu-5/khoan-1/diem-a", "dieu-5/khoan-1/diem-b", "dieu-5/khoan-3"], None, None,
    )  # fmt: skip
    assert one("1. Thay thế cụm từ “Bộ Lao động” bằng cụm từ “Bộ Nội vụ” tại khoản 2 Điều 7 và Điều 9.") == (
        OpKind.PHRASE, ["dieu-7/khoan-2", "dieu-9"], "Bộ Lao động", "Bộ Nội vụ",
    )  # fmt: skip
    assert one("1. Bỏ cụm từ “hằng năm” tại Điều 4.") == (OpKind.PHRASE, ["dieu-4"], "hằng năm", "")
    # Several verbs in one sentence, or a title change: refused rather than half-read.
    mixed = "1. Sửa đổi, bổ sung điểm a và bổ sung điểm đ vào sau điểm d khoản 1 Điều 5 như sau:\n“a) x”"
    assert one(mixed)[0] is OpKind.UNSUPPORTED
    assert one("1. Sửa đổi, bổ sung tên Điều 5 như sau:\n“Điều 5. Tên mới”")[0] is OpKind.UNSUPPORTED


def test_unquote_handles_one_quote_per_block() -> None:
    assert unquote("\n“1. Một.”\n“2. Hai “mới”.”;") == "1. Một.\n2. Hai “mới”."
    assert unquote("không có trích dẫn") == ""
