"""Provision comparison across versions (FR-13, M5): align, diff, classify.

Three entry points, all read-only:
- ``compare_provisions``: two given provisions, diffed and compared clause by clause.
- ``align_versions``: every article of one version paired with its counterpart in another.
- ``find_counterpart``: where a provision was (or went) in the neighbouring version.

Texts and diffs are exact. Pairings made by text similarity carry their score and a review flag, and the change
classification is a list of keyword signals: neither is a statement about legal effect.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType
from vietlaw.legal.alignment import Alignment, Candidate, Match, MatchMethod, Unit, align
from vietlaw.legal.citations import path_label
from vietlaw.legal.textdiff import Classification, Segment, classify_change, diff_words, similarity, strip_marker
from vietlaw.legal.versions import next_versions, previous_versions

Direction = Literal["previous", "next"]
MAX_ALIGNMENT_PAIRS = 1_000_000
_COMPARABLE = (ProvisionType.ARTICLE, ProvisionType.CLAUSE, ProvisionType.POINT)


class ComparisonError(ValueError):
    """The request cannot be compared (for example a chapter, or a version against itself)."""


class NotFoundError(ComparisonError):
    """A provision or version id that is not in the store."""


class ChangeStatus(StrEnum):
    IDENTICAL = "identical"
    MODIFIED = "modified"
    ADDED = "added"  # no counterpart found in the old version
    REMOVED = "removed"  # no counterpart found in the new version


@dataclass(frozen=True, slots=True)
class ProvisionRef:
    provision_id: str
    citation: str
    path: str
    heading: str | None
    text: str
    version_id: str
    work_id: str
    valid_from: dt.date
    valid_to: dt.date | None


@dataclass(frozen=True, slots=True)
class Pairing:
    """How two provisions were paired. ``None`` on a comparison means the caller named both sides."""

    method: MatchMethod
    score: float
    margin: float
    needs_review: bool


@dataclass(slots=True)
class ProvisionComparison:
    status: ChangeStatus
    old: ProvisionRef | None
    new: ProvisionRef | None
    pairing: Pairing | None
    similarity: float | None  # 0-1 word overlap between the two texts; None when one side is missing
    segments: list[Segment]
    classification: Classification
    children: list[ProvisionComparison] = field(default_factory=list["ProvisionComparison"])
    closest: tuple[ProvisionRef, float] | None = None  # for added/removed: nearest candidate on the other side


@dataclass(frozen=True, slots=True)
class AlignedPair:
    status: ChangeStatus
    old: ProvisionRef | None
    new: ProvisionRef | None
    pairing: Pairing | None
    closest: tuple[ProvisionRef, float] | None


@dataclass(slots=True)
class VersionAlignment:
    old_version: m.LegalVersion
    new_version: m.LegalVersion
    same_work: bool
    pairs: list[AlignedPair]

    def counts(self) -> dict[str, int]:
        totals = {status.value: 0 for status in ChangeStatus}
        for pair in self.pairs:
            totals[pair.status.value] += 1
        totals["needs_review"] = sum(1 for pair in self.pairs if pair.pairing and pair.pairing.needs_review)
        return totals


@dataclass(slots=True)
class Counterpart:
    source: ProvisionRef
    direction: Direction
    target_version: m.LegalVersion | None
    match: ProvisionRef | None
    pairing: Pairing | None
    alternatives: list[tuple[ProvisionRef, float]] = field(default_factory=list[tuple[ProvisionRef, float]])
    notes: list[str] = field(default_factory=list[str])


class _Loader:
    """Provision lookups for one request, with versions and works fetched once."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self._versions: dict[str, m.LegalVersion] = {}
        self._titles: dict[str, str] = {}

    def version(self, version_id: str) -> m.LegalVersion:
        if version_id not in self._versions:
            version = self.session.get(m.LegalVersion, version_id)
            if version is None:
                raise NotFoundError(f"no version {version_id!r}")
            self._versions[version_id] = version
        return self._versions[version_id]

    def provision(self, provision_id: str) -> m.LegalProvision:
        provision = self.session.get(m.LegalProvision, provision_id)
        if provision is None:
            raise NotFoundError(f"no provision {provision_id!r}")
        return provision

    def ref(self, provision: m.LegalProvision) -> ProvisionRef:
        version = self.version(provision.legal_version_id)
        if version.legal_work_id not in self._titles:
            work = self.session.get(m.LegalWork, version.legal_work_id)
            number = work.aliases[0] if work and work.aliases else None
            title = work.canonical_title if work else version.legal_work_id
            self._titles[version.legal_work_id] = f"{title} ({number})" if number else title
        return ProvisionRef(
            provision_id=provision.id,
            citation=f"{path_label(provision.path)} {self._titles[version.legal_work_id]}",
            path=provision.path,
            heading=provision.heading,
            text=provision.exact_text,
            version_id=version.id,
            work_id=version.legal_work_id,
            valid_from=version.valid_from,
            valid_to=version.valid_to,
        )

    def children(self, provision_id: str) -> list[m.LegalProvision]:
        return list(
            self.session.scalars(
                sa.select(m.LegalProvision)
                .where(m.LegalProvision.parent_provision_id == provision_id)
                .order_by(m.LegalProvision.ordinal)
            ).all()
        )

    def articles(self, version_id: str) -> list[m.LegalProvision]:
        return list(
            self.session.scalars(
                sa.select(m.LegalProvision)
                .where(
                    m.LegalProvision.legal_version_id == version_id,
                    m.LegalProvision.provision_type == ProvisionType.ARTICLE,
                )
                .order_by(m.LegalProvision.ordinal)
            ).all()
        )


