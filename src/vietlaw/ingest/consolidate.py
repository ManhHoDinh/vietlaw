"""Consolidated versions: apply an amending document's instructions to the law it amends (FR-6).

When an amending document is ingested and the law it amends is stored, the instructions it contains
(``legal/amendments.py``) are applied to the version of that law in force the day before they take effect. The
result is a new ``LegalVersion`` of the amended work from that day; the earlier version is closed on the same day.
Instructions that take effect on different days (split effectivity) give one new version per day, in order.

Nothing is guessed. An instruction that cannot be read or applied exactly (a provision that does not exist, a
phrase that is not in the text, an appendix) is left out, recorded on the new version, and the version is put
under review. Unchanged provisions keep their stored text and provenance; changed ones point at the amending
document and the instruction. The new version is built inside the ingestion transaction, so in the update
workflow it is staged, checked by the release gates and released only after human approval like any other.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import DocumentRole, EntityType, FactStatus, ProvisionType, RelationshipType, VersionStatus
from vietlaw.ingest import ids
from vietlaw.ingest.parser import parse_legal_text
from vietlaw.ingest.text import content_hash
from vietlaw.legal.amendments import Instruction, OpKind, SourceNode, amended_number, read_instructions
from vietlaw.logs import get_logger

log = get_logger(__name__)

CONSOLIDATOR_VERSION = "consolidate-v1"
_DIVISIONS = {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}
_CLAUSE_LINE = re.compile(r"^(\d+[a-zđ]?)\.\s+\S")
_POINT_LINE = re.compile(r"^([a-zđ])\)\s+\S")


class ConsolidationError(RuntimeError):
    pass


@dataclass(slots=True)
class _Node:
    provision_type: ProvisionType
    number: str | None
    path: str
    heading: str | None
    label: str | None  # "Điều 6. Heading" or "Chương I\nHEADING"; None for clauses and points
    own: str
    children: list[_Node] = field(default_factory=list["_Node"])
    provenance: dict[str, Any] = field(default_factory=dict[str, Any])
    effective_from: dt.date | None = None

    def text(self) -> str:
        if self.provision_type in _DIVISIONS:
            return self.label or ""
        parts = [self.label or "", self.own, *(child.text() for child in self.children)]
        return "\n".join(part for part in parts if part)

    def walk(self) -> list[_Node]:
        out: list[_Node] = [self]
        for child in self.children:
            out.extend(child.walk())
        return out


@dataclass(slots=True)
class Consolidated:
    version_id: str
    base_version_id: str
    work_id: str
    valid_from: dt.date
    applied: list[dict[str, Any]]
    failed: list[dict[str, Any]]


# -- tree from the store ---------------------------------------------------------------------------------


def _load(session: Session, version_id: str) -> list[_Node]:
    rows = session.scalars(
        sa.select(m.LegalProvision)
        .where(m.LegalProvision.legal_version_id == version_id)
        .order_by(m.LegalProvision.ordinal)
    ).all()
    children: dict[str | None, list[m.LegalProvision]] = defaultdict(list)
    for row in rows:
        children[row.parent_provision_id].append(row)

    def build(row: m.LegalProvision) -> _Node:
        kids = [build(child) for child in children.get(row.id, [])]
        text = row.exact_text
        if row.provision_type in _DIVISIONS:
            label, own = text, ""
        elif row.provision_type is ProvisionType.ARTICLE:
            label, _, own = text.partition("\n")
        else:
            label, own = None, text
        # Divisions store only their heading; everything else stores its children's text after its own.
        inline = "" if row.provision_type in _DIVISIONS else "\n".join(kid.text() for kid in kids)
        if inline:
            if not own.endswith(inline):
                raise ConsolidationError(f"{row.id}: stored text does not split into its own text and children")
            own = own[: len(own) - len(inline)].rstrip("\n")
        node = _Node(
            row.provision_type, row.provision_number, row.path, row.heading, label, own, kids,
            dict(row.provenance or {}), row.effective_from,
        )  # fmt: skip
        if node.text() != text:
            raise ConsolidationError(f"{row.id}: stored text cannot be rebuilt from its parts")
        return node

    return [build(row) for row in children.get(None, [])]


def _from_parsed(node: Any) -> _Node:
    return _Node(
        node.provision_type, node.number, node.path, node.heading, node.label_line, node.own_text,
        [_from_parsed(child) for child in node.children],
    )  # fmt: skip


# -- new text from the quotes ----------------------------------------------------------------------------


def _level(path: str) -> ProvisionType:
    last = path.rsplit("/", 1)[-1]
    if last.startswith("diem-"):
        return ProvisionType.POINT
    if last.startswith("khoan-"):
        return ProvisionType.CLAUSE
    return ProvisionType.ARTICLE


def _parent_path(path: str) -> str | None:
    return path.rsplit("/", 1)[0] if "/" in path else None


def _blocks(content: str, level: ProvisionType, parent: str | None) -> list[_Node]:
    """Provisions written out in an instruction's quotes, at the level of its targets."""
    if level is ProvisionType.ARTICLE:
        parsed = parse_legal_text(content)
        return [
            _from_parsed(node)
            for top in parsed.nodes
            for node in top.walk()
            if node.provision_type is ProvisionType.ARTICLE
        ]
    marker = _CLAUSE_LINE if level is ProvisionType.CLAUSE else _POINT_LINE
    slug = "khoan" if level is ProvisionType.CLAUSE else "diem"
    nodes: list[_Node] = []
    for line in content.split("\n"):
        if match := marker.match(line):
            number = match.group(1)
            nodes.append(_Node(level, number, f"{parent}/{slug}-{number}", None, None, line))
        elif not nodes:
            return []  # text before the first provision marker: not something we can place
        elif level is ProvisionType.CLAUSE and (point := _POINT_LINE.match(line)):
            clause = nodes[-1]
            letter = point.group(1)
            clause.children.append(_Node(ProvisionType.POINT, letter, f"{clause.path}/diem-{letter}", None, None, line))
        else:
            target = nodes[-1].children[-1] if nodes[-1].children else nodes[-1]
            target.own = f"{target.own}\n{line}"
    return nodes


