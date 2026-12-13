"""Load the synthetic ontology sample (``data/sample/ontology_sample.json``) in one transaction.

The sample is invented data, labelled as such in the file, in every title ("[MẪU]") and in the source record. It
exists to exercise the ontology end to end: identity collisions of local numbers, an amendment that creates a
second version, a replacement that closes a work, a partial repeal, terms defined differently by two laws, an
ambiguous citation, a transition rule, and a conflicting and an unresolved date.

Everything goes through the same repositories and write commands as real data, so the sample also tests them.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import (
    ApplicabilityCondition,
    AuthorityLevel,
    CitationContextKind,
    ConceptMatchKind,
    DocumentRole,
    DocumentType,
    EntityType,
    FactStatus,
    FactType,
    ProvisionType,
    RelationshipType,
    ResolutionMethod,
    SourceType,
    TemporalCertainty,
    TermScopeKind,
    TrustLevel,
    VersionPolicy,
    VersionStatus,
)
from vietlaw.ingest import ids
from vietlaw.ingest.text import content_hash
from vietlaw.ontology.domain import (
    NewCitationMention,
    NewCitationResolution,
    NewEvidence,
    NewRelationship,
    NewTerm,
    NewVersion,
)
from vietlaw.ontology.repositories import (
    SqlRelationshipRepository,
    SqlVersionRepository,
    add_citation,
    add_evidence,
    add_term,
)

SAMPLE_PATH = Path(__file__).resolve().parents[3] / "data" / "sample" / "ontology_sample.json"
_SLUG = {
    ProvisionType.PART: "phan", ProvisionType.CHAPTER: "chuong", ProvisionType.SECTION: "muc",
    ProvisionType.ARTICLE: "dieu", ProvisionType.CLAUSE: "khoan", ProvisionType.POINT: "diem",
}  # fmt: skip
_CLOSING = {RelationshipType.REPLACES, RelationshipType.REPEALS}


class SampleError(RuntimeError):
    pass


@dataclass
class SampleSummary:
    works: int = 0
    documents: int = 0
    versions: int = 0
    provisions: int = 0
    relationships: int = 0
    terms: int = 0
    citations: int = 0
    rules: int = 0
    work_ids: dict[str, str] = field(default_factory=dict[str, str])


def _date(value: str | None) -> dt.date | None:
    return dt.date.fromisoformat(value) if value else None


def _path(kind: ProvisionType, number: str, parent_path: str | None) -> str:
    """Same convention as the parser: articles are roots ("dieu-3"); clauses and points extend their article."""
    own = f"{_SLUG[kind]}-{number.lower()}"
    if kind in {ProvisionType.CLAUSE, ProvisionType.POINT} and parent_path:
        return f"{parent_path}/{own}"
    return own


def _flatten(nodes: list[dict[str, Any]], parent: str | None = None) -> list[dict[str, Any]]:
    """Depth-first list of provisions with path and parent path filled in."""
    out: list[dict[str, Any]] = []
    for node in nodes:
        kind = ProvisionType(node["type"])
        path = _path(kind, node["number"], parent)
        out.append({**node, "path": path, "parent_path": parent, "kind": kind})
        out.extend(_flatten(node.get("children", []), path))
    return out


def load_sample(session: Session, path: Path = SAMPLE_PATH) -> SampleSummary:
    """Insert the sample. The caller owns the transaction (commit on success, roll back on error)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("synthetic"):
        raise SampleError(f"{path} is not marked synthetic; refusing to load it as sample data")
    raw_hash = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    loader = _Loader(session, data, raw_hash, path)
    return loader.run()


