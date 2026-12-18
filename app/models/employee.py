# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Employee record and weekly work schedules (versioned by start date)."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    SmallInteger,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.engine.enums import Presence
from app.models.base import (
    DAYS,
    HOURS,
    Base,
    ClinicScoped,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    str_enum,
)


class Employee(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Employment record of a clinic user with the employee role (1:1 with the account).

    Administrators have no employee record: they hold no balance and send no requests.
    """

    __tablename__ = "employee"
    __table_args__ = (
        # Composite keys: the account and the position belong to the employee's clinic.
        ForeignKeyConstraint(
            ["user_id", "clinic_id"], ["user.id", "user.clinic_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["position_id", "clinic_id"], ["position.id", "position.clinic_id"]),
        UniqueConstraint("id", "clinic_id"),
        CheckConstraint("end_date IS NULL OR end_date >= hire_date", name="end_after_hire"),
        CheckConstraint("start_date >= hire_date", name="start_after_hire"),
        CheckConstraint("annual_days IS NULL OR annual_days >= 0", name="annual_days_positive"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False, unique=True)
    position_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    hire_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date)
    # NULL: the clinic's default.
    annual_days: Mapped[Decimal | None] = mapped_column(DAYS)
    # Date the app starts following the employee: the hire date for a hire on or after the
    # day the record is created, otherwise chosen by the administrator (onboarding of an
    # existing employee, spec 8.1). No entitlement or compensatory hours before it.
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Start date set automatically by a data migration: the administrator should check it.
    start_date_to_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    # Set when the contract has ended; the record is deleted after the retention period.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    schedules: Mapped[list["WorkSchedule"]] = relationship(
        back_populates="employee",
        order_by="WorkSchedule.valid_from",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class WorkSchedule(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A weekly schedule in force from `valid_from` until the next one.

    A contract change creates a new schedule; past schedules are never modified.
    """

    __tablename__ = "work_schedule"
    __table_args__ = (
        ForeignKeyConstraint(
            ["employee_id", "clinic_id"],
            ["employee.id", "employee.clinic_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("employee_id", "valid_from"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="schedules")
    days: Mapped[list["WorkScheduleDay"]] = relationship(
        order_by="(WorkScheduleDay.week, WorkScheduleDay.weekday)",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class WorkScheduleDay(Base):
    """Hours of one weekday of a schedule.

    `week` is 0 for "every week". It is reserved for alternating A/B weeks (1 / 2), which
    are out of scope for now.
    """

    __tablename__ = "work_schedule_day"
    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday_range"),
        CheckConstraint("week BETWEEN 0 AND 2", name="week_range"),
        CheckConstraint("hours >= 0 AND hours <= 24", name="hours_range"),
        # A worked day has a presence; a day off has none.
        CheckConstraint(
            "(hours > 0 AND presence IS NOT NULL) OR (hours = 0 AND presence IS NULL)",
            name="presence_when_worked",
        ),
    )

    schedule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("work_schedule.id", ondelete="CASCADE"), primary_key=True
    )
    week: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=0)
    weekday: Mapped[int] = mapped_column(SmallInteger, primary_key=True)  # 0 = Monday
    hours: Mapped[Decimal] = mapped_column(HOURS, nullable=False)
    presence: Mapped[Presence | None] = mapped_column(str_enum(Presence))
