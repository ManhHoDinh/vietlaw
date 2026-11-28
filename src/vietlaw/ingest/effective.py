"""Provision-level effective dates (FR-5): put the provisions a split effectivity clause names on their own date.

Used at ingestion and by ``vietlaw provisions backfill-effective`` for documents stored before this existed.
Idempotent: running it twice sets the same dates. Provisions the clause does not clearly name keep the
version's date, and every date that could not be placed is reported.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from vietlaw.db import models as m
from vietlaw.legal.effective_scope import scope_paths


@dataclass(slots=True)
class SplitDate:
    date: dt.date
    location: str
    paths: list[str] = field(default_factory=list[str])  # provisions found and dated
    missing: list[str] = field(default_factory=list[str])  # named by the clause but not in the stored text


def apply_split_dates(session: Session, version: m.LegalVersion, document: m.LegalDocument) -> list[SplitDate]:
    """Date the provisions of ``version`` that ``document``'s effectivity clauses put in force on another day."""
    results: list[SplitDate] = []
    # Copies: editing the stored dicts in place would make SQLAlchemy see no change and skip the write.
    entries = [
        dict(cast(dict[str, Any], raw)) for raw in cast(list[Any], document.extra.get("partial_effective_dates") or [])
    ]
    for entry in entries:
        try:
            day = dt.date.fromisoformat(str(entry.get("date")))
        except ValueError:
            continue
        location = str(entry.get("location") or "")
        split = SplitDate(day, location)
        results.append(split)
        article = session.get(m.LegalProvision, f"{version.id}#{location}")
        if article is None or article.provision_number is None:
            continue
        for path in scope_paths(article.exact_text, article.provision_number, day):
            provisions = session.scalars(
                sa.select(m.LegalProvision).where(
                    m.LegalProvision.legal_version_id == version.id,
                    sa.or_(m.LegalProvision.path == path, m.LegalProvision.path.startswith(f"{path}/")),
                )
            ).all()
            if not provisions:
                split.missing.append(path)
                continue
            split.paths.append(path)
            for provision in provisions:
                provision.effective_from = day
        entry["provisions"] = split.paths
        entry["provisions_not_found"] = split.missing
    if entries:
        document.extra = {**document.extra, "partial_effective_dates": entries}
        flag_modified(document, "extra")
    session.flush()
    return results