def _unit(provision: m.LegalProvision) -> Unit:
    return Unit(provision.id, provision.provision_number, provision.heading, provision.exact_text)


def _pairing(match: Match) -> Pairing:
    return Pairing(match.method, match.score, match.margin, match.needs_review)


def _align(old: list[m.LegalProvision], new: list[m.LegalProvision], *, same_work: bool) -> Alignment:
    # Text matching scores every old-new pair. The largest stored codes have a few hundred articles
    # (242 x 220 takes about 0.7 s); refuse anything far beyond that rather than tie up a worker.
    if len(old) * len(new) > MAX_ALIGNMENT_PAIRS:
        raise ComparisonError(f"too many provisions to align ({len(old)} x {len(new)}); compare smaller parts")
    return align([_unit(p) for p in old], [_unit(p) for p in new], by_number=same_work)


def _compare(
    loader: _Loader, old: m.LegalProvision | None, new: m.LegalProvision | None, pairing: Pairing | None
) -> ProvisionComparison:
    old_text, new_text = (old.exact_text if old else ""), (new.exact_text if new else "")
    if old is None or new is None:
        status = ChangeStatus.ADDED if old is None else ChangeStatus.REMOVED
        return ProvisionComparison(
            status=status,
            old=loader.ref(old) if old else None,
            new=loader.ref(new) if new else None,
            pairing=None,
            similarity=None,
            segments=diff_words(old_text, new_text),
            classification=classify_change(old_text, new_text),
        )
    classification = classify_change(old_text, new_text)
    comparison = ProvisionComparison(
        status=ChangeStatus.MODIFIED if classification.signals else ChangeStatus.IDENTICAL,
        old=loader.ref(old),
        new=loader.ref(new),
        pairing=pairing,
        similarity=round(similarity(strip_marker(old_text), strip_marker(new_text)), 4),
        segments=diff_words(old_text, new_text),
        classification=classification,
    )
    old_children, new_children = loader.children(old.id), loader.children(new.id)
    if not old_children and not new_children:
        return comparison
    same_work = loader.version(old.legal_version_id).legal_work_id == loader.version(new.legal_version_id).legal_work_id
    alignment = _align(old_children, new_children, same_work=same_work)
    by_id = {p.id: p for p in [*old_children, *new_children]}
    matched_new = {match.new.key: match for match in alignment.matches}
    matched_old = {match.old.key: match for match in alignment.matches}
    # New-text order, with each removed provision placed after the last paired provision that preceded it.
    new_index = {child.id: index for index, child in enumerate(new_children)}
    ordered: list[tuple[tuple[int, int, int], ProvisionComparison]] = []
    for index, child in enumerate(new_children):
        match = matched_new.get(child.id)
        if match is None:
            entry = _compare(loader, None, child, None)
            entry.closest = _closest(loader, by_id, alignment.closest.get(child.id))
        else:
            entry = _compare(loader, by_id[match.old.key], child, _pairing(match))
        ordered.append(((index, 0, 0), entry))
    anchor = -1
    for position, child in enumerate(old_children):
        match = matched_old.get(child.id)
        if match is not None:
            anchor = new_index[match.new.key]
            continue
        entry = _compare(loader, child, None, None)
        entry.closest = _closest(loader, by_id, alignment.closest.get(child.id))
        ordered.append(((anchor, 1, position), entry))
    comparison.children = [entry for _, entry in sorted(ordered, key=lambda item: item[0])]
    return comparison


def _closest(
    loader: _Loader, by_id: dict[str, m.LegalProvision], candidate: Candidate | None
) -> tuple[ProvisionRef, float] | None:
    return (loader.ref(by_id[candidate.unit.key]), candidate.score) if candidate else None


def compare_provisions(session: Session, old_provision_id: str, new_provision_id: str) -> ProvisionComparison:
    """Diff two provisions and, when they have clauses or points, pair and diff those too."""
    loader = _Loader(session)
    return _compare(loader, loader.provision(old_provision_id), loader.provision(new_provision_id), None)


