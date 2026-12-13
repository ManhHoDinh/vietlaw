"""A throwaway database at the current migration head, for the update demo and the update benchmark.

Both need a store with no released index of their own (they bring an in-memory Qdrant), and neither may touch the
configured corpus. The database is created from the configured server URL, migrated with Alembic (so triggers and
constraints are the real ones) and dropped afterwards, also on failure.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

_ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def scratch_session(database_url: str, *, prefix: str = "vietlaw_sandbox") -> Generator[Session]:
    admin = sa.create_engine(database_url, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 5})
    name = f"{prefix}_{uuid.uuid4().hex[:8]}"
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = make_url(database_url).set(database=name).render_as_string(hide_password=False)
    engine = sa.create_engine(url)
    try:
        config = Config(str(_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(_ROOT / "migrations"))
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        command.upgrade(config, "head")
        with Session(engine, expire_on_commit=False) as session:
            yield session
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
