# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic administration (phase 4): settings, positions, employees, versioned schedules,
start balances and the balance shown to the administrator and the employee."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.engine.enums import (
    AbsenceKind,
    AbsenceStatus,
    BucketKind,
    HolidayMethod,
    PeerVisibility,
    Role,
)
from app.models import (
    Absence,
    AuditLog,
    BalanceBucket,
    Clinic,
    Employee,
    Position,
    User,
    WorkSchedule,
    YearClosure,
)
from app.repositories.scope import bind_clinic
from app.services import balances, staff
from tests.conftest import post_form
from tests.factories import add_schedule, make_clinic, make_employee, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")

WEEK_40 = {f"hours_{d}": "8" for d in range(5)} | {"hours_5": "0", "hours_6": "0"}


@pytest.fixture
async def admin(client, db):
    """Signed-in administrator of a clinic with one position."""
    clinic = await make_clinic(db, "Cabinet Fictif")
    user = await make_user(db, role=Role.ADMIN, clinic=clinic)
    position = Position(clinic_id=clinic.id, name="Secrétariat", min_present=1)
    db.add(position)
    await sign_in(client, db, user)
    return user, clinic, position


async def _employee_by_email(db, email):
    user = await db.scalar(select(User).where(User.email == email))
    assert user is not None
    employee = await db.scalar(select(Employee).where(Employee.user_id == user.id))
    assert employee is not None
    await db.refresh(employee, ["schedules"])
    return user, employee


async def _create(client, position, **overrides):
    data = {
        "full_name": "Employée Fictive",
        "email": "employee@example.test",
        "position_id": str(position.id),
        "hire_date": "2025-01-01",
        "start_date": "2026-01-01",  # hired before being added: required
        **WEEK_40,
        **overrides,
    }
    return await post_form(client, "/employes", data)


# --- Clinic settings --------------------------------------------------------------------


async def test_clinic_settings(client, db, admin):
    _user, clinic, _position = admin
    page = await client.get("/cabinet")
    assert page.status_code == 200
    response = await post_form(
        client,
        "/cabinet",
        {
            "name": "Cabinet Renommé",
            "default_annual_days": "28,5",
            "holiday_method": "uncapped",
            "peer_visibility": "team_calendar",
            "retention_years": "5",
            "confirm": "1",
        },
    )
    assert response.status_code == 303
    await db.refresh(clinic)
    assert clinic.name == "Cabinet Renommé"
    assert clinic.default_annual_days == Decimal("28.5")
    assert clinic.holiday_method == HolidayMethod.UNCAPPED
    assert clinic.peer_visibility == PeerVisibility.TEAM_CALENDAR
    assert clinic.retention_years == 5
    entry = await db.scalar(select(AuditLog).where(AuditLog.action == "clinic_settings_changed"))
    assert entry is not None and "holiday_method" in entry.meta


@pytest.mark.parametrize(
    "bad",
    [
        {"default_annual_days": "abc"},
        {"default_annual_days": "26,555"},
        {"holiday_method": "other"},
        {"retention_years": "0"},
        {"name": "x"},
    ],
)
async def test_clinic_settings_validation(client, db, admin, bad):
    base = {
        "name": "Cabinet",
        "default_annual_days": "26",
        "holiday_method": "capped",
        "peer_visibility": "anonymous",
        "retention_years": "3",
        "confirm": "1",
    }
    response = await post_form(client, "/cabinet", base | bad)
    assert response.status_code == 400


async def test_employee_cannot_reach_admin_pages(client, db):
    clinic = await make_clinic(db)
    employee = await make_employee(db, clinic)
    user = await db.get(User, employee.user_id)
    await sign_in(client, db, user)
    for path in ("/cabinet", "/postes", "/employes", f"/employes/{employee.id}"):
        assert (await client.get(path)).status_code == 404


# --- Positions --------------------------------------------------------------------------


