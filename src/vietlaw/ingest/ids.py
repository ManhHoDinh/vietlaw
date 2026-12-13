"""Canonical identifiers. Stable and human-readable; none is derived from text content (FR-3).

| Entity            | Pattern                                   | Example                                            |
| ----------------- | ----------------------------------------- | -------------------------------------------------- |
| LegalWork         | ``work:<number>`` (local: issuer first)   | ``work:45-2019-qh14``                              |
| LegalDocument     | ``doc:<source>:<number>``                 | ``doc:congbao:45-2019-qh14``                       |
| LegalVersion      | ``ver:<number>:<valid_from>``             | ``ver:45-2019-qh14:2021-01-01``                    |
| LegalProvision    | ``<version>#<path>``                      | ``ver:45-2019-qh14:2021-01-01#dieu-3/khoan-1``     |
| IssuingAuthority  | ``authority:<name>``                      | ``authority:quoc-hoi``                             |
| LegalTerm         | ``term:<label>@<defining provision>``     | ``term:nguoi-lao-dong@ver:…#dieu-3/khoan-1``       |
| LegalConcept      | ``concept:<label>``                       | ``concept:nguoi-lao-dong``                         |
| CitationMention   | ``mention:<provision>@<start>-<end>``     |                                                    |
| EvidenceSpan      | ``span:<document>@<start>-<end>:<hash8>`` |                                                    |

The work identity key (``work_identity_key``) is what decides "same instrument?". It deliberately leaves the
document type out: the gazette labels the 2019 Labour Code "Nghị quyết" (docs/INGESTION.md), so a key built from
the page's type would split one work in two. The number already carries the issuer's code (QH14, NĐ-CP).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re

from vietlaw.ingest.text import slugify

# Local (provincial / district) numbering: "01/2024/QĐ-UBND", "15/2023/NQ-HĐND". The same number is reused in
# every province, so it identifies nothing without the issuer.
_LOCAL_SUFFIX = re.compile(r"(?:^|-)(?:ubnd|hdnd)$")


def is_local_number(document_number: str) -> bool:
    return bool(_LOCAL_SUFFIX.search(slugify(document_number)))


def _issuer_slug(issuer_id: str) -> str:
    return issuer_id.removeprefix("authority:")


def work_identity_key(document_number: str, issuer_id: str | None = None) -> tuple[str, str]:
    """(identity key, method). Local numbers need the issuer; without one the key is marked provisional."""
    number = slugify(document_number)
    if not is_local_number(document_number):
        return f"vn:{number}", "number_root"
    if issuer_id is None:
        return f"vn:?:{number}", "local_number_without_issuer"
    return f"vn:{_issuer_slug(issuer_id)}:{number}", "issuer_number_root"


def work_id(document_number: str, issuer_id: str | None = None) -> str:
    if is_local_number(document_number) and issuer_id is not None:
        return f"work:{_issuer_slug(issuer_id)}:{slugify(document_number)}"
    return f"work:{slugify(document_number)}"


def document_id(source_id: str, document_number: str) -> str:
    return f"doc:{source_id}:{slugify(document_number)}"


def version_id(document_number: str, valid_from: dt.date) -> str:
    return f"ver:{slugify(document_number)}:{valid_from.isoformat()}"


def provision_id(version: str, path: str) -> str:
    return f"{version}#{path}"


def authority_id(name: str) -> str:
    return f"authority:{slugify(name)}"


def term_id(label: str, defining_provision_id: str) -> str:
    return f"term:{slugify(label)}@{defining_provision_id}"


def concept_id(label: str) -> str:
    return f"concept:{slugify(label)}"


def mention_id(
    provision: str, char_start: int | None, char_end: int | None, raw_text: str, target_key: str = ""
) -> str:
    """One mention per cited target: a list ("khoản 1, 2 và 3 Điều 36") shares offsets, so the target is hashed in."""
    where = f"{char_start}-{char_end}" if char_start is not None and char_end is not None else _hash8(raw_text)
    return f"mention:{provision}@{where}" + (f":{_hash8(target_key)}" if target_key else "")


def evidence_span_id(document: str, char_start: int | None, char_end: int | None, quote: str) -> str:
    where = f"{char_start}-{char_end}" if char_start is not None else "na"
    return f"span:{document}@{where}:{_hash8(quote)}"


def _hash8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
