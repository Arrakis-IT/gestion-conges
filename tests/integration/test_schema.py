# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Database-level guarantees of the data model."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay, Presence, Role
from app.models import Absence, Clinic, Employee, Position, User, WorkSchedule, WorkScheduleDay


async def _clinic(db, name: str = "Cabinet Test") -> Clinic:
    clinic = Clinic(name=name)
    db.add(clinic)
    await db.flush()
    return clinic


def _user(clinic: Clinic | None, email: str, role: Role = Role.EMPLOYEE) -> User:
    return User(
        email=email,
        full_name="Utilisatrice Fictive",
        role=role,
        clinic_id=clinic.id if clinic else None,
    )


async def test_clinic_defaults(db):
    clinic = await _clinic(db)
    await db.commit()
    await db.refresh(clinic)
    assert clinic.default_annual_days == Decimal(26)
    assert clinic.holiday_method == "capped"
    assert clinic.peer_visibility == "anonymous"
    assert clinic.retention_years == 3
    assert clinic.is_active


async def test_email_unique_case_insensitive(db):
    clinic = await _clinic(db)
    db.add(_user(clinic, "Anne@example.lu"))
    await db.commit()
    db.add(_user(clinic, "anne@EXAMPLE.lu"))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_superadmin_has_no_clinic(db):
    clinic = await _clinic(db)
    db.add(_user(clinic, "root@example.lu", Role.SUPERADMIN))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_one_active_admin_per_clinic(db):
    clinic = await _clinic(db)
    first = _user(clinic, "admin1@example.lu", Role.ADMIN)
    db.add(first)
    await db.commit()
    first_id, clinic_id = first.id, clinic.id
    db.add(_user(clinic, "admin2@example.lu", Role.ADMIN))
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()
    # Replacing: the previous administrator is deactivated first.
    previous = await db.get(User, first_id)
    previous.active = False
    await db.flush()
    db.add(User(email="admin2@example.lu", full_name="Admin", role=Role.ADMIN, clinic_id=clinic_id))
    await db.commit()


async def test_employee_position_must_belong_to_the_same_clinic(db):
    clinic_a = await _clinic(db, "Cabinet A")
    clinic_b = await _clinic(db, "Cabinet B")
    position_b = Position(clinic_id=clinic_b.id, name="Secrétariat")
    user_a = _user(clinic_a, "employee@example.lu")
    db.add_all([position_b, user_a])
    await db.flush()
    db.add(
        Employee(
            clinic_id=clinic_a.id,
            user_id=user_a.id,
            position_id=position_b.id,
            hire_date=date(2026, 1, 1),
            start_date=date(2026, 1, 1),
        )
    )
    with pytest.raises(IntegrityError):
        await db.commit()


async def _employee(db) -> Employee:
    clinic = await _clinic(db)
    position = Position(clinic_id=clinic.id, name="Secrétariat", min_present=1)
    user = _user(clinic, f"e-{uuid.uuid4().hex[:8]}@example.lu")
    db.add_all([position, user])
    await db.flush()
    employee = Employee(
        clinic_id=clinic.id,
        user_id=user.id,
        position_id=position.id,
        hire_date=date(2026, 1, 1),
        start_date=date(2026, 1, 1),
    )
    db.add(employee)
    await db.flush()
    return employee


async def test_schedule_days_and_presence_rule(db):
    employee = await _employee(db)
    schedule = WorkSchedule(
        clinic_id=employee.clinic_id, employee_id=employee.id, valid_from=date(2026, 1, 1)
    )
    schedule.days = [
        WorkScheduleDay(weekday=0, hours=Decimal("8"), presence=Presence.FULL),
        WorkScheduleDay(weekday=1, hours=Decimal("0"), presence=None),
    ]
    db.add(schedule)
    await db.commit()
    db.add(WorkScheduleDay(schedule_id=schedule.id, weekday=2, hours=Decimal("4"), presence=None))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_absence_single_day_cannot_be_two_halves(db):
    employee = await _employee(db)
    db.add(
        Absence(
            clinic_id=employee.clinic_id,
            employee_id=employee.id,
            kind=AbsenceKind.VACATION,
            status=AbsenceStatus.PENDING,
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 2),
            start_half=HalfDay.AFTERNOON,
            end_half=HalfDay.MORNING,
        )
    )
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_rejection_requires_a_reason(db):
    employee = await _employee(db)
    db.add(
        Absence(
            clinic_id=employee.clinic_id,
            employee_id=employee.id,
            kind=AbsenceKind.VACATION,
            status=AbsenceStatus.REJECTED,
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 6),
        )
    )
    with pytest.raises(IntegrityError):
        await db.commit()
