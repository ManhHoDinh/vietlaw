"""Change detection at every level (M6): source, document, metadata, version, provision, text and structure.

Each level answers its own question and gets its own class (``ChangeClass``):

| Level     | Question                                              | Classes                                     |
| --------- | ----------------------------------------------------- | ------------------------------------------- |
| source    | is the record still listed by the source?             | NEW, MODIFIED, REMOVED_FROM_SOURCE          |
| document  | is this text new, already stored, or different?       | NEW, UNCHANGED, MODIFIED                    |
| metadata  | did the source page's metadata change?                | UNCHANGED, MODIFIED                         |
| version   | which legal versions start, end or change?            | NEW, REPLACED, REPEALED, AMENDED, UNKNOWN   |
| provision | which provisions are new, changed, unchanged or gone? | NEW, MODIFIED, UNCHANGED, REPEALED, UNKNOWN |
| text      | how much wording changed in a modified provision?     | word diff + keyword signals                 |
| structure | did provisions move (renumbering) or change shape?    | moves, counts per provision type            |

Two rules keep the classification honest:

- A record that disappears from a source listing is REMOVED_FROM_SOURCE, never REPEALED: sources reorganise
  pages, and only a legal act can repeal a law.
- A provision missing from a new text is REPEALED only when an amending document says so; otherwise it is
  UNKNOWN and goes to a reviewer.

All functions are deterministic and read-only.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import ChangeClass, ProvisionType, RelationshipType
from vietlaw.ingest import ids
from vietlaw.ingest.metadata import DocumentMetadata
from vietlaw.ingest.parser import ParsedDocument
from vietlaw.ingest.text import content_hash
from vietlaw.legal.textdiff import SegmentKind, classify_change, diff_words, similarity

_DIVISIONS = {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}
_LISTED = 200
_VERSION_CLASS = {
    RelationshipType.REPLACES: ChangeClass.REPLACED,
    RelationshipType.REPEALS: ChangeClass.REPEALED,
    RelationshipType.AMENDS: ChangeClass.AMENDED,
    RelationshipType.SUPPLEMENTS: ChangeClass.AMENDED,
    RelationshipType.PARTIALLY_REPEALS: ChangeClass.AMENDED,  # the work lives on; some provisions end
}


@dataclass(frozen=True, slots=True)
class ProvisionText:
    content_hash: str
    text: str
    provision_type: str


@dataclass(slots=True)
class ProvisionDiff:
    items: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    moved: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    structure: dict[str, dict[str, int]] = field(default_factory=dict[str, dict[str, int]])

    @property
    def counts(self) -> dict[str, int]:
        tally = Counter(item["class"] for item in self.items)
        return {cls.value: tally.get(cls.value, 0) for cls in ChangeClass if tally.get(cls.value)}

    def paths(self, change: ChangeClass) -> list[str]:
        return [item["path"] for item in self.items if item["class"] == change.value]

    def as_dict(self) -> dict[str, Any]:
        changed = [item for item in self.items if item["class"] != ChangeClass.UNCHANGED.value]
        return {
            "counts": self.counts,
            "items": changed[:_LISTED],
            "unchanged": sum(1 for item in self.items if item["class"] == ChangeClass.UNCHANGED.value),
            "structure": {"moved": self.moved[:_LISTED], "counts": self.structure},
        }


# -- document and metadata level ---------------------------------------------------------------------------


def metadata_changes(stored: dict[str, Any], incoming: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Source-page fields that differ from what was stored. The text stays the authority; this is for review."""
    return {
        key: {"stored": stored.get(key), "source": value} for key, value in incoming.items() if stored.get(key) != value
    }


# -- provision, text and structure level -------------------------------------------------------------------


def provisions_of_parsed(parsed: ParsedDocument) -> dict[str, ProvisionText]:
    """The same text and hash ingestion would store for each node (divisions keep only their label line)."""
    out: dict[str, ProvisionText] = {}
    for node in parsed.all_nodes():
        if node.provision_type is ProvisionType.PREAMBLE:
            continue
        text = (node.label_line or "") if node.provision_type in _DIVISIONS else node.full_text
        out[node.path] = ProvisionText(content_hash(text), text, node.provision_type.value)
    return out


