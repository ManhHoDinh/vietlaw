from __future__ import annotations

from pathlib import Path

import pytest

from vietlaw.ingest.extract import (
    MediaType,
    UnsupportedFormatError,
    extract_text,
    media_type_for,
    repair_hyphen_glyphs,
    repair_split_document_numbers,
    repair_split_syllables,
)
from vietlaw.ingest.text import content_hash, normalize_text, slugify, strip_accents

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_normalize_unifies_unicode_whitespace_and_eth() -> None:
    decomposed = "Người"  # "Người" in NFD
    assert normalize_text(f"  {decomposed} lao\tđộng \r\n\r\n\r\nÐiều 1 ") == "Người lao động\n\nĐiều 1"


def test_content_hash_ignores_wrapping_but_not_wording() -> None:
    assert content_hash("Người lao động\nđược nghỉ") == content_hash("Người lao động được  nghỉ")
    assert content_hash("được nghỉ 12 ngày") != content_hash("được nghỉ 14 ngày")


def test_slug_and_accent_stripping() -> None:
    assert slugify("45/2019/QH14") == "45-2019-qh14"
    assert slugify("145/2020/NĐ-CP") == "145-2020-nd-cp"
    assert strip_accents("Đường Hồ Chí Minh") == "Duong Ho Chi Minh"


@pytest.mark.parametrize(
    ("broken", "fixed"),
    [
        ("ng ười lao động", "người lao động"),  # bare consonant onset is never a word
        ("tr ường h ợp", "trường hợp"),
        ("(ng ười, tr ường", "(người, trường"),  # punctuation around the pair is kept
    ],
)
def test_split_syllables_are_merged(broken: str, fixed: str) -> None:
    assert repair_split_syllables(broken)[0] == fixed


def test_split_syllable_needs_corpus_support_when_left_part_is_a_word() -> None:
    # "thu ận" -> "thuận" only because "thuận" occurs intact elsewhere in the document.
    assert repair_split_syllables("thỏa thu ận; thỏa thuận")[0] == "thỏa thuận; thỏa thuận"
    assert repair_split_syllables("thỏa thu ận")[0] == "thỏa thu ận"


@pytest.mark.parametrize("text", ["cho ăn", "và ước mơ", "lợi ích", "bản án", "Tòa án", "100 ạ"])
def test_real_word_pairs_are_never_merged(text: str) -> None:
    assert repair_split_syllables(text) == (text, 0)


def test_hyphen_glyphs_are_repaired_only_when_text_has_no_hyphens() -> None:
    broken = "Bộ Lao động ộ Thương binh ộ Xã hội; Độc lập Ị Tự do Ị Hạnh phúc; ngày 05ộ08ộ2012"
    fixed, count = repair_hyphen_glyphs(broken)
    assert fixed == "Bộ Lao động - Thương binh - Xã hội; Độc lập - Tự do - Hạnh phúc; ngày 05-08-2012"
    assert count == 6
    # A document that already has real hyphens is left alone.
    assert repair_hyphen_glyphs("a - b ộ c ộ d ộ e")[1] == 0


def test_split_document_numbers_are_joined() -> None:
    assert repair_split_document_numbers("Nghị định số 122/2020/N Đ-CP ngày")[0] == "Nghị định số 122/2020/NĐ-CP ngày"