async def test_positions(client, db, admin):
    _user, _clinic, position = admin
    assert (await post_form(client, "/postes", {"name": "Accueil"})).status_code == 303
    duplicate = await post_form(client, "/postes", {"name": "accueil"})
    assert duplicate.status_code == 400
    response = await post_form(
        client, f"/postes/{position.id}", {"name": "Secrétariat médical", "min_present": ""}
    )
    assert response.status_code == 303
    await db.refresh(position)
    assert position.name == "Secrétariat médical" and position.min_present is None
    accueil = await db.scalar(select(Position).where(Position.name == "Accueil"))
    assert (await post_form(client, f"/postes/{accueil.id}/supprimer")).status_code == 303
    assert await db.get(Position, accueil.id, populate_existing=True) is None


async def test_position_held_by_employee_cannot_be_deleted(client, db, admin):
    _user, _clinic, position = admin
    await _create(client, position)
    response = await post_form(client, f"/postes/{position.id}/supprimer")
    assert response.status_code == 400
    assert await db.get(Position, position.id) is not None


# --- Employees --------------------------------------------------------------------------


async def test_create_employee_with_schedule_and_invitation(client, db, admin, mailer):
    _user, clinic, position = admin
    form = await client.get("/employes/nouveau")
    assert form.status_code == 200
    response = await _create(
        client,
        position,
        hours_2="4",
        presence_2="morning",
        hours_5="0",
        presence_5="afternoon",  # ignored: day off
        annual_days="",
    )
    assert response.status_code == 303
    user, employee = await _employee_by_email(db, "employee@example.test")
    assert user.role == Role.EMPLOYEE and user.clinic_id == clinic.id
    assert user.password_hash is None  # the administrator never knows it
    assert employee.annual_days is None  # clinic default
    [schedule] = employee.schedules
    assert schedule.valid_from == date(2025, 1, 1)  # from the hire date
    days = {d.weekday: (d.hours, d.presence) for d in schedule.days}
    assert days[2] == (Decimal(4), "morning")
    assert days[5] == (Decimal(0), None)
    [email] = mailer.sent
    assert email.to == "employee@example.test" and "/invitation/" in email.text
    page = await client.get(response.headers["location"])
    assert page.status_code == 200
    assert "Employée Fictive" in page.text and "36 h" in page.text  # 4 x 8 + 4
    listing = await client.get("/employes")
    assert "Employée Fictive" in listing.text


async def test_email_of_another_clinic_is_refused(client, db, admin):
    """One email = one account on the whole platform, although the request only sees its
    own clinic."""
    _user, _clinic, position = admin
    other = await make_clinic(db)
    await make_user(db, clinic=other, email="taken@example.test")
    await db.commit()
    response = await _create(client, position, email="TAKEN@example.test")
    assert response.status_code == 400
    assert "déjà utilisée" in response.text
    assert await db.scalar(select(func.count(Employee.id))) == 0


async def test_email_in_use_sees_every_clinic(db):
    a = await make_clinic(db)
    b = await make_clinic(db)
    await make_user(db, clinic=b, email="b@example.test")
    await db.commit()
    bind_clinic(db.sync_session, a.id)
    assert await staff.email_in_use(db, "b@example.test")
    assert not await staff.email_in_use(db, "free@example.test")


@pytest.mark.parametrize(
    "bad",
    [
        {f"hours_{d}": "0" for d in range(7)},  # no worked day
        {"hours_0": "25"},
        {"hours_0": "7,555"},
        {"presence_0": "night"},
        {"email": "not-an-email"},
        {"position_id": "nope"},
        {"hire_date": ""},
        {"start_date": "2024-12-31"},  # before the hire date
        {"annual_days": "61"},
    ],
)
async def test_create_employee_validation(client, db, admin, bad):
    _user, _clinic, position = admin
    response = await _create(client, position, **bad)
    assert response.status_code == 400
    assert await db.scalar(select(func.count(Employee.id))) == 0
    assert 'value="Employée Fictive"' in response.text  # the form keeps what was typed


async def test_update_employee_moves_first_schedule_with_hire_date(client, db, admin):
    _user, _clinic, position = admin
    await _create(client, position)
    user, employee = await _employee_by_email(db, "employee@example.test")
    response = await post_form(
        client,
        f"/employes/{employee.id}",
        {
            "full_name": "Nom Corrigé",
            "email": "corrige@example.test",
            "position_id": str(position.id),
            "hire_date": "2025-03-01",
            "annual_days": "30",
            "start_date": "2026-01-01",
        },
    )
    assert response.status_code == 303
    await db.refresh(user)
    await db.refresh(employee, ["schedules", "hire_date", "annual_days"])
    assert user.full_name == "Nom Corrigé" and user.email == "corrige@example.test"
    assert employee.hire_date == date(2025, 3, 1) and employee.annual_days == Decimal(30)
    assert [s.valid_from for s in employee.schedules] == [date(2025, 3, 1)]
    entry = await db.scalar(select(AuditLog).where(AuditLog.action == "employee_updated"))
    assert entry is not None
    assert "Nom Corrigé" not in str(entry.meta)  # field names only