class _Loader:
    def __init__(self, session: Session, data: dict[str, Any], raw_hash: str, path: Path) -> None:
        self.session = session
        self.data = data
        self.raw_hash = raw_hash
        self.path = path
        self.summary = SampleSummary()
        self.docs: dict[str, m.LegalDocument] = {}
        self.texts: dict[str, list[dict[str, Any]]] = {}  # document key -> flattened provisions
        self.closing_dates: dict[str, dt.date] = {}

    def run(self) -> SampleSummary:
        source = self.data["source"]
        if self.session.get(m.LegalSource, source["id"]) is not None:
            raise SampleError("the sample is already loaded (source 'synthetic-sample' exists)")
        self.session.add(
            m.LegalSource(id=source["id"], name=source["name"], source_type=SourceType.MANUAL_UPLOAD,
                          trust_level=TrustLevel.LOW, enabled=False)
        )  # fmt: skip
        for item in self.data["authorities"]:
            self.session.add(
                m.LegalAuthority(id=item["id"], name=item["name"], authority_level=AuthorityLevel(item["level"]))
            )
        self.session.flush()
        for item in self.data["documents"]:
            self._document(item)
        for item in self.data["relationships"]:
            if RelationshipType(item["type"]) in _CLOSING and item.get("effective_date"):
                self.closing_dates[item["target"][1]] = dt.date.fromisoformat(item["effective_date"])
        self._versions()
        self._relationships()
        self._terms_and_concepts()
        self._citations()
        self._rules()
        self.session.flush()
        return self.summary

    # -- entities ------------------------------------------------------------------------------------------
    def _document(self, item: dict[str, Any]) -> None:
        number, authority = item["number"], item["authority"]
        work_id = ids.work_id(number, authority)
        if self.session.get(m.LegalWork, work_id) is None:
            key, method = ids.work_identity_key(number, authority)
            self.session.add(
                m.LegalWork(id=work_id, canonical_title=item["title"], document_type=DocumentType(item["type"]),
                            issuing_authority_id=authority, aliases=[number], identity_key=key,
                            identity_method=method, legal_area="sample")
            )  # fmt: skip
            self.summary.works += 1
        flat = _flatten(item["provisions"])
        text = "\n".join(f"{p.get('heading') or ''} {p.get('text') or ''}".strip() for p in flat)
        document = m.LegalDocument(
            id=ids.document_id(self.data["source"]["id"], f"{authority.removeprefix('authority:')}-{number}"),
            legal_work_id=work_id,
            document_number=number,
            title=item["title"],
            document_type=DocumentType(item["type"]),
            document_role=DocumentRole(item["role"]),
            issuing_authority_id=authority,
            promulgation_date=_date(item.get("promulgation_date")),
            publication_date=_date(item.get("publication_date")),
            effective_date=_date(item.get("effective_date")),
            effective_date_certainty=TemporalCertainty(item["effective_date_certainty"]),
            source_id=self.data["source"]["id"],
            source_url=f"sample://{self.path.name}#{item['key']}",
            raw_media_type="application/json",
            content_hash=content_hash(text or item["title"]),
            raw_hash=self.raw_hash,
            needs_review=item.get("effective_date") is None,
            extra={"synthetic": True, **({"conflict_note": item["conflict_note"]} if "conflict_note" in item else {})},
        )
        self.session.add(document)
        self.session.flush()
        self.docs[item["key"]] = document
        self.texts[item["key"]] = flat
        self.summary.documents += 1
        self.summary.work_ids[item["key"]] = work_id

    def _versions(self) -> None:
        repo = SqlVersionRepository(self.session)
        boundaries: list[tuple[str, NewEvidence]] = []
        by_work: dict[str, list[dict[str, Any]]] = {}
        for item in self.data["versions"]:
            by_work.setdefault(item["work"], []).append(item)
        for work_key, items in by_work.items():
            items.sort(key=lambda i: i["valid_from"])

            work_id = self.summary.work_ids[work_key]
            for index, item in enumerate(items):
                start = dt.date.fromisoformat(item["valid_from"])
                end = (
                    dt.date.fromisoformat(items[index + 1]["valid_from"])
                    if index + 1 < len(items)
                    else self.closing_dates.get(work_key)
                )
                version_id = ids.version_id(f"{work_id.removeprefix('work:')}", start)
                evidence = [self._evidence(item["evidence"])] if "evidence" in item else []
                repo.add(
                    NewVersion(
                        id=version_id, legal_work_id=work_id, valid_from=start, valid_to=end,
                        version_label=item["label"], status=VersionStatus.ACTIVE,
                        temporal_certainty=TemporalCertainty(item.get("temporal_certainty", "stated")),
                        build_method=item["build_method"],
                        source_document_ids=[self.docs[key].id for key in item["documents"]],
                        evidence=evidence,
                    )
                )  # fmt: skip
                self._provisions(version_id, self.texts[work_key], item.get("changes", {}))
                boundaries.extend((version_id, e) for e in evidence)
                self.summary.versions += 1
        # The quoted clause may sit in another work's version (an amending law), so ground boundaries last.
        for version_id, evidence in boundaries:
            repo.add_boundary_evidence(version_id, evidence)

    def _provisions(self, version_id: str, flat: list[dict[str, Any]], changes: dict[str, str]) -> None:
        for ordinal, node in enumerate(flat):
            text = changes.get(node["path"], node.get("text") or "")
            self.session.add(
                m.LegalProvision(
                    id=ids.provision_id(version_id, node["path"]),
                    legal_version_id=version_id,
                    parent_provision_id=ids.provision_id(version_id, node["parent_path"]) if node["parent_path"]
                    else None,
                    provision_type=node["kind"], provision_number=node["number"], path=node["path"],
                    ordinal=ordinal, heading=node.get("heading"), exact_text=text, content_hash=content_hash(text),
                    provenance={"synthetic": True},
                )
            )  # fmt: skip
            self.session.flush()  # parents first, so each child's FK resolves
            self.summary.provisions += 1

    # -- facts ---------------------------------------------------------------------------------------------
    def _version_of(self, key: str, valid_from: str) -> str:
        return ids.version_id(self.summary.work_ids[key].removeprefix("work:"), dt.date.fromisoformat(valid_from))

    def _first_version(self, key: str) -> str:
        """The id of a document's original version, computed from the file (it may not be written yet)."""
        starts = sorted(v["valid_from"] for v in self.data["versions"] if v["work"] == key)
        if not starts:
            raise SampleError(f"document {key} has no version to quote from")
        return self._version_of(key, starts[0])

    def _evidence(self, spec: dict[str, Any]) -> NewEvidence:
        """A span located in the original text of a document, with offsets inside the quoted provision."""
        node = next((n for n in self.texts[spec["document"]] if n["path"] == spec["path"]), None)
        text = (node or {}).get("text") or ""
        if spec["quote"] not in text:
            raise SampleError(f"evidence quote not found in {spec['document']} {spec['path']}")
        start = text.index(spec["quote"])
        return NewEvidence(
            legal_document_id=self.docs[spec["document"]].id,
            provision_id=ids.provision_id(self._first_version(spec["document"]), spec["path"]),
            quote=spec["quote"], char_start=start, char_end=start + len(spec["quote"]),
            raw_hash=content_hash(text), extractor="sample",
        )  # fmt: skip

    def _entity(self, kind: str, ref: str) -> tuple[EntityType, str]:
        entity_type = EntityType(kind)
        if entity_type is EntityType.WORK:
            return entity_type, self.summary.work_ids[ref]
        if entity_type is EntityType.DOCUMENT:
            return entity_type, self.docs[ref].id
        return entity_type, ref

    def _relationships(self) -> None:
        repo = SqlRelationshipRepository(self.session)
        for item in self.data["relationships"]:
            source_type, source_id = self._entity(*item["source"])
            target_type, target_id = self._entity(*item["target"])
            evidence = [self._evidence(item["evidence"])] if "evidence" in item else []
            repo.add(
                NewRelationship(
                    source_entity_type=source_type, source_entity_id=source_id,
                    relationship_type=RelationshipType(item["type"]),
                    target_entity_type=target_type, target_entity_id=target_id,
                    effective_date=_date(item.get("effective_date")), scope=item.get("scope"),
                    source_document_id=self.docs[item["source"][1]].id if item["source"][0] == "document" else None,
                    status=FactStatus(item["status"]), extracted_by="sample", evidence=evidence,
                )
            )  # fmt: skip
            self.summary.relationships += 1

    def _terms_and_concepts(self) -> None:
        repo = SqlRelationshipRepository(self.session)
        terms: dict[tuple[str, str, str], m.LegalTerm] = {}
        for item in self.data["terms"]:
            key, valid_from = item["version"]
            provision_id = ids.provision_id(self._version_of(key, valid_from), item["path"])
            provision = self.session.get(m.LegalProvision, provision_id)
            if provision is None:
                raise SampleError(f"term {item['label']!r}: no provision {provision_id}")
            quote = provision.exact_text
            term = add_term(
                self.session,
                NewTerm(label=item["label"], definition_text=item["definition"], defining_provision_id=provision_id,
                        scope_kind=TermScopeKind(item["scope"]), status=FactStatus(item["status"]), method="sample"),
                NewEvidence(legal_document_id=self.docs[key].id, provision_id=provision_id, quote=quote,
                            char_start=0, char_end=len(quote), raw_hash=provision.content_hash, extractor="sample"),
            )  # fmt: skip
            repo.add(
                NewRelationship(
                    source_entity_type=EntityType.PROVISION, source_entity_id=provision_id,
                    relationship_type=RelationshipType.DEFINES, target_entity_type=EntityType.TERM,
                    target_entity_id=term.id, status=FactStatus.STRUCTURAL, extracted_by="sample",
                )
            )  # fmt: skip
            terms[(key, valid_from, item["path"])] = term
            self.summary.terms += 1
        for item in self.data["concepts"]:
            concept = m.LegalConcept(
                id=ids.concept_id(item["label"]), pref_label=item["label"], alt_labels=item["alt_labels"],
                legal_area=item["legal_area"], status=FactStatus.CANDIDATE,
            )  # fmt: skip
            self.session.add(concept)
            self.session.flush()
            for link in item["terms"]:
                term = terms[(link["version"][0], link["version"][1], link["path"])]
                self.session.add(
                    m.TermConcept(term_id=term.id, concept_id=concept.id, match_kind=ConceptMatchKind(link["match"]),
                                  status=FactStatus.CANDIDATE, method="sample")
                )  # fmt: skip

    def _citations(self) -> None:
        for item in self.data["citations"]:
            key, valid_from, path = item["from"]
            provision_id = ids.provision_id(self._version_of(key, valid_from), path)
            provision = self.session.get(m.LegalProvision, provision_id)
            if provision is None or item["raw_text"] not in provision.exact_text:
                raise SampleError(f"citation {item['raw_text']!r} not found in {provision_id}")
            start = provision.exact_text.index(item["raw_text"])
            resolutions: list[NewCitationResolution] = []
            for res in item["resolutions"]:
                target_type, target_id = self._entity(*res["target"])
                resolutions.append(
                    NewCitationResolution(
                        target_entity_type=target_type, target_entity_id=target_id, target_path=res.get("path"),
                        version_policy=VersionPolicy(res["policy"]), method=ResolutionMethod(res["method"]),
                        confidence=res["confidence"], status=FactStatus(res["status"]), rank=res.get("rank", 1),
                        selected=res["selected"], resolved_as_of=_date(res.get("resolved_as_of")),
                    )
                )  # fmt: skip
            add_citation(
                self.session,
                NewCitationMention(from_provision_id=provision_id, raw_text=item["raw_text"], char_start=start,
                                   char_end=start + len(item["raw_text"]),
                                   context_kind=CitationContextKind(item["context"]), parser_version="sample"),
                resolutions,
            )  # fmt: skip
            self.summary.citations += 1

    def _rules(self) -> None:
        for item in self.data["applicability_rules"]:
            key, valid_from, path = item["provision"]
            provision_id = ids.provision_id(self._version_of(key, valid_from), path)
            governing = item.get("governing_version")
            rule_id = f"rule:{provision_id}"
            self.session.add(
                m.ApplicabilityRule(
                    id=rule_id, provision_id=provision_id, applies_to_work_id=self.summary.work_ids[item["applies_to"]],
                    condition_kind=ApplicabilityCondition(item["condition"]), condition_text=item["text"],
                    fact_date_before=_date(item.get("fact_date_before")),
                    fact_date_from=_date(item.get("fact_date_from")),
                    governing_version_id=self._version_of(*governing) if governing else None,
                    status=FactStatus(item["status"]),
                )
            )  # fmt: skip
            self.session.flush()
            provision = self.session.get(m.LegalProvision, provision_id)
            if provision is None:
                raise SampleError(f"transition rule: no provision {provision_id}")
            add_evidence(
                self.session, FactType.APPLICABILITY_RULE, rule_id,
                NewEvidence(legal_document_id=self.docs[key].id, provision_id=provision_id, quote=provision.exact_text,
                            char_start=0, char_end=len(provision.exact_text), raw_hash=provision.content_hash,
                            extractor="sample"),
            )  # fmt: skip
            self.summary.rules += 1
