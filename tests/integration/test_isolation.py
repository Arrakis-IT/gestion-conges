# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic isolation (spec 3).

1. The common layer (app/repositories/scope.py): a session bound to a clinic never reads
   nor writes another clinic's rows, whatever the query.
2. Every route with an identifier in its path is called with identifiers of another clinic
   (or another user) and must answer 404. `ROUTE_CASES` must cover every such route of the
   app: adding a route (reports and downloads included) without its case fails the test.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_sessionmaker
from app.engine.enums import AbsenceKind, AbsenceStatus, BucketKind, EmailStatus, Role
from app.models import (
    Absence,
    AuditLog,
    BalanceBucket,
    Clinic,
    EmailOutbox,
    Employee,
    Position,
    User,
    UserSession,
)
from app.repositories.scope import CrossClinicWriteError, bind_clinic, get_or_404
from app.services.auth import create_session
from tests.conftest import with_csrf
from tests.factories import add_schedule, make_clinic, make_employee, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")


# --- 1. The common layer ---------------------------------------------------------------


@pytest.fixture
async def two_clinics(db: AsyncSession):
    a = await make_clinic(db, "Cabinet A")
    b = await make_clinic(db, "Cabinet B")
    emp_a = await make_employee(db, a)
    emp_b = await make_employee(db, b)
    await db.commit()
    return a, b, emp_a, emp_b


async def test_bound_session_reads_only_its_clinic(db, two_clinics):
    a, _b, emp_a, emp_b = two_clinics
    db.expunge_all()
    bind_clinic(db.sync_session, a.id)
    employees = (await db.scalars(select(Employee))).all()
    assert [e.id for e in employees] == [emp_a.id]
    # Joins and aggregates are filtered too.
    joined = (await db.scalars(select(User).join(Employee, Employee.user_id == User.id))).all()
    assert [u.id for u in joined] == [emp_a.user_id]
    assert await db.scalar(select(func.count(Position.id))) == 1
    # Session.get with another clinic's primary key finds nothing.
    assert await db.get(Employee, emp_b.id) is None


async def test_bound_session_bulk_writes_only_its_clinic(db, two_clinics):
    a, b, _emp_a, _emp_b = two_clinics
    db.expunge_all()
    bind_clinic(db.sync_session, a.id)
    await db.execute(update(Position).values(min_present=3))
    await db.execute(delete(AuditLog))
    await db.commit()
    async with get_sessionmaker()() as raw:  # unbound: sees the whole table
        values = dict((await raw.execute(select(Position.clinic_id, Position.min_present))).all())
    assert values[a.id] == 3
    assert values[b.id] is None


async def test_bound_session_refuses_writing_another_clinic(db, two_clinics):
    a, b, _emp_a, _emp_b = two_clinics
    bind_clinic(db.sync_session, a.id)
    db.add(Position(clinic_id=b.id, name="Intrus"))
    with pytest.raises(CrossClinicWriteError):
        await db.flush()


async def test_binding_cannot_switch_clinic(db, two_clinics):
    a, b, _emp_a, _emp_b = two_clinics
    bind_clinic(db.sync_session, a.id)
    with pytest.raises(CrossClinicWriteError):
        bind_clinic(db.sync_session, b.id)


async def test_get_or_404(db, two_clinics):
    a, _b, emp_a, emp_b = two_clinics
    bind_clinic(db.sync_session, a.id)
    assert (await get_or_404(db, Employee, str(emp_a.id))).id == emp_a.id
    for bad in (str(emp_b.id), emp_b.id, "not-a-uuid", str(uuid.uuid4())):
        with pytest.raises(HTTPException) as exc:
            await get_or_404(db, Employee, bad)
        assert exc.value.status_code == 404


async def test_get_or_404_ignores_identity_map_of_other_clinic(db, two_clinics):
    """A row of clinic B already in the session's identity map is still a 404."""
    a, _b, _emp_a, emp_b = two_clinics
    loaded = await db.get(Employee, emp_b.id)  # unbound: loaded
    assert loaded is not None
    bind_clinic(db.sync_session, a.id)
    with pytest.raises(HTTPException) as exc:
        await get_or_404(db, Employee, emp_b.id)
    assert exc.value.status_code == 404


