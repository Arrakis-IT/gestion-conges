# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Email outbox (retries, delivery state visible to the administrator) and markers that
make the daily job idempotent."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.engine.enums import EmailStatus
from app.models.base import Base, ClinicScoped, UUIDPrimaryKeyMixin, str_enum


class EmailOutbox(ClinicScoped, UUIDPrimaryKeyMixin, Base):
    """A queued email. Written in the same transaction as the operation that triggers it,
    so a delivery failure never undoes the operation; sent and retried by a worker."""

    __tablename__ = "email_outbox"
    __table_args__ = (Index("ix_email_outbox_status_next_attempt_at", "status", "next_attempt_at"),)

    clinic_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), index=True
    )
    # Recipient account (to delete its emails with the account).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    to_address: Mapped[str] = mapped_column(Text, nullable=False)
    # Template name (e.g. "request_decided"), shown to the administrator on failures.
    template: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    body_html: Mapped[str | None] = mapped_column(Text)
    status: Mapped[EmailStatus] = mapped_column(
        str_enum(EmailStatus), nullable=False, default=EmailStatus.PENDING, server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Exception type only (never the SMTP message, which may echo the address).
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobMarker(Base):
    """Idempotency key of something the daily job already did (e.g.
    "expiry-30:<employee>:<date>"). Running the job twice never repeats it."""

    __tablename__ = "job_marker"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
