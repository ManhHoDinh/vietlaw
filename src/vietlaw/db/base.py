"""Declarative base, constraint naming, and shared column helpers."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Deterministic constraint names keep Alembic autogenerate diffs stable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Domain IDs are stable, human-readable strings (e.g. "work:luat:45-2019-qh14"), never derived from text.
ID_LENGTH = 255
ID = sa.String(ID_LENGTH)

JSONB = postgresql.JSONB(none_as_null=True)


class Base(DeclarativeBase):
    metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: dict[Any, Any] = {  # noqa: RUF012 - SQLAlchemy reads this class attribute.
        dt.datetime: sa.DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        list[str]: JSONB,
    }


def _enum_values(members: type[StrEnum]) -> list[str]:
    return [member.value for member in members]


def str_enum(enum_cls: type[StrEnum], *, constraint_name: str | None = None) -> sa.Enum:
    """Store a StrEnum by value as VARCHAR with a CHECK constraint.

    Pass ``constraint_name`` when one table has two columns of the same enum, so the CHECKs don't collide.
    """
    return sa.Enum(
        enum_cls,
        name=constraint_name or enum_cls.__name__.lower(),
        native_enum=False,
        create_constraint=True,
        length=40,
        values_callable=_enum_values,
        validate_strings=True,
    )


class TimestampMixin:
    created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now(), onupdate=sa.func.now())
