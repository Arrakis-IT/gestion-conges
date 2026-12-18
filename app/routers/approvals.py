# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic administrator: what awaits a decision, the approval screen (traffic light),
sickness confirmation, cancellations, the team calendar and failed emails."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from starlette.responses import Response

from app.dependencies import AdminAuth, DbSession, require_admin
from app.engine.enums import AbsenceKind, AbsenceStatus, EmailStatus
from app.engine.staffing import Light
from app.i18n import gettext as _
from app.labels import (
    ABSENCE_KIND_CODES,
    ABSENCE_KIND_LABELS,
    ABSENCE_STATUS_LABELS,
    LIGHT_LABELS,
)
from app.models import Absence, EmailOutbox, Employee, Position, User
from app.repositories.scope import get_or_404
from app.services import absences, calendar, datepicker, outbox, staffing
from app.services.forms import FormError
from app.templating import render, set_flash
from app.timeutils import today_local

router = APIRouter(tags=["approvals"], dependencies=[Depends(require_admin)])


def _url(absence: Absence) -> str:
    return f"/validation/{absence.id}"


@router.get("/validation")
async def pending(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Requests to validate, sicknesses to confirm and cancellations to validate."""
    context = {
        "groups": await absences.pending_for_admin(db),
        "kind_labels": ABSENCE_KIND_LABELS,
    }
    return render(request, "validation/list.html", context)


async def _load(db: DbSession, absence_id: str) -> tuple[Absence, Employee, User]:
    absence = await get_or_404(db, Absence, absence_id)
    employee = await get_or_404(db, Employee, absence.employee_id)
    user = await db.get_one(User, employee.user_id)
    return absence, employee, user


async def _screen(
    request: Request,
    auth: AdminAuth,
    db: DbSession,
    absence: Absence,
    employee: Employee,
    user: User,
    *,
    error: str | None = None,
    missing: object = None,
    form: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    """The approval screen: days, hours, balance left, submission date, colleagues of the
    same position day by day and the traffic light."""
    today = today_local()
    data = absences.input_of(absence)
    cost: absences.Preview | None = None
    cost_error: str | None = None
    if absence.status in absences.ACTIVE:
        try:
            cost = await absences.preview(
                db,
                employee,
                auth.own_clinic,
                data,
                today,
                approved_only=True,
                exclude_id=absence.id,
            )
        except FormError as exc:
            cost_error = str(exc)
    view = await staffing.evaluate(db, employee, data.period, exclude_id=absence.id)
    decider = await db.get(User, absence.decided_by_id) if absence.decided_by_id else None
    is_sickness = absence.kind == AbsenceKind.SICKNESS
    picker = (
        datepicker.context(
            employee,
            await absences.own_absences(db, employee),
            today,
            first=datepicker.start_of_previous_year(today),
            exclude_id=absence.id,
        )
        if is_sickness
        else {}
    )
    context = {
        "absence": absence,
        "employee": employee,
        "user": user,
        "cost": cost,
        "cost_error": cost_error,
        "staffing": view,
        "lights": LIGHT_LABELS,
        "Light": Light,
        "kind_labels": ABSENCE_KIND_LABELS,
        "status_labels": ABSENCE_STATUS_LABELS,
        "decider": decider,
        "error": error,
        "missing": missing,
        "form": form or {},
        "reason": (form or {}).get("reason") or view.proposed_reason(),
        "is_request": absence.kind in absences.EMPLOYEE_REQUEST_KINDS,
        "is_sickness": is_sickness,
        "AbsenceStatus": AbsenceStatus,
        **picker,
    }
    return render(request, "validation/detail.html", context, status_code)


@router.get("/validation/{absence_id}")
async def screen(request: Request, absence_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Approval screen of a request (or detail of any absence)."""
    absence, employee, user = await _load(db, absence_id)
    return await _screen(request, auth, db, absence, employee, user)


async def _form(request: Request) -> dict[str, str]:
    return {k: str(v) for k, v in (await request.form()).items()}


def _done(absence: Absence, message: str) -> Response:
    response = RedirectResponse(_url(absence), status_code=303)
    set_flash(response, message)
    return response


@router.post("/validation/{absence_id}/approuver")
async def approve(request: Request, absence_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Approve (balance and overlaps checked again)."""
    absence, employee, user = await _load(db, absence_id)
    form = await _form(request)
    try:
        await absences.approve(
            db,
            absence,
            employee,
            user,
            auth.user,
            auth.own_clinic,
            today_local(),
            confirm_negative=form.get("confirm_negative") == "1",
            request=request,
        )
    except absences.NegativeBalanceError as exc:
        return await _screen(
            request,
            auth,
            db,
            absence,
            employee,
            user,
            error=str(exc),
            missing=exc.missing,
            status_code=400,
        )
    except FormError as exc:
        return await _screen(
            request, auth, db, absence, employee, user, error=str(exc), status_code=400
        )
    await db.commit()
    return _done(absence, _("Request approved."))


@router.post("/validation/{absence_id}/refuser")
async def reject(request: Request, absence_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Reject, with a reason the employee sees."""
    absence, employee, user = await _load(db, absence_id)
    form = await _form(request)
    try:
        await absences.reject(db, absence, user, auth.user, form.get("reason"), request=request)
    except FormError as exc:
        return await _screen(
            request,
            auth,
            db,
            absence,
            employee,
            user,
            error=str(exc),
            form=form,
            status_code=400,
        )
    await db.commit()
    return _done(absence, _("Request rejected."))


@router.post("/validation/{absence_id}/confirmer")
async def confirm(request: Request, absence_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Confirm a declared sickness, or correct / extend its dates."""
    absence, employee, user = await _load(db, absence_id)
    form = await _form(request) | {"kind": AbsenceKind.SICKNESS.value}
    try:
        data = absences.parse_input(form, (AbsenceKind.SICKNESS,))
        await absences.confirm_sickness(
            db,
            absence,
            employee,
            user,
            auth.user,
            auth.own_clinic,
            data,
            today_local(),
            request=request,
        )
    except FormError as exc:
        return await _screen(
            request,
            auth,
            db,
            absence,
            employee,
            user,
            error=str(exc),
            form=form,
            status_code=400,
        )
    await db.commit()
    return _done(absence, _("Absence confirmed."))


@router.post("/validation/{absence_id}/annulation")
async def decide_cancellation(
    request: Request, absence_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Accept or refuse the employee's request to cancel an approved absence."""
    absence, employee, user = await _load(db, absence_id)
    accept = (await _form(request)).get("accept") == "1"
    try:
        await absences.decide_cancellation(
            db, absence, user, auth.user, accept=accept, request=request
        )
    except FormError as exc:
        return await _screen(
            request, auth, db, absence, employee, user, error=str(exc), status_code=400
        )
    await db.commit()
    return _done(absence, _("Cancellation accepted.") if accept else _("Cancellation refused."))


@router.post("/validation/{absence_id}/annuler")
async def cancel(request: Request, absence_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Cancel an approved absence (from the employee's record, after a confirmation)."""
    absence, employee, user = await _load(db, absence_id)
    response = RedirectResponse(f"/employes/{employee.id}#absences", status_code=303)
    try:
        await absences.cancel_by_admin(db, absence, user, auth.user, request=request)
    except FormError as exc:
        set_flash(response, str(exc), "error")
        return response
    await db.commit()
    set_flash(response, _("Absence cancelled."))
    return response


# --- Calendar ----------------------------------------------------------------------------


@router.get("/calendrier")
async def team_calendar(
    request: Request,
    auth: AdminAuth,
    db: DbSession,
    mois: str | None = None,
    poste: str | None = None,
) -> Response:
    """Monthly calendar of the team, filterable by position, with the holidays."""
    first = calendar.parse_month(mois, today_local())
    positions = list(await db.scalars(select(Position).order_by(Position.name)))
    position_id = next((p.id for p in positions if str(p.id) == poste), None)
    month = await calendar.month(db, first, for_admin=True, position_id=position_id)
    context = {
        "month": month,
        "positions": positions,
        "position_id": position_id,
        "base_url": "/calendrier",
        "kind_labels": ABSENCE_KIND_LABELS,
        "kind_codes": ABSENCE_KIND_CODES,
    }
    return render(request, "calendar/admin.html", context)


# --- Emails ------------------------------------------------------------------------------


@router.post("/emails/{email_id}/renvoyer")
async def resend_email(request: Request, email_id: str, auth: AdminAuth, db: DbSession) -> Response:
    """Queue a failed email again."""
    row = await get_or_404(db, EmailOutbox, email_id)
    response = RedirectResponse("/", status_code=303)
    if row.status == EmailStatus.FAILED:
        outbox.resend(row)
        await db.commit()
        set_flash(response, _("The email will be sent again."))
    return response
