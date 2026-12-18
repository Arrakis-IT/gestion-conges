# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Phase 4 review: no entitlement before the start year, year selector, deletion of an
employee created by mistake, confirmation of settings that recalculate balances."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.engine.enums import (
    AbsenceKind,
    AbsenceStatus,
    BucketKind,
    HolidayMethod,
    Role,
    TokenPurpose,
)
from app.models import (
    Absence,
    AuditLog,
    AuthToken,
    BalanceBucket,
    CarryoverRequest,
    Clinic,
    Employee,
    Position,
    User,
    WorkSchedule,
)
from app.services import balances
from app.services.auth import issue_token
from app.timeutils import today_local
from tests.conftest import post_form
from tests.factories import add_schedule, make_clinic, make_employee, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")

TODAY = date(2026, 12, 18)
PART_TIME = ("4", "4", "4", "4", "4", "0", "0")


async def _onboarded(db, start, *, hours=None, method=HolidayMethod.CAPPED, taken=None):
    """Employee hired on 1 January 2020, followed by the app from `start`."""
    clinic = await make_clinic(db)
    clinic.holiday_method = method
    employee = await make_employee(db, clinic, hire_date=date(2020, 1, 1), schedule=False)
    await add_schedule(db, employee, hours=hours or ("8", "8", "8", "8", "8", "0", "0"))
    employee.start_date = start
    if taken:
        db.add(
            BalanceBucket(
                clinic_id=clinic.id,
                employee_id=employee.id,
                kind=BucketKind.TAKEN_BEFORE_START,
                year=start.year,
                hours=Decimal(taken),
                valid_from=start,
            )
        )
    await db.commit()
    return clinic, employee


def _holiday_lines(summary):
    return {line.valid_from: line.hours for line in summary.lines if line.holiday}


# --- 1. Nothing before the start year -----------------------------------------------------


async def test_future_start_gives_nothing_before_it(db):
    clinic, employee = await _onboarded(db, date(2027, 1, 1))
    db.add(
        BalanceBucket(
            clinic_id=clinic.id,
            employee_id=employee.id,
            kind=BucketKind.CARRYOVER,
            year=2026,
            hours=Decimal(16),
            valid_from=date(2027, 1, 1),
            expires_on=date(2027, 3, 31),
        )
    )
    await db.commit()
    now = await balances.summary(db, employee, clinic, 2026, TODAY)
    assert now.entitlement is None
    assert now.available == 0 and now.upcoming == 0
    assert now.not_followed_yet and now.managed_from == date(2027, 1, 1)
    assert not now.lines

    following = await balances.summary(db, employee, clinic, 2027, TODAY)
    assert following.entitlement is not None and following.entitlement.hours == Decimal(208)
    assert _holiday_lines(following) == {
        date(2027, 5, 1): Decimal(8),
        date(2027, 5, 9): Decimal(8),
        date(2027, 8, 15): Decimal(8),
        date(2027, 12, 25): Decimal(8),
        date(2027, 12, 26): Decimal(8),
    }
    assert following.compensatory_hours == Decimal(40)
    # Usable on 1 January 2027: the entitlement and the carryover entered at the start.
    assert following.available == Decimal(208 + 16)


async def test_mid_year_start(db):
    clinic, employee = await _onboarded(db, date(2027, 7, 1), taken="40")
    summary = await balances.summary(db, employee, clinic, 2027, TODAY)
    assert summary.on == date(2027, 7, 1)
    assert summary.entitlement is not None and summary.entitlement.hours == Decimal(208)
    annual = next(line for line in summary.lines if line.category == "annual")
    assert annual.hours == Decimal(208 - 40)
    # Only holidays from the start date: 15 August, 25 and 26 December 2027.
    assert _holiday_lines(summary) == {
        date(2027, 8, 15): Decimal(8),
        date(2027, 12, 25): Decimal(8),
        date(2027, 12, 26): Decimal(8),
    }


async def test_mid_year_start_part_time_cap_uses_the_whole_year(db):
    """20 h a week, ITM cap. Whole year 2027: quota 11 x 4 h - 6 worked holidays x 4 h =
    20 h, allocated chronologically from 1 January; it runs out on 15 August (2 h left).
    Only holidays from 1 July are credited: 15 August (2 h) and nothing after."""
    clinic, employee = await _onboarded(db, date(2027, 7, 1), hours=PART_TIME)
    capped = await balances.summary(db, employee, clinic, 2027, TODAY)
    assert _holiday_lines(capped) == {date(2027, 8, 15): Decimal(2)}
    clinic.holiday_method = HolidayMethod.UNCAPPED
    uncapped = await balances.summary(db, employee, clinic, 2027, TODAY)
    assert _holiday_lines(uncapped) == {
        date(2027, 8, 15): Decimal(4),
        date(2027, 11, 1): Decimal(2),
        date(2027, 12, 25): Decimal(4),
        date(2027, 12, 26): Decimal(4),
    }


