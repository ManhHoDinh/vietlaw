"""Deterministic, structure-aware chunking of stored provisions (FR-6).

One chunk per article (Điều) when it fits. A long article is split at clause (Khoản) boundaries, then at point
(Điểm) boundaries, and only as a last resort into sentence windows. Every chunk repeats the article's label so it
can be read and cited on its own. The text that gets embedded also carries a breadcrumb (document, chapter,
section), which helps both lexical and semantic matching on titles like "Bộ luật Lao động".
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import ProvisionType
from vietlaw.ingest.text import content_hash, strip_accents, word_tokens

CHUNKING_VERSION = "chunk-v1"
MAX_WORDS = 380  # Vietnamese syllables; roughly 500 model tokens, well inside the model's window
_CHUNKED_TYPES = {ProvisionType.ARTICLE, ProvisionType.APPENDIX}
_SENTENCE = re.compile(r"(?<=[.;:])\s+")


def word_count(text: str) -> int:
    return len(text.split())


def bm25_length(embedding_text: str) -> int:
    """Document length as BM25 sees it: tokens of the text plus tokens of its accent-free copy."""
    return len(word_tokens(embedding_text)) + len(word_tokens(strip_accents(embedding_text.lower())))


@dataclass(slots=True)
class _Node:
    provision: m.LegalProvision
    children: list[_Node] = field(default_factory=list["_Node"])


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    provision_id: str
    chunk_index: int
    chunk_text: str
    embedding_text: str
    provision_paths: list[str]


def _own_line(node: _Node) -> str:
    """The node's text without its descendants (the first line(s) of its exact text)."""
    text = node.provision.exact_text
    for child in node.children:
        position = text.find(child.provision.exact_text)
        if position > 0:
            return text[:position].rstrip()
    return text


def _pieces(node: _Node) -> list[tuple[str, list[str]]]:
    """Split a node into (text, covered paths) pieces that each fit MAX_WORDS."""
    text = node.provision.exact_text
    if word_count(text) <= MAX_WORDS:
        return [(text, [node.provision.path])]
    if node.children:
        head = _own_line(node) if node.provision.provision_type is not ProvisionType.ARTICLE else ""
        groups: list[tuple[str, list[str]]] = []
        current_text: list[str] = [head] if head else []
        current_paths: list[str] = []
        for child in node.children:
            for piece_text, piece_paths in _pieces(child):
                candidate = "\n".join([*current_text, piece_text])
                if current_paths and word_count(candidate) > MAX_WORDS:
                    groups.append(("\n".join(current_text), current_paths))
                    current_text, current_paths = ([head] if head else []), []
                current_text.append(piece_text)
                current_paths.extend(piece_paths)
        if current_paths:
            groups.append(("\n".join(current_text), current_paths))
        return groups
    # A long leaf: fixed windows of whole sentences.
    windows: list[tuple[str, list[str]]] = []
    buffer: list[str] = []
    for sentence in _SENTENCE.split(text):
        if buffer and word_count(" ".join([*buffer, sentence])) > MAX_WORDS:
            windows.append((" ".join(buffer), [node.provision.path]))
            buffer = []
        buffer.append(sentence)
    if buffer:
        windows.append((" ".join(buffer), [node.provision.path]))
    return windows


def _breadcrumb(title: str, number: str | None, ancestors: list[m.LegalProvision]) -> str:
    parts = [f"{title} ({number})" if number else title]
    for ancestor in ancestors:
        if ancestor.provision_type in {ProvisionType.PART, ProvisionType.CHAPTER, ProvisionType.SECTION}:
            parts.append(ancestor.exact_text.replace("\n", ". "))
    return " | ".join(parts)


def draft_chunks(session: Session, version_id: str) -> list[ChunkDraft]:
    """Chunk every article and appendix of one legal version, in document order."""
    version = session.get(m.LegalVersion, version_id)
    if version is None:
        raise ValueError(f"unknown version {version_id!r}")
    work = session.get(m.LegalWork, version.legal_work_id)
    document = session.scalars(
        sa.select(m.LegalDocument)
        .join(m.LegalVersionDocument, m.LegalVersionDocument.legal_document_id == m.LegalDocument.id)
        .where(m.LegalVersionDocument.legal_version_id == version_id)
        .order_by(m.LegalVersionDocument.ordinal, m.LegalDocument.id)
    ).first()
    title = work.canonical_title if work else (document.title if document else version_id)
    number = document.document_number if document else None

    provisions = session.scalars(
        sa.select(m.LegalProvision)
        .where(m.LegalProvision.legal_version_id == version_id)
        .order_by(m.LegalProvision.ordinal)
    ).all()
    by_id = {p.id: _Node(p) for p in provisions}
    children: dict[str, list[_Node]] = defaultdict(list)
    for provision in provisions:
        if provision.parent_provision_id in by_id:
            children[provision.parent_provision_id].append(by_id[provision.id])
    for provision_id, node in by_id.items():
        node.children = children.get(provision_id, [])

    def ancestors(provision: m.LegalProvision) -> list[m.LegalProvision]:
        chain: list[m.LegalProvision] = []
        parent_id = provision.parent_provision_id
        while parent_id and parent_id in by_id:
            chain.append(by_id[parent_id].provision)
            parent_id = by_id[parent_id].provision.parent_provision_id
        return list(reversed(chain))

    drafts: list[ChunkDraft] = []
    for provision in provisions:
        if provision.provision_type not in _CHUNKED_TYPES:
            continue
        node = by_id[provision.id]
        crumb = _breadcrumb(title, number, ancestors(provision))
        label = (provision.exact_text.split("\n", 1)[0]) if provision.provision_type is ProvisionType.ARTICLE else ""
        for index, (text, paths) in enumerate(_pieces(node)):
            chunk_text = text if text.startswith(label) else f"{label}\n{text}" if label else text
            drafts.append(ChunkDraft(provision.id, index, chunk_text, f"{crumb}\n{chunk_text}", paths))
    return drafts


def ensure_chunks(session: Session, version_ids: list[str]) -> int:
    """Create chunk rows for versions that have none under the current chunking version. Returns rows added."""
    existing = set(
        session.scalars(
            sa.select(m.LegalChunk.legal_version_id)
            .where(m.LegalChunk.chunking_version == CHUNKING_VERSION, m.LegalChunk.legal_version_id.in_(version_ids))
            .distinct()
        ).all()
    )
    added = 0
    for version_id in version_ids:
        if version_id in existing:
            continue
        for draft in draft_chunks(session, version_id):
            session.add(
                m.LegalChunk(
                    id=f"chunk:{CHUNKING_VERSION}:{draft.provision_id}:{draft.chunk_index}",
                    provision_id=draft.provision_id,
                    legal_version_id=version_id,
                    chunk_index=draft.chunk_index,
                    chunk_text=draft.chunk_text,
                    embedding_text=draft.embedding_text,
                    content_hash=content_hash(draft.embedding_text),
                    chunking_version=CHUNKING_VERSION,
                    token_count=bm25_length(draft.embedding_text),
                    provision_paths=draft.provision_paths,
                    search_ascii=strip_accents(draft.embedding_text.lower()),
                )
            )
            added += 1
    session.flush()
    return added
