"""The agent's view of the official gazette: titles of recently published documents, matched by keywords.

Read-only and allowlisted (the gazette's own hosts only, via PoliteFetcher). Results are leads, never evidence:
a document becomes citable only after the ingestion pipeline has stored and verified it.
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from sqlalchemy.orm import Session

from vietlaw.agent.deps import OfficialDocumentRef, OfficialSearch
from vietlaw.db import models as m
from vietlaw.ingest.text import strip_accents
from vietlaw.sources.congbao import LISTING_PATHS, CongBaoClient, parse_listing_entries

_NUMBER = re.compile(r"\b\d{1,4}/\d{4}/[A-ZĐ][A-ZĐ0-9]*(?:-[A-ZĐ0-9]+)*\b")


def _norm(text: str) -> str:
    return " ".join(strip_accents(text.lower()).split())


def rank_entries(entries: list[tuple[str, str]], keywords: list[str]) -> list[tuple[str, str]]:
    """Entries whose title contains any keyword (accent-insensitive), most keywords first, page order kept."""
    wanted = [_norm(k) for k in keywords if k.strip()]
    scored = [(sum(k in _norm(title) for k in wanted), index, url, title) for index, (url, title) in enumerate(entries)]
    return [(url, title) for score, _, url, title in sorted(scored, key=lambda s: (-s[0], s[1])) if score > 0]


def congbao_official_search(session: Session, client: CongBaoClient) -> OfficialSearch:
    def search(keywords: list[str], category: str) -> list[OfficialDocumentRef]:
        path = LISTING_PATHS.get(category, LISTING_PATHS["luat"])
        page = client.fetcher.get(f"https://congbao.chinhphu.vn{path}")
        entries = rank_entries(parse_listing_entries(page.content.decode("utf-8", "replace")), keywords)[:10]
        numbers = {number for _, title in entries for number in _NUMBER.findall(title)}
        stored: set[str | None] = set()
        if numbers:
            stored = set(
                session.scalars(
                    sa.select(m.LegalDocument.document_number).where(m.LegalDocument.document_number.in_(numbers))
                ).all()
            )
        return [
            OfficialDocumentRef(
                title=title, url=url, in_verified_store=any(n in stored for n in _NUMBER.findall(title))
            )
            for url, title in entries
        ]

    return search
