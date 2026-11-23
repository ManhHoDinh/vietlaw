from __future__ import annotations

from collections.abc import Iterator

import pytest

from vietlaw.config import get_settings


@pytest.fixture(autouse=True)
def _isolate_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep tests independent of the developer's .env and ambient VIETLAW_* variables."""
    import os

    for key in list(os.environ):
        if key.startswith("VIETLAW_") and key != "VIETLAW_TEST_DATABASE_URL":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("VIETLAW_ENV", "test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
