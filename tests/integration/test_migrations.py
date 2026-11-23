"""Run Alembic against a real Postgres. Uses a throwaway database so the dev database is untouched."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import exc as sa_exc
from sqlalchemy.engine import make_url

from vietlaw.db import Base

pytestmark = pytest.mark.integration

ADMIN_URL = os.environ.get(
    "VIETLAW_TEST_DATABASE_URL", "postgresql+psycopg://vietlaw:vietlaw@127.0.0.1:5433/vietlaw"
)
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    admin = sa.create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2})
    try:
        with admin.connect() as connection:
            name = f"vietlaw_test_{uuid.uuid4().hex[:8]}"
            connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except sa_exc.OperationalError as exc:
        pytest.skip(f"Postgres not reachable: {exc.orig}")
    try:
        yield make_url(ADMIN_URL).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _alembic(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def test_upgrade_matches_models_and_downgrades_cleanly(database_url: str) -> None:
    config = _alembic(database_url)
    command.upgrade(config, "head")

    engine = sa.create_engine(database_url)
    try:
        tables = set(sa.inspect(engine).get_table_names())
        assert set(Base.metadata.tables) <= tables

        # No drift between the ORM models and the migration history.
        from alembic.autogenerate import compare_metadata

        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            assert compare_metadata(context, Base.metadata) == []

        command.downgrade(config, "base")
        assert set(sa.inspect(engine).get_table_names()) <= {"alembic_version"}
    finally:
        engine.dispose()


def test_constraints_reject_invalid_temporal_data(database_url: str) -> None:
    config = _alembic(database_url)
    command.upgrade(config, "head")
    engine = sa.create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO legal_works (id, canonical_title, document_type) "
                    "VALUES ('w1', 'Bộ luật Lao động', 'bo_luat')"
                )
            )
        with (
            pytest.raises(sa_exc.IntegrityError, match="ck_legal_versions_valid_range"),
            engine.begin() as connection,
        ):
            connection.execute(
                sa.text(
                    "INSERT INTO legal_versions (id, legal_work_id, valid_from, valid_to) "
                    "VALUES ('v1', 'w1', '2021-01-01', '2020-01-01')"
                )
            )
        with pytest.raises(sa_exc.IntegrityError, match="documenttype"), engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO legal_works (id, canonical_title, document_type) VALUES ('w2', 'x', 'bogus')"
                )
            )
    finally:
        engine.dispose()
        command.downgrade(config, "base")


def test_duplicate_edges_rejected_and_raw_updates_bump_updated_at(database_url: str) -> None:
    config = _alembic(database_url)
    command.upgrade(config, "head")
    engine = sa.create_engine(database_url)
    edge = sa.text(
        "INSERT INTO legal_relationships (id, source_entity_type, source_entity_id, relationship_type, "
        "target_entity_type, target_entity_id) "
        "VALUES (gen_random_uuid(), 'document', 'd2', 'amends', 'work', 'w1')"
    )
    try:
        with engine.begin() as connection:
            connection.execute(edge)
        # Same edge with NULL effective_date / source_document_id is still a duplicate (NULLS NOT DISTINCT).
        with (
            pytest.raises(sa_exc.IntegrityError, match="uq_legal_relationships_edge"),
            engine.begin() as connection,
        ):
            connection.execute(edge)

        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO legal_works (id, canonical_title, document_type, updated_at) "
                    "VALUES ('w1', 'Bộ luật Lao động', 'bo_luat', '2000-01-01T00:00:00Z')"
                )
            )
            connection.execute(sa.text("UPDATE legal_works SET legal_area = 'lao_dong' WHERE id = 'w1'"))
            updated_at = connection.execute(
                sa.text("SELECT updated_at FROM legal_works WHERE id = 'w1'")
            ).scalar_one()
        assert updated_at.year > 2000
    finally:
        engine.dispose()
        command.downgrade(config, "base")
