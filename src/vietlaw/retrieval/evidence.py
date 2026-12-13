"""Evidence items: what retrieval hands to the agent and the API, one per article, with everything needed to cite it.

Each item says which work, document, version and provision the text comes from, the exact text, the clauses that
most likely hold the answer (evidence selection), how it was retrieved, and its temporal status on the date the
question is about. The status is computed, never assumed: a law that is promulgated but not in force, or one that
was replaced, is labelled as such even when the question named it on purpose.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType
from vietlaw.ingest.text import strip_accents
from vietlaw.legal.citations import path_label
from vietlaw.legal.versions import closing_edges
from vietlaw.retrieval.early import LateProvision
from vietlaw.retrieval.lexical import STOPWORDS, tokenize


class TemporalStatus(StrEnum):
    IN_FORCE = "in_force"
    PARTIALLY_IN_FORCE = "partially_in_force"  # some provisions of the article start later
    NOT_YET_IN_FORCE = "not_yet_in_force"
    NO_LONGER_IN_FORCE = "no_longer_in_force"
    NOT_CHECKED = "not_checked"  # history search: no date to check against


@dataclass(slots=True)
class Temporal:
    status: TemporalStatus
    checked_on: dt.date | None
    explanation: str
    applicable_on: list[dt.date] = field(default_factory=list[dt.date])  # change questions: dates it applies on
    not_yet_in_force: list[LateProvision] = field(default_factory=list[LateProvision])
    changes: list[str] = field(default_factory=list[str])  # recorded amendments / repeals touching the work


@dataclass(slots=True)
class Passage:
    provision_id: str
    path: str
    label: str
    text: str
    score: float
    reason: str  # cited | definition | best_match | first


@dataclass(slots=True)
class Retrieval:
    methods: list[str]  # e.g. ["vector", "lexical", "citation", "graph:cited_by"]
    ranks: dict[str, int]  # best rank of the article in each list
    fused_score: float
    rerank_score: float | None = None
    reasons: list[str] = field(default_factory=list[str])


@dataclass(slots=True)
class Provenance:
    source_id: str | None
    source_url: str | None
    raw_hash: str | None
    content_hash: str | None  # hash of the document's normalised text
    chunk_ids: list[str]
    index_version_id: str
    embedding_model_version: str | None
    chunking_version: str | None


@dataclass(slots=True)
class Evidence:
    rank: int
    score: float
    legal_work_id: str
    document_id: str | None
    document_number: str | None
    document_type: str
    title: str
    issuing_authority: str | None
    version_id: str
    version_valid_from: dt.date
    version_valid_to: dt.date | None
    provision_id: str
    path: str
    label: str
    article: str | None
    clause: str | None
    point: str | None
    heading: str | None
    effective_from: dt.date | None  # the provision's own start date when the law gives one, else the version's
    effective_to: dt.date | None
    text: str
    passages: list[Passage]
    retrieval: Retrieval
    temporal: Temporal
    provenance: Provenance

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)


_PATH_PART = re.compile(r"^(dieu|khoan|diem)-(.+)$")


def split_path(path: str) -> tuple[str | None, str | None, str | None]:
    parts: dict[str, str] = {}
    for segment in path.split("/"):
        match = _PATH_PART.match(segment)
        if match:
            parts[match.group(1)] = match.group(2).split("~")[0]
    return parts.get("dieu"), parts.get("khoan"), parts.get("diem")


def path_order(path: str) -> tuple[tuple[int, str], ...]:
    """Document order of paths: 'dieu-2/khoan-10' after 'dieu-2/khoan-9' (string order would put it first)."""
    key: list[tuple[int, str]] = []
    for segment in path.split("/"):
        kind, _, number = segment.rpartition("-")
        key.append((int(number), kind) if number.isdigit() else (10_000, segment))
    return tuple(key)


def paths_overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


# --- evidence selection ----------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Unit:
    id: str
    path: str
    type: ProvisionType
    text: str


def _passage_terms(query: str) -> tuple[set[str], bool]:
    accented = strip_accents(query) != query
    tokens = {t for t in tokenize(query) if t not in STOPWORDS and not t.isdigit()}
    return tokens, accented


def select_passages(
    query: str,
    units: list[_Unit],
    *,
    idf: dict[str, float],
    limit: int,
    pinned: list[tuple[str, str]],
    scoring: str = "bm25",
) -> list[Passage]:
    """Clauses of one article most likely to hold the answer.

    ``pinned``: (provision id, reason) placed first, e.g. the clause an exact citation names or a definition.
    The rest are clauses (each with its points' text) ranked against the query, accent-insensitive when the query
    has no accents. ``scoring``: ``bm25`` (term frequency, length-normalised) or ``coverage`` (the idf of each
    distinct query word the clause contains; ties go to the earlier clause, where Vietnamese drafting puts the
    main rule). Points are only returned when pinned.
    """
    by_id = {u.id: u for u in units}
    passages: list[Passage] = []
    for provision_id, reason in pinned:
        unit = by_id.get(provision_id)
        if unit is not None and all(p.provision_id != unit.id for p in passages):
            passages.append(Passage(unit.id, unit.path, path_label(unit.path), unit.text, 1.0, reason))
    clauses = [u for u in units if u.type is ProvisionType.CLAUSE]
    if not clauses:
        return passages[:limit]
    terms, accented = _passage_terms(query)
    texts: dict[str, list[str]] = {}
    for clause in clauses:
        body = " ".join(u.text for u in units if u.path == clause.path or u.path.startswith(clause.path + "/"))
        tokens = tokenize(body)
        texts[clause.id] = tokens if accented else [strip_accents(t) for t in tokens]
    query_terms = terms if accented else {strip_accents(t) for t in terms}
    average = sum(len(t) for t in texts.values()) / len(texts) or 1.0
    scored: list[tuple[float, _Unit]] = []
    for clause in clauses:
        counts = Counter(texts[clause.id])
        length = len(texts[clause.id]) or 1
        score = 0.0
        for term in query_terms:
            frequency = counts.get(term, 0)
            if not frequency:
                continue
            weight = idf.get(term, 1.0)
            if scoring == "coverage":
                score += weight
            else:
                score += weight * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / average))
        scored.append((round(score, 6), clause))
    scored.sort(key=lambda item: (-item[0], path_order(item[1].path)))
    for score, clause in scored:
        if len(passages) >= limit:
            break
        if score <= 0 or any(paths_overlap(p.path, clause.path) for p in passages):
            continue
        passages.append(
            Passage(clause.id, clause.path, path_label(clause.path), clause.text, round(score, 4), "best_match")
        )
    return passages[:limit]


# --- hydration --------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Candidate:
    """One ranked article before hydration."""

    article_id: str
    score: float
    chunk_ids: list[str]
    methods: list[str]
    ranks: dict[str, int]
    reasons: list[str] = field(default_factory=list[str])
    rerank_score: float | None = None
    pinned_provisions: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    late: list[LateProvision] = field(default_factory=list[LateProvision])


def temporal_of(
    session: Session,
    version: m.LegalVersion,
    *,
    checked_on: dt.date | None,
    dates: list[dt.date],
    late: list[LateProvision],
    early_from: dt.date | None,
    closing_cache: dict[str, list[str]],
) -> Temporal:
    work_id = version.legal_work_id
    if work_id not in closing_cache:
        notes: list[str] = []
        for edge in closing_edges(session, work_id):
            source = session.get(m.LegalDocument, edge.source_entity_id)
            label = source.document_number if source and source.document_number else edge.source_entity_id
            verb = {"replaces": "replaced", "repeals": "repealed"}.get(
                edge.relationship_type.value, edge.relationship_type.value
            )
            notes.append(f"{verb} by {label} from {edge.effective_date}")
        closing_cache[work_id] = notes
    changes = list(closing_cache[work_id])

    def applies(day: dt.date) -> bool:
        started = version.valid_from <= day or (early_from is not None and early_from <= day)
        return started and (version.valid_to is None or version.valid_to > day)

    applicable_on = [d for d in dates if applies(d)]
    if checked_on is None:
        window = f"{version.valid_from} to {version.valid_to or 'open'}"
        return Temporal(
            TemporalStatus.NOT_CHECKED, None, f"history search; version valid {window}", applicable_on, late, changes
        )
    if applies(checked_on):
        if late:
            first = min(p.effective_from for p in late)
            return Temporal(
                TemporalStatus.PARTIALLY_IN_FORCE,
                checked_on,
                f"in force on {checked_on}; some provisions start only on {first}",
                applicable_on,
                late,
                changes,
            )
        return Temporal(
            TemporalStatus.IN_FORCE,
            checked_on,
            f"in force on {checked_on} (from {version.valid_from})",
            applicable_on,
            late,
            changes,
        )
    if checked_on < version.valid_from:
        return Temporal(
            TemporalStatus.NOT_YET_IN_FORCE,
            checked_on,
            f"promulgated but not in force on {checked_on}; takes effect {version.valid_from}",
            applicable_on,
            late,
            changes,
        )
    ended = f"no longer in force on {checked_on}: ended {version.valid_to}"
    if changes:
        ended += f" ({'; '.join(changes)})"
    return Temporal(TemporalStatus.NO_LONGER_IN_FORCE, checked_on, ended, applicable_on, late, changes)


def build_evidence(
    session: Session,
    query: str,
    candidates: list[Candidate],
    *,
    checked_on: dt.date | None,
    dates: list[dt.date],
    index: m.IndexVersion,
    idf: dict[str, float],
    passages_per_item: int,
    early_by_chunk: dict[str, dt.date],
    passage_scoring: str = "bm25",
) -> list[Evidence]:
    if not candidates:
        return []
    article_ids = [c.article_id for c in candidates]
    version_ids = {a.partition("#")[0] for a in article_ids}
    versions = {v.id: v for v in session.scalars(sa.select(m.LegalVersion).where(m.LegalVersion.id.in_(version_ids)))}
    works = {
        w.id: w
        for w in session.scalars(
            sa.select(m.LegalWork).where(m.LegalWork.id.in_({v.legal_work_id for v in versions.values()}))
        )
    }
    authorities = dict(session.execute(sa.select(m.LegalAuthority.id, m.LegalAuthority.name)).all())
    documents: dict[str, m.LegalDocument] = {}
    for version_id, document in session.execute(
        sa.select(m.LegalVersionDocument.legal_version_id, m.LegalDocument)
        .join(m.LegalDocument, m.LegalDocument.id == m.LegalVersionDocument.legal_document_id)
        .where(m.LegalVersionDocument.legal_version_id.in_(version_ids))
        .order_by(m.LegalVersionDocument.ordinal.desc())
    ):
        documents[version_id] = document  # lowest ordinal (the original text) wins
    # Every provision of each article: the article itself, its clauses and points.
    conditions = [
        sa.and_(
            m.LegalProvision.legal_version_id == a.partition("#")[0],
            sa.or_(m.LegalProvision.id == a, m.LegalProvision.id.like(f"{a}/%")),
        )
        for a in article_ids
    ]
    units: dict[str, list[_Unit]] = defaultdict(list)
    articles: dict[str, m.LegalProvision] = {}
    for provision in session.scalars(sa.select(m.LegalProvision).where(sa.or_(*conditions))):
        article_id = f"{provision.legal_version_id}#{provision.path.split('/')[0]}"
        if provision.id == article_id:
            articles[article_id] = provision
        units[article_id].append(_Unit(provision.id, provision.path, provision.provision_type, provision.exact_text))
    chunk_texts = dict(
        session.execute(
            sa.select(m.LegalChunk.id, m.LegalChunk.chunk_text).where(
                m.LegalChunk.id.in_([cid for c in candidates for cid in c.chunk_ids])
            )
        ).all()
    )
    closing_cache: dict[str, list[str]] = {}
    evidence: list[Evidence] = []
    for rank, candidate in enumerate(candidates, start=1):
        version_id, _, path = candidate.article_id.partition("#")
        version = versions.get(version_id)
        article = articles.get(candidate.article_id)
        if version is None or article is None:
            continue
        work = works[version.legal_work_id]
        document = documents.get(version_id)
        article_no, clause, point = split_path(path)
        early = min((early_by_chunk[c] for c in candidate.chunk_ids if c in early_by_chunk), default=None)
        text = "\n".join(chunk_texts[c] for c in candidate.chunk_ids if c in chunk_texts) or article.exact_text
        number = work.aliases[0] if work.aliases else (document.document_number if document else None)
        evidence.append(
            Evidence(
                rank=rank,
                score=round(candidate.score, 6),
                legal_work_id=work.id,
                document_id=document.id if document else None,
                document_number=number,
                document_type=work.document_type.value,
                title=work.canonical_title,
                issuing_authority=authorities.get(work.issuing_authority_id or ""),
                version_id=version.id,
                version_valid_from=version.valid_from,
                version_valid_to=version.valid_to,
                provision_id=candidate.article_id,
                path=path,
                label=f"{path_label(path)} {work.canonical_title}" + (f" ({number})" if number else ""),
                article=article_no,
                clause=clause,
                point=point,
                heading=article.heading,
                effective_from=article.effective_from or version.valid_from,
                effective_to=article.effective_to or version.valid_to,
                text=text,
                passages=select_passages(
                    query,
                    units[candidate.article_id],
                    idf=idf,
                    limit=passages_per_item,
                    pinned=candidate.pinned_provisions,
                    scoring=passage_scoring,
                ),
                retrieval=Retrieval(
                    candidate.methods,
                    candidate.ranks,
                    round(candidate.score, 6),
                    candidate.rerank_score,
                    candidate.reasons,
                ),
                temporal=temporal_of(
                    session,
                    version,
                    checked_on=checked_on,
                    dates=dates,
                    late=candidate.late,
                    early_from=early,
                    closing_cache=closing_cache,
                ),
                provenance=Provenance(
                    source_id=document.source_id if document else None,
                    source_url=document.source_url if document else None,
                    raw_hash=document.raw_hash if document else None,
                    content_hash=document.content_hash if document else None,
                    chunk_ids=candidate.chunk_ids,
                    index_version_id=index.id,
                    embedding_model_version=index.embedding_model_version,
                    chunking_version=index.chunking_version,
                ),
            )
        )
    return evidence


def idf_table(document_frequency: dict[str, int], documents: int) -> dict[str, float]:
    return {term: math.log(1 + (documents - df + 0.5) / (df + 0.5)) for term, df in document_frequency.items()}
