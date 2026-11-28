"""Version resolution, alignment and comparison against Postgres, on the synthetic laws from test_ingestion
(Luật 1/2010 replaced by Luật 2/2020 on 2021-01-01) plus a hand-built second version of the newer law."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.integration.test_ingestion import NEW_LAW, OLD_LAW, TODAY, raw_input
from vietlaw.agent.ledger import EvidenceLedger, EvidenceRecord
from vietlaw.agent.schemas import AnswerStatus, BasisRole, KeyPoint, LegalAnswer, LegalBasis
from vietlaw.agent.verifier import verify_answer
from vietlaw.api.deps import get_db
from vietlaw.api.main import create_app
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType, VersionStatus
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import IngestionService
from vietlaw.ingest.text import content_hash
from vietlaw.legal.alignment import MatchMethod
from vietlaw.legal.compare import (
    ChangeStatus,
    ComparisonError,
    NotFoundError,
    align_versions,
    compare_provisions,
    find_counterpart,
)
from vietlaw.legal.textdiff import ChangeCategory
from vietlaw.legal.versions import ResolutionStatus, find_work, next_versions, previous_versions, resolve_version
from vietlaw.sources.registry import ensure_default_sources

pytestmark = pytest.mark.integration

OLD_VERSION = "ver:1-2010-qh12:2011-01-01"
NEW_VERSION = "ver:2-2020-qh14:2021-01-01"
AMENDED_VERSION = "ver:2-2020-qh14:2023-01-01"


@pytest.fixture
def corpus(db_session: Session, tmp_path: Path) -> Session:
    ensure_default_sources(db_session)
    service = IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY)
    service.ingest(raw_input(OLD_LAW), actor="test")
    service.ingest(raw_input(NEW_LAW), actor="test")
    db_session.commit()
    return db_session


def _work(session: Session, reference: str) -> m.LegalWork:
    work = find_work(session, reference)
    assert work is not None
    return work


def _add_amended_version(session: Session) -> None:
    """A later version of Luật 2/2020: khoản 1 of Điều 1 changed, khoản 2 kept, khoản 3 added."""
    current = session.get(m.LegalVersion, NEW_VERSION)
    assert current is not None
    current.valid_to = dt.date(2023, 1, 1)
    session.add(
        m.LegalVersion(
            id=AMENDED_VERSION, legal_work_id=current.legal_work_id, valid_from=dt.date(2023, 1, 1),
            status=VersionStatus.NEEDS_REVIEW, resolution_confidence=0.7,
        )
    )  # fmt: skip
    session.flush()
    clauses = [
        ("khoan-1", "1", "1. Người lao động được nghỉ 16 ngày."),
        ("khoan-2", "2", "2. Xem thêm Luật số 1/2010/QH12."),
        ("khoan-3", "3", "3. Người sử dụng lao động phải thông báo lịch nghỉ."),
    ]
    article_text = "Điều 1. Thời gian nghỉ\n" + "\n".join(text for _, _, text in clauses)
    article_id = f"{AMENDED_VERSION}#dieu-1"
    session.add(
        m.LegalProvision(
            id=article_id, legal_version_id=AMENDED_VERSION, provision_type=ProvisionType.ARTICLE,
            provision_number="1", path="dieu-1", ordinal=1, heading="Thời gian nghỉ", exact_text=article_text,
            content_hash=content_hash(article_text),
        )
    )  # fmt: skip
    session.flush()
    for ordinal, (segment, number, text) in enumerate(clauses, start=2):
        session.add(
            m.LegalProvision(
                id=f"{article_id}/{segment}", legal_version_id=AMENDED_VERSION, parent_provision_id=article_id,
                provision_type=ProvisionType.CLAUSE, provision_number=number, path=f"dieu-1/{segment}",
                ordinal=ordinal, exact_text=text, content_hash=content_hash(text),
            )
        )  # fmt: skip
    session.commit()


# --- version resolution ---------------------------------------------------------------------------------------


def test_law_not_yet_effective_points_to_the_law_it_replaced(corpus: Session) -> None:
    resolution = resolve_version(corpus, _work(corpus, "2/2020/QH14"), dt.date(2020, 6, 1))

    assert resolution.status is ResolutionStatus.NOT_YET_EFFECTIVE and resolution.version is None
    assert "2021-01-01" in resolution.explanation
    assert [(e.kind, e.location, e.date) for e in resolution.evidence] == [
        ("effective_date", "dieu-2", dt.date(2021, 1, 1))
    ]
    [predecessor] = resolution.related
    assert (predecessor.relation, predecessor.work_id, predecessor.relationship) == (
        "predecessor", "work:1-2010-qh12", "replaces",
    )  # fmt: skip
    assert predecessor.version_in_force is not None and predecessor.version_in_force.id == OLD_VERSION
    assert resolution.uncertainties == []


def test_replaced_law_cites_the_replacing_clause_as_evidence(corpus: Session) -> None:
    work = _work(corpus, "work:1-2010-qh12")
    in_2020 = resolve_version(corpus, work, dt.date(2020, 6, 1))
    assert in_2020.status is ResolutionStatus.IN_FORCE
    assert in_2020.version is not None and in_2020.version.id == OLD_VERSION

    today = resolve_version(corpus, work, TODAY)
    assert today.status is ResolutionStatus.NO_LONGER_IN_FORCE and today.version is None
    kinds = {(e.kind, e.document_id) for e in today.evidence}
    assert ("replaces", "doc:manual:2-2020-qh14") in kinds and ("effective_date", "doc:manual:1-2010-qh12") in kinds
    [successor] = today.related
    assert successor.relation == "successor" and successor.version_in_force is not None
    assert successor.version_in_force.id == NEW_VERSION

    before = resolve_version(corpus, work, dt.date(2010, 12, 31))
    assert before.status is ResolutionStatus.NOT_YET_EFFECTIVE


def test_unreviewed_version_is_reported_as_uncertain(corpus: Session) -> None:
    _add_amended_version(corpus)
    resolution = resolve_version(corpus, _work(corpus, "2/2020/QH14"), TODAY)

    assert resolution.version is not None and resolution.version.id == AMENDED_VERSION
    assert [v.id for v in resolution.candidates] == [NEW_VERSION, AMENDED_VERSION]
    notes = " ".join(resolution.uncertainties)
    assert "needs_review" in notes and "0.70" in notes and "No evidence is stored" in notes


def test_neighbouring_versions_cross_work_and_same_work(corpus: Session) -> None:
    old, new = corpus.get(m.LegalVersion, OLD_VERSION), corpus.get(m.LegalVersion, NEW_VERSION)
    assert old is not None and new is not None
    assert [v.id for v in previous_versions(corpus, new)] == [OLD_VERSION]
    assert [v.id for v in next_versions(corpus, old)] == [NEW_VERSION]
    assert previous_versions(corpus, old) == [] and next_versions(corpus, new) == []

    _add_amended_version(corpus)
    amended = corpus.get(m.LegalVersion, AMENDED_VERSION)
    assert amended is not None
    assert [v.id for v in previous_versions(corpus, amended)] == [NEW_VERSION]
    assert [v.id for v in next_versions(corpus, new)] == [AMENDED_VERSION]


# --- alignment and comparison ---------------------------------------------------------------------------------


def test_counterpart_across_a_replacing_law(corpus: Session) -> None:
    found = find_counterpart(corpus, f"{NEW_VERSION}#dieu-1", "previous")
    assert found.target_version is not None and found.target_version.id == OLD_VERSION
    assert found.match is not None and found.match.provision_id == f"{OLD_VERSION}#dieu-1"
    assert found.pairing is not None and found.pairing.method is MatchMethod.SIMILAR_TEXT

    forward = find_counterpart(corpus, f"{OLD_VERSION}#dieu-1", "next")
    assert forward.match is not None and forward.match.provision_id == f"{NEW_VERSION}#dieu-1"

    # The old article has no clauses: the clause's counterpart is the enclosing article, and the note says so.
    clause = find_counterpart(corpus, f"{NEW_VERSION}#dieu-1/khoan-1", "previous")
    assert clause.match is not None and clause.match.provision_id == f"{OLD_VERSION}#dieu-1"
    assert any("enclosing provision" in note for note in clause.notes)

    nothing = find_counterpart(corpus, f"{OLD_VERSION}#dieu-1", "previous")
    assert nothing.match is None and nothing.target_version is None and "No earlier version" in nothing.notes[0]


def test_counterpart_rejects_what_it_cannot_compare(corpus: Session) -> None:
    with pytest.raises(NotFoundError):
        find_counterpart(corpus, "ver:none#dieu-1")
    with pytest.raises(ComparisonError, match="chapter"):
        find_counterpart(corpus, f"{NEW_VERSION}#chuong-i")
    with pytest.raises(ComparisonError, match="own version"):
        find_counterpart(corpus, f"{NEW_VERSION}#dieu-1", target_version_id=NEW_VERSION)


def test_compare_provisions_across_works(corpus: Session) -> None:
    result = compare_provisions(corpus, f"{OLD_VERSION}#dieu-1", f"{NEW_VERSION}#dieu-1")

    assert result.status is ChangeStatus.MODIFIED and result.pairing is None
    assert result.old is not None and result.old.valid_to == dt.date(2021, 1, 1)
    assert result.new is not None and result.new.citation == "Điều 1 Luật Thử nghiệm (2/2020/QH14)"
    assert " ".join(s.old for s in result.segments if s.old) == " ".join(result.old.text.split())
    assert " ".join(s.new for s in result.segments if s.new) == " ".join(result.new.text.split())
    deadline = next(s for s in result.classification.signals if s.category is ChangeCategory.CHANGED_DEADLINE)
    assert deadline.basis == "12 ngày → 14 ngày"
    assert [(c.status, c.new.path if c.new else None) for c in result.children] == [
        (ChangeStatus.ADDED, "dieu-1/khoan-1"),
        (ChangeStatus.ADDED, "dieu-1/khoan-2"),
    ]

    renumbered = compare_provisions(corpus, f"{OLD_VERSION}#dieu-2", f"{OLD_VERSION}#dieu-2")
    assert renumbered.similarity == 1.0

    same = compare_provisions(corpus, f"{NEW_VERSION}#dieu-1", f"{NEW_VERSION}#dieu-1")
    assert same.status is ChangeStatus.IDENTICAL and same.similarity == 1.0
    assert all(child.status is ChangeStatus.IDENTICAL for child in same.children)


def test_compare_provisions_within_one_work_pairs_clauses_by_number(corpus: Session) -> None:
    _add_amended_version(corpus)
    result = compare_provisions(corpus, f"{NEW_VERSION}#dieu-1", f"{AMENDED_VERSION}#dieu-1")

    summary = [
        (
            c.status,
            c.old.path if c.old else None,
            c.new.path if c.new else None,
            c.pairing.method if c.pairing else None,
        )
        for c in result.children
    ]
    assert summary == [
        (ChangeStatus.MODIFIED, "dieu-1/khoan-1", "dieu-1/khoan-1", MatchMethod.SAME_NUMBER),
        (ChangeStatus.IDENTICAL, "dieu-1/khoan-2", "dieu-1/khoan-2", MatchMethod.IDENTICAL_TEXT),
        (ChangeStatus.ADDED, None, "dieu-1/khoan-3", None),
    ]
    changed, _, added = result.children
    assert [s.basis for s in changed.classification.signals] == ["14 ngày → 16 ngày"]
    assert ChangeCategory.ADDED_OBLIGATION in {s.category for s in added.classification.signals}

    backwards = compare_provisions(corpus, f"{AMENDED_VERSION}#dieu-1", f"{NEW_VERSION}#dieu-1")
    assert [c.status for c in backwards.children] == [
        ChangeStatus.MODIFIED, ChangeStatus.IDENTICAL, ChangeStatus.REMOVED,
    ]  # fmt: skip

    found = find_counterpart(corpus, f"{AMENDED_VERSION}#dieu-1/khoan-1", "previous")
    assert found.match is not None and found.match.provision_id == f"{NEW_VERSION}#dieu-1/khoan-1"
    assert found.pairing is not None and found.pairing.method is MatchMethod.SAME_NUMBER

    forward = find_counterpart(corpus, f"{NEW_VERSION}#dieu-1/khoan-2", "next")
    assert forward.match is not None and forward.match.provision_id == f"{AMENDED_VERSION}#dieu-1/khoan-2"
    assert forward.pairing is not None and forward.pairing.method is MatchMethod.IDENTICAL_TEXT
    gone = find_counterpart(corpus, f"{AMENDED_VERSION}#dieu-1/khoan-3", "previous")
    assert gone.match is not None and gone.match.provision_id == f"{NEW_VERSION}#dieu-1"  # enclosing article only
    assert any("enclosing provision" in note for note in gone.notes)


def test_align_versions(corpus: Session) -> None:
    alignment = align_versions(corpus, OLD_VERSION, NEW_VERSION)
    assert not alignment.same_work
    pairs = {(p.old.path if p.old else None, p.new.path if p.new else None) for p in alignment.pairs}
    assert pairs == {("dieu-1", "dieu-1"), ("dieu-2", "dieu-2")}
    assert alignment.counts()["modified"] == 2 and alignment.counts()["identical"] == 0
    with pytest.raises(NotFoundError):
        align_versions(corpus, OLD_VERSION, "ver:none")


def test_oversized_alignment_is_refused(corpus: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vietlaw.legal.compare.MAX_ALIGNMENT_PAIRS", 3)  # the test laws have 2 x 2 articles
    with pytest.raises(ComparisonError, match="too many provisions"):
        align_versions(corpus, OLD_VERSION, NEW_VERSION)
    with pytest.raises(ComparisonError, match="too many provisions"):
        find_counterpart(corpus, f"{NEW_VERSION}#dieu-1", "previous")


# --- API ------------------------------------------------------------------------------------------------------


@pytest.fixture
def client(corpus: Session) -> Iterator[TestClient]:
    app = create_app(Settings(_env_file=None), health_checks=[])  # pyright: ignore[reportCallIssue]

    def override_db() -> Iterator[Session]:
        yield corpus

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


def test_resolve_endpoint(client: TestClient) -> None:
    body = client.get("/versions/resolve", params={"work": "2/2020/QH14", "as_of": "2020-06-01"}).json()
    assert body["status"] == "not_yet_effective" and body["version"] is None
    assert body["related"][0]["version_in_force"]["id"] == OLD_VERSION
    assert body["evidence"][0]["kind"] == "effective_date"

    current = client.get("/versions/resolve", params={"work": "work:2-2020-qh14", "as_of": "2021-01-01"}).json()
    assert current["status"] == "in_force" and current["version"]["id"] == NEW_VERSION
    assert client.get("/versions/resolve", params={"work": "99/2099/QH99"}).status_code == 404
    assert client.get("/versions/resolve", params={"work": "2/2020/QH14", "as_of": "not-a-date"}).status_code == 422


def test_compare_endpoints(client: TestClient) -> None:
    params = {"old": f"{OLD_VERSION}#dieu-1", "new": f"{NEW_VERSION}#dieu-1"}
    body = client.get("/compare/provisions", params=params).json()
    assert body["status"] == "modified"
    assert {"kind": "modified", "old": "12", "new": "14"} in body["segments"]
    assert body["classification"]["signals"][0] == {"category": "changed_deadline", "basis": "12 ngày → 14 ngày"}
    assert "not a legal conclusion" in body["classification"]["note"]
    assert [child["status"] for child in body["children"]] == ["added", "added"]
    assert client.get("/compare/provisions", params={**params, "new": "ver:none#dieu-1"}).status_code == 404

    versions = client.get("/compare/versions", params={"old": OLD_VERSION, "new": NEW_VERSION}).json()
    assert versions["counts"]["modified"] == 2 and versions["same_work"] is False
    assert "text" not in versions["pairs"][0]["old"]  # the listing carries references, not full texts
    assert client.get("/compare/versions", params={"old": OLD_VERSION, "new": "ver:none"}).status_code == 404

    found = client.get("/compare/counterpart", params={"provision_id": f"{NEW_VERSION}#dieu-1"}).json()
    assert found["match"]["provision_id"] == f"{OLD_VERSION}#dieu-1" and found["direction"] == "previous"
    chapter = client.get("/compare/counterpart", params={"provision_id": f"{NEW_VERSION}#chuong-i"})
    assert chapter.status_code == 422
    assert client.get("/compare/counterpart", params={"provision_id": "ver:none#dieu-1"}).status_code == 404
    bad_direction = {"provision_id": f"{NEW_VERSION}#dieu-1", "direction": "sideways"}
    assert client.get("/compare/counterpart", params=bad_direction).status_code == 422


SPLIT_LAW = """\
QUỐC HỘI
Luật số: 7/2026/QH16
LUẬT
THỬ NGHIỆM HIỆU LỰC
Căn cứ Hiến pháp;
Điều 1. Nội dung
1. Quy định này có hiệu lực sớm hơn phần còn lại của Luật.
2. Quy định còn lại có hiệu lực cùng toàn bộ Luật.
Điều 2. Hiệu lực thi hành
1. Luật này có hiệu lực thi hành từ ngày 01 tháng 3 năm 2027, trừ quy định tại khoản 2 Điều này.
2. Khoản 1 Điều 1 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027.
Luật này đã được Quốc hội thông qua ngày 24 tháng 8 năm 2026.
"""


def test_provisions_with_their_own_effective_date_are_disclosed(db_session: Session, tmp_path: Path) -> None:
    ensure_default_sources(db_session)
    IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY).ingest(raw_input(SPLIT_LAW), actor="test")
    db_session.commit()
    work = _work(db_session, "7/2026/QH16")

    version = "ver:7-2026-qh16:2027-03-01"
    early, rest = f"{version}#dieu-1/khoan-1", f"{version}#dieu-1/khoan-2"
    dated = {p.id: p.effective_from for p in db_session.query(m.LegalProvision).filter_by(legal_version_id=version)}
    assert dated[early] == dt.date(2027, 1, 1)
    assert dated[rest] is None and dated[f"{version}#dieu-1"] is None  # only the named clause moves
    document = db_session.get(m.LegalDocument, "doc:manual:7-2026-qh16")
    assert document is not None
    assert document.extra["partial_effective_dates"][0]["provisions"] == ["dieu-1/khoan-1"]

    between = resolve_version(db_session, work, dt.date(2027, 1, 15))
    assert between.status is ResolutionStatus.NOT_YET_EFFECTIVE  # the version as a whole still starts in March
    assert "different date" in between.explanation
    [note] = between.uncertainties
    assert f"Khoản 1 Điều 1 [{early}]" in note and "apply on 2027-01-15" in note

    for day in (dt.date(2026, 12, 31), dt.date(2027, 3, 1)):  # before both dates, and once all of it applies
        outside = resolve_version(db_session, work, day)
        assert outside.uncertainties == [] and "different date" not in outside.explanation

    # The verifier judges each provision on its own date: the early clause is citable as applicable law.
    ledger = EvidenceLedger()
    for provision_id in (early, rest):
        provision = db_session.get(m.LegalProvision, provision_id)
        assert provision is not None
        ledger.add(EvidenceRecord(provision_id, version, provision.exact_text, "", None, None, "get_provision"))

    quotes = {
        "1": "Quy định này có hiệu lực sớm hơn phần còn lại của Luật",
        "2": "Quy định còn lại có hiệu lực cùng toàn bộ Luật",
    }

    def basis(provision_id: str, clause: str) -> LegalAnswer:
        return LegalAnswer(
            status=AnswerStatus.ANSWERED, conclusion="x", applicable_date=dt.date(2027, 1, 15),
            key_points=[KeyPoint(statement="x", basis=[0])],
            legal_basis=[LegalBasis(provision_id=provision_id, citation=f"{clause} Điều 1 Luật số 7/2026/QH16",
                                    evidence_text=quotes[clause], role=BasisRole.APPLICABLE)],
        )  # fmt: skip

    assert verify_answer(basis(early, "1"), ledger, db_session) == []
    issues = verify_answer(basis(rest, "2"), ledger, db_session)
    assert [i.code.value for i in issues] == [
        "version_not_in_force_on_date", "key_point_without_basis", "answered_without_applicable_basis",
    ]  # fmt: skip
    assert "2027-03-01" in issues[0].message


def test_backfill_dates_documents_stored_before(db_session: Session, tmp_path: Path) -> None:
    from vietlaw.ingest.effective import apply_split_dates

    ensure_default_sources(db_session)
    IngestionService(db_session, RawStore(tmp_path / "raw"), today=TODAY).ingest(raw_input(SPLIT_LAW), actor="test")
    early = db_session.get(m.LegalProvision, "ver:7-2026-qh16:2027-03-01#dieu-1/khoan-1")
    version = db_session.get(m.LegalVersion, "ver:7-2026-qh16:2027-03-01")
    document = db_session.get(m.LegalDocument, "doc:manual:7-2026-qh16")
    assert early is not None and version is not None and document is not None
    early.effective_from = None  # as stored before provision-level dates existed
    db_session.flush()

    [split] = apply_split_dates(db_session, version, document)
    assert split.paths == ["dieu-1/khoan-1"] and split.missing == []
    assert early.effective_from == dt.date(2027, 1, 1)
    assert apply_split_dates(db_session, version, document)[0].paths == ["dieu-1/khoan-1"]  # idempotent