def provisions_of_version(session: Session, version_id: str) -> dict[str, ProvisionText]:
    rows = session.execute(
        sa.select(
            m.LegalProvision.path, m.LegalProvision.content_hash, m.LegalProvision.exact_text,
            m.LegalProvision.provision_type,
        ).where(
            m.LegalProvision.legal_version_id == version_id, m.LegalProvision.provision_type != ProvisionType.PREAMBLE
        )
    ).all()  # fmt: skip
    return {path: ProvisionText(digest, text, kind.value) for path, digest, text, kind in rows}


def _text_change(old: str, new: str) -> dict[str, Any]:
    segments = diff_words(old, new)
    added = sum(len(s.new.split()) for s in segments if s.kind in {SegmentKind.ADDED, SegmentKind.MODIFIED})
    removed = sum(len(s.old.split()) for s in segments if s.kind in {SegmentKind.REMOVED, SegmentKind.MODIFIED})
    classification = classify_change(old, new)
    return {
        "similarity": round(similarity(old, new), 3),
        "words_added": added,
        "words_removed": removed,
        "signals": sorted({signal.category.value for signal in classification.signals}),
        "needs_review": classification.needs_review,
    }


def diff_provisions(
    old: dict[str, ProvisionText],
    new: dict[str, ProvisionText],
    *,
    missing_class: ChangeClass = ChangeClass.UNKNOWN,
    repealed_paths: set[str] | None = None,
) -> ProvisionDiff:
    """Path-aligned diff. A path only in ``old`` is REPEALED when listed in ``repealed_paths``, else
    ``missing_class`` (UNKNOWN by default: absence alone is not evidence of repeal)."""
    repealed_paths = repealed_paths or set()
    diff = ProvisionDiff()
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        kind = after.provision_type if after is not None else before.provision_type if before is not None else ""
        item: dict[str, Any] = {"path": path, "provision_type": kind}
        if before is None and after is not None:
            item |= {"class": ChangeClass.NEW.value, "new_hash": after.content_hash}
        elif after is None and before is not None:
            repealed = any(path == p or path.startswith(f"{p}/") for p in repealed_paths)
            item |= {
                "class": (ChangeClass.REPEALED if repealed else missing_class).value,
                "old_hash": before.content_hash,
            }
            if not repealed and missing_class is ChangeClass.UNKNOWN:
                item["note"] = "missing from the new text; not assumed to be repealed"
        elif before is not None and after is not None and before.content_hash != after.content_hash:
            item |= {
                "class": ChangeClass.MODIFIED.value, "old_hash": before.content_hash, "new_hash": after.content_hash,
                "text": _text_change(before.text, after.text),
            }  # fmt: skip
        else:
            item["class"] = ChangeClass.UNCHANGED.value
        diff.items.append(item)

    # Structure: an article whose exact text reappears under another number was moved (renumbered).
    old_articles = {p.content_hash: path for path, p in old.items() if p.provision_type == "article"}
    for path, provision in new.items():
        source = old_articles.get(provision.content_hash)
        if provision.provision_type == "article" and source is not None and source != path:
            diff.moved.append({"from": source, "to": path})
    kinds = sorted({p.provision_type for p in [*old.values(), *new.values()]})
    diff.structure = {
        kind: {
            "old": sum(1 for p in old.values() if p.provision_type == kind),
            "new": sum(1 for p in new.values() if p.provision_type == kind),
        }
        for kind in kinds
    }
    return diff


# -- version level -----------------------------------------------------------------------------------------


def _open_versions(session: Session, work_id: str) -> list[str]:
    return list(
        session.scalars(
            sa.select(m.LegalVersion.id)
            .where(m.LegalVersion.legal_work_id == work_id, m.LegalVersion.valid_to.is_(None))
            .order_by(m.LegalVersion.valid_from)
        ).all()
    )