def _sort_key(number: str | None) -> tuple[int, str]:
    match = re.match(r"(\d+)([a-zđ]?)$", number or "")
    if match:
        return int(match.group(1)), match.group(2)
    return 0, number or ""  # point letters: alphabetical


# -- the tree being edited -------------------------------------------------------------------------------


class _Tree:
    def __init__(self, roots: list[_Node]) -> None:
        self.roots = roots

    def _locate(self, path: str) -> tuple[list[_Node], int] | None:
        stack: list[list[_Node]] = [self.roots]
        while stack:
            siblings = stack.pop()
            for index, node in enumerate(siblings):
                if node.path == path:
                    return siblings, index
                stack.append(node.children)
        return None

    def get(self, path: str) -> _Node | None:
        found = self._locate(path)
        return found[0][found[1]] if found else None

    def articles(self) -> list[tuple[list[_Node], int]]:
        out: list[tuple[list[_Node], int]] = []
        stack: list[list[_Node]] = [self.roots]
        while stack:
            siblings = stack.pop()
            for index, node in enumerate(siblings):
                if node.provision_type is ProvisionType.ARTICLE:
                    out.append((siblings, index))
                elif node.provision_type in _DIVISIONS:
                    stack.append(node.children)
        return out

    def replace(self, path: str, new: _Node) -> bool:
        found = self._locate(path)
        if found is None:
            return False
        siblings, index = found
        siblings[index] = new
        return True

    def remove(self, path: str) -> bool:
        found = self._locate(path)
        if found is None:
            return False
        siblings, index = found
        del siblings[index]
        return True

    def insert_after(self, anchor: str, new: _Node) -> bool:
        found = self._locate(anchor)
        if found is None:
            return False
        siblings, index = found
        siblings.insert(index + 1, new)
        return True

    def insert_ordered(self, new: _Node, parent: str | None) -> bool:
        """Place ``new`` among its siblings by number (articles: among all articles of the law)."""
        if new.provision_type is ProvisionType.ARTICLE:
            articles = self.articles()
            earlier = [(s, i) for s, i in articles if _sort_key(s[i].number) < _sort_key(new.number)]
            if earlier:
                siblings, index = max(earlier, key=lambda item: _sort_key(item[0][item[1]].number))
                siblings.insert(index + 1, new)
            elif articles:
                siblings, index = articles[0]
                siblings.insert(index, new)
            else:
                self.roots.append(new)
            return True
        owner = self.get(parent) if parent else None
        if owner is None:
            return False
        same = [i for i, c in enumerate(owner.children) if c.provision_type is new.provision_type]
        position = next(
            (i for i in same if _sort_key(owner.children[i].number) > _sort_key(new.number)),
            (same[-1] + 1) if same else len(owner.children),
        )
        owner.children.insert(position, new)
        return True


# -- applying instructions -------------------------------------------------------------------------------


def _mark(node: _Node, document_id: str, instruction: Instruction) -> None:
    for item in node.walk():
        item.provenance = {
            "document_id": document_id,
            "instruction": instruction.source_path,
            "operation": instruction.kind.value,
            "consolidator": CONSOLIDATOR_VERSION,
        }
        item.effective_from = None


