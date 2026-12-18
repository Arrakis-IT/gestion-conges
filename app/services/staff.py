# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic administration: settings, positions, employees and their start balances.

Every function runs in a request bound to the administrator's clinic
(app/repositories/scope.py): rows of other clinics are invisible to it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from fastapi import Request
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.engine.enums import BucketKind, HolidayMethod, PeerVisibility, Role
from app.i18n import gettext as _
from app.models import (
    Absence,
    BalanceBucket,
    CarryoverRequest,
    Clinic,
    Employee,
    Position,
    User,
)
from app.services import audit, schedules
from app.services.auth import invalidate_tokens, send_invitation
from app.services.forms import FormError
from app.services.mail import MailSender
from app.timeutils import CLINIC_TZ, today_local

# --- Email uniqueness (platform-wide) ---------------------------------------------------


async def email_in_use(
    db: AsyncSession, email: str, *, except_user: uuid.UUID | None = None
) -> bool:
    """True if any account of the platform uses this email (one email = one account).

    Deliberately reads the `user` table at Core level: the clinic filter applies to ORM
    entities only, and the check must see every clinic. It returns a yes/no answer only."""
    table = User.__table__
    stmt = select(table.c.id).where(table.c.email == email.strip())
    if except_user is not None:
        stmt = stmt.where(table.c.id != except_user)
    return (await db.execute(stmt)).first() is not None


# --- Clinic settings --------------------------------------------------------------------


@dataclass(frozen=True)
class ClinicSettingsInput:
    """Settings an administrator can change (spec 5)."""

    name: str
    default_annual_days: Decimal
    holiday_method: HolidayMethod
    peer_visibility: PeerVisibility
    retention_years: int


def update_clinic(
    db: AsyncSession, clinic: Clinic, data: ClinicSettingsInput, *, actor: User, request: Request
) -> None:
    """Apply the settings and audit the changed fields. Caller commits."""
    changes = {}
    for field in (
        "name",
        "default_annual_days",
        "holiday_method",
        "peer_visibility",
        "retention_years",
    ):
        old, new = getattr(clinic, field), getattr(data, field)
        if old != new:
            changes[field] = {"from": str(old), "to": str(new)}
            setattr(clinic, field, new)
    if changes:
        audit.record(
            db,
            "clinic_settings_changed",
            actor=actor,
            target_type="clinic",
            target_id=clinic.id,
            meta=changes,
            request=request,
        )


# --- Positions --------------------------------------------------------------------------


async def positions_with_counts(db: AsyncSession) -> list[tuple[Position, int]]:
    """Positions of the clinic with their number of non-archived employees."""
    count = (
        select(func.count(Employee.id))
        .where(Employee.position_id == Position.id, Employee.archived_at.is_(None))
        .correlate(Position)
        .scalar_subquery()
    )
    rows = (await db.execute(select(Position, count).order_by(Position.name))).all()
    return [(row[0], int(row[1] or 0)) for row in rows]


async def _position_name_taken(
    db: AsyncSession, name: str, except_id: uuid.UUID | None = None
) -> bool:
    stmt = select(Position.id).where(func.lower(Position.name) == name.lower())
    if except_id is not None:
        stmt = stmt.where(Position.id != except_id)
    return (await db.scalar(stmt)) is not None


async def save_position(
    db: AsyncSession,
    clinic_id: uuid.UUID,
    position: Position | None,
    name: str,
    min_present: int | None,
    *,
    actor: User,
    request: Request,
) -> Position:
    """Create (position=None) or update a position. Caller commits."""
    if await _position_name_taken(db, name, position.id if position else None):
        raise FormError(_("A position with this name already exists."))
    if position is None:
        position = Position(clinic_id=clinic_id, name=name, min_present=min_present)
        db.add(position)
        await db.flush()
        action = "position_created"
    else:
        position.name, position.min_present = name, min_present
        action = "position_updated"
    audit.record(
        db,
        action,
        actor=actor,
        target_type="position",
        target_id=position.id,
        meta={"min_present": min_present},
        request=request,
    )
    return position


async def delete_position(
    db: AsyncSession, position: Position, *, actor: User, request: Request
) -> None:
    """Delete a position nobody holds (archived employees included). Caller commits."""
    used = await db.scalar(
        select(func.count(Employee.id)).where(Employee.position_id == position.id)
    )
    if used:
        raise FormError(_("This position is held by employees: move them first."))
    await db.delete(position)
    audit.record(
        db,
        "position_deleted",
        actor=actor,
        target_type="position",
        target_id=position.id,
        request=request,
    )


# --- Employees --------------------------------------------------------------------------


