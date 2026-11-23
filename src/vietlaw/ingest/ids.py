"""Stable, human-readable identifiers. None are derived from text content (FR-3)."""

from __future__ import annotations

import datetime as dt

from vietlaw.ingest.text import slugify


def work_id(document_number: str) -> str:
    return f"work:{slugify(document_number)}"


def document_id(source_id: str, document_number: str) -> str:
    return f"doc:{source_id}:{slugify(document_number)}"


def version_id(document_number: str, valid_from: dt.date) -> str:
    return f"ver:{slugify(document_number)}:{valid_from.isoformat()}"


def provision_id(version: str, path: str) -> str:
    return f"{version}#{path}"


def authority_id(name: str) -> str:
    return f"authority:{slugify(name)}"
