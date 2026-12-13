from __future__ import annotations

import datetime as dt
from pathlib import Path

from vietlaw.db.enums import DocumentRole, DocumentType, RelationshipType
from vietlaw.ingest.metadata import DocumentMetadata, extract_metadata
from vietlaw.ingest.parser import parse_legal_text

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _meta(text: str) -> DocumentMetadata:
    return extract_metadata(parse_legal_text(text))


def test_labour_code_2019_metadata_from_text() -> None:
    meta = _meta((FIXTURES / "bll2019_excerpt.txt").read_text(encoding="utf-8"))
    assert meta.document_number == "45/2019/QH14"
    assert meta.document_type is DocumentType.BO_LUAT  # the gazette page wrongly says "Nghị quyết"
    assert meta.title == "Bộ luật Lao động"
    assert meta.issuing_authority == "QUỐC HỘI"
    assert meta.promulgation_date is not None
    assert meta.promulgation_date.value == dt.date(2019, 11, 20)
    assert meta.promulgation_date.evidence.location == "closing"
    assert meta.effective_date is not None
    assert meta.effective_date.value == dt.date(2021, 1, 1)
    assert meta.effective_date.evidence.location == "dieu-220"
    replaces = [r for r in meta.relationships if r.relationship_type is RelationshipType.REPLACES]
    assert [(r.target_document_number, r.effective_with_this_document, r.scope) for r in replaces] == [
        ("10/2012/QH13", True, None)
    ]
    assert meta.issues == []


# Clause 2 of Điều 140, Luật Bảo hiểm xã hội 41/2024/QH15 (real text).
SOCIAL_INSURANCE_2024_REPEAL = """\
QUỐC HỘI
Luật số: 41/2024/QH15
LUẬT
BẢO HIỂM XÃ HỘI
Điều 1. Phạm vi điều chỉnh
Nội dung.
Điều 2. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 7 năm 2025.
2. Luật Bảo hiểm xã hội số 58/2014/QH13 đã được sửa đổi, bổ sung một số
điều theo Luật số 84/2015/QH13, Luật số 35/2018/QH14, Bộ luật số
45/2019/QH14 (sau đây gọi chung là Luật số 58/2014/QH13) và Nghị quyết số
93/2015/QH13 ngày 22 tháng 6 năm 2015 của Quốc hội về việc thực hiện chính
sách hưởng bảo hiểm xã hội một lần đối với người lao động hết hiệu lực thi hành
kể từ ngày Luật này có hiệu lực thi hành.
3. Bãi bỏ khoản 2 Điều 17 của Luật Người cao tuổi số 39/2009/QH12.
Luật này được Quốc hội thông qua ngày 29 tháng 6 năm 2024.
"""


def test_repeal_sentence_names_only_the_real_subjects() -> None:
    meta = _meta(SOCIAL_INSURANCE_2024_REPEAL)
    assert meta.effective_date is not None
    assert meta.effective_date.value == dt.date(2025, 7, 1)
    whole = {
        (r.relationship_type, r.target_document_number)
        for r in meta.relationships
        if r.scope is None and r.relationship_type in {RelationshipType.REPLACES, RelationshipType.REPEALS}
    }
    # The amending laws listed after "đã được sửa đổi, bổ sung ... theo" (including the Labour Code
    # 45/2019/QH14) identify the text being repealed; they are not repealed themselves.
    assert whole == {
        (RelationshipType.REPLACES, "58/2014/QH13"),
        (RelationshipType.REPEALS, "93/2015/QH13"),
    }
    partial = [r for r in meta.relationships if r.scope is not None]
    assert [(r.relationship_type, r.target_document_number, r.scope) for r in partial] == [
        (RelationshipType.PARTIALLY_REPEALS, "39/2009/QH12", "khoản 2 Điều 17")
    ]


