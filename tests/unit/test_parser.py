from __future__ import annotations

from pathlib import Path

from vietlaw.db.enums import ProvisionType
from vietlaw.ingest.parser import parse_legal_text

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

# Synthetic document exercising the structural edge cases (not a real law).
SYNTHETIC = """\
QUỐC HỘI
Luật số: 1/2010/QH12
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Quốc hội ban hành Luật Thử nghiệm.
Chương I
QUY ĐỊNH CHUNG
Điều 1. Phạm vi điều chỉnh và đối tượng
áp dụng của Luật
Luật này quy định việc thử nghiệm.
Điều 2. Giải thích từ ngữ
1. Đoạn một kéo dài và bị ngắt
dòng ở giữa câu.
2. Đoạn hai có các điểm:
a) điểm a;
b) điểm b, xem quy định tại
Điều 1. của Luật này;
đ) không phải điểm tiếp theo nên là nội dung;
c) điểm c.
2a. Khoản được bổ sung.
Chương II
QUY ĐỊNH CỤ THỂ
Mục 1
MỤC MỘT
Điều 3. Sửa đổi luật khác
1. Sửa đổi Điều 5 như sau:
“Điều 5. Nội dung mới
1. Khoản mới.”
2. Chương III và Chương IV của Luật này không áp dụng.
Điều 3a. Điều được bổ sung
Nội dung.
Điều 4. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2011.
Luật này đã được Quốc hội khóa XII, kỳ họp thứ 9
thông qua ngày 20 tháng 6 năm 2010.
CHỦ TỊCH QUỐC HỘI
PHỤ LỤC
Danh mục
"""


def test_structure_paths_and_counts() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    paths = [node.path for node in parsed.all_nodes()]
    assert paths == [
        "mo-dau",
        "chuong-i",
        "dieu-1",
        "dieu-2",
        "dieu-2/khoan-1",
        "dieu-2/khoan-2",
        "dieu-2/khoan-2/diem-a",
        "dieu-2/khoan-2/diem-b",
        "dieu-2/khoan-2/diem-c",
        "dieu-2/khoan-2a",
        "chuong-ii",
        "chuong-ii/muc-1",
        "dieu-3",
        "dieu-3/khoan-1",
        "dieu-3/khoan-2",
        "dieu-3a",
        "dieu-4",
    ]
    assert parsed.warnings == []
    assert parsed.header_lines[:2] == ["QUỐC HỘI", "Luật số: 1/2010/QH12"]


def test_wrapped_heading_and_wrapped_lines_are_joined() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    article = parsed.find("dieu-1")
    assert article is not None
    assert article.heading == "Phạm vi điều chỉnh và đối tượng áp dụng của Luật"
    clause = parsed.find("dieu-2/khoan-1")
    assert clause is not None
    assert clause.own_text == "1. Đoạn một kéo dài và bị ngắt dòng ở giữa câu."


def test_cross_reference_and_out_of_order_point_stay_body_text() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    point_b = parsed.find("dieu-2/khoan-2/diem-b")
    assert point_b is not None
    # "Điều 1. của Luật này" at line start is a wrapped reference (numbering goes backwards), and "đ)" does
    # not follow "b)", so both stay inside point b.
    assert "Điều 1. của Luật này" in point_b.own_text
    assert "đ) không phải điểm" in point_b.own_text


def test_quoted_amendment_text_is_not_parsed_as_structure() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    assert parsed.find("dieu-5") is None
    clause = parsed.find("dieu-3/khoan-1")
    assert clause is not None
    assert "“Điều 5. Nội dung mới" in clause.full_text


def test_body_line_starting_with_chuong_is_not_a_chapter() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    chapters = [n.number for n in parsed.all_nodes() if n.provision_type is ProvisionType.CHAPTER]
    assert chapters == ["I", "II"]


def test_closing_and_appendix() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    assert parsed.closing_lines[0].startswith("Luật này đã được Quốc hội")
    # Text after the closing formula belongs to the closing block, appendix included.
    assert "PHỤ LỤC" in parsed.closing_lines


def test_full_text_keeps_markers_in_document_order() -> None:
    parsed = parse_legal_text(SYNTHETIC)
    article = parsed.find("dieu-2")
    assert article is not None
    assert article.full_text.split("\n")[:4] == [
        "Điều 2. Giải thích từ ngữ",
        "1. Đoạn một kéo dài và bị ngắt dòng ở giữa câu.",
        "2. Đoạn hai có các điểm:",
        "a) điểm a;",
    ]


def test_golden_labour_code_excerpt() -> None:
    """Real text of Bộ luật Lao động 2019 (header, Điều 1-3, Điều 109-114, Điều 218-220, closing)."""
    parsed = parse_legal_text((FIXTURES / "bll2019_excerpt.txt").read_text(encoding="utf-8"))
    assert [a.number for a in parsed.articles()] == ["1", "2", "3", "109", "110", "111", "112", "113", "114",
                                                     "218", "219", "220"]  # fmt: skip
    article = parsed.find("dieu-113")
    assert article is not None
    assert article.heading == "Nghỉ hằng năm"
    assert [child.path for child in article.walk()][:5] == [
        "dieu-113",
        "dieu-113/khoan-1",
        "dieu-113/khoan-1/diem-a",
        "dieu-113/khoan-1/diem-b",
        "dieu-113/khoan-1/diem-c",
    ]
    point_a = parsed.find("dieu-113/khoan-1/diem-a")
    assert point_a is not None
    assert point_a.own_text == "a) 12 ngày làm việc đối với người làm công việc trong điều kiện bình thường;"
    assert "CHỦ TỊCH QUỐC HỘI" in parsed.closing_lines
    # The excerpt skips chapters and articles on purpose; the parser reports the gaps instead of failing.
    assert any("jumps to VII" in warning for warning in parsed.warnings)


def test_unbalanced_quote_does_not_hide_later_articles() -> None:
    text = """\
Điều 1. Một
Nội dung có dấu “mở nhưng không bao giờ đóng.
Điều 2. Hai
Nội dung.
Điều 3. Ba
Nội dung.
"""
    parsed = parse_legal_text(text)
    assert [a.number for a in parsed.articles()] == ["1", "2", "3"]
    assert parsed.warnings == ["line 2: unbalanced quotation mark ignored"]


def test_balanced_multiline_quote_is_still_body_text() -> None:
    text = "Điều 1. Sửa đổi\n1. Sửa đổi Điều 2 như sau:\n“Điều 2. Mới\nNội dung mới.”\nĐiều 2. Hiệu lực\nNội dung.\n"
    parsed = parse_legal_text(text)
    assert [(a.number, a.heading) for a in parsed.articles()] == [("1", "Sửa đổi"), ("2", "Hiệu lực")]
    assert parsed.warnings == []


def test_several_appendices_get_distinct_paths() -> None:
    parsed = parse_legal_text("Điều 1. Một\nNội dung.\nPHỤ LỤC I\nA\nPHỤ LỤC II\nB\n")
    appendices = [n.path for n in parsed.all_nodes() if n.provision_type is ProvisionType.APPENDIX]
    assert appendices == ["phu-luc", "phu-luc~2"]
