"""Bounded graph expansion: a few ontology neighbours of the best hits, each with the reason it was added.

A legal answer often needs a provision the question never mentions: the decree article that details a law article,
the clause a hit cites, the definition of a term the question uses, or the counterpart of an old article in the law
that replaced it. Walking the graph finds them; walking it far floods the context with loosely related text. So:

- only the top ``seeds`` articles are expanded, at most ``per_seed`` neighbours each, ``budget`` in total;
- one hop only; only edges whose status is allowed (validated / structural by default);
- a neighbour must be applicable on one of the scope's dates, or belong to a version the question named;
- every neighbour carries ``reason`` and the edge it came from, and ranks below its seed (score × ``decay``).

Kinds: ``cites`` (the seed cites it), ``cited_by`` (an article of another work cites the seed, e.g. a decree
detailing a law article), ``amended_by`` (the citing work amends the seed's work), ``defines`` (definition of a term
in the question, from the seed's work), ``lineage`` (the aligned article in the successor or predecessor version).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import EntityType, FactStatus, RelationshipType
from vietlaw.logs import get_logger
from vietlaw.retrieval.entities import TermHit

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class GraphConfig:
    seeds: int = 5
    per_seed: int = 2
    budget: int = 5
    decay: float = 0.5
    statuses: tuple[str, ...] = (FactStatus.VALIDATED.value, FactStatus.STRUCTURAL.value)
    kinds: tuple[str, ...] = ("cites", "cited_by", "defines", "lineage")


@dataclass(frozen=True, slots=True)
class Neighbour:
    article_id: str
    seed_article_id: str
    reason: str  # cites | cited_by | amended_by | defines | lineage
    edge: str  # what links them: a citation resolution id, a relationship id, a term, an alignment
    edge_status: str
    score: float


@dataclass(slots=True)
class ExpansionReport:
    neighbours: list[Neighbour] = field(default_factory=list[Neighbour])
    considered: int = 0
    dropped_not_applicable: int = 0
    dropped_budget: int = 0


def article_of(provision_id: str) -> str:
    """'ver:x#dieu-5/khoan-2/diem-a' -> 'ver:x#dieu-5' (articles are the ranking unit)."""
    version, _, path = provision_id.partition("#")
    first = path.split("/")[0]
    return f"{version}#{first}" if first.startswith("dieu-") else provision_id


def version_of(provision_id: str) -> str:
    return provision_id.partition("#")[0]


def _is_article(provision_id: str) -> bool:
    """Neighbours are articles or appendices: a citation of a whole chapter is too broad to add as evidence."""
    path = provision_id.partition("#")[2]
    return path.startswith(("dieu-", "phu-luc")) and "/" not in path


_alignment_cache: dict[tuple[str, str], dict[str, str]] = {}
_alignment_lock = threading.Lock()


def _aligned(session: Session, old_version: str, new_version: str) -> dict[str, str]:
    """old article id -> new article id (and the reverse under the swapped key), computed once per pair."""
    with _alignment_lock:
        cached = _alignment_cache.get((old_version, new_version))
    if cached is not None:
        return cached
    from vietlaw.legal.compare import ComparisonError, align_versions

    forward: dict[str, str] = {}
    try:
        alignment = align_versions(session, old_version, new_version)
        for pair in alignment.pairs:
            if pair.old is not None and pair.new is not None:
                forward[pair.old.provision_id] = pair.new.provision_id
    except ComparisonError as exc:
        log.warning("graph_alignment_failed", old=old_version, new=new_version, error=str(exc)[:200])
    backward = {new: old for old, new in forward.items()}
    with _alignment_lock:
        _alignment_cache[(old_version, new_version)] = forward
        _alignment_cache[(new_version, old_version)] = backward
    return forward


class GraphExpander:
    def __init__(self, session: Session, config: GraphConfig) -> None:
        self.session = session
        self.config = config

    def expand(
        self,
        seeds: Sequence[tuple[str, float]],
        *,
        applicable: Callable[[str], bool],
        terms: Sequence[TermHit] = (),
        existing: set[str] | None = None,
        decay_by_reason: dict[str, float] | None = None,
    ) -> ExpansionReport:
        """``seeds``: (article id, score), best first. ``applicable(version_id)`` says whether a version may be used."""
        report = ExpansionReport()
        taken = set(existing or ()) | {seed for seed, _ in seeds}
        added: set[str] = set()
        for seed, score in list(seeds)[: self.config.seeds]:
            per_seed = 0
            for reason, target, edge, status in self._candidates(seed, terms):
                report.considered += 1
                if target in taken or target in added or target == seed or not _is_article(target):
                    continue
                if not applicable(version_of(target)):
                    report.dropped_not_applicable += 1
                    continue
                if per_seed >= self.config.per_seed or len(report.neighbours) >= self.config.budget:
                    report.dropped_budget += 1
                    continue
                decay = (decay_by_reason or {}).get(reason, self.config.decay)
                report.neighbours.append(Neighbour(target, seed, reason, edge, status, score * decay))
                added.add(target)
                per_seed += 1
        return report

    def _candidates(self, seed: str, terms: Sequence[TermHit]) -> list[tuple[str, str, str, str]]:
        """(reason, target article, edge id, edge status), most useful kinds first."""
        found: list[tuple[str, str, str, str]] = []
        kinds = self.config.kinds
        # Lineage first: it is admitted only when the other version is applicable (a change question, or a version
        # the question named), and then it is the counterpart the answer needs, so it must not lose the budget.
        if "lineage" in kinds:
            found.extend(self._lineage(seed))
        if "defines" in kinds:
            seed_version = version_of(seed)
            for term in terms:
                if term.version_id == seed_version:
                    found.append(("defines", article_of(term.provision_id), f"term:{term.term}", "structural"))
        if "cited_by" in kinds:
            found.extend(self._cited_by(seed))
        if "cites" in kinds:
            found.extend(self._cites(seed))
        return found

    def _statuses(self) -> list[FactStatus]:
        return [FactStatus(s) for s in self.config.statuses]

    def _cites(self, seed: str) -> list[tuple[str, str, str, str]]:
        mention, resolution = m.CitationMention, m.CitationResolution
        rows = self.session.execute(
            sa.select(resolution.id, resolution.target_entity_id, resolution.status)
            .join(mention, mention.id == resolution.mention_id)
            .where(
                resolution.selected,
                resolution.target_entity_type == EntityType.PROVISION,
                resolution.status.in_(self._statuses()),
                sa.or_(mention.from_provision_id == seed, mention.from_provision_id.like(f"{seed}/%")),
            )
            .order_by(mention.from_provision_id, resolution.id)
        ).all()
        return [("cites", article_of(target), rid, status.value) for rid, target, status in rows]

    def _cited_by(self, seed: str) -> list[tuple[str, str, str, str]]:
        """Articles of *other* works that cite the seed (implementing detail, amendments)."""
        mention, resolution = m.CitationMention, m.CitationResolution
        rows = self.session.execute(
            sa.select(resolution.id, mention.from_provision_id, resolution.status)
            .join(mention, mention.id == resolution.mention_id)
            .where(
                resolution.selected,
                resolution.target_entity_type == EntityType.PROVISION,
                resolution.status.in_(self._statuses()),
                sa.or_(resolution.target_entity_id == seed, resolution.target_entity_id.like(f"{seed}/%")),
            )
            .order_by(mention.from_provision_id, resolution.id)
        ).all()
        seed_work = self._work(version_of(seed))
        amending = self._amending_works(seed_work)
        found: list[tuple[str, str, str, str]] = []
        for rid, source, status in rows:
            source_work = self._work(version_of(source))
            if source_work is None or source_work == seed_work:
                continue
            reason = "amended_by" if source_work in amending else "cited_by"
            found.append((reason, article_of(source), rid, status.value))
        return found

    def _lineage(self, seed: str) -> list[tuple[str, str, str, str]]:
        """The aligned article in the version that replaced the seed's work, or that the seed's work replaced."""
        version = self.session.get(m.LegalVersion, version_of(seed))
        if version is None:
            return []
        found: list[tuple[str, str, str, str]] = []
        for other_version, edge in self._neighbour_versions(version):
            mapping = _aligned(self.session, version.id, other_version)
            target = mapping.get(seed)
            if target:
                found.append(("lineage", target, edge, "validated"))
        return found

    def _neighbour_versions(self, version: m.LegalVersion) -> list[tuple[str, str]]:
        """Versions of works linked to this version's work by a validated REPLACES edge, either direction."""
        r = m.LegalRelationship
        work_id = version.legal_work_id
        documents = dict(self.session.execute(sa.select(m.LegalDocument.id, m.LegalDocument.legal_work_id)).all())
        own_documents = [d for d, w in documents.items() if w == work_id]
        edges = self.session.execute(
            sa.select(r.id, r.source_entity_id, r.target_entity_id).where(
                r.relationship_type == RelationshipType.REPLACES,
                r.status.in_(self._statuses()),
                sa.or_(
                    sa.and_(r.target_entity_type == EntityType.WORK, r.target_entity_id == work_id),
                    r.source_entity_id.in_(own_documents),
                ),
            )
        ).all()
        result: list[tuple[str, str]] = []
        for edge_id, source_document, target_work in edges:
            other_work = target_work if target_work != work_id else documents.get(source_document)
            if not other_work or other_work == work_id:
                continue
            versions = self.session.scalars(
                sa.select(m.LegalVersion.id)
                .where(m.LegalVersion.legal_work_id == other_work)
                .order_by(m.LegalVersion.valid_from.desc())
            ).all()
            if versions:
                # Successor: its first version; predecessor: its last one.
                chosen = versions[-1] if target_work == work_id else versions[0]
                result.append((chosen, f"relationship:{edge_id}"))
        return result

    def _work(self, version_id: str) -> str | None:
        return self.session.scalar(sa.select(m.LegalVersion.legal_work_id).where(m.LegalVersion.id == version_id))

    def _amending_works(self, work_id: str | None) -> set[str]:
        if work_id is None:
            return set()
        r = m.LegalRelationship
        documents = self.session.scalars(
            sa.select(r.source_entity_id).where(
                r.target_entity_type == EntityType.WORK,
                r.target_entity_id == work_id,
                r.relationship_type.in_(
                    [RelationshipType.AMENDS, RelationshipType.PARTIALLY_REPEALS, RelationshipType.SUPPLEMENTS]
                ),
                r.status != FactStatus.REJECTED,
            )
        ).all()
        if not documents:
            return set()
        works = self.session.scalars(
            sa.select(m.LegalDocument.legal_work_id).where(m.LegalDocument.id.in_(documents))
        ).all()
        return {w for w in works if w is not None}


def clear_alignment_cache() -> None:
    with _alignment_lock:
        _alignment_cache.clear()
