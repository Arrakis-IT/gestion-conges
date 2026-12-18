# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Absences and requests (vacation, special leave, sickness, family leaves).

The hours an absence consumes are not stored: the engine derives them from the period and
the schedules in force (see app/engine).
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay
from app.models.base import Base, ClinicScoped, TimestampMixin, UUIDPrimaryKeyMixin, str_enum


class Absence(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A period of absence, requested by the employee or entered by the administrator.

    Half days: the first day may start in the afternoon and the last day may end in the
    morning. A single-day absence is a full day, a morning or an afternoon.
    """

    __tablename__ = "absence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["employee_id", "clinic_id"],
            ["employee.id", "employee.clinic_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("end_date >= start_date", name="end_after_start"),
        CheckConstraint("start_half IN ('full', 'afternoon')", name="start_half_values"),
        CheckConstraint("end_half IN ('full', 'morning')", name="end_half_values"),
        # One day cannot both start in the afternoon and end in the morning.
        CheckConstraint(
            "start_date < end_date OR start_half = 'full' OR end_half = 'full'",
            name="single_day_half",
        ),
        CheckConstraint(
            "status <> 'rejected' OR rejection_reason IS NOT NULL",
            name="rejection_has_reason",
        ),
        Index("ix_absence_clinic_id_dates", "clinic_id", "start_date", "end_date"),
        Index("ix_absence_employee_id_dates", "employee_id", "start_date", "end_date"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    kind: Mapped[AbsenceKind] = mapped_column(str_enum(AbsenceKind), nullable=False)
    status: Mapped[AbsenceStatus] = mapped_column(str_enum(AbsenceStatus), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_half: Mapped[HalfDay] = mapped_column(
        str_enum(HalfDay, create_constraint=False),
        nullable=False,
        default=HalfDay.FULL,
        server_default="full",
    )
    end_half: Mapped[HalfDay] = mapped_column(
        str_enum(HalfDay, create_constraint=False),
        nullable=False,
        default=HalfDay.FULL,
        server_default="full",
    )
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Who entered it (the employee, or the administrator directly). No FK: the history must
    # survive the replacement of an administrator.
    created_by_id: Mapped[uuid.UUID | None] = mapped_column()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column()
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    # The administrator explicitly accepted a negative balance for this vacation.
    negative_balance_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    # Cancellation of an approved vacation requested by the employee, awaiting the admin.
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
