from __future__ import annotations

import datetime as dt

import httpx
import pytest

from vietlaw.ingest.extract import MediaType
from vietlaw.sources.congbao import ALLOWED_HOSTS, CongBaoClient, parse_document_page, parse_listing
from vietlaw.sources.http import HostNotAllowedError, PoliteFetcher, ResponseTooLargeError, RobotsDisallowedError

# Trimmed copy of the structure of a real congbao.chinhphu.vn document page.
PAGE = """<html><head><title>Luật số 41/2024/QH15 luật Bảo hiểm xã hội.</title></head><body>
<script>var x = "Ngày hiệu lực";</script>
<div class="detail"><span>Loại văn bản</span><span>Lu&#x1EAD;t</span>
<span>Số, ký hiệu</span><span>41/2024/QH15</span>
<span>Ngày ban hành</span><span>29/06/2024</span>
<span>Ngày hiệu lực</span><span>29/06/2024</span></div>
<a href="https://congbaocdn.chinhphu.vn/CongBaoCP/VanBan/2024/7/42576/51466-1-2024987-98841-2024-qh15.pdf">PDF</a>
<a href="https://g7.cdnchinhphu.vn/api/download/stream?Url=abc&amp;file_name=2024_987+%2b+988_41-2024-QH15.pdf">PDF</a>
<a href="https://g7.cdnchinhphu.vn/api/download/stream?Url=def&amp;file_name=2024_987+%2b+988_41-2024-QH15.doc">DOC</a>
</body></html>"""


def test_document_page_hints_and_files() -> None:
    page = parse_document_page("https://congbao.chinhphu.vn/van-ban/luat-so-412024qh15-42576.htm", PAGE)
    assert page.title == "Luật số 41/2024/QH15 luật Bảo hiểm xã hội."
    assert page.hints == {
        "document_type": "Luật",
        "document_number": "41/2024/QH15",
        "issued_date": "29/06/2024",
        "effective_date": "29/06/2024",  # wrong on the real page; kept only as a hint
    }
    assert page.hint_date("effective_date") == dt.date(2024, 6, 29)
    assert [f.media_type for f in page.files] == [MediaType.PDF, MediaType.PDF, None]
    assert page.files[1].filename.endswith("41-2024-QH15.pdf")
    # Primary CDN PDF wins; the legacy .doc is never chosen.
    assert [f.url for f in page.best_files()] == [page.files[0].url]


def test_docx_is_preferred_when_present() -> None:
    html = PAGE.replace('.doc">DOC', '.docx">DOCX')
    page = parse_document_page("https://congbao.chinhphu.vn/van-ban/x.htm", html)
    assert [f.media_type for f in page.best_files()] == [MediaType.DOCX]


def test_listing_links_are_deduplicated_in_order() -> None:
    html = '<a href="/van-ban/b-2.htm"></a><a href="/van-ban/a-1.htm#print"></a><a href="/van-ban/b-2.htm"></a>'
    assert parse_listing(html) == [
        "https://congbao.chinhphu.vn/van-ban/b-2.htm",
        "https://congbao.chinhphu.vn/van-ban/a-1.htm",
    ]


def _fetcher(handler: httpx.MockTransport, **kwargs: object) -> PoliteFetcher:
    return PoliteFetcher(ALLOWED_HOSTS, min_interval_seconds=0, transport=handler, **kwargs)  # type: ignore[arg-type]


def test_fetcher_refuses_hosts_outside_the_allowlist() -> None:
    fetcher = _fetcher(httpx.MockTransport(lambda _r: httpx.Response(200)))
    with pytest.raises(HostNotAllowedError):
        fetcher.get("https://example.com/x.pdf")
    with pytest.raises(HostNotAllowedError):
        fetcher.get("http://congbao.chinhphu.vn/plain-http")


def test_fetcher_checks_every_redirect_hop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "congbao.chinhphu.vn":
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        return httpx.Response(200, content=b"never")

    with pytest.raises(HostNotAllowedError):
        _fetcher(httpx.MockTransport(handler)).get("https://congbao.chinhphu.vn/van-ban/x.htm")


def test_fetcher_follows_allowed_redirects_and_bounds_size() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(301, headers={"location": "https://congbaocdn.chinhphu.vn/file.pdf"})
        return httpx.Response(200, content=b"%PDF-1.7 data", headers={"content-type": "application/pdf"})

    fetched = _fetcher(httpx.MockTransport(handler)).get("https://congbao.chinhphu.vn/start")
    assert fetched.final_url == "https://congbaocdn.chinhphu.vn/file.pdf"
    assert fetched.content.startswith(b"%PDF")
    with pytest.raises(ResponseTooLargeError):
        _fetcher(httpx.MockTransport(handler), max_bytes=4).get("https://congbao.chinhphu.vn/start")


def test_client_reads_document_page_through_the_fetcher() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, content=PAGE.encode()))
    with CongBaoClient(_fetcher(transport)) as client:
        page = client.document_page("https://congbao.chinhphu.vn/van-ban/luat-so-412024qh15-42576.htm")
    assert page.hints["document_number"] == "41/2024/QH15"


def test_fetcher_obeys_robots_txt() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\nCrawl-delay: 0\n")
        return httpx.Response(200, content=b"ok")

    fetcher = _fetcher(httpx.MockTransport(handler))
    assert fetcher.get("https://congbao.chinhphu.vn/van-ban/x.htm").content == b"ok"
    with pytest.raises(RobotsDisallowedError, match="disallowed"):
        fetcher.get("https://congbao.chinhphu.vn/private/y.htm")
    assert requested.count("/robots.txt") == 1  # read once per host


def test_missing_robots_allows_and_server_error_refuses() -> None:
    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(200, content=b"ok")

    assert _fetcher(httpx.MockTransport(missing)).get("https://congbao.chinhphu.vn/a").content == b"ok"

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if request.url.path == "/robots.txt" else httpx.Response(200, content=b"ok")

    with pytest.raises(RobotsDisallowedError, match="unavailable"):
        _fetcher(httpx.MockTransport(broken)).get("https://congbao.chinhphu.vn/a")