@dataclass(frozen=True)
class EmployeeInput:
    """Employee fields entered by the administrator."""

    full_name: str
    email: str
    position_id: uuid.UUID
    hire_date: date
    annual_days: Decimal | None  # None: the clinic's default
    start_date: date | None  # as entered; see resolve_start_date


async def list_employees(db: AsyncSession) -> list[tuple[Employee, User, Position]]:
    """Non-archived employees of the clinic with their account and position, by name."""
    rows = (
        await db.execute(
            select(Employee, User, Position)
            .join(User, User.id == Employee.user_id)
            .join(Position, Position.id == Employee.position_id)
            .where(Employee.archived_at.is_(None))
            .order_by(User.full_name)
        )
    ).all()
    return [(row[0], row[1], row[2]) for row in rows]


def default_start_date(today: date) -> date:
    """Start date proposed for an employee hired before being added: 1 January of the
    current year."""
    return date(today.year, 1, 1)


def added_on(employee: Employee) -> date:
    """Day the record was created in the app (Luxembourg date)."""
    return employee.created_at.astimezone(CLINIC_TZ).date()


def resolve_start_date(data: EmployeeInput, added: date) -> date:
    """The app never computes years it did not follow. Hired on or after the day the
    record is created (`added`): the app follows the employee from the hire date and the
    entered start date is ignored. Hired before: the start date is required and cannot be
    before the hire date."""
    if data.hire_date >= added:
        return data.hire_date
    if data.start_date is None:
        raise FormError(
            _("Start date in the application: required when the hire date is in the past.")
        )
    if data.start_date < data.hire_date:
        raise FormError(_("The start date cannot be before the hire date."))
    return data.start_date


async def _check(db: AsyncSession, data: EmployeeInput, user_id: uuid.UUID | None) -> None:
    if await email_in_use(db, data.email, except_user=user_id):
        raise FormError(_("This email address is already used by an account."))
    if await db.get(Position, data.position_id) is None:
        raise FormError(_("Choose a position."))


async def create_employee(
    db: AsyncSession,
    clinic: Clinic,
    data: EmployeeInput,
    week: Sequence[schedules.DayInput],
    *,
    actor: User,
    settings: Settings,
    request: Request,
    mailer: MailSender,
) -> tuple[Employee, bool]:
    """Create the account, the record and the first schedule (from the hire date), and
    send the invitation. Returns (employee, invitation_sent). Caller commits."""
    await _check(db, data, None)
    start_date = resolve_start_date(data, today_local())
    user = User(
        email=data.email,
        full_name=data.full_name,
        role=Role.EMPLOYEE,
        clinic_id=clinic.id,
        locale=settings.default_locale,
    )
    db.add(user)
    await db.flush()
    employee = Employee(
        clinic_id=clinic.id,
        user_id=user.id,
        position_id=data.position_id,
        hire_date=data.hire_date,
        annual_days=data.annual_days,
        start_date=start_date,
    )
    employee.schedules = [schedules.new_version(employee, data.hire_date, week)]
    db.add(employee)
    await db.flush()
    audit.record(
        db,
        "employee_created",
        actor=actor,
        employee_id=employee.id,
        target_type="employee",
        target_id=employee.id,
        request=request,
    )
    sent = await send_invitation(db, user, settings, request, mailer, actor=actor)
    return employee, sent


async def update_employee(
    db: AsyncSession,
    employee: Employee,
    user: User,
    data: EmployeeInput,
    *,
    actor: User,
    request: Request,
) -> None:
    """Change the record. A new hire date moves the first schedule; it is refused once
    absences or a closed year depend on the schedules. Caller commits."""
    await _check(db, data, user.id)
    start_date = resolve_start_date(data, added_on(employee))
    moved_start = start_date != employee.start_date
    if moved_start and await start_buckets(db, employee):
        raise FormError(
            _("Start balances depend on the start date: delete them before changing it.")
        )
    if data.hire_date != employee.hire_date:
        first = min(employee.schedules, key=lambda s: s.valid_from)
        later = [s.valid_from for s in employee.schedules if s is not first]
        if later and data.hire_date >= min(later):
            raise FormError(_("The hire date must be before every later schedule."))
        if await schedules.is_locked(db, employee, min(data.hire_date, employee.hire_date), None):
            raise FormError(
                _("Absences or a closed year already depend on the hire date: it cannot change.")
            )
        first.valid_from = data.hire_date
    changed = sorted(
        name
        for name, old, new in (
            ("full_name", user.full_name, data.full_name),
            ("email", user.email, data.email),
            ("position", employee.position_id, data.position_id),
            ("hire_date", employee.hire_date, data.hire_date),
            ("annual_days", employee.annual_days, data.annual_days),
            ("start_date", employee.start_date, start_date),
        )
        if old != new
    )
    user.full_name, user.email = data.full_name, data.email
    employee.position_id = data.position_id
    employee.hire_date = data.hire_date
    employee.annual_days = data.annual_days
    employee.start_date = start_date
    employee.start_date_to_review = False  # the administrator saw and saved it
    if changed:
        # Field names only: values may be personal data.
        audit.record(
            db,
            "employee_updated",
            actor=actor,
            employee_id=employee.id,
            target_type="employee",
            target_id=employee.id,
            meta={"fields": changed},
            request=request,
        )


