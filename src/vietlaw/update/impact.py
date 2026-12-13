"""Impact analysis for a proposed update (FR-19, M6): what a new document changes in the store and around it.

Two passes. ``predicted_impact`` runs before anything is stored, from the document's own statements (which works
it replaces, repeals or amends). ``build_impact`` runs on the staged store and is exact: versions closed or
consolidated, provisions, citation resolutions and relationships that point at them, chunks and embeddings,
retrieval results, benchmark questions and saved agent answers.

Conservative by design: anything that might be affected is listed, and what could not be checked is named.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import RelationshipType
from vietlaw.ingest.service import IngestResult
from vietlaw.legal.compare import ComparisonError, align_versions
from vietlaw.legal.versions import edge_scope
from vietlaw.retrieval.chunking import CHUNKING_VERSION

_SAMPLE = 20
_RECENT_RUNS = 500


def _count(session: Session, model: type[Any], *conditions: sa.ColumnElement[bool]) -> int:
    return session.scalar(sa.select(sa.func.count()).select_from(model).where(*conditions)) or 0


def _alignment(session: Session, old_version_id: str, new_version_id: str) -> dict[str, Any]:
    """Article-level diff between a replaced version and the new one (M5 alignment)."""
    try:
        alignment = align_versions(session, old_version_id, new_version_id)
    except ComparisonError as exc:
        return {"old_version": old_version_id, "new_version": new_version_id, "error": str(exc)}
    review = [
        {"old": pair.old.path, "new": pair.new.path, "score": pair.pairing.score}
        for pair in alignment.pairs
        if pair.old and pair.new and pair.pairing and pair.pairing.needs_review
    ]
    return {
        "old_version": old_version_id,
        "new_version": new_version_id,
        "counts": alignment.counts(),
        "needs_review": review[:_SAMPLE],
        "removed": [p.old.path for p in alignment.pairs if p.old and not p.new][:_SAMPLE],
        "added": [p.new.path for p in alignment.pairs if p.new and not p.old][:_SAMPLE],
    }


def affected_eval_queries(files: list[Path], closed_version_ids: list[str]) -> dict[str, list[str]]:
    """Evaluation rows without a fixed date whose expected provisions are in a version that just ended."""
    affected: dict[str, list[str]] = {}
    for path in files:
        if not path.is_file():
            continue
        ids: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = cast(dict[str, Any], json.loads(line))
            if row.get("as_of"):
                continue  # pinned to a date: still answered by the old version
            expected = [*row.get("relevant", {}), *row.get("expect_cited", [])]
            if any(str(item).startswith(f"{version}#") for item in expected for version in closed_version_ids):
                ids.append(str(row.get("id")))
        if ids:
            affected[path.as_posix()] = ids
    return affected


def citation_resolutions_into(session: Session, work_ids: list[str], version_ids: list[str]) -> dict[str, Any]:
    """Citation resolutions whose target is one of these works, versions, or a provision inside the versions."""
    if not work_ids and not version_ids:
        return {"count": 0, "selected": 0, "sample": []}
    r = m.CitationResolution
    conditions: list[sa.ColumnElement[bool]] = [r.target_entity_id.in_([*work_ids, *version_ids])]
    conditions += [r.target_entity_id.like(f"{version}#%") for version in version_ids]
    rows = session.execute(
        sa.select(r.mention_id, r.target_entity_id, r.target_path, r.selected).where(sa.or_(*conditions))
        .order_by(r.mention_id)
    ).all()  # fmt: skip
    return {
        "count": len(rows),
        "selected": sum(1 for row in rows if row.selected),
        "sample": [
            {"mention": row.mention_id, "target": row.target_entity_id, "path": row.target_path}
            for row in rows[:_SAMPLE]
        ],
    }


def relationships_touching(
    session: Session, work_ids: list[str], *, exclude_document: str | None = None
) -> dict[str, Any]:
    """Edges into these works from other documents (they may need review when a work ends)."""
    if not work_ids:
        return {"count": 0, "sample": []}
    rel = m.LegalRelationship
    statement = sa.select(rel.relationship_type, rel.source_entity_id, rel.target_entity_id).where(
        rel.target_entity_id.in_(work_ids)
    )
    if exclude_document is not None:
        statement = statement.where(
            sa.or_(rel.source_document_id.is_(None), rel.source_document_id != exclude_document)
        )
    rows = session.execute(statement.order_by(rel.source_entity_id)).all()
    return {
        "count": len(rows),
        "sample": [
            {"type": row.relationship_type.value, "from": row.source_entity_id, "to": row.target_entity_id}
            for row in rows[:_SAMPLE]
        ],
    }


def predicted_impact(
    session: Session, version_changes: list[dict[str, Any]], *, eval_files: list[Path]
) -> dict[str, Any]:
    """Before staging: what the document's statements would touch, from what is stored today."""
    targets = [c for c in version_changes if c.get("work_id")]
    work_ids = sorted({str(c["work_id"]) for c in targets})
    version_ids = sorted({str(c["version_id"]) for c in targets if c.get("version_id")})
    return {
        "works": work_ids,
        "versions": version_ids,
        "provisions": _count(session, m.LegalProvision, m.LegalProvision.legal_version_id.in_(version_ids)),
        "chunks": _count(
            session,
            m.LegalChunk,
            m.LegalChunk.legal_version_id.in_(version_ids),
            m.LegalChunk.chunking_version == CHUNKING_VERSION,
        ),
        "citation_resolutions": citation_resolutions_into(session, work_ids, version_ids),
        "relationships": relationships_touching(session, work_ids),
        "evaluation_queries": affected_eval_queries(eval_files, version_ids),
        "saved_answers": saved_answers(session, version_ids)[:_SAMPLE],
        "targets_not_stored": [str(c["work_id"]) for c in targets if c.get("class") == "unknown"],
    }