def test_raw_gazette_pages_are_cleaned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real PDF text of three pages of the 2019 Labour Code, with headers and broken syllables."""
    raw = (FIXTURES / "bll2019_raw_pages.txt").read_text(encoding="utf-8")
    assert "CÔNG BÁO/Số 993 + 994" in raw
    assert "vi ệc" in raw or "ng ười" in raw

    import vietlaw.ingest.extract as extract

    class _Page:
        def __init__(self, text: str) -> None:
            self.text = text

        def extract_text(self) -> str:
            return self.text

    class _Reader:
        def __init__(self, _stream: object) -> None:
            self.pages = [_Page(raw)]

    monkeypatch.setattr("pypdf.PdfReader", _Reader)
    result = extract.extract_text(b"%PDF", MediaType.PDF)
    assert "CÔNG BÁO" not in result.text
    assert "Người lao động làm việc đủ 12 tháng" in result.text
    assert result.repairs["page_headers_removed"] == 2
    assert result.repairs["split_syllables_merged"] > 10


def test_html_and_text_extraction_keep_line_structure() -> None:
    html = "<html><script>alert(1)</script><p>Điều 1. Phạm vi</p><div>1. Nội dung</div></html>".encode()
    assert extract_text(html, MediaType.HTML).text == "Điều 1. Phạm vi\n\n1. Nội dung"
    assert extract_text("﻿Điều 1.\r\nA".encode(), MediaType.TEXT).text == "Điều 1.\nA"


def test_media_type_detection() -> None:
    assert media_type_for("x.PDF") is MediaType.PDF
    assert media_type_for("x.bin", "application/pdf; charset=utf-8") is MediaType.PDF
    with pytest.raises(UnsupportedFormatError):
        media_type_for("legacy.doc")


def test_docx_header_table_is_read_in_body_order() -> None:
    import io

    import docx

    from vietlaw.ingest.extract import MediaType, extract_text

    document = docx.Document()
    header = document.add_table(rows=2, cols=2)
    header.cell(0, 0).text = "QUỐC HỘI"
    header.cell(0, 1).text = "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"
    header.cell(1, 0).text = "Luật số: 24/2026/QH16"
    header.cell(1, 1).text = "Hà Nội, ngày 24 tháng 8 năm 2026"
    merged = document.add_table(rows=1, cols=2)
    merged.cell(0, 0).merge(merged.cell(0, 1)).text = "Một ô gộp"
    document.add_paragraph("LUẬT")
    document.add_paragraph("Điều 1. Phạm vi điều chỉnh")
    buffer = io.BytesIO()
    document.save(buffer)

    lines = extract_text(buffer.getvalue(), MediaType.DOCX).text.split("\n")
    assert lines[:4] == [
        "QUỐC HỘI", "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", "Luật số: 24/2026/QH16", "Hà Nội, ngày 24 tháng 8 năm 2026",
    ]  # fmt: skip
    assert lines.count("Một ô gộp") == 1
    assert lines[-2:] == ["LUẬT", "Điều 1. Phạm vi điều chỉnh"]


def test_docx_word_auto_numbering_is_rendered() -> None:
    """Gazette DOCX files number articles and clauses with Word lists ("Điều %1.", "%1."), not typed text."""
    import io

    import docx
    from docx.oxml import parse_xml

    from vietlaw.ingest.extract import MediaType, extract_text

    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    document = docx.Document()
    numbering = document.part.numbering_part.element
    numbering.insert(0, parse_xml(
        f'<w:abstractNum {w} w:abstractNumId="90">'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="Điều %1."/></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%2."/></w:lvl>'
        '<w:lvl w:ilvl="2"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/><w:lvlText w:val="%3)"/></w:lvl>'
        "</w:abstractNum>"
    ))  # fmt: skip
    numbering.append(parse_xml(f'<w:num {w} w:numId="90"><w:abstractNumId w:val="90"/></w:num>'))
    numbering.append(parse_xml(
        f'<w:num {w} w:numId="91"><w:abstractNumId w:val="90"/>'
        '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="7"/></w:lvlOverride></w:num>'
    ))  # fmt: skip

    def numbered(text: str, num_id: int, level: int) -> None:
        paragraph = document.add_paragraph(text)
        paragraph._p.get_or_add_pPr().append(  # pyright: ignore[reportPrivateUsage]
            parse_xml(f'<w:numPr {w}><w:ilvl w:val="{level}"/><w:numId w:val="{num_id}"/></w:numPr>')
        )

    numbered("Phạm vi điều chỉnh", 90, 0)
    numbered("Luật này quy định về thử nghiệm.", 90, 1)
    numbered("Các trường hợp sau:", 90, 1)
    numbered("trường hợp thứ nhất;", 90, 2)
    numbered("trường hợp thứ hai.", 90, 2)
    numbered("Đối tượng áp dụng", 90, 0)
    numbered("Khoản đầu của điều hai.", 90, 1)  # restarts at 1 under the new article
    document.add_paragraph("Đoạn không đánh số.")
    numbered("Hiệu lực thi hành", 91, 0)  # a new instance with a start override
    document.add_paragraph("Mục danh sách", style="List Number")  # numbering inherited from the style
    buffer = io.BytesIO()
    document.save(buffer)

    lines = [line for line in extract_text(buffer.getvalue(), MediaType.DOCX).text.split("\n") if line]
    assert lines[:9] == [
        "Điều 1. Phạm vi điều chỉnh",
        "1. Luật này quy định về thử nghiệm.",
        "2. Các trường hợp sau:",
        "a) trường hợp thứ nhất;",
        "b) trường hợp thứ hai.",
        "Điều 2. Đối tượng áp dụng",
        "1. Khoản đầu của điều hai.",
        "Đoạn không đánh số.",
        "Điều 7. Hiệu lực thi hành",
    ]
    assert lines[9] == "1. Mục danh sách"