# --- Schedules --------------------------------------------------------------------------


async def _employee(db, clinic):
    employee = await make_employee(db, clinic, hire_date=date(2025, 1, 1))
    await db.commit()
    return employee


async def test_add_correct_and_delete_schedule_versions(client, db, admin):
    _user, clinic, _position = admin
    employee = await _employee(db, clinic)
    url = f"/employes/{employee.id}/horaires"
    half_time = {f"hours_{d}": "4" for d in range(5)} | {"valid_from": "2026-07-01"}
    assert (await post_form(client, url, half_time)).status_code == 303
    for bad in (
        {"valid_from": "2026-07-01"},
        {"valid_from": "2024-12-31"},
        {"valid_from": "2025-01-01"},
    ):
        assert (await post_form(client, url, half_time | bad)).status_code == 400
    await db.refresh(employee, ["schedules"])
    first, second = employee.schedules
    assert second.valid_from == date(2026, 7, 1)
    assert sum(d.hours for d in second.days) == 20
    # The past version is untouched.
    assert sum(d.hours for d in first.days) == 40

    corrected = {f"hours_{d}": "5" for d in range(4)}
    assert (await post_form(client, f"{url}/{second.id}", corrected)).status_code == 303
    await db.refresh(second, ["days"])
    assert sum(d.hours for d in second.days) == 20 and second.days[4].hours == 0

    assert (await post_form(client, f"{url}/{first.id}/supprimer")).status_code == 400
    assert (await post_form(client, f"{url}/{second.id}/supprimer")).status_code == 303
    assert await db.scalar(select(func.count(WorkSchedule.id))) == 1


async def test_schedule_locked_by_absence_or_closed_year(client, db, admin):
    _user, clinic, _position = admin
    employee = await _employee(db, clinic)
    [first] = employee.schedules
    db.add(
        Absence(
            clinic_id=clinic.id,
            employee_id=employee.id,
            kind=AbsenceKind.VACATION,
            status=AbsenceStatus.APPROVED,
            start_date=date(2026, 8, 3),
            end_date=date(2026, 8, 7),
        )
    )
    await db.commit()
    url = f"/employes/{employee.id}/horaires"
    week = {f"hours_{d}": "6" for d in range(5)}
    # The version in force during the absence cannot be corrected…
    response = await post_form(client, f"{url}/{first.id}", week)
    assert response.status_code == 400
    # …nor shortened by a version inserted before the absence…
    assert (await post_form(client, url, week | {"valid_from": "2026-06-01"})).status_code == 400
    # …but a contract change after it is fine.
    assert (await post_form(client, url, week | {"valid_from": "2026-09-01"})).status_code == 303
    # A rejected request does not lock anything.
    absence = await db.scalar(select(Absence))
    absence.status = AbsenceStatus.REJECTED
    absence.rejection_reason = "Service"
    await db.commit()
    assert (await post_form(client, f"{url}/{first.id}", week)).status_code == 303

    db.add(
        YearClosure(
            clinic_id=clinic.id,
            employee_id=employee.id,
            year=2025,
            remaining_hours=Decimal(0),
            carried_hours=Decimal(0),
            reason="none",
            snapshot={},
        )
    )
    await db.commit()
    assert (await post_form(client, f"{url}/{first.id}", week)).status_code == 400
    page = await client.get(f"/employes/{employee.id}")
    assert "ne peut plus être corrigé" in page.text


# --- Start balances and balance ---------------------------------------------------------


