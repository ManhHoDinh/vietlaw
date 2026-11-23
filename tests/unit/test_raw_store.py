from __future__ import annotations

from pathlib import Path

import pytest

from vietlaw.ingest.raw_store import RawStore


def test_put_is_content_addressed_and_idempotent(tmp_path: Path) -> None:
    store = RawStore(tmp_path)
    uri, digest = store.put(b"hello", "PDF")
    assert uri.endswith(".pdf") and digest.startswith("sha256:")
    assert store.put(b"hello", ".pdf") == (uri, digest)
    assert store.get(uri) == b"hello"


@pytest.mark.parametrize("extension", ["../../evil", "pdf/../../x", "a" * 50, ""])
def test_untrusted_extensions_cannot_escape_or_bloat_the_path(tmp_path: Path, extension: str) -> None:
    uri, _ = RawStore(tmp_path / "raw").put(b"data", extension)
    assert uri.endswith(".bin")
    assert (tmp_path / "raw" / uri).is_file()


def test_get_refuses_traversal(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("x")
    with pytest.raises(ValueError, match="escapes"):
        RawStore(tmp_path / "raw").get("../secret.txt")
