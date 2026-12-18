# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic (the tenant) and its positions."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.engine.enums import HolidayMethod, PeerVisibility
from app.models.base import DAYS, Base, ClinicScoped, TimestampMixin, UUIDPrimaryKeyMixin, str_enum


class Clinic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A medical practice. Every clinic-scoped row references it."""

    __tablename__ = "clinic"
    __table_args__ = (
        CheckConstraint("default_annual_days >= 0", name="default_annual_days_positive"),
        CheckConstraint("retention_years BETWEEN 1 AND 30", name="retention_years_range"),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Suspended clinics cannot log in (set and cleared by the superadmin).
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    default_annual_days: Mapped[Decimal] = mapped_column(
        DAYS, nullable=False, server_default=text("26")
    )
    holiday_method: Mapped[HolidayMethod] = mapped_column(
        str_enum(HolidayMethod),
        nullable=False,
        default=HolidayMethod.CAPPED,
        server_default=HolidayMethod.CAPPED.value,
    )
    peer_visibility: Mapped[PeerVisibility] = mapped_column(
        str_enum(PeerVisibility),
        nullable=False,
        default=PeerVisibility.ANONYMOUS,
        server_default=PeerVisibility.ANONYMOUS.value,
    )
    # Archived employee records are deleted this many years after the end of contract.
    retention_years: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")

    @property
    def is_active(self) -> bool:
        """Not suspended."""
        return self.suspended_at is None


class Position(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A job position of a clinic (e.g. secretary), with an optional minimum staffing."""

    __tablename__ = "position"
    __table_args__ = (
        UniqueConstraint("clinic_id", "name"),
        # Target of composite foreign keys: a row can only reference a position of its clinic.
        UniqueConstraint("id", "clinic_id"),
        CheckConstraint("min_present IS NULL OR min_present >= 0", name="min_present_positive"),
    )

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    min_present: Mapped[int | None] = mapped_column(Integer)
