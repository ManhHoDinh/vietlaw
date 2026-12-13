"""Source adapters (M6): one small interface for every approved legal source.

An adapter knows how to *discover* what a source lists and how to *fetch* one record's raw bytes. It does not
parse, ground or store anything; the update workflow does that, the same way for every source.

| Concern        | Where it lives                                                                          |
| -------------- | --------------------------------------------------------------------------------------- |
| configuration  | ``legal_sources``: ``monitoring_strategy`` (kind, listings or path, interval), ``allowed_hosts`` |
| discovery      | ``discover()``: listing entries -> ``DiscoveredItem`` (identifier, URL, title, metadata) |
| fetching       | ``fetch()``: raw parts + retrieval time + HTTP status                                   |
| metadata       | listing / page metadata kept as *hints*, never trusted over the text                     |
| rate limiting  | ``PoliteFetcher``: minimum interval per source, robots.txt Crawl-delay                    |
| access control | host allowlist (also after redirects), robots.txt obeyed; nothing behind a login is read |
| retry          | the workflow retries the fetch stage on transient errors (``update/retry.py``)          |
| errors         | transient errors are raised as-is; refusals (robots, allowlist, no parseable file) are permanent |

``complete_listing`` says whether ``discover()`` returns *every* record of the source. Only then can a record that
stops being listed be reported as REMOVED_FROM_SOURCE (and even then it is never read as a repeal).
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.orm import Session

from vietlaw.db import models as m
from vietlaw.db.enums import SourceType, TrustLevel
from vietlaw.ingest.extract import UnsupportedFormatError, media_type_for
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.ingest.text import sha256_hex
from vietlaw.sources import congbao
from vietlaw.sources.fetch import fetch_congbao
from vietlaw.sources.http import PoliteFetcher

_DIRECTORY_SUFFIXES = {".txt", ".docx", ".pdf", ".html", ".htm"}
_SIDECAR = ".meta.json"


class AdapterError(ValueError):
    """The source cannot be used (unknown kind, disabled, misconfigured). Not retried."""


@dataclass(frozen=True, slots=True)
class DiscoveredItem:
    source_id: str
    identifier: str  # stable at the source: page URL, file path
    url: str | None
    title: str | None = None
    metadata: dict[str, str] = field(default_factory=dict[str, str])
    # Changes when the record's content changes, when the source can tell without a download (e.g. file hash).
    version_tag: str | None = None


@dataclass(slots=True)
class FetchedDocument:
    raw: RawInput
    retrieved_at: dt.datetime
    http_status: int | None = None


class SourceAdapter(Protocol):
    @property
    def source_id(self) -> str: ...

    @property
    def complete_listing(self) -> bool: ...

    def discover(self) -> list[DiscoveredItem]: ...

    def fetch(self, item: DiscoveredItem) -> FetchedDocument: ...

    def close(self) -> None: ...


class CongBaoAdapter:
    """The official gazette. Listings show only recent documents, so absence proves nothing."""

    complete_listing = False

    def __init__(self, source: m.LegalSource, client: congbao.CongBaoClient | None = None) -> None:
        strategy = source.monitoring_strategy or {}
        self._listings = [str(item) for item in strategy.get("listings", [])]
        if client is None:
            hosts = set(source.allowed_hosts or congbao.ALLOWED_HOSTS)
            interval = float(strategy.get("min_interval_seconds", 1.0))
            client = congbao.CongBaoClient(PoliteFetcher(hosts, min_interval_seconds=interval))
        self._client = client
        self._source_id = source.id

    @property
    def source_id(self) -> str:
        return self._source_id

    def discover(self) -> list[DiscoveredItem]:
        urls: dict[str, None] = {}
        for listing in self._listings:
            for url in self._client.latest(listing):
                urls.setdefault(url, None)
        return [DiscoveredItem(self._source_id, url, url) for url in urls]

    def fetch(self, item: DiscoveredItem) -> FetchedDocument:
        raw = fetch_congbao(item.url or item.identifier, self._client)
        return FetchedDocument(raw, dt.datetime.now(dt.UTC), 200)

    def close(self) -> None:
        self._client.fetcher.close()


class DirectoryAdapter:
    """A local folder of official files (an inbox, a mirror, test fixtures). The listing is complete.

    Each file is one record; its path relative to the folder is its identifier and its SHA-256 its version tag, so
    replacing a file with new bytes is a new event while re-listing the same file is not. An optional sidecar
    ``<file>.meta.json`` holds source metadata (e.g. ``{"effective_date": "01/01/2026"}``) kept as hints.
    """

    complete_listing = True

    def __init__(self, source_id: str, root: Path) -> None:
        if not root.is_dir():
            raise AdapterError(f"source {source_id!r}: {root} is not a directory")
        self._source_id = source_id
        self.root = root

    @property
    def source_id(self) -> str:
        return self._source_id

    def _metadata(self, path: Path) -> dict[str, str]:
        sidecar = path.with_name(path.name + _SIDECAR)
        if not sidecar.is_file():
            return {}
        data: Any = json.loads(sidecar.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]

    def discover(self) -> list[DiscoveredItem]:
        items: list[DiscoveredItem] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _DIRECTORY_SUFFIXES or path.name.endswith(_SIDECAR):
                continue
            relative = path.relative_to(self.root).as_posix()
            items.append(
                DiscoveredItem(
                    self._source_id, relative, f"dir://{self._source_id}/{relative}", path.stem,
                    self._metadata(path), sha256_hex(path.read_bytes()),
                )
            )  # fmt: skip
        return items

    def fetch(self, item: DiscoveredItem) -> FetchedDocument:
        path = (self.root / item.identifier).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            raise AdapterError(f"{item.identifier!r} is not a file in {self.root}")
        try:
            media_type = media_type_for(path.name)
        except UnsupportedFormatError as exc:
            raise AdapterError(str(exc)) from exc
        part = RawPart(path.read_bytes(), media_type, path.name, item.url)
        return FetchedDocument(RawInput(self._source_id, [part], source_url=item.url, hints=dict(item.metadata)),
                               dt.datetime.now(dt.UTC))  # fmt: skip

    def close(self) -> None:
        return None


def adapter_for(source: m.LegalSource) -> SourceAdapter:
    """Build the adapter a source's configuration asks for. Disabled or paused sources are refused."""
    if not source.enabled:
        raise AdapterError(f"source {source.id!r} is disabled")
    strategy = source.monitoring_strategy or {}
    kind = strategy.get("kind")
    if kind == "listing" and source.id == congbao.SOURCE_ID:
        return CongBaoAdapter(source)
    if kind == "directory" and strategy.get("path"):
        return DirectoryAdapter(source.id, Path(str(strategy["path"])))
    raise AdapterError(f"source {source.id!r} has no adapter for monitoring strategy {kind!r}")


def register_directory_source(
    session: Session, source_id: str, path: Path, *, name: str | None = None
) -> m.LegalSource:
    """Configure a local folder as a source (idempotent: an existing row keeps its settings, the path is updated)."""
    source = session.get(m.LegalSource, source_id)
    strategy = {"kind": "directory", "path": str(path)}
    if source is None:
        source = m.LegalSource(
            id=source_id, name=name or f"Directory {path.name}", url=None, source_type=SourceType.OTHER,
            trust_level=TrustLevel.MEDIUM, allowed_hosts=[], monitoring_strategy=strategy,
        )  # fmt: skip
        session.add(source)
    else:
        source.monitoring_strategy = {**(source.monitoring_strategy or {}), **strategy}
    session.flush()
    return source