async def test_page_says_when_following_starts(client, db):
    start = today_local() + timedelta(days=40)
    clinic, employee = await _onboarded(db, start)
    admin = await make_user(db, role=Role.ADMIN, clinic=await db.get(Clinic, clinic.id))
    await sign_in(client, db, admin)
    page = await client.get(f"/employes/{employee.id}")
    assert page.status_code == 200
    assert "Suivi à partir du" in page.text


# --- 2. Year selector --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hire", "start", "expected", "default"),
    [
        # Future start: only the start year, shown by default and for any other year.
        (date(2020, 1, 1), date(2027, 1, 1), [2027], 2027),
        # Past start: from the start year, not the hire year.
        (date(2020, 1, 1), date(2025, 3, 1), [2025, 2026, 2027], 2026),
        # Start date long ago: no lower limit.
        (date(2020, 1, 1), date(2020, 1, 1), list(range(2020, 2028)), 2026),
        # Hired today (no start date asked): the start is the hire date.
        (TODAY, None, [2026, 2027], 2026),
    ],
)
def test_year_range(hire, start, expected, default):
    employee = Employee(hire_date=hire, start_date=start or hire)
    years = balances.selectable_years(employee, TODAY)
    assert years == expected
    assert balances.pick_year(None, years, TODAY) == default
    assert balances.pick_year(2019, years, TODAY) == default
    assert balances.pick_year(2030, years, TODAY) == default
    assert balances.pick_year(years[0], years, TODAY) == years[0]


def _selector(text):
    return 'class="year-selector"' in text, '<select id="annee"' in text


async def _signed_in_employee(client, db, hire, start=None):
    clinic = await make_clinic(db)
    employee = await make_employee(db, clinic, hire_date=hire, start_date=start)
    await db.commit()
    admin = await make_user(db, role=Role.ADMIN, clinic=clinic)
    await sign_in(client, db, admin)
    return employee


async def test_year_buttons_up_to_four_years(client, db):
    this_year = today_local().year
    employee = await _signed_in_employee(client, db, date(this_year - 2, 3, 1))
    page = await client.get(f"/employes/{employee.id}")
    assert _selector(page.text) == (True, False)
    for y in range(this_year - 2, this_year + 2):
        assert f'href="/employes/{employee.id}?annee={y}"' in page.text
    assert f"?annee={this_year - 3}" not in page.text
    assert f"Droit annuel {this_year}" in page.text
    following = await client.get(f"/employes/{employee.id}?annee={this_year + 1}")
    assert f"Droit annuel {this_year + 1}" in following.text
    outside = await client.get(f"/employes/{employee.id}?annee={this_year - 3}")
    assert f"Droit annuel {this_year}" in outside.text


async def test_past_year_is_view_only(client, db):
    this_year = today_local().year
    employee = await _signed_in_employee(client, db, date(this_year - 1, 1, 1))
    page = await client.get(f"/employes/{employee.id}?annee={this_year - 1}")
    assert "Année passée : consultation uniquement." in page.text
    assert f"Disponible le 31 déc. {this_year - 1}" in page.text
    current = await client.get(f"/employes/{employee.id}")
    assert "consultation uniquement" not in current.text


async def test_year_drop_down_beyond_four_years(client, db):
    this_year = today_local().year
    employee = await _signed_in_employee(client, db, date(this_year - 4, 1, 1))
    page = await client.get(f"/employes/{employee.id}")
    assert _selector(page.text) == (True, True)
    assert f'<option value="{this_year}" selected>' in page.text
    assert f'<option value="{this_year - 4}" >' in page.text
    assert f"?annee={this_year}" not in page.text  # no buttons
    chosen = await client.get(f"/employes/{employee.id}?annee={this_year - 4}")
    assert f'<option value="{this_year - 4}" selected>' in chosen.text


async def test_no_selector_for_a_single_year(client, db):
    start = date(today_local().year + 1, 1, 1)
    employee = await _signed_in_employee(client, db, date(2020, 1, 1), start)
    page = await client.get(f"/employes/{employee.id}")
    assert _selector(page.text) == (False, False)
    assert f"Droit annuel {start.year}" in page.text
    assert "Suivi à partir du" in page.text


async def test_year_selector_on_home_page(client, db):
    this_year = today_local().year
    clinic = await make_clinic(db)
    employee = await make_employee(db, clinic, hire_date=date(this_year, 1, 1))
    await sign_in(client, db, await db.get(User, employee.user_id))
    home = await client.get(f"/?annee={this_year + 1}")
    assert f"Droit annuel {this_year + 1}" in home.text
    assert f'href="/?annee={this_year}"' in home.text
    outside = await client.get(f"/?annee={this_year - 1}")
    assert f"Droit annuel {this_year}" in outside.text


