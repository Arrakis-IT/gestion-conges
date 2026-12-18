# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Start date in the application: required for an employee hired before being added
(proposed 1 January of the current year), the hire date otherwise; data migration of the
employees created without one."""

import asyncio
from datetime import date, timedelta
from decimal import Decimal

import pytest
from alembic.config import Config
from sqlalchemy import select, text

from alembic import command
from app.engine.enums import BucketKind, Role
from app.models import BalanceBucket, Clinic, Employee, Position, User
from app.timeutils import today_local
from tests.conftest import post_form
from tests.factories import make_clinic, make_employee, make_user, sign_in
from tests.integration.test_staff import WEEK_40

pytestmark = pytest.mark.usefixtures("db")


@pytest.fixture
async def admin(client, db):
    clinic = await make_clinic(db)
    position = Position(clinic_id=clinic.id, name="Accueil")
    db.add(position)
    user = await make_user(db, role=Role.ADMIN, clinic=clinic)
    await sign_in(client, db, user)
    return position


def _form(position, **overrides):
    return {
        "full_name": "Employée Fictive",
        "email": "employee@example.test",
        "position_id": str(position.id),
        **WEEK_40,
        **overrides,
    }


async def _created(db):
    return await db.scalar(
        select(Employee)
        .join(User, User.id == Employee.user_id)
        .where(User.email == "employee@example.test")
        .execution_options(populate_existing=True)
    )


async def test_form_proposes_1_january(client, admin):
    page = await client.get("/employes/nouveau")
    assert f'name="start_date" value="{today_local().year}-01-01"' in page.text


@pytest.mark.parametrize(
    ("start", "message"),
    [("", "obligatoire"), ("2019-12-31", "ne peut pas précéder")],
)
async def test_past_hire_requires_a_valid_start(client, db, admin, start, message):
    response = await post_form(
        client, "/employes", _form(admin, hire_date="2020-01-01", start_date=start)
    )
    assert response.status_code == 400
    assert message in response.text
    assert await _created(db) is None


async def test_past_hire_keeps_the_chosen_start(client, db, admin):
    response = await post_form(
        client, "/employes", _form(admin, hire_date="2020-01-01", start_date="2024-09-01")
    )
    assert response.status_code == 303
    employee = await _created(db)
    assert employee.start_date == date(2024, 9, 1) and not employee.start_date_to_review


@pytest.mark.parametrize("days", [0, 30])
async def test_hire_today_or_later_starts_at_hire(client, db, admin, days):
    hire = today_local() + timedelta(days=days)
    for start in ("", "2020-01-01"):  # not asked: ignored whatever its value
        response = await post_form(
            client,
            "/employes",
            _form(admin, hire_date=hire.isoformat(), start_date=start, email=f"e{start}@x.test"),
        )
        assert response.status_code == 303
    rows = (await db.scalars(select(Employee))).all()
    assert len(rows) == 2 and all(e.start_date == hire for e in rows)


async def test_update_applies_the_rule_from_the_day_added(client, db, admin):
    hire = today_local()
    assert (
        await post_form(client, "/employes", _form(admin, hire_date=hire.isoformat()))
    ).status_code == 303
    employee = await _created(db)
    url = f"/employes/{employee.id}"
    # Hire date moved before the day the record was added: a start date is needed.
    past = {
        "full_name": "Employée Fictive",
        "email": "employee@example.test",
        "position_id": str(admin.id),
        "hire_date": "2024-05-01",
        "annual_days": "",
        "start_date": "",
    }
    response = await post_form(client, url, past)
    assert response.status_code == 400 and "obligatoire" in response.text
    response = await post_form(client, url, past | {"start_date": "2025-01-01"})
    assert response.status_code == 303
    assert (await _created(db)).start_date == date(2025, 1, 1)
    # Back to a hire on the day added: the start follows the hire date.
    response = await post_form(client, url, past | {"hire_date": hire.isoformat()})
    assert response.status_code == 303
    assert (await _created(db)).start_date == hire


async def test_review_warning_until_the_record_is_saved(client, db, admin):
    employee = await make_employee(
        db,
        await db.get(Clinic, admin.clinic_id),
        hire_date=date(2020, 1, 1),
        start_date=date(2026, 1, 1),
    )
    employee.start_date_to_review = True
    user = await db.get(User, employee.user_id)
    await db.commit()
    url = f"/employes/{employee.id}"
    page = await client.get(url)
    assert "a été fixée automatiquement" in page.text
    form = {
        "full_name": user.full_name,
        "email": user.email,
        "position_id": str(employee.position_id),
        "hire_date": "2020-01-01",
        "annual_days": "",
        "start_date": "2026-01-01",
    }
    assert (await post_form(client, url, form)).status_code == 303
    await db.refresh(employee)
    assert not employee.start_date_to_review
    assert "a été fixée automatiquement" not in (await client.get(url)).text


# --- Data migration -----------------------------------------------------------------------


def _alembic(action: str, revision: str) -> None:
    getattr(command, action)(Config("alembic.ini"), revision)


async def test_migration_sets_missing_start_dates(db):
    today = today_local()
    clinic = await make_clinic(db)
    long_ago = await make_employee(db, clinic, hire_date=date(2020, 1, 1))
    this_year = await make_employee(db, clinic, hire_date=date(today.year, 1, 2))
    with_balances = await make_employee(db, clinic, hire_date=date(2021, 3, 1))
    hired_when_added = await make_employee(db, clinic, hire_date=today)
    chosen = await make_employee(
        db, clinic, hire_date=date(2020, 1, 1), start_date=date(2025, 1, 1)
    )
    db.add(
        BalanceBucket(
            clinic_id=clinic.id,
            employee_id=with_balances.id,
            kind=BucketKind.CARRYOVER,
            year=2020,
            hours=Decimal(8),
            valid_from=date(2021, 3, 1),
            expires_on=date(2021, 6, 30),
        )
    )
    await db.commit()
    unset = [long_ago.id, this_year.id, with_balances.id, hired_when_added.id]
    await asyncio.to_thread(_alembic, "downgrade", "0002")
    try:
        await db.execute(
            text("UPDATE employee SET start_date = NULL WHERE id = ANY(:ids)"), {"ids": unset}
        )
        await db.commit()
    finally:
        await asyncio.to_thread(_alembic, "upgrade", "head")
    rows = {
        e.id: (e.start_date, e.start_date_to_review)
        for e in await db.scalars(select(Employee).execution_options(populate_existing=True))
    }
    assert rows[long_ago.id] == (date(today.year, 1, 1), True)
    assert rows[this_year.id] == (date(today.year, 1, 2), True)  # not before the hire date
    assert rows[with_balances.id] == (date(2021, 3, 1), True)  # consistent with its balances
    assert rows[hired_when_added.id] == (today, False)
    assert rows[chosen.id] == (date(2025, 1, 1), False)
