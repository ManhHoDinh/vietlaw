"""Content-addressed storage for original source bytes, so every document can be re-inspected (FR-2)."""

from __future__ import annotations

import re
from pathlib import Path

from vietlaw.ingest.text import sha256_hex

_SAFE_EXTENSION = re.compile(r"[a-z0-9]{1,10}")


class RawStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def put(self, data: bytes, extension: str) -> tuple[str, str]:
        """Store bytes; return (relative uri, sha256). Writing the same bytes twice is a no-op."""
        digest = sha256_hex(data)
        hex_digest = digest.split(":", 1)[1]
        suffix = extension.lower().lstrip(".")
        if not _SAFE_EXTENSION.fullmatch(suffix):
            suffix = "bin"  # the extension comes from an untrusted filename
        relative = Path(hex_digest[:2]) / f"{hex_digest}.{suffix}"
        target = self.root / relative
        if not target.resolve().is_relative_to(self.root.resolve()):
            raise ValueError(f"raw path escapes the store: {relative}")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_bytes(data)
            temporary.replace(target)
        return relative.as_posix(), digest

    def get(self, uri: str) -> bytes:
        path = (self.root / uri).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError(f"raw uri escapes the store: {uri!r}")
        return path.read_bytes()