async def test_unscoped_lookup_of_clinic_data_is_refused(db, two_clinics):
    _a, _b, emp_a, _emp_b = two_clinics
    with pytest.raises(CrossClinicWriteError):
        await get_or_404(db, Employee, emp_a.id)


# --- 2. Every route with an identifier ---------------------------------------------------


@dataclass
class World:
    """Clinic A (the visitor's) and clinic B (the target), with one account of each role
    and one row of every kind of clinic data."""

    db: AsyncSession
    admin_a: User
    employee_a: User
    admin_b: User
    employee_b: User
    clinic_b_id: uuid.UUID
    session_b_id: uuid.UUID  # a session of a user of clinic B
    record_a: uuid.UUID  # employee record of clinic A (valid for the visitor admin)
    record_b: uuid.UUID
    position_b: uuid.UUID
    schedule_b: uuid.UUID
    bucket_b: uuid.UUID
    absence_b: uuid.UUID  # pending vacation of clinic B
    approved_b: uuid.UUID  # approved vacation of clinic B (cancellation asked)
    email_b: uuid.UUID  # failed email of clinic B


@pytest.fixture
async def world(db: AsyncSession) -> World:
    a = await make_clinic(db, "Cabinet A")
    b = await make_clinic(db, "Cabinet B")
    admin_a = await make_user(db, role=Role.ADMIN, clinic=a)
    admin_b = await make_user(db, role=Role.ADMIN, clinic=b)
    record_a = await make_employee(db, a)
    # Never activated, no absence: deletable by its own administrator.
    record_b = await make_employee(db, b, password=None)
    later_b = await add_schedule(db, record_b, date(2026, 6, 1))
    bucket_b = BalanceBucket(
        clinic_id=b.id,
        employee_id=record_b.id,
        kind=BucketKind.CARRYOVER,
        year=2025,
        hours=Decimal(16),
        valid_from=date(2026, 1, 1),
        expires_on=date(2026, 3, 31),
    )
    db.add(bucket_b)
    absence_b = _absence(b.id, record_b.id, AbsenceStatus.PENDING, date(2026, 9, 7))
    approved_b = _absence(b.id, record_b.id, AbsenceStatus.APPROVED, date(2026, 10, 5))
    approved_b.cancellation_requested_at = datetime.now(UTC)
    email_b = EmailOutbox(
        clinic_id=b.id,
        user_id=admin_b.id,
        to_address=admin_b.email,
        template="request_submitted",
        subject="s",
        body_text="t",
        status=EmailStatus.FAILED,
        attempts=8,
    )
    db.add_all([absence_b, approved_b, email_b])
    session_b = await create_session(db, admin_b, get_settings())
    await db.commit()
    return World(
        db=db,
        admin_a=admin_a,
        employee_a=await db.get(User, record_a.user_id),  # type: ignore[arg-type]
        admin_b=admin_b,
        employee_b=await db.get(User, record_b.user_id),  # type: ignore[arg-type]
        clinic_b_id=b.id,
        session_b_id=session_b.row.id,
        record_a=record_a.id,
        record_b=record_b.id,
        position_b=record_b.position_id,
        schedule_b=later_b.id,
        bucket_b=bucket_b.id,
        absence_b=absence_b.id,
        approved_b=approved_b.id,
        email_b=email_b.id,
    )


def _absence(clinic_id, employee_id, status, start) -> Absence:  # type: ignore[no-untyped-def]
    return Absence(
        clinic_id=clinic_id,
        employee_id=employee_id,
        kind=AbsenceKind.VACATION,
        status=status,
        start_date=start,
        end_date=start + timedelta(days=1),
    )


