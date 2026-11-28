"""A polite, allowlisted HTTP fetcher for legal sources (FR-1, FR-25).

- Only hosts on the source's allowlist may be contacted, including after redirects.
- TLS is always verified, against the OS trust store (some official CDNs serve chains that the bundled CA
  list cannot complete, but the OS store can).
- Requests are rate limited and bounded in size and time.
- robots.txt is read once per host and obeyed (RFC 9309): a disallowed path is refused, a Crawl-delay longer than
  our own interval is honoured, a 4xx robots.txt means "no rules", and a 5xx one means "stay away for now".
"""

from __future__ import annotations

import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import truststore

from vietlaw import __version__

USER_AGENT = f"VietLawBot/{__version__} (+legal research; respects robots.txt)"
ROBOTS_AGENT = "VietLawBot"
MAX_BYTES = 50 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024


class HostNotAllowedError(PermissionError):
    pass


class ResponseTooLargeError(ValueError):
    pass


class RobotsDisallowedError(PermissionError):
    pass


@dataclass(frozen=True, slots=True)
class FetchedResource:
    url: str
    final_url: str
    status_code: int
    content_type: str | None
    content: bytes


class PoliteFetcher:
    def __init__(
        self,
        allowed_hosts: set[str],
        *,
        min_interval_seconds: float = 1.0,
        timeout_seconds: float = 60.0,
        max_bytes: int = MAX_BYTES,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.allowed_hosts = {host.lower() for host in allowed_hosts}
        self.min_interval_seconds = min_interval_seconds
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._robots: dict[str, RobotFileParser | None] = {}  # host -> rules; None = robots.txt unavailable (5xx)
        self._client = httpx.Client(
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            timeout=timeout_seconds,
            follow_redirects=False,  # redirects are followed manually so every hop is allowlist-checked
            headers={"User-Agent": USER_AGENT},
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteFetcher:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def check_allowed(self, url: str) -> None:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or host not in self.allowed_hosts:
            raise HostNotAllowedError(f"refusing to fetch {url!r}: host not on the source allowlist")

    def _rules(self, scheme: str, host: str) -> RobotFileParser | None:
        if host not in self._robots:
            parser = RobotFileParser()
            self._throttle(0.0)
            try:
                response = self._client.get(f"{scheme}://{host}/robots.txt")
            except httpx.HTTPError:
                self._robots[host] = None
                return None
            if response.status_code >= 500:
                self._robots[host] = None
                return None
            if response.status_code == 200:
                parser.parse(response.content[:MAX_ROBOTS_BYTES].decode("utf-8", "replace").splitlines())
            else:
                parser.parse([])  # 3xx/4xx: no usable rules, everything is allowed
            self._robots[host] = parser
        return self._robots[host]

    def check_robots(self, url: str) -> float:
        """Raise if robots.txt disallows the URL; return the host's Crawl-delay (0 if none)."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        rules = self._rules(parts.scheme, host)
        if rules is None:
            raise RobotsDisallowedError(f"refusing to fetch {url!r}: {host}/robots.txt is unavailable (server error)")
        if not rules.can_fetch(ROBOTS_AGENT, url):
            raise RobotsDisallowedError(f"refusing to fetch {url!r}: disallowed by {host}/robots.txt")
        delay = rules.crawl_delay(ROBOTS_AGENT)
        return float(delay) if delay else 0.0

    def _throttle(self, crawl_delay: float = 0.0) -> None:
        with self._lock:
            interval = max(self.min_interval_seconds, crawl_delay)
            wait = self._last_request + interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def get(self, url: str, *, max_redirects: int = 5) -> FetchedResource:
        current = url
        for _ in range(max_redirects + 1):
            self.check_allowed(current)
            self._throttle(self.check_robots(current))
            with self._client.stream("GET", current) as response:
                if response.is_redirect:
                    location = response.headers.get("location", "")
                    current = str(response.url.join(location))
                    continue
                response.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise ResponseTooLargeError(f"{url!r} exceeds {self.max_bytes} bytes")
                    chunks.append(chunk)
                return FetchedResource(
                    url=url,
                    final_url=current,
                    status_code=response.status_code,
                    content_type=response.headers.get("content-type"),
                    content=b"".join(chunks),
                )
        raise httpx.TooManyRedirects(f"too many redirects for {url!r}")
