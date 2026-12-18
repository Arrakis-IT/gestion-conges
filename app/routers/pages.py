# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Home page: each role lands on its own dashboard."""

from fastapi import APIRouter, Request
from sqlalchemy import func, select
from starlette.responses import Response

from app.dependencies import ClinicAuth, DbSession
from app.models import Employee, Position
from app.services import balances
from app.templating import render
from app.timeutils import today_local

router = APIRouter(tags=["pages"])


@router.get("/")
async def home(
    request: Request, auth: ClinicAuth, db: DbSession, annee: int | None = None
) -> Response:
    """Dashboard of the clinic administrator or of the employee. Anonymous visitors go to
    the login page, the superadmin to the Arrakis panel."""
    if auth.user.is_admin:
        context = {
            "employee_count": await db.scalar(
                select(func.count(Employee.id)).where(Employee.archived_at.is_(None))
            ),
            "position_count": await db.scalar(select(func.count(Position.id))),
        }
        return render(request, "dashboard/admin.html", context)
    employee = await db.scalar(select(Employee).where(Employee.user_id == auth.user.id))
    today = today_local()
    balance, years = None, []
    if employee:
        years = balances.selectable_years(employee, today)
        year = balances.pick_year(annee, years, today)
        balance = await balances.summary(db, employee, auth.own_clinic, year, today)
    context = {"balance": balance, "years": years, "base_url": "/"}
    return render(request, "dashboard/employee.html", context)
