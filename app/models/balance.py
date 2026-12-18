# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Stored balance inputs: manual buckets, compensatory extensions, year closures.

The annual entitlement and the compensatory hours of public holidays are computed by the
engine from schedules and holidays; only what an administrator decides is stored here.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.engine.enums import BucketKind, CarryoverReason
from app.models.base import HOURS, Base, ClinicScoped, TimestampMixin, UUIDPrimaryKeyMixin, str_enum

_EMPLOYEE_FK = (["employee_id", "clinic_id"], ["employee.id", "employee.clinic_id"])


class BalanceBucket(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Hours usable between `valid_from` and `expires_on` (inclusive).

    * CARRYOVER: hours carried over from `year` (onboarding or year closure).
    * COMPENSATORY: compensatory hours entered at onboarding, with their own expiry.
    * TAKEN_BEFORE_START: vacation hours of `year` taken before onboarding (deducted
      from that year's entitlement).
    * ADJUSTMENT: explicit, motivated correction of `year`, positive or negative.
    """

    __tablename__ = "balance_bucket"
    __table_args__ = (
        ForeignKeyConstraint(*_EMPLOYEE_FK, ondelete="CASCADE"),
        CheckConstraint("expires_on IS NULL OR expires_on >= valid_from", name="expiry_order"),
        CheckConstraint("kind = 'adjustment' OR hours >= 0", name="only_adjustments_negative"),
        CheckConstraint("kind <> 'adjustment' OR reason IS NOT NULL", name="adjustment_has_reason"),
        Index("ix_balance_bucket_employee_id_year", "employee_id", "year"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    kind: Mapped[BucketKind] = mapped_column(str_enum(BucketKind), nullable=False)
    # Year the hours come from (carryover: the closed year; others: the year they apply to).
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    hours: Mapped[Decimal] = mapped_column(HOURS, nullable=False)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    expires_on: Mapped[date | None] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column()


class CompensatoryExtension(ClinicScoped, UUIDPrimaryKeyMixin, Base):
    """Administrator's extension of the use period of a holiday's compensatory hours.

    Holidays are identified by date and key (two holidays may fall on the same day).
    """

    __tablename__ = "compensatory_extension"
    __table_args__ = (
        ForeignKeyConstraint(*_EMPLOYEE_FK, ondelete="CASCADE"),
        UniqueConstraint("employee_id", "holiday_date", "holiday_key"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    holiday_date: Mapped[date] = mapped_column(Date, nullable=False)
    holiday_key: Mapped[str] = mapped_column(Text, nullable=False)
    expires_on: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column()


class CarryoverRequest(ClinicScoped, UUIDPrimaryKeyMixin, Base):
    """Employee's request to carry over the hours of their first year of work."""

    __tablename__ = "carryover_request"
    __table_args__ = (
        ForeignKeyConstraint(*_EMPLOYEE_FK, ondelete="CASCADE"),
        UniqueConstraint("employee_id", "year"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class YearClosure(ClinicScoped, UUIDPrimaryKeyMixin, Base):
    """Administrator's decision closing an employee's year. A closed year is frozen:
    `snapshot` keeps its final figures; corrections go through ADJUSTMENT buckets."""

    __tablename__ = "year_closure"
    __table_args__ = (
        ForeignKeyConstraint(*_EMPLOYEE_FK, ondelete="CASCADE"),
        UniqueConstraint("employee_id", "year"),
        CheckConstraint("carried_hours >= 0", name="carried_hours_positive"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    remaining_hours: Mapped[Decimal] = mapped_column(HOURS, nullable=False)
    carried_hours: Mapped[Decimal] = mapped_column(HOURS, nullable=False)
    reason: Mapped[CarryoverReason] = mapped_column(str_enum(CarryoverReason), nullable=False)
    carryover_expires_on: Mapped[date | None] = mapped_column(Date)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    closed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column()