# (method, path template) -> path parameters pointing at clinic B. Nested routes are also
# tried with the visitor's own employee and a child row of clinic B.
ParamsFor = Callable[[World], list[dict[str, object]]]
ROUTE_CASES: dict[tuple[str, str], ParamsFor] = {
    ("POST", "/compte/sessions/{session_id}/fermer"): lambda w: [{"session_id": w.session_b_id}],
    ("GET", "/admin/cabinets/{clinic_id}"): lambda w: [{"clinic_id": w.clinic_b_id}],
    ("POST", "/admin/cabinets/{clinic_id}/suspendre"): lambda w: [{"clinic_id": w.clinic_b_id}],
    ("POST", "/admin/cabinets/{clinic_id}/reactiver"): lambda w: [{"clinic_id": w.clinic_b_id}],
    ("POST", "/admin/cabinets/{clinic_id}/administrateur"): lambda w: [
        {"clinic_id": w.clinic_b_id}
    ],
    ("POST", "/admin/cabinets/{clinic_id}/invitation"): lambda w: [{"clinic_id": w.clinic_b_id}],
    ("POST", "/postes/{position_id}"): lambda w: [{"position_id": w.position_b}],
    ("POST", "/postes/{position_id}/supprimer"): lambda w: [{"position_id": w.position_b}],
    ("GET", "/employes/{employee_id}"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/invitation"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/supprimer"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/horaires"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/horaires/{schedule_id}"): lambda w: [
        {"employee_id": w.record_b, "schedule_id": w.schedule_b},
        {"employee_id": w.record_a, "schedule_id": w.schedule_b},
    ],
    ("POST", "/employes/{employee_id}/horaires/{schedule_id}/supprimer"): lambda w: [
        {"employee_id": w.record_b, "schedule_id": w.schedule_b},
        {"employee_id": w.record_a, "schedule_id": w.schedule_b},
    ],
    ("POST", "/employes/{employee_id}/soldes"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/soldes/{bucket_id}/supprimer"): lambda w: [
        {"employee_id": w.record_b, "bucket_id": w.bucket_b},
        {"employee_id": w.record_a, "bucket_id": w.bucket_b},
    ],
    ("GET", "/employes/{employee_id}/absences/nouvelle"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/absences"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/employes/{employee_id}/absences/apercu"): lambda w: [{"employee_id": w.record_b}],
    ("POST", "/absences/{absence_id}/annuler"): lambda w: [
        {"absence_id": w.absence_b},
        {"absence_id": w.approved_b},
    ],
    ("GET", "/validation/{absence_id}"): lambda w: [{"absence_id": w.absence_b}],
    ("POST", "/validation/{absence_id}/approuver"): lambda w: [{"absence_id": w.absence_b}],
    ("POST", "/validation/{absence_id}/refuser"): lambda w: [{"absence_id": w.absence_b}],
    ("POST", "/validation/{absence_id}/confirmer"): lambda w: [{"absence_id": w.absence_b}],
    ("POST", "/validation/{absence_id}/annulation"): lambda w: [{"absence_id": w.approved_b}],
    ("POST", "/validation/{absence_id}/annuler"): lambda w: [{"absence_id": w.approved_b}],
    ("POST", "/emails/{email_id}/renvoyer"): lambda w: [{"email_id": w.email_b}],
}
# Routes whose path parameter is not an identifier of clinic data (tested elsewhere).
NOT_IDENTIFIERS = {
    ("GET", "/invitation/{token}"),  # single-use tokens: tests/integration/test_links.py
    ("POST", "/invitation/{token}"),
    ("GET", "/reinitialisation/{token}"),
    ("POST", "/reinitialisation/{token}"),
}
# Valid form fields, so that a route answering anything but 404 would act.
FORM_FIELDS = {
    "full_name": "Personne Fictive",
    "email": "fictive@example.test",
    "name": "Poste Intrus",
    "min_present": "1",
    "hire_date": "2026-01-01",
    "valid_from": "2026-09-01",
    "kind": "carryover",
    "hours": "8",
    "expires_on": "2026-12-31",
    **{f"hours_{d}": "4" for d in range(5)},
    "start_date": "2026-09-07",
    "end_date": "2026-09-08",
    "reason": "Motif",
    "accept": "1",
    "confirm": "1",
    "confirm_negative": "1",
}


def _routes_with_params(app) -> set[tuple[str, str]]:  # type: ignore[no-untyped-def]
    """(METHOD, path) of every route with a path parameter (from the OpenAPI description,
    which lists every route of every included router)."""
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if "{" in path
        for method in operations
    }


def test_every_route_with_an_identifier_has_an_isolation_case(app):
    missing = _routes_with_params(app) - set(ROUTE_CASES) - NOT_IDENTIFIERS
    assert not missing, f"add an isolation case to ROUTE_CASES for: {sorted(missing)}"
    stale = (set(ROUTE_CASES) | NOT_IDENTIFIERS) - _routes_with_params(app)
    assert not stale, f"cases for routes that no longer exist: {sorted(stale)}"