def _apply(tree: _Tree, instruction: Instruction, document_id: str) -> str | None:
    """Apply one instruction; returns why it could not be applied (and leaves the tree as it was)."""
    match instruction.kind:
        case OpKind.REPEAL:
            missing = [path for path in instruction.targets if tree.get(path) is None]
            if missing:
                return f"not in the amended text: {', '.join(missing)}"
            for path in instruction.targets:
                tree.remove(path)
            return None
        case OpKind.PHRASE:
            old, new = instruction.old_phrase or "", instruction.new_phrase or ""
            nodes = [tree.get(path) for path in instruction.targets]
            if any(node is None for node in nodes):
                return "a target provision is not in the amended text"
            hits = [(item, item.own.count(old)) for node in nodes if node for item in node.walk()]
            if not any(count for _, count in hits):
                return f"the phrase “{old}” is not in the target provisions"
            for item, count in hits:
                if count:
                    item.own = item.own.replace(old, new)
                    item.provenance = {**item.provenance, "phrase_changed_by": document_id}
            return None
        case OpKind.AMEND | OpKind.INSERT:
            level = _level(instruction.targets[0])
            if any(_level(path) is not level for path in instruction.targets):
                return "targets at different levels"
            parent = _parent_path(instruction.targets[0])
            blocks = _blocks(instruction.content, level, parent)
            by_path = {block.path: block for block in blocks}
            if not blocks or set(by_path) != set(instruction.targets):
                return f"quoted text gives {sorted(by_path) or 'nothing'}, expected {instruction.targets}"
            if instruction.kind is OpKind.INSERT:
                if any(tree.get(path) is not None for path in instruction.targets):
                    return "a provision to be added already exists"
                where = instruction.anchor
                if where is not None and tree.get(where) is None:
                    return f"anchor {where} is not in the amended text"
                if instruction.parent is not None and tree.get(instruction.parent) is None:
                    return f"{instruction.parent} is not in the amended text"
                for block in blocks:
                    _mark(block, document_id, instruction)
                    if where is not None:
                        tree.insert_after(where, block)
                        where = block.path
                    else:
                        tree.insert_ordered(block, instruction.parent or parent)
                return None
            if level is not ProvisionType.ARTICLE and parent is not None and tree.get(parent) is None:
                return f"{parent} is not in the amended text"
            for block in blocks:
                _mark(block, document_id, instruction)
                if not tree.replace(block.path, block):
                    tree.insert_ordered(block, parent)  # "sửa đổi, bổ sung" may also add the provision
            return None
        case OpKind.UNSUPPORTED:
            return instruction.problem or "not supported"


# -- versions --------------------------------------------------------------------------------------------


def _write(session: Session, version: m.LegalVersion, roots: list[_Node]) -> int:
    count = 0

    def add(node: _Node, parent_id: str | None) -> None:
        nonlocal count
        text = node.text()
        provision = m.LegalProvision(
            id=ids.provision_id(version.id, node.path),
            legal_version_id=version.id,
            parent_provision_id=parent_id,
            provision_type=node.provision_type,
            provision_number=node.number,
            path=node.path,
            ordinal=count,
            heading=node.heading,
            exact_text=text,
            content_hash=content_hash(text),
            provenance=node.provenance,
            effective_from=node.effective_from
            if node.effective_from is not None and node.effective_from > version.valid_from
            else None,
        )
        session.add(provision)
        count += 1
        for child in node.children:
            add(child, provision.id)

    for root in roots:
        add(root, None)
    session.flush()
    return count


def _source_tree(session: Session, version_id: str) -> tuple[list[SourceNode], dict[str, dt.date | None]]:
    rows = session.scalars(
        sa.select(m.LegalProvision)
        .where(m.LegalProvision.legal_version_id == version_id)
        .order_by(m.LegalProvision.ordinal)
    ).all()
    children: dict[str | None, list[m.LegalProvision]] = defaultdict(list)
    for row in rows:
        children[row.parent_provision_id].append(row)

    def build(row: m.LegalProvision) -> SourceNode:
        kids = [build(child) for child in children.get(row.id, [])]
        return SourceNode(row.path, row.provision_type, row.heading, row.exact_text, kids)

    return [build(row) for row in children.get(None, [])], {row.path: row.effective_from for row in rows}


def _base(session: Session, work_id: str, day: dt.date) -> m.LegalVersion | None:
    return session.scalars(
        sa.select(m.LegalVersion)
        .where(
            m.LegalVersion.legal_work_id == work_id,
            m.LegalVersion.status != VersionStatus.DRAFT,
            m.LegalVersion.valid_from < day,
            sa.or_(m.LegalVersion.valid_to.is_(None), m.LegalVersion.valid_to > day),
        )
        .order_by(m.LegalVersion.valid_from.desc())
    ).first()