def test_amending_law_of_a_predecessor_is_a_repeal_not_a_replacement() -> None:
    text = """\
QUỐC HỘI
Luật số: 10/2012/QH13
BỘ LUẬT
Lao động
Điều 1. Hiệu lực thi hành
Bộ luật này có hiệu lực thi hành từ ngày 01 tháng 5 năm 2013. Luật sửa đổi, bổ sung một số điều của Bộ luật lao
động số 84/2007/QH11 hết hiệu lực kể từ ngày Bộ luật này có hiệu lực.
"""
    meta = _meta(text)
    assert meta.title == "Bộ luật Lao động"
    assert [(r.relationship_type, r.target_document_number) for r in meta.relationships] == [
        (RelationshipType.REPEALS, "84/2007/QH11")
    ]


def test_decree_dates_title_and_implements() -> None:
    text = """\
CHÍNH PHỦ
Số: 145/2020/NĐ-CP
Hà Nội, ngày 14 tháng 12 năm 2020
NGHỊ ĐỊNH
Quy định chi tiết và hướng dẫn thi hành một số điều của Bộ luật Lao động về điều kiện lao động
Căn cứ Bộ luật Lao động ngày 20 tháng 11 năm 2019;
Điều 1. Phạm vi
Nội dung.
Điều 2. Hiệu lực thi hành
Nghị định này có hiệu lực thi hành từ ngày 01 tháng 02 năm 2021.
"""
    meta = _meta(text)
    assert meta.document_type is DocumentType.NGHI_DINH
    assert meta.title is not None and meta.title.startswith("Nghị định quy định chi tiết")
    assert meta.promulgation_date is not None and meta.promulgation_date.value == dt.date(2020, 12, 14)
    assert meta.promulgation_date.evidence.location == "header"
    assert meta.effective_date is not None and meta.effective_date.value == dt.date(2021, 2, 1)
    implements = [r for r in meta.relationships if r.relationship_type is RelationshipType.IMPLEMENTS]
    assert [r.target_title for r in implements] == ["Bộ luật Lao động"]


def test_effective_on_signing_is_explicit_not_assumed() -> None:
    base = """\
CHÍNH PHỦ
Số: 1/2021/NĐ-CP
Hà Nội, ngày 05 tháng 01 năm 2021
NGHỊ ĐỊNH
Về thử nghiệm
Điều 1. Hiệu lực thi hành
{effective}
"""
    signed = _meta(base.format(effective="Nghị định này có hiệu lực thi hành kể từ ngày ký."))
    assert signed.effective_on_signing
    assert signed.effective_date is not None and signed.effective_date.value == dt.date(2021, 1, 5)
    # Without any statement, the effective date stays unknown: never copied from the promulgation date.
    unknown = _meta(base.format(effective="Bộ trưởng chịu trách nhiệm thi hành."))
    assert unknown.effective_date is None
    assert "effective date not found" in unknown.issues


def test_partial_effective_dates_are_kept_separately() -> None:
    text = """\
QUỐC HỘI
Luật số: 58/2014/QH13
LUẬT
BẢO HIỂM XÃ HỘI
Điều 1. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2016, trừ quy định tại điểm b khoản 1 Điều 2 của Luật này
thì có hiệu lực thi hành kể từ ngày 01 tháng 01 năm 2018.
"""
    meta = _meta(text)
    assert meta.effective_date is not None and meta.effective_date.value == dt.date(2016, 1, 1)
    assert [d.value for d in meta.partial_effective_dates] == [dt.date(2018, 1, 1)]
    assert meta.document_role is DocumentRole.ORIGINAL


def test_amendment_document_role_and_target() -> None:
    text = """\
QUỐC HỘI
Luật số: 84/2015/QH13
LUẬT
SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA LUẬT BẢO HIỂM XÃ HỘI SỐ 58/2014/QH13
Điều 1. Sửa đổi
Nội dung.
"""
    meta = _meta(text)
    assert meta.document_number == "84/2015/QH13"
    assert meta.document_role is DocumentRole.AMENDMENT
    assert meta.title == "Luật Sửa đổi, bổ sung một số điều của luật bảo hiểm xã hội số 58/2014/QH13"
    amends = [r for r in meta.relationships if r.relationship_type is RelationshipType.AMENDS]
    assert [(r.target_document_number, r.scope) for r in amends] == [("58/2014/QH13", None)]
