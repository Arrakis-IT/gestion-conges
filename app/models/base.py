# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Declarative base and mixins shared by all SQLAlchemy models."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, Enum, MetaData, Numeric, Uuid, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Deterministic constraint names so Alembic autogenerate produces stable migrations.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UUIDPrimaryKeyMixin:
    """UUID primary key generated application-side."""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    """`created_at` / `updated_at` maintained by the database."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


def str_enum(
    enum_cls: type[StrEnum], length: int = 30, *, create_constraint: bool = True, **kwargs: Any
) -> Enum:
    """Portable VARCHAR + CHECK enum column type storing the member values.

    Pass `create_constraint=False` when a table has two columns of the same enum (the
    CHECK constraint names would collide) and declare explicit constraints instead.
    """
    return Enum(
        enum_cls,
        name=enum_cls.__name__.lower(),
        native_enum=False,
        create_constraint=create_constraint,
        length=length,
        values_callable=lambda e: [m.value for m in e],
        **kwargs,
    )


# Hours and day counts: exact decimals, never floats (see app/engine).
HOURS = Numeric(7, 2)
DAYS = Numeric(5, 2)


class ClinicScoped:
    """Marker of models carrying a `clinic_id`: in a clinic request, every ORM query on them
    is filtered on the request's clinic and writes to another clinic are refused
    (app/repositories/scope.py). Each model declares its own `clinic_id` (nullable or not,
    with its own foreign key), which overrides the placeholder below."""

    if not TYPE_CHECKING:
        # `with_loader_criteria` analyses its lambda against the mixin itself, so the mixin
        # needs a `clinic_id` attribute (SQLAlchemy's documented multi-tenant pattern).
        clinic_id = mapped_column(Uuid)
