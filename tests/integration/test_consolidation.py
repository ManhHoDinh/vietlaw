"""Consolidated versions built from amending laws: instructions applied, split dates, failures put under review,
and the resolver no longer reporting merged amendments as missing."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import TODAY, raw_input
from vietlaw.db import models as m
from vietlaw.db.enums import DocumentRole, VersionStatus
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService
from vietlaw.legal.versions import resolve_version
from vietlaw.sources.registry import ensure_default_sources

pytestmark = pytest.mark.integration

BASE_LAW = """\
QUỐC HỘI
Luật số: 3/2015/QH13
LUẬT
THỬ NGHIỆM HỢP NHẤT
Căn cứ Hiến pháp;
Chương I
QUY ĐỊNH CHUNG
Điều 1. Phạm vi điều chỉnh
Luật này quy định về chế độ nghỉ của người lao động.
Điều 2. Thời gian nghỉ
1. Người lao động được nghỉ 12 ngày làm việc mỗi năm.
2. Người lao động làm nghề nặng nhọc được nghỉ thêm:
a) 02 ngày đối với nghề nặng nhọc;
b) 04 ngày đối với nghề đặc biệt nặng nhọc.
3. Người sử dụng lao động phải lập kế hoạch nghỉ hằng năm.
Điều 3. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2016.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2015.
"""

AMENDING_LAW = """\
QUỐC HỘI
Luật số: 4/2026/QH15
LUẬT
SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA LUẬT THỬ NGHIỆM HỢP NHẤT
Căn cứ Hiến pháp;
Quốc hội ban hành Luật sửa đổi, bổ sung một số điều của Luật Thử nghiệm hợp nhất số 3/2015/QH13.
Điều 1. Sửa đổi, bổ sung một số điều của Luật Thử nghiệm hợp nhất
1. Sửa đổi, bổ sung khoản 1 Điều 2 như sau:
“1. Người lao động được nghỉ 14 ngày làm việc mỗi năm.”.
2. Bổ sung một số điểm, khoản của Điều 2 như sau:
a) Bổ sung điểm c vào sau điểm b khoản 2 như sau:
“c) 06 ngày đối với nghề có yếu tố nguy hiểm.”;
b) Bổ sung khoản 2a vào sau khoản 2 như sau:
“2a. Người lao động chưa thành niên được nghỉ thêm 02 ngày.”.
3. Bãi bỏ khoản 3 Điều 2.
4. Thay thế cụm từ “chế độ nghỉ” bằng cụm từ “chế độ nghỉ hằng năm” tại Điều 1.
5. Bổ sung Điều 2a vào sau Điều 2 như sau:
“Điều 2a. Nghỉ bù
Người lao động được nghỉ bù khi làm việc vào ngày nghỉ hằng năm.”.
Điều 2. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 7 năm 2027, trừ quy định tại khoản 2 Điều này.
2. Khoản 1 Điều 1 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027.
Luật này đã được Quốc hội thông qua ngày 24 tháng 8 năm 2026.
"""

FLAWED_AMENDMENT = """\
QUỐC HỘI
Luật số: 5/2027/QH15
LUẬT
SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA LUẬT THỬ NGHIỆM HỢP NHẤT
Căn cứ Hiến pháp;
Quốc hội ban hành Luật sửa đổi, bổ sung một số điều của Luật Thử nghiệm hợp nhất số 3/2015/QH13.
Điều 1. Sửa đổi, bổ sung một số điều của Luật Thử nghiệm hợp nhất
1. Bãi bỏ khoản 9 Điều 2.
2. Thay thế Phụ lục I bằng Phụ lục ban hành kèm theo Luật này.
3. Sửa đổi, bổ sung điểm a khoản 2 Điều 2 như sau:
“a) 03 ngày đối với nghề nặng nhọc;”.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2028.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2027.
"""

BASE = "ver:3-2015-qh13:2016-01-01"
EARLY = "ver:3-2015-qh13:2027-01-01"
MAIN = "ver:3-2015-qh13:2027-07-01"


def _ingest(session: Session, tmp_path: Path, *texts: str) -> IngestionService:
    ensure_default_sources(session)
    service = IngestionService(session, RawStore(tmp_path / "raw"), today=TODAY)
    for text in texts:
        service.ingest(raw_input(text), actor="test")
    session.commit()
    return service


def _text(session: Session, version_id: str, path: str) -> str | None:
    provision = session.get(m.LegalProvision, f"{version_id}#{path}")
    return provision.exact_text if provision else None


def test_amending_law_builds_consolidated_versions(db_session: Session, tmp_path: Path) -> None:
    _ingest(db_session, tmp_path, BASE_LAW, AMENDING_LAW)

    versions = {
        v.id: v
        for v in db_session.scalars(sa.select(m.LegalVersion).where(m.LegalVersion.legal_work_id == "work:3-2015-qh13"))
    }
    assert set(versions) == {BASE, EARLY, MAIN}
    # One version per effective date of the instructions, chained without gaps.
    assert versions[BASE].valid_to == dt.date(2027, 1, 1)
    assert (versions[EARLY].valid_from, versions[EARLY].valid_to) == (dt.date(2027, 1, 1), dt.date(2027, 7, 1))
    assert (versions[MAIN].valid_from, versions[MAIN].valid_to) == (dt.date(2027, 7, 1), None)
    assert versions[EARLY].status is versions[MAIN].status is VersionStatus.ACTIVE

    # From 01/01/2027 only khoản 1 Điều 1 of the amending law applies: 14 days, nothing else changed yet.
    assert _text(db_session, EARLY, "dieu-2/khoan-1") == "1. Người lao động được nghỉ 14 ngày làm việc mỗi năm."
    assert _text(db_session, EARLY, "dieu-2/khoan-3") is not None
    assert _text(db_session, EARLY, "dieu-2a") is None

    assert _text(db_session, MAIN, "dieu-2") == (
        "Điều 2. Thời gian nghỉ\n"
        "1. Người lao động được nghỉ 14 ngày làm việc mỗi năm.\n"
        "2. Người lao động làm nghề nặng nhọc được nghỉ thêm:\n"
        "a) 02 ngày đối với nghề nặng nhọc;\n"
        "b) 04 ngày đối với nghề đặc biệt nặng nhọc.\n"
        "c) 06 ngày đối với nghề có yếu tố nguy hiểm.\n"
        "2a. Người lao động chưa thành niên được nghỉ thêm 02 ngày."
    )
    assert _text(db_session, MAIN, "dieu-2/khoan-3") is None  # repealed
    assert _text(db_session, MAIN, "dieu-1") == (
        "Điều 1. Phạm vi điều chỉnh\nLuật này quy định về chế độ nghỉ hằng năm của người lao động."
    )
    assert _text(db_session, MAIN, "dieu-2a") == (
        "Điều 2a. Nghỉ bù\nNgười lao động được nghỉ bù khi làm việc vào ngày nghỉ hằng năm."
    )
    order = db_session.scalars(
        sa.select(m.LegalProvision.path)
        .where(m.LegalProvision.legal_version_id == MAIN, m.LegalProvision.provision_type == "article")
        .order_by(m.LegalProvision.ordinal)
    ).all()
    assert order == ["dieu-1", "dieu-2", "dieu-2a", "dieu-3"]
    article = db_session.get_one(m.LegalProvision, f"{MAIN}#dieu-2a")
    assert article.parent_provision_id == f"{MAIN}#chuong-i"

    # Provenance: unchanged text points at the original law, new text at the amending law and instruction.
    assert db_session.get_one(m.LegalProvision, f"{MAIN}#dieu-3").provenance["document_id"] == "doc:manual:3-2015-qh13"
    inserted = db_session.get_one(m.LegalProvision, f"{MAIN}#dieu-2/khoan-2/diem-c").provenance
    assert inserted["document_id"] == "doc:manual:4-2026-qh15" and inserted["instruction"] == "dieu-1/khoan-2/diem-a"
    sources = db_session.execute(
        sa.select(m.LegalVersionDocument.legal_document_id, m.LegalVersionDocument.role)
        .where(m.LegalVersionDocument.legal_version_id == MAIN)
        .order_by(m.LegalVersionDocument.ordinal)
    ).all()
    assert [tuple(row) for row in sources] == [
        ("doc:manual:3-2015-qh13", DocumentRole.ORIGINAL),
        ("doc:manual:4-2026-qh15", DocumentRole.AMENDMENT),
    ]

    # The resolver picks the consolidated text and no longer warns that the amendment is missing from it.
    work = db_session.get_one(m.LegalWork, "work:3-2015-qh13")
    resolution = resolve_version(db_session, work, dt.date(2027, 8, 1))
    assert resolution.version is not None and resolution.version.id == MAIN
    assert not any("may not include this change" in note for note in resolution.uncertainties)
    assert resolve_version(db_session, work, dt.date(2026, 12, 31)).version.id == BASE  # type: ignore[union-attr]


def test_instructions_that_cannot_be_applied_put_the_version_under_review(db_session: Session, tmp_path: Path) -> None:
    service = _ingest(db_session, tmp_path, BASE_LAW, AMENDING_LAW)
    result = service.ingest(raw_input(FLAWED_AMENDMENT), actor="test")
    db_session.commit()

    flawed = "ver:3-2015-qh13:2028-01-01"
    assert [item.version_id for item in result.consolidated] == [flawed]
    assert MAIN in result.closed_versions
    version = db_session.get_one(m.LegalVersion, flawed)
    assert version.status is VersionStatus.NEEDS_REVIEW and version.resolution_confidence < 1
    [record] = [item for item in version.version_evidence if item["kind"] == "consolidation"]
    assert [item["instruction"] for item in record["applied"]] == ["dieu-1/khoan-3"]
    problems = {item["instruction"]: item["problem"] for item in record["failed"]}
    assert set(problems) == {"dieu-1/khoan-1", "dieu-1/khoan-2"}
    assert "dieu-2/khoan-9" in problems["dieu-1/khoan-1"]
    assert _text(db_session, flawed, "dieu-2/khoan-2/diem-a") == "a) 03 ngày đối với nghề nặng nhọc;"
    assert any("not applied" in issue for issue in result.issues)

    # Re-ingesting the same text changes nothing.
    again = service.ingest(raw_input(FLAWED_AMENDMENT), actor="test")
    assert again.outcome.value == "unchanged"