async def test_start_balances_and_summary(client, db, admin):
    _user, clinic, _position = admin
    employee = await make_employee(db, clinic, hire_date=date(2020, 1, 1))
    employee.start_date = date(2026, 2, 1)
    await db.commit()
    url = f"/employes/{employee.id}/soldes"
    added = [
        {"kind": "carryover", "hours": "16", "expires_on": "2026-03-31"},
        {"kind": "compensatory", "hours": "4", "expires_on": "2026-04-30"},
        {"kind": "taken_before_start", "hours": "8"},
    ]
    for data in added:
        assert (await post_form(client, url, data)).status_code == 303
    refused = [
        {"kind": "carryover", "hours": "16"},  # no expiry
        {"kind": "carryover", "hours": "16", "expires_on": "2026-01-15"},  # before the start
        {"kind": "compensatory", "hours": "0", "expires_on": "2026-04-30"},
        {"kind": "adjustment", "hours": "5", "expires_on": "2026-04-30"},
    ]
    for data in refused:
        assert (await post_form(client, url, data)).status_code == 400
    rows = (await db.scalars(select(BalanceBucket).order_by(BalanceBucket.kind))).all()
    assert {(b.kind, b.year, b.valid_from) for b in rows} == {
        (BucketKind.CARRYOVER, 2025, date(2026, 2, 1)),
        (BucketKind.COMPENSATORY, 2026, date(2026, 2, 1)),
        (BucketKind.TAKEN_BEFORE_START, 2026, date(2026, 2, 1)),
    }

    # Full time, 26 days: 208 h for 2026, minus 8 h taken before the start. Holidays on a
    # weekend in 2026 (9 May, 15 August, 1 November, 26 December) give 4 x 8 h, still to
    # come on 1 March; 1 November 2025 (a Saturday) expired on 1 February.
    clinic_row = await db.get(Clinic, clinic.id)
    await db.refresh(employee, ["schedules"])
    summary = await balances.summary(db, employee, clinic_row, 2026, date(2026, 3, 1))
    assert summary.entitlement.hours == Decimal(208)
    assert summary.taken_before_start == Decimal(8)
    assert summary.available == Decimal(200 + 16 + 4)
    assert summary.upcoming == Decimal(32)

    # Changing the start date would move the start balances: refused while they exist.
    user = await db.get(User, employee.user_id)
    response = await post_form(
        client,
        f"/employes/{employee.id}",
        {
            "full_name": user.full_name,
            "email": user.email,
            "position_id": str(employee.position_id),
            "hire_date": "2020-01-01",
            "start_date": "2026-03-01",
        },
    )
    assert response.status_code == 400

    bucket = rows[0]
    assert (await post_form(client, f"{url}/{bucket.id}/supprimer")).status_code == 303
    assert await db.scalar(select(func.count(BalanceBucket.id))) == 2


async def test_taken_before_start_needs_a_start_after_new_year(client, db, admin):
    _user, clinic, _position = admin
    employee = await _employee(db, clinic)
    data = {"kind": "taken_before_start", "hours": "8"}
    response = await post_form(client, f"/employes/{employee.id}/soldes", data)
    assert response.status_code == 400


async def test_part_time_capped_balance(db):
    """20 h a week (Monday–Friday 4 h): every 2026 holiday on a weekday is worked for 4 h
    or less, so compensatory hours are capped by the ITM quota (spec 6.3)."""
    clinic = await make_clinic(db)
    employee = await make_employee(db, clinic, hire_date=date(2026, 1, 1), schedule=False)
    await add_schedule(db, employee, hours=("4", "4", "4", "4", "4", "0", "0"))
    await db.commit()
    capped = await balances.summary(db, employee, clinic, 2026, date(2026, 1, 2))
    assert capped.entitlement.hours == Decimal(104)
    clinic.holiday_method = HolidayMethod.UNCAPPED
    uncapped = await balances.summary(db, employee, clinic, 2026, date(2026, 1, 2))
    assert uncapped.upcoming > capped.upcoming


async def test_employee_sees_own_balance_only(client, db):
    clinic = await make_clinic(db)
    mine = await make_employee(db, clinic, full_name="Moi Fictif")
    await make_employee(db, clinic, full_name="Collègue Fictive")
    user = await db.get(User, mine.user_id)
    await sign_in(client, db, user)
    page = await client.get("/")
    assert page.status_code == 200
    assert "Disponible aujourd&#39;hui" in page.text or "Disponible aujourd'hui" in page.text
    assert "Collègue Fictive" not in page.text