def predicted_version_changes(session: Session, meta: DocumentMetadata) -> list[dict[str, Any]]:
    """Before anything is stored: which versions the document's own statements would start, end or amend."""
    changes: list[dict[str, Any]] = []
    if meta.document_number and meta.effective_date:
        changes.append(
            {
                "version_id": ids.version_id(meta.document_number, meta.effective_date.value),
                "class": ChangeClass.NEW.value,
                "basis": f"effective {meta.effective_date.value.isoformat()} ({meta.effective_date.evidence.location})",
            }
        )
    for candidate in meta.relationships:
        change = _VERSION_CLASS.get(candidate.relationship_type)
        if change is None or candidate.target_document_number is None:
            continue
        work_id = ids.work_id(candidate.target_document_number)
        stored = session.get(m.LegalWork, work_id) is not None
        open_versions = _open_versions(session, work_id) if stored else []
        entry: dict[str, Any] = {
            "work_id": work_id,
            "version_id": open_versions[0] if len(open_versions) == 1 else None,
            "class": (change if stored else ChangeClass.UNKNOWN).value,
            "relationship": candidate.relationship_type.value,
            "scope": candidate.scope,
            "basis": candidate.evidence.snippet[:300],
            "confidence": candidate.confidence,
        }
        if not stored:
            entry["note"] = f"{candidate.target_document_number} is not in the corpus; its versions cannot change"
        elif candidate.relationship_type is RelationshipType.PARTIALLY_REPEALS:
            entry["note"] = f"partial repeal of {candidate.scope}: the work stays in force"
        changes.append(entry)
    return changes


def exact_version_changes(
    session: Session,
    *,
    new_version_ids: list[str],
    closed_version_ids: list[str],
    consolidated: list[tuple[str, str]],  # (base version, new consolidated version)
    document_id: str,
) -> list[dict[str, Any]]:
    """After staging: what actually happened to versions, classified by the edge that caused it."""
    changes: list[dict[str, Any]] = [{"version_id": v, "class": ChangeClass.NEW.value} for v in new_version_ids]
    successors = dict(consolidated)
    for version_id in closed_version_ids:
        version = session.get(m.LegalVersion, version_id)
        if version is None:
            continue
        if version_id in successors:
            changes.append(
                {
                    "version_id": version_id,
                    "class": ChangeClass.AMENDED.value,
                    "successor": successors[version_id],
                    "valid_to": version.valid_to.isoformat() if version.valid_to else None,
                }
            )
            continue
        edge = session.scalars(
            sa.select(m.LegalRelationship).where(
                m.LegalRelationship.source_document_id == document_id,
                m.LegalRelationship.target_entity_id == version.legal_work_id,
                m.LegalRelationship.relationship_type.in_([RelationshipType.REPLACES, RelationshipType.REPEALS]),
            )
        ).first()
        change = _VERSION_CLASS[edge.relationship_type] if edge is not None else ChangeClass.UNKNOWN
        changes.append(
            {
                "version_id": version_id,
                "class": change.value,
                "valid_to": version.valid_to.isoformat() if version.valid_to else None,
                "basis": (edge.evidence or {}).get("snippet") if edge is not None else "no closing edge found",
            }
        )
    for base, successor in consolidated:
        if successor not in new_version_ids:
            changes.append({"version_id": successor, "class": ChangeClass.NEW.value, "consolidates": base})
    return changes


def summarize_levels(change_set: dict[str, Any]) -> dict[str, str]:
    """One class per level, for the reviewer's overview."""
    versions = change_set.get("versions", [])
    provisions: Counter[str] = Counter()
    moved = False
    for diff in change_set.get("provision_changes", []):
        provisions.update(diff.get("counts", {}))
        moved = moved or bool(diff.get("structure", {}).get("moved"))
    version_classes = sorted({v["class"] for v in versions if v["class"] != ChangeClass.NEW.value})
    return {
        "source": change_set.get("source", {}).get("class", ChangeClass.NEW.value),
        "document": change_set.get("document", {}).get("class", ChangeClass.UNKNOWN.value),
        "metadata": change_set.get("metadata", {}).get("class", ChangeClass.UNCHANGED.value),
        "version": ",".join(version_classes) or (ChangeClass.NEW.value if versions else ChangeClass.UNCHANGED.value),
        "provision": ",".join(sorted(k for k in provisions if k != ChangeClass.UNCHANGED.value))
        or ChangeClass.UNCHANGED.value,
        "structure": "moved" if moved else "unchanged",
    }
