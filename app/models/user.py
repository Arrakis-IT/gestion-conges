# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Accounts and authentication: users, sessions, single-use links, TOTP recovery codes."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import CITEXT, INET
from sqlalchemy.orm import Mapped, mapped_column

from app.engine.enums import Role, TokenPurpose
from app.models.base import Base, ClinicScoped, TimestampMixin, UUIDPrimaryKeyMixin, str_enum


class User(ClinicScoped, UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An account. One email = one account on the whole platform."""

    __tablename__ = "user"
    __table_args__ = (
        CheckConstraint(
            "(role = 'superadmin' AND clinic_id IS NULL) "
            "OR (role <> 'superadmin' AND clinic_id IS NOT NULL)",
            name="superadmin_has_no_clinic",
        ),
        # Exactly one active administrator per clinic (replacing one deactivates the other).
        Index(
            "uq_user_one_active_admin",
            "clinic_id",
            unique=True,
            postgresql_where="role = 'admin' AND active",
        ),
        UniqueConstraint("id", "clinic_id"),
    )

    email: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    # NULL until the user chooses a password through the invitation link.
    password_hash: Mapped[str | None] = mapped_column(Text)
    full_name: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[Role] = mapped_column(str_enum(Role), nullable=False)
    clinic_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("clinic.id", ondelete="CASCADE"), index=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # UI / email language; NULL = DEFAULT_LOCALE.
    locale: Mapped[str | None] = mapped_column(Text)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Terms of use: version accepted and when (asked again when TERMS_VERSION changes).
    accepted_terms_version: Mapped[str | None] = mapped_column(Text)
    accepted_terms_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # TOTP (mandatory for superadmins): secret encrypted with a key derived from
    # APP_SECRET_KEY; last accepted time step, to refuse a replayed code.
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)

    @property
    def is_superadmin(self) -> bool:
        """Platform operator (Arrakis)."""
        return self.role == Role.SUPERADMIN

    @property
    def is_admin(self) -> bool:
        """Administrator of a clinic."""
        return self.role == Role.ADMIN


class UserSession(UUIDPrimaryKeyMixin, Base):
    """A login session. Only the SHA-256 hash of the session token is stored."""

    __tablename__ = "session"

    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ip_address: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)


class AuthToken(UUIDPrimaryKeyMixin, Base):
    """Single-use emailed link (invitation or password reset). Only its hash is stored;
    it is consumed by the POST of the form, never by opening the link."""

    __tablename__ = "auth_token"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purpose: Mapped[TokenPurpose] = mapped_column(str_enum(TokenPurpose), nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecoveryCode(UUIDPrimaryKeyMixin, Base):
    """One-time TOTP recovery code (hash only)."""

    __tablename__ = "recovery_code"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