def align_versions(session: Session, old_version_id: str, new_version_id: str) -> VersionAlignment:
    """Pair every article of the old version with its counterpart in the new one."""
    loader = _Loader(session)
    old_version, new_version = loader.version(old_version_id), loader.version(new_version_id)
    same_work = old_version.legal_work_id == new_version.legal_work_id
    old_articles, new_articles = loader.articles(old_version.id), loader.articles(new_version.id)
    alignment = _align(old_articles, new_articles, same_work=same_work)
    by_id = {p.id: p for p in [*old_articles, *new_articles]}
    pairs: list[AlignedPair] = []
    for match in alignment.matches:
        old_ref, new_ref = loader.ref(by_id[match.old.key]), loader.ref(by_id[match.new.key])
        # Same words apart from the provision's own number and letter case, as in classify_change.
        identical = strip_marker(old_ref.text).lower().split() == strip_marker(new_ref.text).lower().split()
        status = ChangeStatus.IDENTICAL if identical else ChangeStatus.MODIFIED
        pairs.append(AlignedPair(status, old_ref, new_ref, _pairing(match), None))
    for unit in alignment.unmatched_old:
        closest = _closest(loader, by_id, alignment.closest.get(unit.key))
        pairs.append(AlignedPair(ChangeStatus.REMOVED, loader.ref(by_id[unit.key]), None, None, closest))
    for unit in alignment.unmatched_new:
        closest = _closest(loader, by_id, alignment.closest.get(unit.key))
        pairs.append(AlignedPair(ChangeStatus.ADDED, None, loader.ref(by_id[unit.key]), None, closest))
    return VersionAlignment(old_version, new_version, same_work, pairs)


def _chain(loader: _Loader, provision: m.LegalProvision) -> list[m.LegalProvision]:
    """The provision with its ancestors up to its article: [article, clause?, point?]."""
    if provision.provision_type not in _COMPARABLE:
        raise ComparisonError(
            f"{provision.id!r} is a {provision.provision_type.value}; only articles, clauses and points are compared"
        )
    chain = [provision]
    while chain[0].provision_type is not ProvisionType.ARTICLE:
        parent_id = chain[0].parent_provision_id
        if parent_id is None:
            raise ComparisonError(f"{provision.id!r} is not inside an article")
        chain.insert(0, loader.provision(parent_id))
    return chain


def find_counterpart(
    session: Session, provision_id: str, direction: Direction = "previous", target_version_id: str | None = None
) -> Counterpart:
    """The provision corresponding to ``provision_id`` in the version before it (or after it).

    For a clause or point, its article is paired first and the search continues inside the paired article. If a
    level has no counterpart, the deepest paired ancestor is returned as the match, with a note saying so.
    """
    loader = _Loader(session)
    source = loader.provision(provision_id)
    chain = _chain(loader, source)
    source_version = loader.version(source.legal_version_id)
    result = Counterpart(loader.ref(source), direction, None, None, None)

    if target_version_id is not None:
        target = loader.version(target_version_id)
    else:
        neighbours = (previous_versions if direction == "previous" else next_versions)(session, source_version)
        if not neighbours:
            which = "earlier" if direction == "previous" else "later"
            result.notes.append(
                f"No {which} version of this law, or of a law it replaced or was replaced by, is stored."
            )
            return result
        target = neighbours[0]
        if len(neighbours) > 1:
            others = ", ".join(v.id for v in neighbours[1:])
            result.notes.append(f"More than one {direction} version exists; compared with {target.id}, not {others}.")
    if target.id == source_version.id:
        raise ComparisonError("the target version is the provision's own version")
    result.target_version = target
    same_work = target.legal_work_id == source_version.legal_work_id

    source_side: list[m.LegalProvision] = loader.articles(source_version.id)
    target_side: list[m.LegalProvision] = loader.articles(target.id)
    matched: m.LegalProvision | None = None
    for depth, node in enumerate(chain):
        # The aligner takes (old, new); which side the source is on depends on the direction.
        if direction == "previous":
            alignment = _align(target_side, source_side, same_work=same_work)
            match = next((x for x in alignment.matches if x.new.key == node.id), None)
            partner_key = match.old.key if match else None
        else:
            alignment = _align(source_side, target_side, same_work=same_work)
            match = next((x for x in alignment.matches if x.old.key == node.id), None)
            partner_key = match.new.key if match else None
        targets = {p.id: p for p in target_side}
        if match is None or partner_key is None:
            closest = alignment.closest.get(node.id)
            if closest is not None:
                result.alternatives.append((loader.ref(targets[closest.unit.key]), closest.score))
            level = path_label(node.path.split("/")[-1])
            if matched is None:
                result.notes.append(
                    f"No counterpart found for {level} in {target.id}; it may be new, removed or merged."
                )
            else:
                result.notes.append(
                    f"No counterpart found for {level}; the match is its enclosing provision, compare from there."
                )
            break
        matched = targets[partner_key]
        result.match, result.pairing = loader.ref(matched), _pairing(match)
        if match.needs_review:
            result.notes.append(
                f"{path_label(node.path.split('/')[-1])} was paired by text similarity "
                f"(score {match.score:.2f}, lead {match.margin:.2f}); check that it is the same provision."
            )
        if depth + 1 < len(chain):
            source_side, target_side = loader.children(node.id), loader.children(matched.id)
    return result
