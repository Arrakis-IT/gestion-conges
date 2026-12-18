# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Employee: requests, sickness declarations and the team calendar."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from starlette.responses import Response

from app.dependencies import DbSession, EmployeeAuth, require_employee
from app.engine.enums import AbsenceKind, PeerVisibility
from app.i18n import gettext as _
from app.labels import ABSENCE_KIND_LABELS, ABSENCE_STATUS_LABELS
from app.models import Absence, Employee
from app.repositories.scope import get_or_404
from app.services import absences, calendar
from app.services.forms import FormError
from app.templating import render, set_flash
from app.timeutils import today_local

router = APIRouter(tags=["absences"], dependencies=[Depends(require_employee)])

SICKNESS_TYPE = "maladie"


async def _own_employee(db: DbSession, auth: EmployeeAuth) -> Employee:
    employee = await db.scalar(select(Employee).where(Employee.user_id == auth.user.id))
    if employee is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return employee


def _kinds(sickness: bool) -> tuple[AbsenceKind, ...]:
    return (AbsenceKind.SICKNESS,) if sickness else absences.EMPLOYEE_REQUEST_KINDS


@router.get("/absences")
async def my_absences(request: Request, auth: EmployeeAuth, db: DbSession) -> Response:
    """The employee's requests and absences, most recent first."""
    employee = await _own_employee(db, auth)
    today = today_local()
    rows = await absences.own_absences(db, employee)
    context = {
        "rows": rows,
        "today": today,
        "can_cancel": {a.id: absences.can_cancel(a, today) for a in rows},
        "kind_labels": ABSENCE_KIND_LABELS,
        "status_labels": ABSENCE_STATUS_LABELS,
    }
    return render(request, "absences/list.html", context)


async def _form_page(
    request: Request,
    auth: EmployeeAuth,
    *,
    sickness: bool,
    form: dict[str, str] | None = None,
    error: str | None = None,
    preview: absences.Preview | None = None,
    status_code: int = 200,
) -> Response:
    context = {
        "sickness": sickness,
        "kinds": {k: ABSENCE_KIND_LABELS[k] for k in _kinds(sickness)},
        "form": form or {"start_date": today_local().isoformat()},
        "error": error,
        "preview": preview,
    }
    return render(request, "absences/new.html", context, status_code)


@router.get("/absences/nouvelle")
async def new_absence(request: Request, auth: EmployeeAuth, type: str | None = None) -> Response:
    """Request form (vacation, special leave) or sickness declaration (?type=maladie)."""
    return await _form_page(request, auth, sickness=type == SICKNESS_TYPE)


@router.post("/absences")
async def create_absence(request: Request, auth: EmployeeAuth, db: DbSession) -> Response:
    """First post: what the request costs (hours, balance left). Second post (confirm=1):
    send it."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    sickness = form.get("kind") == AbsenceKind.SICKNESS.value
    employee = await _own_employee(db, auth)
    today = today_local()
    try:
        data = absences.parse_input(form, _kinds(sickness))
        if form.get("confirm") != "1":
            cost = await absences.preview(
                db, employee, auth.own_clinic, data, today, approved_only=False, peers=True
            )
            return await _form_page(request, auth, sickness=sickness, form=form, preview=cost)
        await absences.submit(
            db, employee, auth.user, auth.own_clinic, data, today, request=request
        )
    except FormError as exc:
        return await _form_page(
            request, auth, sickness=sickness, form=form, error=str(exc), status_code=400
        )
    await db.commit()
    response = RedirectResponse("/absences", status_code=303)
    set_flash(
        response,
        _("Absence declared: the administrator will confirm it.")
        if sickness
        else _("Request sent to the administrator."),
    )
    return response


@router.post("/absences/{absence_id}/annuler")
async def cancel_absence(
    request: Request, absence_id: str, auth: EmployeeAuth, db: DbSession
) -> Response:
    """Cancel a pending request, or ask to cancel an approved one."""
    employee = await _own_employee(db, auth)
    absence = await get_or_404(db, Absence, absence_id)
    if absence.employee_id != employee.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    response = RedirectResponse("/absences", status_code=303)
    try:
        outcome = await absences.cancel_by_employee(
            db, absence, auth.user, today_local(), request=request
        )
    except FormError as exc:
        set_flash(response, str(exc), "error")
        return response
    await db.commit()
    set_flash(
        response,
        _("Request cancelled.")
        if outcome == "cancelled"
        else _("Cancellation asked: the administrator will decide."),
    )
    return response


@router.get("/equipe")
async def team_calendar(
    request: Request, auth: EmployeeAuth, db: DbSession, mois: str | None = None
) -> Response:
    """Team calendar: names and dates of approved absences, never their type (only when
    the clinic chose it)."""
    if auth.own_clinic.peer_visibility != PeerVisibility.TEAM_CALENDAR:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    first = calendar.parse_month(mois, today_local())
    month = await calendar.month(db, first, for_admin=False)
    return render(request, "absences/team.html", {"month": month, "base_url": "/equipe"})