# --- 3. Deleting an employee created by mistake ------------------------------------------


@pytest.fixture
async def admin_client(client, db):
    clinic = await make_clinic(db)
    admin = await make_user(db, role=Role.ADMIN, clinic=clinic)
    await sign_in(client, db, admin)
    return clinic


async def test_delete_never_activated_employee(client, db, admin_client):
    clinic = admin_client
    employee = await make_employee(db, clinic, password=None, full_name="Erreur De Saisie")
    user = await db.get(User, employee.user_id)
    token = await issue_token(db, user, TokenPurpose.INVITATION, get_settings())
    db.add(
        BalanceBucket(
            clinic_id=clinic.id,
            employee_id=employee.id,
            kind=BucketKind.CARRYOVER,
            year=2025,
            hours=Decimal(8),
            valid_from=date(2026, 1, 1),
            expires_on=date(2026, 3, 31),
        )
    )
    await db.commit()
    page = await client.get(f"/employes/{employee.id}")
    assert f'action="/employes/{employee.id}/supprimer"' in page.text

    response = await post_form(client, f"/employes/{employee.id}/supprimer")
    assert response.status_code == 303 and response.headers["location"] == "/employes"
    for model in (Employee, User, WorkSchedule, BalanceBucket, AuthToken):
        assert await db.scalar(select(func.count()).select_from(model)) == (
            1 if model is User else 0  # the administrator stays
        )
    # The invitation link no longer works.
    assert (await client.get(f"/invitation/{token}")).status_code == 400
    # The history keeps the deletion, without personal data.
    entry = await db.scalar(select(AuditLog).where(AuditLog.action == "employee_deleted"))
    assert entry is not None and entry.target_id == str(employee.id)
    assert "Erreur" not in str(entry.meta) and entry.employee_id is None
    # Its position stays.
    assert await db.scalar(select(func.count(Position.id))) == 1


@pytest.mark.parametrize("reason", ["activated", "absence", "cancelled_absence", "carryover"])
async def test_delete_refused(client, db, admin_client, reason):
    clinic = admin_client
    employee = await make_employee(db, clinic, password=None if reason != "activated" else "x" * 12)
    if reason in {"absence", "cancelled_absence"}:
        db.add(
            Absence(
                clinic_id=clinic.id,
                employee_id=employee.id,
                kind=AbsenceKind.SICKNESS,
                status=AbsenceStatus.CANCELLED
                if reason == "cancelled_absence"
                else AbsenceStatus.PENDING,
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 3),
            )
        )
    if reason == "carryover":
        db.add(CarryoverRequest(clinic_id=clinic.id, employee_id=employee.id, year=2026))
    await db.commit()
    page = await client.get(f"/employes/{employee.id}")
    assert f'action="/employes/{employee.id}/supprimer"' not in page.text
    assert "fin de contrat" in page.text
    response = await post_form(client, f"/employes/{employee.id}/supprimer")
    assert response.status_code == 400
    assert await db.get(Employee, employee.id) is not None


# --- 4. Settings that recalculate balances need a confirmation ---------------------------------

SETTINGS = {
    "name": "Cabinet",
    "default_annual_days": "26",
    "holiday_method": "capped",
    "peer_visibility": "anonymous",
    "retention_years": "3",
}


@pytest.mark.parametrize("change", [{"holiday_method": "uncapped"}, {"default_annual_days": "28"}])
async def test_recalculating_settings_ask_for_confirmation(client, db, admin_client, change):
    clinic = admin_client
    response = await post_form(client, "/cabinet", SETTINGS | change)
    assert response.status_code == 200
    assert "solde négatif" in response.text
    assert 'name="confirm" value="1"' in response.text
    await db.refresh(clinic)
    assert clinic.holiday_method == HolidayMethod.CAPPED and clinic.default_annual_days == 26
    confirmed = await post_form(client, "/cabinet", SETTINGS | change | {"confirm": "1"})
    assert confirmed.status_code == 303
    await db.refresh(clinic)
    assert clinic.holiday_method != HolidayMethod.CAPPED or clinic.default_annual_days == 28


async def test_other_settings_need_no_confirmation(client, db, admin_client):
    clinic = admin_client
    response = await post_form(client, "/cabinet", SETTINGS | {"name": "Nouveau Nom"})
    assert response.status_code == 303
    await db.refresh(clinic)
    assert clinic.name == "Nouveau Nom"


async def test_holiday_method_learn_more(client, admin_client):
    page = await client.get("/cabinet")
    assert "<summary>En savoir plus</summary>" in page.text
    assert "44 \N{MINUS SIGN} 28 = 16 h" in page.text and "Total : 58 h" in page.text
