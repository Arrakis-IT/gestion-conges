# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Test data builders (fictitious data only) and login helpers."""

import itertools
import re
from datetime import date
from decimal import Decimal

import pyotp
from httpx import AsyncClient
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.engine.enums import Presence, Role
from app.models import Clinic, Employee, Position, User, WorkSchedule, WorkScheduleDay
from app.services.auth import SESSION_COOKIE_NAME, create_session
from app.services.security import encrypt_secret, hash_password
from app.services.terms import TERMS_VERSION
from app.timeutils import now_utc
from tests.conftest import DEFAULT_PASSWORD

TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
_seq = itertools.count(1)


async def make_clinic(db: AsyncSession, name: str | None = None) -> Clinic:
    clinic = Clinic(name=name or f"Cabinet Test {next(_seq)}")
    db.add(clinic)
    await db.flush()
    return clinic


async def make_user(
    db: AsyncSession,
    *,
    role: Role = Role.EMPLOYEE,
    clinic: Clinic | None = None,
    email: str | None = None,
    full_name: str | None = None,
    password: str | None = DEFAULT_PASSWORD,
    terms: bool = True,
    totp: bool = False,
) -> User:
    n = next(_seq)
    user = User(
        email=email or f"user{n}@example.test",
        full_name=full_name or f"Personne Fictive {n}",
        role=role,
        clinic_id=clinic.id if clinic else None,
        password_hash=hash_password(password) if password else None,
        accepted_terms_version=TERMS_VERSION if terms and role != Role.SUPERADMIN else None,
        accepted_terms_at=now_utc() if terms and role != Role.SUPERADMIN else None,
    )
    if totp:
        key = get_settings().app_secret_key.get_secret_value()
        user.totp_secret_encrypted = encrypt_secret(key, TOTP_SECRET)
        user.totp_enabled_at = now_utc()
    db.add(user)
    await db.flush()
    return user


async def make_employee(
    db: AsyncSession,
    clinic: Clinic,
    *,
    hire_date: date = date(2026, 1, 1),
    start_date: date | None = None,
    schedule: bool = True,
    **user_kwargs: object,
) -> Employee:
    """An employee (account + record + Monday–Friday 8 h schedule) of the clinic, followed
    from `start_date` (default: the hire date)."""
    user = await make_user(db, role=Role.EMPLOYEE, clinic=clinic, **user_kwargs)  # type: ignore[arg-type]
    position = Position(clinic_id=clinic.id, name=f"Poste {next(_seq)}")
    db.add(position)
    await db.flush()
    employee = Employee(
        clinic_id=clinic.id,
        user_id=user.id,
        position_id=position.id,
        hire_date=hire_date,
        start_date=start_date or hire_date,
    )
    db.add(employee)
    await db.flush()
    if schedule:
        await add_schedule(db, employee)
    return employee


async def add_schedule(
    db: AsyncSession,
    employee: Employee,
    valid_from: date | None = None,
    hours: tuple[str, ...] = ("8", "8", "8", "8", "8", "0", "0"),
) -> WorkSchedule:
    """A schedule version (default: Monday–Friday 8 h, from the hire date)."""
    schedule = WorkSchedule(
        clinic_id=employee.clinic_id, valid_from=valid_from or employee.hire_date
    )
    schedule.days = [
        WorkScheduleDay(
            week=0,
            weekday=weekday,
            hours=Decimal(value),
            presence=Presence.FULL if Decimal(value) > 0 else None,
        )
        for weekday, value in enumerate(hours)
    ]
    if "schedules" in inspect(employee).unloaded:
        await db.refresh(employee, ["schedules"])
    employee.schedules.append(schedule)
    await db.flush()
    return schedule


async def sign_in(client: AsyncClient, db: AsyncSession, user: User) -> None:
    """Give the client a valid session of `user` (bypasses the login form)."""
    session = await create_session(db, user, get_settings())
    await db.commit()
    client.cookies.set(SESSION_COOKIE_NAME, session.cookie)


def totp_code(offset_steps: int = 0) -> str:
    """Code of TOTP_SECRET for the current step (+ offset)."""
    totp = pyotp.TOTP(TOTP_SECRET)
    return totp.generate_otp(totp.timecode(now_utc()) + offset_steps)


def link_from_email(text: str) -> str:
    """Path of the single-use link in an email body."""
    match = re.search(r"http://testserver(/(?:invitation|reinitialisation)/[A-Za-z0-9_-]+)", text)
    assert match, "no link in the email"
    return match.group(1)
