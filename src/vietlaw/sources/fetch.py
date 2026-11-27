"""Turn a source's document page into raw input for ingestion or the update workflow."""

from __future__ import annotations

from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.sources import congbao


class NoParseableFileError(ValueError):
    """The document page links no file in a format we can read (DOCX or PDF)."""


def fetch_congbao(url: str, client: congbao.CongBaoClient) -> RawInput:
    page = client.document_page(url)
    files = page.best_files()
    if not files:
        raise NoParseableFileError(f"no parseable file (DOCX/PDF) on {url}")
    parts: list[RawPart] = []
    for file in files:
        if file.media_type is None:  # best_files() only returns parseable formats; be defensive anyway
            continue
        resource = client.download(file)
        parts.append(RawPart(resource.content, file.media_type, file.filename, file.url))
    return RawInput(congbao.SOURCE_ID, parts, source_url=page.url, hints=page.hints)