# --- Deletion (an employee created by mistake) ------------------------------------------


async def can_delete_employee(db: AsyncSession, employee: Employee, user: User) -> bool:
    """Only an employee who never activated their account and has no request or absence
    of any status (vacation, sickness, carryover request) can be deleted; any other one
    leaves through the end of contract, which keeps the history."""
    if user.password_hash is not None or user.last_login_at is not None:
        return False
    absence = select(Absence.id).where(Absence.employee_id == employee.id)
    carryover = select(CarryoverRequest.id).where(CarryoverRequest.employee_id == employee.id)
    return not await db.scalar(select(exists(absence) | exists(carryover)))


async def delete_employee(
    db: AsyncSession, employee: Employee, user: User, *, actor: User, request: Request
) -> None:
    """Delete the account and the record: the invitation stops working, schedules and
    start balances go with the record. The history keeps an entry without personal data.
    Caller commits."""
    if not await can_delete_employee(db, employee, user):
        raise FormError(
            _("This employee has activated their account or has absences: use the end of contract.")
        )
    await invalidate_tokens(db, user.id)
    audit.record(
        db,
        "employee_deleted",
        actor=actor,
        target_type="employee",
        target_id=employee.id,
        request=request,
    )
    # Schedules (ORM cascade) and balances, tokens, sessions (database cascades) go too.
    await db.delete(employee)
    await db.flush()
    await db.delete(user)


# --- Start balances (spec 8.1) ------------------------------------------------------------

START_KINDS = (BucketKind.CARRYOVER, BucketKind.COMPENSATORY, BucketKind.TAKEN_BEFORE_START)


async def start_buckets(db: AsyncSession, employee: Employee) -> list[BalanceBucket]:
    """Start balances entered for the employee."""
    return list(
        await db.scalars(
            select(BalanceBucket)
            .where(BalanceBucket.employee_id == employee.id, BalanceBucket.kind.in_(START_KINDS))
            .order_by(BalanceBucket.kind, BalanceBucket.expires_on)
        )
    )


def add_start_bucket(
    db: AsyncSession,
    employee: Employee,
    kind: BucketKind,
    hours: Decimal,
    expires_on: date | None,
    *,
    actor: User,
    request: Request,
) -> BalanceBucket:
    """Record a start balance. Usable from the start date (or hire date):

    * carryover of the year before the start, until `expires_on`;
    * pending compensatory hours, until `expires_on`;
    * vacation hours already taken in the start year (deducted from its entitlement).
    Caller commits."""
    if kind not in START_KINDS:
        raise FormError(_("Choose the kind of balance."))
    if hours <= 0:
        raise FormError(_("Hours: must be more than 0."))
    managed_from = employee.start_date
    if kind == BucketKind.TAKEN_BEFORE_START:
        expires_on = None
        if employee.start_date in (employee.hire_date, date(employee.start_date.year, 1, 1)):
            raise FormError(
                _(
                    "Vacation taken before the start only applies with a start date after"
                    " 1 January and after the hire date."
                )
            )
    elif expires_on is None:
        raise FormError(_("Enter the expiry date."))
    elif expires_on < managed_from:
        raise FormError(_("The expiry date cannot be before the start date."))
    year = managed_from.year - 1 if kind == BucketKind.CARRYOVER else managed_from.year
    bucket = BalanceBucket(
        clinic_id=employee.clinic_id,
        employee_id=employee.id,
        kind=kind,
        year=year,
        hours=hours,
        valid_from=managed_from,
        expires_on=expires_on,
        created_by_id=actor.id,
    )
    db.add(bucket)
    audit.record(
        db,
        "start_balance_added",
        actor=actor,
        employee_id=employee.id,
        target_type="balance_bucket",
        meta={"kind": kind.value, "hours": str(hours)},
        request=request,
    )
    return bucket


async def delete_start_bucket(
    db: AsyncSession, employee: Employee, bucket: BalanceBucket, *, actor: User, request: Request
) -> None:
    """Remove a start balance entered by mistake. Caller commits."""
    await db.delete(bucket)
    audit.record(
        db,
        "start_balance_deleted",
        actor=actor,
        employee_id=employee.id,
        target_type="balance_bucket",
        target_id=bucket.id,
        meta={"kind": bucket.kind.value, "hours": str(bucket.hours)},
        request=request,
    )
