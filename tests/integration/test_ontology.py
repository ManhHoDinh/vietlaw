"""The ontology foundation against a real PostgreSQL: identity, constraints, immutable history, temporal queries,
provision hierarchy, relationships, validation rules and the read API. Data: the synthetic sample (invented law,
``data/sample/ontology_sample.json``)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import exc as sa_exc
from sqlalchemy.orm import Session

from vietlaw.api.deps import get_db
from vietlaw.api.main import create_app
from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import DocumentType, EntityType, FactStatus, RelationshipType, VersionStatus
from vietlaw.ontology.domain import NewRelationship
from vietlaw.ontology.repositories import SqlRelationshipRepository
from vietlaw.ontology.sample import SampleError, load_sample
from vietlaw.ontology.services import LegalLookupService, NotFoundError
from vietlaw.ontology.validation import run_validation

pytestmark = pytest.mark.integration

LAW1 = "work:901-2030-qh99"
V1 = "ver:901-2030-qh99:2021-01-01"
V2 = "ver:901-2030-qh99:2023-07-01"
DECREE = "work:905-2030-nd-cp"


@pytest.fixture
def sample(db_session: Session) -> Session:
    load_sample(db_session)
    db_session.commit()
    return db_session


def _raises_db_error(session: Session, sql: str, match: str, **params: object) -> None:
    with pytest.raises(sa_exc.DBAPIError, match=match):
        session.execute(sa.text(sql), params)
        session.flush()
    session.rollback()


def _codes(session: Session, rule: str) -> list[str]:
    return [v.message for v in run_validation(session, [rule]).rules[0].violations]


# --- Identity and duplicates -------------------------------------------------------------------------------
def test_same_local_number_from_two_provinces_is_two_works(sample: Session) -> None:
    works = sample.scalars(
        sa.select(m.LegalWork).join(m.LegalDocument).where(m.LegalDocument.document_number == "01/2030/QĐ-UBND")
    ).all()
    assert len({w.id for w in works}) == 2
    assert {w.identity_key for w in works} == {
        "vn:ubnd-tinh-mau-a:01-2030-qd-ubnd",
        "vn:ubnd-tinh-mau-b:01-2030-qd-ubnd",
    }


def test_identity_key_is_unique(sample: Session) -> None:
    _raises_db_error(
        sample,
        "INSERT INTO legal_works (id, canonical_title, document_type, identity_key) "
        "VALUES ('work:dup', 'x', 'luat', 'vn:901-2030-qh99')",
        "uq_legal_works_identity_key",
    )


def test_loading_the_sample_twice_is_refused(sample: Session) -> None:
    with pytest.raises(SampleError, match="already loaded"):
        load_sample(sample)


def test_duplicate_term_definitions(sample: Session) -> None:
    term = sample.scalars(sa.select(m.LegalTerm).order_by(m.LegalTerm.id)).first()
    assert term is not None
    # Same label, same defining provision: a constraint.
    _raises_db_error(
        sample,
        "INSERT INTO legal_terms (id, label, normalized_label, definition_text, defining_provision_id, scope_kind, "
        "method) VALUES ('t-dup', 'x', :label, 'd', :provision, 'document', 'test')",
        "uq_legal_terms_normalized_label_defining_provision_id",
        label=term.normalized_label,
        provision=term.defining_provision_id,
    )
    # Same label, another provision of the same version: allowed by the schema, reported by V-DUP1.
    sample.add(m.LegalTerm(id="t-other", label=term.label, normalized_label=term.normalized_label,
                           definition_text="khác", defining_provision_id=f"{V1}#dieu-1",
                           scope_kind="article", method="test"))  # fmt: skip
    sample.flush()
    assert any("defined 2 times" in message for message in _codes(sample, "V-DUP1"))


# --- Immutable history -------------------------------------------------------------------------------------
def test_provision_text_cannot_change(sample: Session) -> None:
    _raises_db_error(
        sample,
        "UPDATE legal_provisions SET exact_text = 'sửa lén' WHERE id = :id",
        "is immutable",
        id=f"{V1}#dieu-3/khoan-2",
    )


def test_version_start_cannot_change_but_it_can_be_closed(sample: Session) -> None:
    _raises_db_error(
        sample, "UPDATE legal_versions SET valid_from = '2020-01-01' WHERE id = :id", "is immutable", id=V1
    )
    version = sample.get(m.LegalVersion, "ver:903-2030-qh99:2026-01-01")
    assert version is not None and version.valid_to is None
    version.valid_to = dt.date(2030, 1, 1)  # closing an open version is how history moves on
    version.status = VersionStatus.SUPERSEDED
    sample.flush()


def test_released_history_cannot_be_deleted_but_drafts_can(sample: Session) -> None:
    _raises_db_error(sample, "DELETE FROM legal_provisions WHERE id = :id", "cannot be deleted", id=f"{V1}#dieu-1")
    _raises_db_error(sample, "DELETE FROM legal_versions WHERE id = :id", "cannot be deleted", id=V1)
    sample.add(m.LegalVersion(id="ver:draft", legal_work_id=LAW1, valid_from=dt.date(2040, 1, 1)))
    sample.flush()
    sample.execute(sa.text("DELETE FROM legal_versions WHERE id = 'ver:draft'"))
    sample.flush()


def test_the_amended_text_lives_in_a_new_version(sample: Session) -> None:
    service = LegalLookupService(sample)
    old = service.provision_by_path(V1, "dieu-3/khoan-2").provision
    new = service.provision_by_path(V2, "dieu-3/khoan-2").provision
    assert old.id != new.id and old.content_hash != new.content_hash
    assert "200 giờ" in old.exact_text and "300 giờ" in new.exact_text


# --- Temporal queries --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("day", "status", "version"),
    [
        (dt.date(2020, 12, 31), "not_yet_effective", None),
        (dt.date(2021, 1, 1), "in_force", V1),  # valid_from is inclusive
        (dt.date(2023, 6, 30), "in_force", V1),
        (dt.date(2023, 7, 1), "in_force", V2),  # valid_to is exclusive: the amendment's first day is V2
        (dt.date(2025, 12, 31), "in_force", V2),
        (dt.date(2026, 1, 1), "no_longer_in_force", None),  # replaced
    ],
)
def test_version_as_of(sample: Session, day: dt.date, status: str, version: str | None) -> None:
    result = LegalLookupService(sample).version_as_of("901/2030/QH99", day)
    assert result.status == status
    assert (result.version.id if result.version else None) == version


def test_fact_date_decides_and_transition_rules_are_surfaced(sample: Session) -> None:
    service = LegalLookupService(sample)
    # A contract signed in 2025, asked about in 2026: the old law's V2 applies to the fact, and the transition rule
    # (Điều 50 of the replacing law) is shown, not applied.
    result = service.version_as_of("901/2030/QH99", dt.date(2026, 6, 1), fact_date=dt.date(2025, 3, 1))
    assert result.resolved_on == dt.date(2025, 3, 1)
    assert result.version is not None and result.version.id == V2
    assert [r.condition_kind.value for r in result.applicability_rules] == ["contract_concluded_before"]
    assert any("On 2026-06-01 the answer differs" in u for u in result.uncertainties)
    # A fact after the cut-off date: the transition rule does not apply to it.
    later = service.version_as_of("901/2030/QH99", dt.date(2026, 6, 1), fact_date=dt.date(2026, 3, 1))
    assert later.applicability_rules == [] and later.version is None


def test_uncertain_dates_are_reported_not_hidden(sample: Session) -> None:
    result = LegalLookupService(sample).version_as_of("905/2030/NĐ-CP", dt.date(2022, 1, 1))
    assert result.version is not None
    assert any("conflicting" in u for u in result.uncertainties)
    # A partial repeal that takes effect later is noted once it is in effect.
    later = LegalLookupService(sample).version_as_of("905/2030/NĐ-CP", dt.date(2027, 1, 1))
    assert any("partially_repeals khoản 2 Điều 2" in u for u in later.uncertainties)


# --- Hierarchy and relationships ---------------------------------------------------------------------------
def test_provision_context_has_ancestors_and_children(sample: Session) -> None:
    context = LegalLookupService(sample).provision(f"{V1}#dieu-3/khoan-2/diem-a")
    assert [p.path for p in context.ancestors] == ["chuong-i", "dieu-3", "dieu-3/khoan-2"]
    clause = LegalLookupService(sample).provision(f"{V1}#dieu-3/khoan-2")
    assert [p.path for p in clause.children] == ["dieu-3/khoan-2/diem-a", "dieu-3/khoan-2/diem-b"]


def test_hierarchy_rule_reports_a_clause_under_a_point(sample: Session) -> None:
    sample.add(m.LegalProvision(id=f"{V1}#bad", legal_version_id=V1, parent_provision_id=f"{V1}#dieu-3/khoan-2/diem-a",
                                provision_type="clause", path="dieu-3/khoan-2/diem-a/khoan-9", ordinal=99,
                                exact_text="x", content_hash="sha256:x"))  # fmt: skip
    sample.flush()
    assert _codes(sample, "V-P1") == [f"{V1}#bad is a clause under a point ({V1}#dieu-3/khoan-2/diem-a)"]


def test_relationship_lookup(sample: Session) -> None:
    service = LegalLookupService(sample)
    incoming = service.relationships_of(EntityType.WORK, LAW1, direction="incoming")
    assert {r.relationship_type for r in incoming} == {
        RelationshipType.AMENDS, RelationshipType.REPLACES, RelationshipType.IMPLEMENTS
    }  # fmt: skip
    partial = service.relationships_of(EntityType.WORK, DECREE, types=[RelationshipType.PARTIALLY_REPEALS])
    assert partial[0].scope == {"text": "khoản 2 Điều 2", "paths": ["dieu-2/khoan-2"]}
    # CITED_BY is derived from selected resolutions, not stored.
    assert service.cited_by(EntityType.WORK, LAW1) == [
        "ver:903-2030-qh99:2026-01-01#dieu-3",
        f"{DECREE.replace('work', 'ver')}:2021-03-15#dieu-1",
    ]


def test_edges_need_both_endpoints(sample: Session) -> None:
    with pytest.raises(LookupError, match="work work:nope does not exist"):
        SqlRelationshipRepository(sample).add(
            NewRelationship(
                source_entity_type=EntityType.DOCUMENT,
                source_entity_id=sample.scalars(sa.select(m.LegalDocument.id)).first() or "",
                relationship_type=RelationshipType.AMENDS,
                target_entity_type=EntityType.WORK,
                target_entity_id="work:nope",
            )
        )


def test_lookups_say_what_was_not_found(sample: Session) -> None:
    with pytest.raises(NotFoundError, match="45/2019/QH14"):
        LegalLookupService(sample).work("12/3456/QH00")


# --- Constraints -------------------------------------------------------------------------------------------
def test_at_most_one_selected_resolution_per_mention(sample: Session) -> None:
    mention = sample.scalars(sa.select(m.CitationResolution.mention_id).where(m.CitationResolution.rank == 2)).one()
    _raises_db_error(
        sample,
        "UPDATE citation_resolutions SET selected = true WHERE mention_id = :mention",
        "uq_citation_resolutions_selected",
        mention=mention,
    )


def test_check_constraints(sample: Session) -> None:
    _raises_db_error(sample, "UPDATE evidence_spans SET char_end = char_start", "ck_evidence_spans_offsets")
    _raises_db_error(sample, "UPDATE applicability_rules SET fact_date_from = '2030-01-01'",
                     "ck_applicability_rules_fact_window")  # fmt: skip
    _raises_db_error(sample, "UPDATE legal_relationships SET status = 'maybe'", "factstatus")
    _raises_db_error(
        sample, "UPDATE legal_documents SET effective_date_certainty = 'guess'", "effective_date_certainty"
    )


# --- Validation --------------------------------------------------------------------------------------------
def test_the_sample_has_no_blocking_violations_and_lists_its_uncertain_dates(sample: Session) -> None:
    report = run_validation(sample)
    assert report.ok and report.blocking == 0
    uncertain = next(r for r in report.rules if r.rule_id == "V-T5")
    assert uncertain.count == 3  # the conflicting decree (document + version) and the undated resolution
    assert all(v.hint for r in report.rules for v in r.violations)


def test_overlapping_versions_block(sample: Session) -> None:
    sample.add(m.LegalVersion(id="ver:overlap", legal_work_id=LAW1, valid_from=dt.date(2022, 1, 1),
                              valid_to=dt.date(2024, 1, 1), status=VersionStatus.ACTIVE))  # fmt: skip
    sample.flush()
    messages = _codes(sample, "V-T1")
    assert f"version {V1} overlaps ver:overlap from 2022-01-01" in messages
    assert not run_validation(sample).ok


def test_dangling_edges_replace_cycles_and_scope(sample: Session) -> None:
    def edge(source_type: str, source: str, kind: str, target_type: str, target: str, **extra: object) -> None:
        sample.add(m.LegalRelationship(source_entity_type=source_type, source_entity_id=source, relationship_type=kind,
                                       target_entity_type=target_type, target_entity_id=target,
                                       status=FactStatus.CANDIDATE, **extra))  # fmt: skip
        sample.flush()

    edge("document", "doc:ghost", "amends", "work", LAW1)
    edge("document", "doc:synthetic-sample:quoc-hoi-mau-901-2030-qh99", "implements", "work", "work:not-ingested")
    edge("work", LAW1, "replaces", "work", "work:903-2030-qh99")  # the replacing law already replaces LAW1
    edge("document", "doc:synthetic-sample:quoc-hoi-mau-903-2030-qh99", "partially_repeals", "work", LAW1)
    edge("provision", f"{V1}#dieu-1", "repeals", "work", DECREE)

    assert any("doc:ghost does not exist" in msg for msg in _codes(sample, "V-REF1"))
    assert any("work:not-ingested does not exist" in msg for msg in _codes(sample, "V-REF2"))
    assert any("REPLACES cycle" in msg for msg in _codes(sample, "V-R2"))
    assert _codes(sample, "V-R4") == [f"partial repeal of {LAW1} has no scope"]
    assert any("REPEALS cannot start from a provision" in msg for msg in _codes(sample, "V-R5"))


def test_evidence_and_date_rules(sample: Session) -> None:
    span = sample.scalars(sa.select(m.EvidenceSpan).order_by(m.EvidenceSpan.id)).first()
    assert span is not None
    sample.execute(sa.update(m.EvidenceSpan).where(m.EvidenceSpan.id == span.id).values(quote_hash="sha256:0"))
    sample.execute(
        sa.text("UPDATE legal_documents SET promulgation_date = '2030-01-01' WHERE document_number = '901/2030/QH99'")
    )
    sample.flush()
    assert _codes(sample, "V-E3") == [f"span {span.id} quote_hash does not match its quote"]
    assert any("before promulgation 2030-01-01" in msg for msg in _codes(sample, "V-T4"))


def test_lower_authority_repealing_a_law_is_flagged(sample: Session) -> None:
    sample.add(m.LegalRelationship(
        source_entity_type="document", source_entity_id="doc:synthetic-sample:ubnd-tinh-mau-a-01-2030-qd-ubnd",
        relationship_type="repeals", target_entity_type="work", target_entity_id=LAW1,
        source_document_id="doc:synthetic-sample:ubnd-tinh-mau-a-01-2030-qd-ubnd", status=FactStatus.CANDIDATE,
    ))  # fmt: skip
    sample.flush()
    assert _codes(sample, "V-R1") == [f"a provincial authority repeals {LAW1}, issued by a central authority"]


def test_missing_identifiers_and_orphans(db_session: Session) -> None:
    db_session.add(m.LegalSource(id="s", name="s", source_type="manual_upload", trust_level="low"))
    db_session.add(m.LegalWork(id="work:x", canonical_title="x", document_type=DocumentType.LUAT))
    db_session.add(m.LegalDocument(id="doc:x", title="x", document_type="luat", document_role="original",
                                   source_id="s", content_hash="sha256:x"))  # fmt: skip
    db_session.flush()
    assert _codes(db_session, "V-I2") == ["work work:x has no identity key", "document doc:x has no document number"]
    assert _codes(db_session, "V-ORPH1") == ["document doc:x belongs to no work and is not waiting for review"]
    assert _codes(db_session, "V-REQ2") == ["document doc:x has neither source_url nor raw_hash"]


def test_unknown_rule_is_an_error(db_session: Session) -> None:
    with pytest.raises(KeyError, match="known rules"):
        run_validation(db_session, ["V-NOPE"])


# --- API ---------------------------------------------------------------------------------------------------
@pytest.fixture
def client(sample: Session, tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, raw_store_dir=tmp_path / "raw")  # pyright: ignore[reportCallIssue]
    app = create_app(settings, health_checks=[])

    def override_db() -> Iterator[Session]:
        yield sample

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client


def test_api_lookups(client: TestClient) -> None:
    assert client.get("/ontology/work", params={"ref": "901/2030/QH99"}).json()["id"] == LAW1
    assert len(client.get("/ontology/work/versions", params={"ref": LAW1}).json()) == 2
    provision = client.get("/ontology/provision", params={"id": f"{V2}#dieu-3/khoan-2"}).json()
    assert "300 giờ" in provision["provision"]["exact_text"] and provision["version"]["id"] == V2
    as_of = client.get("/ontology/as-of", params={"work": LAW1, "as_of": "2024-01-01"}).json()
    assert as_of["version"]["id"] == V2 and as_of["status"] == "in_force"
    edges = client.get("/ontology/relationships", params={"entity_type": "work", "entity_id": DECREE,
                                                          "direction": "incoming"}).json()  # fmt: skip
    assert {e["relationship_type"] for e in edges} == {"partially_repeals"}
    assert client.get("/ontology/validation", params={"rule": "V-T5"}).json()["rules"][0]["count"] == 3
    assert {s["name"] for s in client.get("/ontology/vocabulary").json()} >= {"DEFINES", "PARTIALLY_REPEALS"}


def test_api_errors(client: TestClient) -> None:
    missing = client.get("/ontology/work", params={"ref": "nope"})
    assert missing.status_code == 404 and "no work matches 'nope'" in missing.json()["detail"]
    assert client.get("/ontology/provision").status_code == 422
    assert client.get("/ontology/as-of", params={"work": LAW1, "as_of": "not-a-date"}).status_code == 422
    assert client.get("/ontology/validation", params={"rule": "V-NOPE"}).status_code == 422