def consolidate(
    session: Session, document: m.LegalDocument, version: m.LegalVersion, *, actor: str
) -> tuple[list[Consolidated], list[str]]:
    """Build consolidated versions of every stored law ``document`` amends. Returns them and any issues."""
    sources, dates = _source_tree(session, version.id)
    preamble = "\n".join(
        [document.title or "", *(s.text for s in sources if s.provision_type is ProvisionType.PREAMBLE)]
    )
    instructions = read_instructions(sources, amended_number(preamble))
    issues: list[str] = []
    groups: dict[tuple[str, dt.date], list[Instruction]] = defaultdict(list)
    for instruction in instructions:
        if instruction.target_number is None:
            issues.append(f"{instruction.source_path}: the amended law is not named")
            continue
        day = dates.get(instruction.source_path) or version.valid_from
        groups[(ids.work_id(instruction.target_number), day)].append(instruction)

    made: list[Consolidated] = []
    for (work_id, day), group in sorted(groups.items(), key=lambda item: (item[0][1], item[0][0])):
        work = session.get(m.LegalWork, work_id)
        if work is None:
            continue  # the amended law is not stored; the AMENDS relationship still records the change
        base = _base(session, work_id, day)
        if base is None:
            issues.append(f"{work_id}: no stored version in force before {day} to amend")
            continue
        if base.valid_to is not None:
            issues.append(f"{work_id}: a later version than {base.id} is already stored; not consolidated")
            continue
        number = work.aliases[0] if work.aliases else work_id.removeprefix("work:")
        new_id = ids.version_id(number, day)
        if session.get(m.LegalVersion, new_id) is not None:
            continue  # already consolidated (same amendment from another source)
        try:
            tree = _Tree(_load(session, base.id))
        except ConsolidationError as exc:
            issues.append(f"{base.id}: {exc}")
            continue
        applied: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for instruction in group:
            summary = {"instruction": instruction.source_path, "operation": instruction.kind.value,
                       "targets": instruction.targets, "text": instruction.raw[:300]}  # fmt: skip
            problem = _apply(tree, instruction, document.id)
            (failed if problem else applied).append({**summary, **({"problem": problem} if problem else {})})
        if not applied:
            issues.append(f"{work_id}: no instruction of {document.id} could be applied; no version built")
            continue

        consolidated = m.LegalVersion(
            id=new_id,
            legal_work_id=work_id,
            version_label=f"{number} (sửa đổi bởi {document.document_number})",
            valid_from=day,
            valid_to=None,
            status=VersionStatus.NEEDS_REVIEW if failed else VersionStatus.ACTIVE,
            version_evidence=[
                *(item for item in version.version_evidence if item.get("kind") == "effective_date"),
                {
                    "kind": "consolidation",
                    "base_version": base.id,
                    "amending_document": document.id,
                    "consolidator": CONSOLIDATOR_VERSION,
                    "applied": applied,
                    "failed": failed,
                },
            ],
            resolution_confidence=0.5 if failed else 1.0,
            build_method=CONSOLIDATOR_VERSION,
        )
        session.add(consolidated)
        session.flush()
        sources_of_base = session.scalars(
            sa.select(m.LegalVersionDocument)
            .where(m.LegalVersionDocument.legal_version_id == base.id)
            .order_by(m.LegalVersionDocument.ordinal)
        ).all()
        for link in sources_of_base:
            session.add(m.LegalVersionDocument(legal_version_id=new_id, legal_document_id=link.legal_document_id,
                                               role=link.role, ordinal=link.ordinal))  # fmt: skip
        if all(link.legal_document_id != document.id for link in sources_of_base):  # split dates: listed once
            session.add(m.LegalVersionDocument(legal_version_id=new_id, legal_document_id=document.id,
                                               role=DocumentRole.AMENDMENT, ordinal=len(sources_of_base)))  # fmt: skip
        session.add(
            m.LegalRelationship(
                source_entity_type=EntityType.WORK, source_entity_id=work_id,
                relationship_type=RelationshipType.HAS_VERSION, target_entity_type=EntityType.VERSION,
                target_entity_id=new_id, effective_date=day, source_document_id=document.id,
                extracted_by=CONSOLIDATOR_VERSION, status=FactStatus.STRUCTURAL,
            )
        )  # fmt: skip
        provisions = _write(session, consolidated, tree.roots)
        base.valid_to = day
        session.add(
            m.AuditLog(
                actor=actor, action="version.consolidated", entity_type="version", entity_id=new_id,
                details={"base_version": base.id, "amending_document": document.id, "valid_from": day.isoformat(),
                         "provisions": provisions, "applied": len(applied), "failed": failed},
            )
        )  # fmt: skip
        session.flush()
        log.info("version_consolidated", version_id=new_id, base=base.id, applied=len(applied), failed=len(failed))
        made.append(Consolidated(new_id, base.id, work_id, day, applied, failed))
        issues.extend(f"{new_id}: {item['instruction']} not applied: {item['problem']}" for item in failed)
    return made, issues
