"""Adapter for the official gazette, Công báo điện tử (congbao.chinhphu.vn).

A document page gives metadata hints (type, number, dates) and links to the full text as DOCX / DOC / PDF.
The page's metadata is recorded as a *hint* only: it is compared against the text, never trusted over it.
"""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

from vietlaw.ingest.extract import MediaType
from vietlaw.sources.http import FetchedResource, PoliteFetcher

SOURCE_ID = "congbao"
SOURCE_NAME = "Công báo điện tử nước CHXHCN Việt Nam"
BASE_URL = "https://congbao.chinhphu.vn"
ALLOWED_HOSTS = {"congbao.chinhphu.vn", "congbaocdn.chinhphu.vn", "g7.cdnchinhphu.vn"}
PRIMARY_FILE_HOST = "congbaocdn.chinhphu.vn"

_FILE_LINK = re.compile(r'href="([^"]+?\.(pdf|docx|doc))"', re.IGNORECASE)
_DOC_LINK = re.compile(r'href="(/van-ban/[^"#?]+\.htm)(?:[#?][^"]*)?"')
_TITLE = re.compile(r"<title>(.*?)</title>", re.DOTALL)
_FIELD_LABELS = {
    "document_type": "Loại văn bản",
    "document_number": "Số, ký hiệu",
    "issued_date": "Ngày ban hành",
    "effective_date": "Ngày hiệu lực",
}


@dataclass(frozen=True, slots=True)
class SourceFile:
    url: str
    media_type: MediaType | None  # None for formats we cannot parse (legacy .doc)
    filename: str


@dataclass(slots=True)
class SourceDocumentPage:
    url: str
    title: str | None
    hints: dict[str, str] = field(default_factory=dict[str, str])
    files: list[SourceFile] = field(default_factory=list[SourceFile])

    def best_files(self) -> list[SourceFile]:
        """The files that together hold the full text, in order.

        DOCX keeps the cleanest text. Otherwise the gazette PDFs: a long document can be printed across several
        gazette issues, so every part on the primary CDN is returned. The secondary CDN mirrors the same parts.
        Legacy .doc is skipped (no parser).
        """
        docx = [file for file in self.files if file.media_type is MediaType.DOCX]
        if docx:
            return docx[:1]
        pdfs = [file for file in self.files if file.media_type is MediaType.PDF]
        primary = [file for file in pdfs if urlsplit(file.url).hostname == PRIMARY_FILE_HOST]
        return primary or pdfs[:1]

    def hint_date(self, key: str) -> dt.date | None:
        value = self.hints.get(key)
        if not value:
            return None
        try:
            return dt.datetime.strptime(value, "%d/%m/%Y").date()
        except ValueError:
            return None


def _page_text(page_html: str) -> str:
    without_code = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page_html, flags=re.DOTALL)
    text = html.unescape(re.sub(r"<[^>]+>", "\n", without_code))
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def parse_document_page(url: str, page_html: str) -> SourceDocumentPage:
    title_match = _TITLE.search(page_html)
    title = html.unescape(title_match.group(1)).strip() if title_match else None
    lines = _page_text(page_html).split("\n")
    hints: dict[str, str] = {}
    for key, label in _FIELD_LABELS.items():
        for index, line in enumerate(lines[:-1]):
            if line.rstrip(":").strip() == label:
                hints[key] = lines[index + 1].lstrip(":").strip()
                break
    files: list[SourceFile] = []
    seen: set[str] = set()
    for raw_href, extension in _FILE_LINK.findall(page_html):
        href = urljoin(BASE_URL, html.unescape(raw_href))
        if href in seen:
            continue
        seen.add(href)
        name_part = href.split("file_name=")[-1] if "file_name=" in href else href.rsplit("/", 1)[-1]
        media = {"pdf": MediaType.PDF, "docx": MediaType.DOCX}.get(extension.lower())
        files.append(SourceFile(href, media, unquote(name_part.replace("+", " "))))
    return SourceDocumentPage(url=url, title=title, hints=hints, files=files)


def parse_listing(page_html: str) -> list[str]:
    """Document page URLs on a listing page, in page order, without duplicates."""
    seen: dict[str, None] = {}
    for href in _DOC_LINK.findall(page_html):
        seen.setdefault(urljoin(BASE_URL, href), None)
    return list(seen)


class CongBaoClient:
    def __init__(self, fetcher: PoliteFetcher | None = None) -> None:
        self.fetcher = fetcher or PoliteFetcher(ALLOWED_HOSTS)

    def __enter__(self) -> CongBaoClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.fetcher.close()

    def document_page(self, url: str) -> SourceDocumentPage:
        page = self.fetcher.get(url)
        return parse_document_page(page.final_url, page.content.decode("utf-8", "replace"))

    def download(self, file: SourceFile) -> FetchedResource:
        return self.fetcher.get(file.url)

    def latest(self, listing_path: str) -> list[str]:
        """Newest documents in a listing, e.g. '/van-ban-dang-cong-bao/luat-l13.htm' (used by monitoring)."""
        page = self.fetcher.get(urljoin(BASE_URL, listing_path))
        return parse_listing(page.content.decode("utf-8", "replace"))


_LISTING_ENTRY = re.compile(r'<a[^>]+href="(/van-ban/[^"#?]+\.htm)"[^>]*>(.*?)</a>', re.DOTALL)
LISTING_PATHS = {"luat": "/van-ban-dang-cong-bao/luat-l13.htm", "nghi_dinh": "/van-ban-dang-cong-bao/nghi-dinh-l1.htm"}


def parse_listing_entries(page_html: str) -> list[tuple[str, str]]:
    """(url, title) for each document on a listing page, first non-empty title per url, in page order."""
    titles: dict[str, str] = {}
    for href, inner in _LISTING_ENTRY.findall(page_html):
        title = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
        url = urljoin(BASE_URL, href)
        if title and url not in titles:
            titles[url] = title
    return list(titles.items())
