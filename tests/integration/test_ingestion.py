"""End-to-end ingestion against Postgres, using small synthetic documents (not real laws)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import LegalStatus, RelationshipType, VersionStatus
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService, IngestOutcome, RawInput, RawPart
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources

pytestmark = pytest.mark.integration

OLD_LAW = """\
QUỐC HỘI
Luật số: 1/2010/QH12
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Chương I
QUY ĐỊNH CHUNG
Điều 1. Thời gian nghỉ
Người lao động được nghỉ 12 ngày.
Điều 2. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2011.
Luật này đã được Quốc hội thông qua ngày 20 tháng 6 năm 2010.
"""

NEW_LAW = """\
QUỐC HỘI
Luật số: 2/2020/QH14
LUẬT
THỬ NGHIỆM
Căn cứ Hiến pháp;
Chương I
QUY ĐỊNH CHUNG
Điều 1. Thời gian nghỉ
1. Người lao động được nghỉ 14 ngày.
2. Xem thêm Luật số 1/2010/QH12.
Điều 2. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2021.
2. Luật Thử nghiệm số 1/2010/QH12 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành.
Luật này đã được Quốc hội thông qua ngày 20 tháng 11 năm 2020.
"""

TODAY = dt.date(2026, 11, 23)


def raw_input(text: str, *, hints: dict[str, str] | None = None) -> RawInput:
    part = RawPart(text.encode(), MediaType.TEXT, "law.txt")
    return RawInput(MANUAL_SOURCE_ID, [part], hints=hints or {})


def _service(session: Session, tmp_path: Path) -> IngestionService:
    ensure_default_sources(session)
    return IngestionService(session, RawStore(tmp_path / "raw"), today=TODAY)


def _version(session: Session, version_id: str) -> m.LegalVersion:
    version = session.get(m.LegalVersion, version_id)
    assert version is not None
    return version


def test_ingest_creates_document_version_and_provisions(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    result = service.ingest(raw_input(OLD_LAW), actor="test")
    db_session.commit()

    assert result.outcome is IngestOutcome.CREATED
    assert result.document_id == "doc:manual:1-2010-qh12"
    assert result.version_id == "ver:1-2010-qh12:2011-01-01"
    document = db_session.get(m.LegalDocument, result.document_id)
    assert document is not None
    assert (document.promulgation_date, document.effective_date) == (dt.date(2010, 6, 20), dt.date(2011, 1, 1))
    assert document.raw_uri and (tmp_path / "raw" / document.raw_uri).read_bytes() == OLD_LAW.encode()
    paths = db_session.scalars(
        sa.select(m.LegalProvision.path).where(m.LegalProvision.legal_version_id == result.version_id)
        .order_by(m.LegalProvision.ordinal)
    ).all()  # fmt: skip
    assert paths == ["mo-dau", "chuong-i", "dieu-1", "dieu-2"]
    assert _version(db_session, "ver:1-2010-qh12:2011-01-01").status is VersionStatus.ACTIVE
    actions = db_session.scalars(sa.select(m.AuditLog.action)).all()
    assert actions == ["document.ingested"]


def test_reingesting_identical_content_is_a_no_op(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    service.ingest(raw_input(OLD_LAW), actor="test")
    db_session.commit()
    before = db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalProvision))

    again = service.ingest(raw_input(OLD_LAW.replace("\n", "\r\n")), actor="test")  # line endings don't matter
    db_session.commit()
    assert again.outcome is IngestOutcome.UNCHANGED
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalProvision)) == before


def test_changed_text_under_known_number_is_a_conflict_not_an_overwrite(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    service.ingest(raw_input(OLD_LAW), actor="test")
    db_session.commit()

    changed = service.ingest(raw_input(OLD_LAW.replace("12 ngày", "13 ngày")), actor="test")
    db_session.commit()
    assert changed.outcome is IngestOutcome.CONFLICT
    provision = db_session.get(m.LegalProvision, "ver:1-2010-qh12:2011-01-01#dieu-1")
    assert provision is not None and "12 ngày" in provision.exact_text


@pytest.mark.parametrize("order", ["old_first", "new_first"])
def test_replacement_closes_the_old_version_in_either_order(db_session: Session, tmp_path: Path, order: str) -> None:
    service = _service(db_session, tmp_path)
    texts = [OLD_LAW, NEW_LAW] if order == "old_first" else [NEW_LAW, OLD_LAW]
    for text in texts:
        service.ingest(raw_input(text), actor="test")
        db_session.commit()

    old = _version(db_session, "ver:1-2010-qh12:2011-01-01")
    new = _version(db_session, "ver:2-2020-qh14:2021-01-01")
    assert (old.valid_from, old.valid_to) == (dt.date(2011, 1, 1), dt.date(2021, 1, 1))
    assert (new.valid_from, new.valid_to) == (dt.date(2021, 1, 1), None)

    edge = db_session.scalars(
        sa.select(m.LegalRelationship).where(m.LegalRelationship.relationship_type == RelationshipType.REPLACES)
    ).one()
    assert (edge.source_entity_id, edge.target_entity_id) == ("doc:manual:2-2020-qh14", "work:1-2010-qh12")
    assert edge.effective_date == dt.date(2021, 1, 1)
    assert "hết hiệu lực" in edge.evidence["snippet"]

    statuses = dict(db_session.execute(sa.select(m.LegalDocument.id, m.LegalDocument.status)).all())
    assert statuses == {"doc:manual:1-2010-qh12": LegalStatus.EXPIRED, "doc:manual:2-2020-qh14": LegalStatus.EFFECTIVE}


def test_citations_resolve_against_known_documents(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    service.ingest(raw_input(OLD_LAW), actor="test")
    result = service.ingest(raw_input(NEW_LAW), actor="test")
    db_session.commit()
    citations = db_session.scalars(sa.select(m.Citation).order_by(m.Citation.from_provision_id)).all()
    assert [(c.from_provision_id.split("#")[1], c.target_document_id, c.status.value) for c in citations] == [
        ("dieu-1/khoan-2", "doc:manual:1-2010-qh12", "resolved"),
        ("dieu-2/khoan-2", "doc:manual:1-2010-qh12", "resolved"),
    ]
    assert result.citations == 2


def test_missing_effective_date_is_flagged_without_guessing(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    text = OLD_LAW.replace("Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2011.", "Chính phủ hướng dẫn.")
    result = service.ingest(raw_input(text), actor="test")
    db_session.commit()
    assert result.outcome is IngestOutcome.NEEDS_REVIEW
    assert result.version_id is None
    document = db_session.get(m.LegalDocument, result.document_id)
    assert document is not None
    assert document.needs_review and document.effective_date is None
    assert document.promulgation_date == dt.date(2010, 6, 20)  # known, but never used as the effective date
    assert db_session.scalar(sa.select(sa.func.count()).select_from(m.LegalVersion)) == 0


def test_source_hint_conflicts_are_recorded_and_text_wins(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    hints = {"document_type": "Nghị quyết", "effective_date": "20/06/2010", "document_number": "1/2010/QH12"}
    result = service.ingest(raw_input(OLD_LAW, hints=hints), actor="test")
    db_session.commit()
    document = db_session.get(m.LegalDocument, result.document_id)
    assert document is not None
    assert document.effective_date == dt.date(2011, 1, 1)
    assert document.extra["source_hints"] == hints
    assert any("source says type 'Nghị quyết'" in issue for issue in document.extra["issues"])
    assert any("source says effective 2010-06-20" in issue for issue in document.extra["issues"])
    # A wrong source page says nothing about our reading of the text.
    assert _version(db_session, "ver:1-2010-qh12:2011-01-01").status is VersionStatus.ACTIVE


def test_unidentified_document_is_kept_for_review(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    result = service.ingest(raw_input("Một văn bản không có số hiệu.\nĐiều 1. Nội dung\nVăn bản."), actor="test")
    db_session.commit()
    assert result.outcome is IngestOutcome.NEEDS_REVIEW
    assert result.document_id is not None and ":unidentified:" in result.document_id
    document = db_session.get(m.LegalDocument, result.document_id)
    assert document is not None and document.needs_review and document.legal_work_id is None


def test_conflicting_closure_dates_are_flagged_not_overwritten(db_session: Session, tmp_path: Path) -> None:
    service = _service(db_session, tmp_path)
    service.ingest(raw_input(OLD_LAW), actor="test")
    service.ingest(raw_input(NEW_LAW), actor="test")  # closes the old version on 2021-01-01
    # A third (synthetic) document claims the old law ended earlier, in 2019.
    other = (
        NEW_LAW.replace("2/2020/QH14", "3/2018/QH14")
        .replace("LUẬT\nTHỬ NGHIỆM", "LUẬT\nKHÁC")
        .replace("01 tháng 01 năm 2021", "01 tháng 01 năm 2019")
    )
    service.ingest(raw_input(other), actor="test")
    db_session.commit()

    old = _version(db_session, "ver:1-2010-qh12:2011-01-01")
    assert old.valid_to == dt.date(2021, 1, 1)  # the first closure is kept
    assert old.status is VersionStatus.NEEDS_REVIEW
    conflicts = db_session.scalars(sa.select(m.AuditLog).where(m.AuditLog.action == "version.closure_conflict")).all()
    assert [(c.details["existing_valid_to"], c.details["valid_to"]) for c in conflicts] == [
        ("2021-01-01", "2019-01-01")
    ]
