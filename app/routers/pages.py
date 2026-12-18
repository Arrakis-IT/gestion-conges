# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Home page: each role lands on its own dashboard."""

from fastapi import APIRouter, Request
from sqlalchemy import func, select
from starlette.responses import Response

from app.dependencies import ClinicAuth, DbSession
from app.engine.enums import EmailStatus, PeerVisibility
from app.labels import ABSENCE_KIND_LABELS, ABSENCE_STATUS_LABELS, EMAIL_EVENT_LABELS
from app.models import Employee, Position
from app.services import absences, balances, outbox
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
            "pending": await absences.pending_for_admin(db),
            "emails": await outbox.problems(db),
            "email_labels": EMAIL_EVENT_LABELS,
            "EmailStatus": EmailStatus,
        }
        return render(request, "dashboard/admin.html", context)
    employee = await db.scalar(select(Employee).where(Employee.user_id == auth.user.id))
    today = today_local()
    balance, years = None, []
    if employee:
        years = balances.selectable_years(employee, today)
        year = balances.pick_year(annee, years, today)
        balance = await balances.summary(db, employee, auth.own_clinic, year, today)
    today_rows = await absences.own_absences(db, employee) if employee else []
    context = {
        "balance": balance,
        "years": years,
        "base_url": "/",
        "upcoming": [a for a in today_rows if a.end_date >= today and a.status in absences.ACTIVE][
            ::-1
        ],
        "kind_labels": ABSENCE_KIND_LABELS,
        "status_labels": ABSENCE_STATUS_LABELS,
        "team_calendar": auth.own_clinic.peer_visibility == PeerVisibility.TEAM_CALENDAR,
    }
    return render(request, "dashboard/employee.html", context)
