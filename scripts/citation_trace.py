"""Demo 4: walk one answer's citation graph, from the question down to the source file.

    Question → answer claim → citation → provision → version → legal document → legal work → source

Every hop is read from PostgreSQL; nothing is generated. With no argument the most recent answered run is
used; pass a run id (see `vietlaw trace --last 10`), or `--provision <id>` to start at a provision when no
agent run is stored yet.

    uv run python scripts/citation_trace.py
    uv run python scripts/citation_trace.py 5c587202-981c-42fc-ba0a-bbc3f1e80126
    uv run python scripts/citation_trace.py --provision "ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1"
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.session import get_session_factory


def _short(text: str | None, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _line(depth: int, label: str, value: object) -> None:
    print(f"{'  ' * depth}{label:<12} {value}")


def trace_provision(session: Session, provision_id: str, quote: str | None, depth: int) -> bool:
    provision = session.get(m.LegalProvision, provision_id)
    if provision is None:
        _line(depth, "PROVISION", f"{provision_id}  -- NOT IN THE STORE")
        return False
    _line(depth, "PROVISION", f"{provision.id}  ({provision.provision_type} {provision.provision_number})")
    _line(depth + 1, "text", _short(provision.exact_text))
    _line(depth + 1, "text sha256", hashlib.sha256(provision.exact_text.encode()).hexdigest()[:16])
    if quote is not None:
        # The same normalisation idea as the verifier: whitespace-insensitive, otherwise verbatim.
        verbatim = " ".join(quote.split()) in " ".join(provision.exact_text.split())
        _line(depth + 1, "quote check", "verbatim in the stored text" if verbatim else "NOT verbatim")

    version = session.get(m.LegalVersion, provision.legal_version_id)
    if version is None:
        return False
    last_day = version.valid_to.isoformat() if version.valid_to else "open"
    _line(depth + 1, "VERSION", f"{version.id}  [{version.valid_from} → {last_day})  status={version.status}")
    _line(depth + 2, "built by", f"{version.build_method}; temporal certainty: {version.temporal_certainty}")

    links = session.scalars(
        sa.select(m.LegalVersionDocument)
        .where(m.LegalVersionDocument.legal_version_id == version.id)
        .order_by(m.LegalVersionDocument.ordinal)
    ).all()
    for link in links:
        document = session.get(m.LegalDocument, link.legal_document_id)
        if document is None:
            continue
        _line(depth + 2, "DOCUMENT", f"{document.id}  {document.document_number}  ({link.role})")
        _line(depth + 3, "title", _short(document.title, 100))
        _line(
            depth + 3,
            "dates",
            f"promulgated {document.promulgation_date}, effective {document.effective_date} "
            f"({document.effective_date_certainty}), expires {document.expiration_date}",
        )
        _line(
            depth + 3,
            "raw file",
            f"sha256 {(document.raw_hash or '–').removeprefix('sha256:')[:16]}  {document.raw_uri or '–'}",
        )
        if document.source_id:
            source = session.get(m.LegalSource, document.source_id)
            if source is not None:
                _line(depth + 3, "SOURCE", f"{source.id}  {source.name}  trust={source.trust_level}")
                _line(depth + 4, "url", document.source_url or source.url)

    work = session.get(m.LegalWork, version.legal_work_id)
    if work is not None:
        _line(depth + 2, "WORK", f"{work.id}  {work.canonical_title}  (identity {work.identity_key})")
    return True


def trace_run(session: Session, run: m.AgentRun) -> int:
    answer: dict[str, Any] = run.answer or {}
    print(f"QUESTION     {run.question}")
    print(f"run          {run.id}  status={run.status}  answer date={answer.get('applicable_date')}")
    print(f"ANSWER       {_short(answer.get('conclusion'), 300)}")
    basis: list[dict[str, Any]] = answer.get("legal_basis") or []
    points: list[dict[str, Any]] = answer.get("key_points") or []
    if not points:
        print("  (this run returned no claims; nothing to trace)")
        return 1
    ok = True
    for number, point in enumerate(points, start=1):
        kind = "interpretation" if point.get("is_interpretation") else "restates the law"
        print(f"\nCLAIM {number}      {_short(point.get('statement'), 220)}  [{kind}]")
        for index in point.get("basis") or []:
            if not 0 <= index < len(basis):
                _line(1, "CITATION", f"basis index {index} out of range")
                ok = False
                continue
            cited = basis[index]
            _line(1, "CITATION", f"{cited.get('citation')}  (role: {cited.get('role')})")
            _line(2, "quote", _short(cited.get("evidence_text")))
            ok = trace_provision(session, cited["provision_id"], cited.get("evidence_text"), depth=2) and ok
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_id", nargs="?", help="agent run id; default: the latest answered run")
    parser.add_argument("--provision", help="start at this provision id instead of an agent run")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportUnknownMemberType, reportAttributeAccessIssue]

    with get_session_factory()() as session:
        if args.provision:
            return 0 if trace_provision(session, args.provision, None, depth=0) else 1
        if args.run_id:
            run = session.get(m.AgentRun, uuid.UUID(args.run_id))
        else:
            run = session.scalars(
                sa.select(m.AgentRun).where(m.AgentRun.status == "answered").order_by(m.AgentRun.created_at.desc())
            ).first()
        if run is None:
            print('no such agent run; ask a question first (vietlaw research "…") or use --provision')
            return 1
        return trace_run(session, run)


if __name__ == "__main__":
    raise SystemExit(main())
