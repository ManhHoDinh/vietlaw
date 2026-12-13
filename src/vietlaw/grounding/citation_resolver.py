"""Resolve parsed citations to canonical entities: instrument -> version -> provision, with reasons and evidence.

Workflow per mention (each step appends a reason, so every outcome explains itself):

1. extract     the parser found the mention (``citation_parser``)
2. normalize   canonical target key, e.g. ``num:105/2020/NĐ-CP|dieu-10``
3. instrument  which LegalWork: the citing one ("Luật này", "Điều này", bare "Điều 15"), by number, or by title
4. version     the version in force on the resolution date (a citation means the law as it applies then)
5. provision   the exact path in that version; never silently replaced by another provision
6. temporal    the version and the provision's own window contain the date
7. evidence    the target provision's text is attached; the mention text is checked at its offsets
8. outcome     RESOLVED / PARTIALLY_RESOLVED / AMBIGUOUS / UNRESOLVED / INVALID, ranked candidates, confidence

Confidence is a score for *how the answer was reached*, not a probability of being right. Only RESOLVED outcomes
reached by deterministic methods with confidence >= ``AUTO_VALIDATE`` are stored as ``validated``; everything else
is a ``candidate`` for review.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import CitationOutcome, EntityType, FactStatus, ResolutionMethod, VersionPolicy, VersionStatus
from vietlaw.grounding.citation_parser import (
    PARSER_VERSION,
    InstrumentKind,
    ParsedCitation,
    named_instruments,
    normalize_title,
    parse_citations,
)
from vietlaw.ingest import ids
from vietlaw.ingest.parser import ParsedDocument
from vietlaw.logs import get_logger

log = get_logger(__name__)

RESOLVER_VERSION = "citation-resolver-v1"
AUTO_VALIDATE = 0.9
_DETERMINISTIC = {ResolutionMethod.RELATIVE_PATH, ResolutionMethod.ANAPHORA, ResolutionMethod.EXACT_NUMBER}
_EVIDENCE_CHARS = 500

# Base confidence of each way of identifying the instrument (documented in docs/architecture/10_grounding.md).
_BASE = {
    "relative": 1.0,  # "khoản 2 Điều này": the citing article itself
    "self": 0.98,  # "Điều 23 của Bộ luật này"
    "number": 0.97,  # "Nghị định số 105/2020/NĐ-CP"
    "title_unique": 0.9,  # "Bộ luật Tố tụng dân sự": one stored work has this title
    "implicit": 0.85,  # bare "Điều 15": drafting convention says the citing document
    "title_by_date": 0.75,  # several works share the title; the one in force on the date was taken
    "quoted_anaphora": 0.6,  # "Luật này" inside quoted amending text: the amended law, inferred from context
    "context_instrument": 0.6,  # bare reference that does not fit the citing document; the context names a law
}


@dataclass(frozen=True, slots=True)
class CitingContext:
    """Where a citation was written. ``as_of`` is the date the citation is read on (default: version start)."""

    provision_id: str
    provision_path: str
    version_id: str
    work_id: str
    as_of: dt.date
    text: str = ""  # the citing provision's own text, used to find the instrument before a quote
    # The enclosing provisions' text (article heading, parent intro): "Nghị định này quy định chi tiết ... Bộ luật
    # Lao động về: ... 6. ... theo khoản 5 Điều 107" names the instrument of the bare references below it.
    context_text: str = ""


@dataclass(slots=True)
class Candidate:
    target_type: EntityType
    target_id: str
    target_path: str | None
    method: ResolutionMethod
    confidence: float
    reasons: list[str]
    evidence_text: str | None = None
    rank: int = 1


@dataclass(slots=True)
class ResolutionOutcome:
    citation: ParsedCitation
    target_key: str
    outcome: CitationOutcome
    candidates: list[Candidate] = field(default_factory=list[Candidate])
    reasons: list[str] = field(default_factory=list[str])

    @property
    def selected(self) -> Candidate | None:
        # Only an exact resolution is selected. A partial one keeps its candidates (the nearest existing provision,
        # other versions) for review instead of pointing the citation at a provision it did not name.
        if self.outcome is CitationOutcome.RESOLVED and self.candidates:
            return self.candidates[0]
        return None

    @property
    def certified(self) -> bool:
        chosen = self.selected
        return (
            chosen is not None
            and self.outcome is CitationOutcome.RESOLVED
            and chosen.method in _DETERMINISTIC
            and chosen.confidence >= AUTO_VALIDATE
        )


@dataclass(slots=True)
class PendingVersion:
    """A document being grounded but not stored yet: its citations to itself must still resolve.

    Holds transient (never added to the session) version and provision objects built from the parsed tree.
    """

    work_id: str
    title: str
    version: m.LegalVersion
    provisions: dict[str, m.LegalProvision]

    @classmethod
    def from_parsed(
        cls, work_id: str, version_id: str, valid_from: dt.date, parsed: ParsedDocument, *, title: str
    ) -> PendingVersion:
        version = m.LegalVersion(
            id=version_id, legal_work_id=work_id, valid_from=valid_from, valid_to=None, status=VersionStatus.ACTIVE
        )
        provisions = {
            node.path: m.LegalProvision(
                id=ids.provision_id(version_id, node.path),
                legal_version_id=version_id,
                provision_type=node.provision_type,
                path=node.path,
                ordinal=0,
                exact_text=node.full_text,
                effective_from=None,
            )
            for node in parsed.all_nodes()
        }
        return cls(work_id, title, version, provisions)


@dataclass(frozen=True, slots=True)
class _Work:
    id: str
    title: str
    identity_key: str | None
    number: str | None


class CitationResolver:
    """Stateless apart from per-run caches; safe to reuse for one session."""

    def __init__(self, session: Session, *, pending: PendingVersion | None = None) -> None:
        self.session = session
        self.pending = pending
        self._works: list[_Work] | None = None
        self._paths: dict[str, dict[str, m.LegalProvision]] = {}

    # -- lookups -------------------------------------------------------------------------------------------
    def works(self) -> list[_Work]:
        if self._works is None:
            rows = self.session.execute(
                sa.select(m.LegalWork.id, m.LegalWork.canonical_title, m.LegalWork.identity_key, m.LegalWork.aliases)
            ).all()
            self._works = [_Work(i, t, k, a[0] if a else None) for i, t, k, a in rows]
            if self.pending is not None and all(w.id != self.pending.work_id for w in self._works):
                self._works.append(_Work(self.pending.work_id, self.pending.title, None, None))
        return self._works

    def _provisions(self, version_id: str) -> dict[str, m.LegalProvision]:
        if self.pending is not None and version_id == self.pending.version.id and version_id not in self._paths:
            stored = self.session.scalar(
                sa.select(sa.func.count())
                .select_from(m.LegalProvision)
                .where(m.LegalProvision.legal_version_id == version_id)
            )
            if not stored:
                self._paths[version_id] = self.pending.provisions
        if version_id not in self._paths:
            rows = self.session.scalars(
                sa.select(m.LegalProvision).where(m.LegalProvision.legal_version_id == version_id)
            )
            self._paths[version_id] = {p.path: p for p in rows}
        return self._paths[version_id]

    def _versions(self, work_id: str) -> list[m.LegalVersion]:
        versions = list(
            self.session.scalars(
                sa.select(m.LegalVersion)
                .where(m.LegalVersion.legal_work_id == work_id, m.LegalVersion.status != VersionStatus.DRAFT)
                .order_by(m.LegalVersion.valid_from)
            )
        )
        pending = self.pending
        if pending is not None and work_id == pending.work_id and all(v.id != pending.version.id for v in versions):
            versions = sorted([*versions, pending.version], key=lambda v: v.valid_from)
        return versions

    @staticmethod
    def _in_force(version: m.LegalVersion, day: dt.date) -> bool:
        return version.valid_from <= day and (version.valid_to is None or version.valid_to > day)

    # -- step 3: instrument --------------------------------------------------------------------------------
    def _instrument(
        self, citation: ParsedCitation, context: CitingContext | None
    ) -> tuple[list[tuple[str, str, ResolutionMethod]], list[str]]:
        """Candidate works as (work id, confidence key, method), plus reasons."""
        instrument = citation.instrument
        if instrument.kind in {InstrumentKind.SELF, InstrumentKind.IMPLICIT}:
            if context is None:
                return [], ["instrument: 'this document' with no citing document"]
            if citation.in_quote:
                named = self._named_before_quote(citation, context)
                if named is not None:
                    return [(named, "quoted_anaphora", ResolutionMethod.ANAPHORA)], [
                        f"instrument: inside quoted amending text, read as the amended law {named}"
                    ]
                return [], ["instrument: inside quoted amending text and no amended law is named before the quote"]
            if instrument.kind is InstrumentKind.IMPLICIT:
                return [(context.work_id, "implicit", ResolutionMethod.SAME_DOCUMENT)], [
                    "instrument: bare reference, read as the citing document (drafting convention)"
                ]
            relative = citation.target is not None and (citation.target.this_article or citation.target.this_clause)
            key, method = (
                ("relative", ResolutionMethod.RELATIVE_PATH) if relative else ("self", ResolutionMethod.ANAPHORA)
            )
            return [(context.work_id, key, method)], [f"instrument: the citing document ({context.work_id})"]
        if instrument.kind is InstrumentKind.NUMBER and instrument.number:
            key, _ = ids.work_identity_key(instrument.number)
            hits = [w for w in self.works() if w.identity_key == key]
            if not hits:  # local numbers carry the issuer in the key; fall back to the document number
                number = instrument.number.upper()
                hits = [w for w in self.works() if w.number and w.number.upper() == number]
            if not hits:
                return [], [f"instrument: {instrument.number} is not in the corpus"]
            return [(w.id, "number", ResolutionMethod.EXACT_NUMBER) for w in hits], [
                f"instrument: number {instrument.number} -> {', '.join(w.id for w in hits)}"
            ]
        title = normalize_title(instrument.title or "")
        hits = [w for w in self.works() if _title_matches(normalize_title(w.title), title)]
        if instrument.year:
            dated = [w for w in hits if w.number and f"/{instrument.year}/" in w.number]
            hits = dated or hits
        if not hits:
            return [], [f"instrument: no stored work is titled '{instrument.title}'"]
        if len(hits) == 1:
            return [(hits[0].id, "title_unique", ResolutionMethod.EXACT_TITLE)], [
                f"instrument: title '{instrument.title}' matches only {hits[0].id}"
            ]
        return [(w.id, "title_by_date", ResolutionMethod.EXACT_TITLE) for w in hits], [
            f"instrument: title '{instrument.title}' matches {len(hits)} works: {', '.join(w.id for w in hits)}"
        ]

    def _named_before_quote(self, citation: ParsedCitation, context: CitingContext) -> str | None:
        before = context.text[: citation.start]
        quote = max(before.rfind("“"), before.rfind('"'))
        return self._last_named_work(before[:quote] if quote >= 0 else before, context.as_of) or (
            self._last_named_work(context.context_text, context.as_of)
        )

    def _last_named_work(self, text: str, day: dt.date) -> str | None:
        """The last instrument named by number or title in ``text``, if it identifies one stored work."""
        named = named_instruments(text)
        if not named:
            return None
        works, _ = self._instrument(ParsedCitation(named[-1].title or "", 0, 0, None, named[-1]), None)
        ids_ = [w for w, _, _ in works]
        if len(ids_) > 1:  # e.g. two codes share the title: the one in force on the date
            ids_ = [w for w in ids_ if any(self._in_force(v, day) for v in self._versions(w))]
        return ids_[0] if len(ids_) == 1 else None

    # -- steps 4-8 -----------------------------------------------------------------------------------------
    def resolve(
        self, citation: ParsedCitation, context: CitingContext | None, *, as_of: dt.date | None = None
    ) -> ResolutionOutcome:
        day = as_of or (context.as_of if context else dt.date.today())
        citing_path = context.provision_path if context else None
        target_key = citation.target_key(citing_path)
        outcome = ResolutionOutcome(citation, target_key, CitationOutcome.UNRESOLVED)
        outcome.reasons.append(f"normalized: {target_key}")

        works, reasons = self._instrument(citation, context)
        outcome.reasons.extend(reasons)
        if not works:
            if citation.in_quote:
                outcome.outcome = CitationOutcome.AMBIGUOUS
            return outcome

        path = citation.target.path(citing_path) if citation.target else None
        if citation.target is not None and path is None:
            outcome.outcome = CitationOutcome.INVALID
            outcome.reasons.append(f"provision: '{citation.target.label}' cannot be placed under {citing_path}")
            return outcome

        per_work = [self._resolve_in_work(work_id, key, method, path, day) for work_id, key, method in works]
        outcome.reasons.extend(r.reason for r in per_work if r.reason)
        if len(per_work) > 1:
            in_force = [c for c in per_work if c.candidate is not None and c.in_force]
            chosen_candidate = in_force[0].candidate if len(in_force) == 1 else None
            if chosen_candidate is not None:
                chosen = in_force[0]
                chosen_candidate.reasons.append(f"disambiguated: the only matching work in force on {day}")
                others = [o.candidate for o in per_work if o is not chosen and o.candidate is not None]
                outcome.candidates = [chosen_candidate, *others]
                outcome.outcome = chosen.outcome
            else:
                outcome.outcome = CitationOutcome.AMBIGUOUS
                outcome.candidates = [c.candidate for c in per_work if c.candidate]
                outcome.reasons.append(f"ambiguous: {len(in_force)} matching works in force on {day}")
        else:
            only = per_work[0]
            outcome.outcome = only.outcome
            outcome.candidates = [only.candidate] if only.candidate else []
            outcome.candidates.extend(only.alternatives)
            self._try_context_instrument(citation, context, outcome, path, day)
        for rank, candidate in enumerate(outcome.candidates, start=1):
            candidate.rank = rank
        return outcome

    def _try_context_instrument(
        self,
        citation: ParsedCitation,
        context: CitingContext | None,
        outcome: ResolutionOutcome,
        path: str | None,
        day: dt.date,
    ) -> None:
        """A bare reference may belong to the law its context names ("quy định chi tiết ... Luật X về: 1. ... Điều 2").

        - It does not fit the citing document: take the named law (as a candidate, never certified).
        - It fits both: AMBIGUOUS with both candidates; a reviewer decides.
        """
        if context is None or citation.instrument.kind is not InstrumentKind.IMPLICIT or citation.in_quote:
            return
        fits_citing = outcome.outcome is CitationOutcome.RESOLVED
        if not fits_citing and outcome.outcome not in {CitationOutcome.INVALID, CitationOutcome.PARTIALLY_RESOLVED}:
            return
        # Only the enclosing provisions count when the citing document also fits; a law mentioned earlier in the
        # same sentence is too weak a signal to override it.
        before = context.text[: citation.start]
        text = context.context_text if fits_citing else f"{context.context_text}\n{before}"
        named = self._last_named_work(text, day)
        if named is None or named == context.work_id:
            return
        alt = self._resolve_in_work(named, "context_instrument", ResolutionMethod.ANAPHORA, path, day)
        if alt.candidate is None or alt.outcome not in {CitationOutcome.RESOLVED, CitationOutcome.PARTIALLY_RESOLVED}:
            return
        if fits_citing:
            if alt.outcome is not CitationOutcome.RESOLVED:
                return
            alt.candidate.reasons.insert(0, f"instrument: the surrounding text names {named}, which also has {path}")
            outcome.outcome = CitationOutcome.AMBIGUOUS
            outcome.reasons.append(f"ambiguous: {path} exists in the citing document and in {named}")
            outcome.candidates = [alt.candidate, *outcome.candidates]
            return
        alt.candidate.reasons.insert(
            0, f"instrument: {path} does not fit the citing document; the surrounding text names {named}"
        )
        outcome.outcome = alt.outcome
        outcome.candidates = [alt.candidate, *alt.alternatives, *outcome.candidates]

    def _resolve_in_work(
        self, work_id: str, key: str, method: ResolutionMethod, path: str | None, day: dt.date
    ) -> _WorkResult:
        base = _BASE[key]
        versions = self._versions(work_id)
        if not versions:
            return _WorkResult(
                CitationOutcome.UNRESOLVED, None, False, reason=f"version: {work_id} has no released version"
            )
        current = next((v for v in reversed(versions) if self._in_force(v, day)), None)
        reasons: list[str] = []
        in_force = current is not None
        if current is None:
            earlier = [v for v in versions if v.valid_from <= day]
            current = earlier[-1] if earlier else versions[0]
            base *= 0.6
            when = "ended before" if earlier else "starts after"
            reasons.append(f"version: no version of {work_id} is in force on {day}; {current.id} ({when}) used")
        else:
            reasons.append(f"version: {current.id} in force on {day}")
        if path is None:  # the instrument itself is cited
            return _WorkResult(
                CitationOutcome.RESOLVED if in_force else CitationOutcome.PARTIALLY_RESOLVED,
                Candidate(EntityType.WORK, work_id, None, method, round(base, 3), reasons),
                in_force,
            )

        provisions = self._provisions(current.id)
        target = provisions.get(path)
        if target is not None:
            reasons.append(f"provision: {path} exists in {current.id}")
            if target.effective_from and target.effective_from > day:
                base *= 0.7
                reasons.append(f"temporal: {path} takes effect only on {target.effective_from}")
            candidate = Candidate(
                EntityType.PROVISION,
                target.id,
                path,
                method,
                round(base, 3),
                reasons,
                target.exact_text[:_EVIDENCE_CHARS],
            )
            status = CitationOutcome.RESOLVED if in_force else CitationOutcome.PARTIALLY_RESOLVED
            return _WorkResult(status, candidate, in_force)

        # The exact provision is missing. Never substitute another one silently: say what exists instead.
        elsewhere = [v for v in versions if v.id != current.id and path in self._provisions(v.id)]
        ancestor = _nearest_ancestor(path, provisions)
        alternatives = [
            Candidate(
                EntityType.PROVISION,
                self._provisions(v.id)[path].id,
                path,
                method,
                round(base * 0.5, 3),
                [
                    f"provision: {path} exists in {v.id} [{v.valid_from}, {v.valid_to or '∞'}), "
                    f"not in the version in force on {day}"
                ],
                self._provisions(v.id)[path].exact_text[:_EVIDENCE_CHARS],
            )
            for v in elsewhere
        ]
        if ancestor is not None:
            reasons.append(
                f"provision: {path} not found in {current.id}; nearest existing provision is {ancestor.path}"
            )
            candidate = Candidate(
                EntityType.PROVISION,
                ancestor.id,
                ancestor.path,
                method,
                round(base * 0.6, 3),
                reasons,
                ancestor.exact_text[:_EVIDENCE_CHARS],
            )
            return _WorkResult(CitationOutcome.PARTIALLY_RESOLVED, candidate, in_force, alternatives)
        if alternatives:
            reasons.append(f"provision: {path} not in {current.id} but exists in other versions")
            candidate = Candidate(EntityType.VERSION, current.id, None, method, round(base * 0.4, 3), reasons)
            return _WorkResult(CitationOutcome.PARTIALLY_RESOLVED, candidate, in_force, alternatives)
        reasons.append(f"provision: {path} exists in no version of {work_id}")
        return _WorkResult(
            CitationOutcome.INVALID, Candidate(EntityType.WORK, work_id, path, method, 0.0, reasons), in_force
        )


@dataclass(slots=True)
class _WorkResult:
    outcome: CitationOutcome
    candidate: Candidate | None
    in_force: bool
    alternatives: list[Candidate] = field(default_factory=list[Candidate])
    reason: str | None = None


def _title_matches(stored: str, cited: str) -> bool:
    """The cited title equals the stored one, or starts with it ("bo luat lao dong hien hanh")."""
    return bool(cited) and (cited == stored or cited.startswith(stored + " "))


def _nearest_ancestor(path: str, provisions: dict[str, m.LegalProvision]) -> m.LegalProvision | None:
    parts = path.split("/")
    for size in range(len(parts) - 1, 0, -1):
        found = provisions.get("/".join(parts[:size]))
        if found is not None:
            return found
    return None


# --- Own text, batch resolution, storage -----------------------------------------------------------------------
def own_text(provision: m.LegalProvision, children: Sequence[m.LegalProvision]) -> tuple[str, int]:
    """The provision's own words (without its children's text or its heading line), and their offset in exact_text.

    A parent's exact_text contains its children's text; reading citations from it would count each one twice.
    """
    text = provision.exact_text
    end = len(text)
    for child in children:
        probe = child.exact_text[:60]
        found = text.find(probe) if probe else -1
        if 0 <= found < end:
            end = found
    start = 0
    if provision.provision_type.value == "article":
        newline = text.find("\n")
        first_line = text[: newline if newline >= 0 else len(text)]
        if first_line.lstrip().lower().startswith("điều "):
            start = newline + 1 if newline >= 0 else len(text)
    return text[start:end], start


def context_text(
    provision: m.LegalProvision, by_id: dict[str, m.LegalProvision], own: dict[str, tuple[str, int]]
) -> str:
    """Article heading and the own text of every enclosing provision, outermost first."""
    parts: list[str] = []
    node = provision
    chain = [provision]
    while node.parent_provision_id and node.parent_provision_id in by_id:
        node = by_id[node.parent_provision_id]
        chain.append(node)
        parts.append(own[node.id][0])
    article = next((n for n in chain if n.provision_type.value == "article"), None)
    if article is not None:
        parts.append(article.exact_text.split("\n", 1)[0])  # the heading line names the subject
    return "\n".join(reversed(parts))


@dataclass(slots=True)
class BatchStats:
    provisions: int = 0
    mentions: int = 0
    skipped_reviewed: int = 0
    by_outcome: dict[str, int] = field(default_factory=dict[str, int])


def resolve_version(session: Session, version_id: str, *, resolver: CitationResolver | None = None) -> BatchStats:
    """Parse, resolve and store every citation in one version (idempotent; reviewed decisions are kept)."""
    resolver = resolver or CitationResolver(session)
    version = session.get(m.LegalVersion, version_id)
    if version is None:
        raise LookupError(f"no version {version_id}")
    provisions = list(
        session.scalars(
            sa.select(m.LegalProvision)
            .where(m.LegalProvision.legal_version_id == version_id)
            .order_by(m.LegalProvision.ordinal)
        )
    )
    children: dict[str | None, list[m.LegalProvision]] = {}
    by_id = {p.id: p for p in provisions}
    for p in provisions:
        children.setdefault(p.parent_provision_id, []).append(p)
    own = {p.id: own_text(p, children.get(p.id, [])) for p in provisions}
    stats = BatchStats()
    for provision in provisions:
        text, offset = own[provision.id]
        context = CitingContext(
            provision.id,
            provision.path,
            version.id,
            version.legal_work_id,
            version.valid_from,
            text,
            context_text(provision, by_id, own),
        )
        outcomes = [resolver.resolve(c, context) for c in parse_citations(text)]
        stats.provisions += 1
        written, skipped = store_outcomes(session, provision.id, outcomes, offset=offset, as_of=version.valid_from)
        stats.mentions += written
        stats.skipped_reviewed += skipped
        for o in outcomes:
            stats.by_outcome[o.outcome.value] = stats.by_outcome.get(o.outcome.value, 0) + 1
    session.flush()
    log.info("citations_resolved", version_id=version_id, mentions=stats.mentions, outcomes=stats.by_outcome)
    return stats


def store_outcomes(
    session: Session, provision_id: str, outcomes: Iterable[ResolutionOutcome], *, offset: int = 0, as_of: dt.date
) -> tuple[int, int]:
    """Upsert mentions and replace their machine resolutions. Human-reviewed resolutions are never overwritten."""
    written = skipped = 0
    now = dt.datetime.now(dt.UTC)
    for outcome in outcomes:
        c = outcome.citation
        start, end = c.start + offset, c.end + offset
        mention_id = ids.mention_id(provision_id, start, end, c.raw, outcome.target_key)
        mention = session.get(m.CitationMention, mention_id)
        if mention is not None:
            reviewed = session.scalar(
                sa.select(sa.func.count())
                .select_from(m.CitationResolution)
                .where(m.CitationResolution.mention_id == mention_id, m.CitationResolution.reviewed_by.is_not(None))
            )
            if reviewed:
                skipped += 1
                continue
            session.execute(sa.delete(m.CitationResolution).where(m.CitationResolution.mention_id == mention_id))
        else:
            mention = m.CitationMention(
                id=mention_id,
                from_provision_id=provision_id,
                char_start=start,
                char_end=end,
                raw_text=c.raw,
                context_kind=c.context_kind,
                parser_version=PARSER_VERSION,
                target_key=outcome.target_key,
            )
            session.add(mention)
        mention.normalized = {**c.normalized(), "reasons": outcome.reasons}
        mention.outcome = outcome.outcome
        mention.resolver_version = RESOLVER_VERSION
        mention.resolved_at = now
        session.flush()
        chosen = outcome.selected
        for candidate in outcome.candidates:
            is_selected = candidate is chosen
            status = FactStatus.VALIDATED if (is_selected and outcome.certified) else FactStatus.CANDIDATE
            target = candidate.target_id + (
                f"#{candidate.target_path}"
                if candidate.target_type is EntityType.WORK and candidate.target_path
                else ""
            )
            session.add(
                m.CitationResolution(
                    id=f"{mention_id}->{target}",
                    mention_id=mention_id,
                    target_entity_type=candidate.target_type,
                    target_entity_id=candidate.target_id,
                    target_path=candidate.target_path,
                    version_policy=VersionPolicy.DYNAMIC,
                    resolved_as_of=as_of,
                    method=candidate.method,
                    confidence=candidate.confidence,
                    status=status,
                    rank=candidate.rank,
                    selected=is_selected,
                    reasons=candidate.reasons,
                    evidence_text=candidate.evidence_text,
                    resolver_version=RESOLVER_VERSION,
                )
            )
        written += 1
    session.flush()
    return written, skipped
