# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic lifecycle, operated by the superadmin (Arrakis panel).

The panel only ever reads aggregates of a clinic's staff (number of employees, last
activity): never a name, an email, a balance or an absence of an employee. The clinic
administrator's name and email are shown: the superadmin creates and replaces them.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.engine.enums import Role
from app.models import Clinic, Employee, User
from app.services import audit
from app.services.auth import (
    invalidate_tokens,
    revoke_clinic_sessions,
    revoke_user_sessions,
    send_invitation,
)
from app.services.mail import MailSender
from app.timeutils import now_utc


class EmailTakenError(ValueError):
    """The email already belongs to an account (one email = one account)."""


@dataclass(frozen=True)
class ClinicSummary:
    """One row of the panel: the clinic, its active administrator and two aggregates."""

    clinic: Clinic
    admin: User | None
    employee_count: int
    last_activity: datetime | None


def _employee_count() -> object:
    return (
        select(func.count(Employee.id))
        .where(Employee.clinic_id == Clinic.id, Employee.archived_at.is_(None))
        .correlate(Clinic)
        .scalar_subquery()
    )


def _last_activity() -> object:
    return (
        select(func.max(User.last_seen_at))
        .where(User.clinic_id == Clinic.id)
        .correlate(Clinic)
        .scalar_subquery()
    )


async def list_summaries(
    db: AsyncSession, clinic_id: uuid.UUID | None = None
) -> list[ClinicSummary]:
    """Every clinic (or one) with its active administrator and aggregates only."""
    stmt = (
        select(Clinic, User, _employee_count(), _last_activity())  # type: ignore[call-overload]
        .outerjoin(User, (User.clinic_id == Clinic.id) & (User.role == Role.ADMIN) & User.active)
        .order_by(Clinic.name)
    )
    if clinic_id is not None:
        stmt = stmt.where(Clinic.id == clinic_id)
    rows = (await db.execute(stmt)).all()
    return [ClinicSummary(row[0], row[1], int(row[2] or 0), row[3]) for row in rows]


async def email_taken(db: AsyncSession, email: str) -> bool:
    """True if any account (any clinic, any role, active or not) uses this email."""
    found = await db.scalar(select(User.id).where(User.email == email.strip()))
    return found is not None


async def _new_admin(
    db: AsyncSession, clinic: Clinic, full_name: str, email: str, locale: str | None
) -> User:
    if await email_taken(db, email):
        raise EmailTakenError(email)
    admin = User(
        email=email.strip(),
        full_name=full_name.strip(),
        role=Role.ADMIN,
        clinic_id=clinic.id,
        locale=locale,
    )
    db.add(admin)
    await db.flush()
    return admin


async def create_clinic(
    db: AsyncSession,
    *,
    name: str,
    admin_name: str,
    admin_email: str,
    actor: User,
    settings: Settings,
    request: Request,
    mailer: MailSender,
) -> tuple[Clinic, bool]:
    """Create a clinic and its administrator, and email the invitation.

    Returns (clinic, invitation_sent). Raises EmailTakenError before writing anything."""
    if await email_taken(db, admin_email):
        raise EmailTakenError(admin_email)
    clinic = Clinic(name=name.strip())
    db.add(clinic)
    await db.flush()
    admin = await _new_admin(db, clinic, admin_name, admin_email, settings.default_locale)
    audit.record(
        db,
        "clinic_created",
        actor=actor,
        clinic_id=clinic.id,
        target_type="clinic",
        target_id=clinic.id,
        request=request,
    )
    sent = await send_invitation(db, admin, settings, request, mailer, actor=actor)
    return clinic, sent


async def active_admin(db: AsyncSession, clinic_id: uuid.UUID) -> User | None:
    """The clinic's active administrator."""
    return await db.scalar(
        select(User).where(User.clinic_id == clinic_id, User.role == Role.ADMIN, User.active)
    )


async def suspend(db: AsyncSession, clinic: Clinic, actor: User, request: Request) -> None:
    """Suspend a clinic: nobody of it can log in, open sessions end now."""
    if clinic.suspended_at is not None:
        return
    clinic.suspended_at = now_utc()
    await revoke_clinic_sessions(db, clinic.id)
    audit.record(
        db,
        "clinic_suspended",
        actor=actor,
        clinic_id=clinic.id,
        target_type="clinic",
        target_id=clinic.id,
        request=request,
    )


def reactivate(db: AsyncSession, clinic: Clinic, actor: User, request: Request) -> None:
    """Lift a suspension."""
    if clinic.suspended_at is None:
        return
    clinic.suspended_at = None
    audit.record(
        db,
        "clinic_reactivated",
        actor=actor,
        clinic_id=clinic.id,
        target_type="clinic",
        target_id=clinic.id,
        request=request,
    )


async def replace_admin(
    db: AsyncSession,
    clinic: Clinic,
    *,
    full_name: str,
    email: str,
    actor: User,
    settings: Settings,
    request: Request,
    mailer: MailSender,
) -> tuple[User, bool]:
    """Deactivate the current administrator (sessions and links ended; the account and its
    name stay in the history) and invite the new one. Raises EmailTakenError first."""
    if await email_taken(db, email):
        raise EmailTakenError(email)
    previous = await active_admin(db, clinic.id)
    if previous is not None:
        previous.active = False
        previous.deactivated_at = now_utc()
        await revoke_user_sessions(db, previous.id)
        await invalidate_tokens(db, previous.id)
        # The partial unique index allows one *active* admin: flush the deactivation first.
        await db.flush()
    admin = await _new_admin(db, clinic, full_name, email, settings.default_locale)
    audit.record(
        db,
        "clinic_admin_replaced",
        actor=actor,
        clinic_id=clinic.id,
        target_type="user",
        target_id=admin.id,
        meta={"previous_user_id": str(previous.id) if previous else None},
        request=request,
    )
    sent = await send_invitation(db, admin, settings, request, mailer, actor=actor)
    return admin, sent