def saved_answers(session: Session, closed_version_ids: list[str]) -> list[str]:
    """Recent agent answers that cite a now-ended version as applicable law."""
    if not closed_version_ids:
        return []
    runs = session.execute(
        sa.select(m.AgentRun.id, m.AgentRun.answer).order_by(m.AgentRun.created_at.desc()).limit(_RECENT_RUNS)
    ).all()
    outdated: list[str] = []
    for run_id, answer in runs:
        for basis in (answer or {}).get("legal_basis", []):
            provision = str(basis.get("provision_id", ""))
            cited_old = any(provision.startswith(f"{version}#") for version in closed_version_ids)
            if basis.get("role") == "applicable" and cited_old:
                outdated.append(str(run_id))
                break
    return outdated


def build_impact(
    session: Session,
    result: IngestResult,
    *,
    index_stats: dict[str, Any],
    eval_files: list[Path],
    retrieval_results: dict[str, Any] | None = None,
) -> dict[str, Any]:
    closed: list[dict[str, Any]] = []
    for version_id in result.closed_versions:
        version = session.get(m.LegalVersion, version_id)
        if version is None:
            continue
        closed.append(
            {
                "version_id": version.id,
                "work_id": version.legal_work_id,
                "valid_to": version.valid_to.isoformat() if version.valid_to else None,
                "provisions": _count(session, m.LegalProvision, m.LegalProvision.legal_version_id == version.id),
                "chunks": _count(
                    session,
                    m.LegalChunk,
                    m.LegalChunk.legal_version_id == version.id,
                    m.LegalChunk.chunking_version == CHUNKING_VERSION,
                ),
            }
        )
    closed_work_ids = [item["work_id"] for item in closed]
    closed_documents = session.scalars(
        sa.select(m.LegalDocument.id).where(m.LegalDocument.legal_work_id.in_(closed_work_ids))
    ).all()
    citing = session.scalars(
        sa.select(m.Citation.from_provision_id)
        .where(m.Citation.target_document_id.in_(closed_documents), m.Citation.from_provision_id.not_like(
            f"{result.version_id}#%"
        ))
        .order_by(m.Citation.from_provision_id)
    ).all()  # fmt: skip
    partial = session.scalars(
        sa.select(m.LegalRelationship).where(
            m.LegalRelationship.source_document_id == result.document_id,
            m.LegalRelationship.relationship_type.in_(
                [
                    RelationshipType.AMENDS,
                    RelationshipType.SUPPLEMENTS,
                    RelationshipType.REPEALS,
                    RelationshipType.PARTIALLY_REPEALS,
                ]
            ),
        )
    ).all()
    consolidated_works = {item.work_id for item in result.consolidated}
    partial_changes = [
        {
            "relationship": edge.relationship_type.value,
            "target": edge.target_entity_id,
            "scope": edge_scope(edge),
            "target_stored": session.get(m.LegalWork, edge.target_entity_id) is not None,
        }
        for edge in partial
        if (edge.evidence or {}).get("scope") is not None and edge.target_entity_id not in consolidated_works
    ]
    successor = {item.base_version_id: item.version_id for item in result.consolidated}
    consolidated = [
        {
            "version_id": item.version_id,
            "base_version_id": item.base_version_id,
            "work_id": item.work_id,
            "valid_from": item.valid_from.isoformat(),
            "instructions_applied": len(item.applied),
            "instructions_not_applied": item.failed,
        }
        for item in result.consolidated
    ]
    new_chunks = _count(
        session, m.LegalChunk, m.LegalChunk.legal_version_id == result.version_id,
        m.LegalChunk.chunking_version == CHUNKING_VERSION,
    )  # fmt: skip
    closed_ids = [item["version_id"] for item in closed]
    affected_works = sorted({*closed_work_ids, *(item.work_id for item in result.consolidated)})
    return {
        "document_id": result.document_id,
        "work_id": result.legal_work_id,
        "version_id": result.version_id,
        "provisions_added": result.provisions,
        "relationships_added": result.relationships,
        "closed_versions": closed,
        "provision_diff": [
            _alignment(session, version, successor.get(version, str(result.version_id))) for version in closed_ids
        ],
        "consolidated_versions": consolidated,
        "index": {
            **index_stats,
            "chunks_of_new_version": new_chunks,
            "chunks_leaving_current_law": sum(item["chunks"] for item in closed),
        },
        "citations_pointing_at_replaced_documents": {"count": len(citing), "sample": list(citing[:_SAMPLE])},
        "citation_resolutions_into_changed_versions": citation_resolutions_into(session, affected_works, closed_ids),
        "relationships_into_changed_works": relationships_touching(
            session, affected_works, exclude_document=result.document_id
        ),
        "retrieval_results_changed": retrieval_results or {"checked": 0, "queries": []},
        "partial_changes_not_consolidated": partial_changes,
        "evaluation_queries_to_update": affected_eval_queries(eval_files, closed_ids),
        "saved_answers_possibly_outdated": saved_answers(session, closed_ids)[:_SAMPLE],
        "not_checked": [
            "embedding training data: it lives in a separate, read-only repository",
            "answers older than the most recent 500 agent runs",
        ],
    }