@pytest.mark.parametrize("visitor", ["admin_a", "employee_a"])
@pytest.mark.parametrize("case", sorted(ROUTE_CASES), ids=lambda c: f"{c[0]} {c[1]}")
async def test_identifiers_of_another_clinic_answer_404(client, world, visitor, case):
    method, template = case
    await sign_in(client, world.db, getattr(world, visitor))
    for params in ROUTE_CASES[case](world):
        path = template.format(**params)
        if method == "GET":
            response = await client.get(path)
        else:
            response = await client.request(method, path, data=with_csrf(FORM_FIELDS))
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"


async def test_requests_of_another_clinic_change_nothing(client, world):
    """After the 404s, clinic B and its session are untouched."""
    await sign_in(client, world.db, world.admin_a)
    for case, params_for in ROUTE_CASES.items():
        if case[0] == "POST":
            for params in params_for(world):
                path = case[1].format(**params)
                await client.post(path, data=with_csrf(FORM_FIELDS))
    async with get_sessionmaker()() as raw:
        clinic_b = await raw.get(Clinic, world.clinic_b_id)
        assert clinic_b is not None and clinic_b.suspended_at is None
        assert await raw.get(UserSession, world.session_b_id) is not None
        admins_b = await raw.scalar(
            select(func.count(User.id)).where(
                User.clinic_id == world.clinic_b_id, User.role == Role.ADMIN
            )
        )
        assert admins_b == 1
        position_b = await raw.get(Position, world.position_b)
        assert position_b is not None and position_b.name != "Poste Intrus"
        assert await raw.get(BalanceBucket, world.bucket_b) is not None
        record_b = await raw.get(Employee, world.record_b)
        assert record_b is not None  # not deleted
        assert await raw.get(User, record_b.user_id) is not None
        assert {s.id for s in record_b.schedules} >= {world.schedule_b}
        assert all(d.hours == 8 for s in record_b.schedules for d in s.days if d.weekday < 5)
        assert len(record_b.schedules) == 2
        absence_b = await raw.get(Absence, world.absence_b)
        assert absence_b is not None and absence_b.status == AbsenceStatus.PENDING
        approved_b = await raw.get(Absence, world.approved_b)
        assert approved_b is not None and approved_b.status == AbsenceStatus.APPROVED
        assert approved_b.cancellation_requested_at is not None
        email_b = await raw.get(EmailOutbox, world.email_b)
        assert email_b is not None and email_b.status == EmailStatus.FAILED
        # Nothing recorded for B's employee by A's administrator.
        assert (
            await raw.scalar(
                select(func.count(Absence.id)).where(Absence.employee_id == world.record_b)
            )
            == 2
        )


async def test_absence_of_a_colleague_of_the_same_clinic_is_404(client, world):
    """An employee cannot cancel a colleague's absence, even in their own clinic."""
    a_id = (await world.db.get(User, world.admin_a.id)).clinic_id  # type: ignore[union-attr]
    colleague = await make_employee(world.db, await world.db.get_one(Clinic, a_id))
    absence = _absence(a_id, colleague.id, AbsenceStatus.PENDING, date(2026, 9, 7))
    world.db.add(absence)
    await world.db.commit()
    await sign_in(client, world.db, world.employee_a)
    response = await client.post(f"/absences/{absence.id}/annuler", data=with_csrf())
    assert response.status_code == 404
    await world.db.refresh(absence)
    assert absence.status == AbsenceStatus.PENDING


async def test_session_of_another_user_of_the_same_clinic_is_404(client, world):
    other = await create_session(world.db, world.admin_a, get_settings())
    await world.db.commit()
    await sign_in(client, world.db, world.employee_a)
    response = await client.post(f"/compte/sessions/{other.row.id}/fermer", data=with_csrf())
    assert response.status_code == 404


async def test_superadmin_gets_404_for_unknown_or_malformed_clinic(client, db):
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    for clinic_id in (str(uuid.uuid4()), "not-a-uuid"):
        assert (await client.get(f"/admin/cabinets/{clinic_id}")).status_code == 404
        response = await client.post(f"/admin/cabinets/{clinic_id}/suspendre", data=with_csrf())
        assert response.status_code == 404
