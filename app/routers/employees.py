# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic administrator: employees, their schedules and start balances."""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from starlette.responses import Response

from app.dependencies import AdminAuth, AppSettings, AuthContext, DbSession, require_admin
from app.engine.enums import AbsenceStatus, BucketKind
from app.engine.schedule import WeekSchedule
from app.i18n import format_number
from app.i18n import gettext as _
from app.labels import (
    ABSENCE_KIND_LABELS,
    ABSENCE_STATUS_LABELS,
    BUCKET_KIND_LABELS,
    PRESENCE_LABELS,
    WEEKDAY_LABELS,
)
from app.models import BalanceBucket, Employee, Position, User
from app.repositories.scope import get_or_404
from app.services import absences, balances, datepicker, schedules, staff
from app.services.auth import send_invitation
from app.services.forms import (
    FormError,
    parse_date,
    parse_decimal,
    parse_email,
    parse_text,
    required_date,
    required_decimal,
)
from app.services.mail import MailSender, get_mail_sender
from app.templating import render, set_flash
from app.timeutils import today_local

router = APIRouter(prefix="/employes", tags=["employees"], dependencies=[Depends(require_admin)])

Mailer = Annotated[MailSender, Depends(get_mail_sender)]
MAX_ANNUAL_DAYS = Decimal(60)
MAX_BUCKET_HOURS = Decimal(2000)


def _url(employee: Employee) -> str:
    return f"/employes/{employee.id}"


async def _form(request: Request) -> dict[str, str]:
    return {k: str(v) for k, v in (await request.form()).items()}


def _schedule_context() -> dict[str, object]:
    return {"weekdays": WEEKDAY_LABELS, "presences": PRESENCE_LABELS}


DEFAULT_WEEK = [("8", "full")] * 5 + [("0", "full")] * 2


def _vals_from_form(form: dict[str, str] | None) -> list[tuple[str, str]]:
    """Schedule fields as typed (after an error), or a Monday–Friday 8-hour week."""
    if not form or "hours_0" not in form:
        return DEFAULT_WEEK
    return [(form.get(f"hours_{d}", ""), form.get(f"presence_{d}", "full")) for d in range(7)]


def _vals_from_week(week: WeekSchedule) -> list[tuple[str, str]]:
    return [
        (format_number(day.hours), day.presence.value if day.presence else "full")
        for day in week.days
    ]


async def _positions(db: DbSession) -> list[Position]:
    return list(await db.scalars(select(Position).order_by(Position.name)))


def _parse_employee(form: dict[str, str]) -> staff.EmployeeInput:
    try:
        position_id = uuid.UUID(form.get("position_id") or "")
    except ValueError:
        raise FormError(_("Choose a position.")) from None
    hire_date = required_date(form.get("hire_date"), field=_("Hire date"))
    return staff.EmployeeInput(
        full_name=parse_text(form.get("full_name"), field=_("Full name"), min_length=2),
        email=parse_email(form.get("email")),
        position_id=position_id,
        hire_date=hire_date,
        annual_days=parse_decimal(
            form.get("annual_days"),
            field=_("Vacation days per year"),
            maximum=MAX_ANNUAL_DAYS,
            required=False,
        ),
        start_date=parse_date(form.get("start_date"), field=_("Start date"), required=False),
    )


# --- List and creation ------------------------------------------------------------------


@router.get("")
async def employees_page(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Employees of the clinic."""
    rows = []
    for employee, user, position in await staff.list_employees(db):
        current = schedules.history(employee).on(today_local())
        rows.append((employee, user, position, current.weekly_hours if current else Decimal(0)))
    return render(request, "employees/list.html", {"rows": rows})


async def _new_page(
    request: Request,
    auth: AuthContext,
    db: DbSession,
    form: dict[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    context = {
        "positions": await _positions(db),
        "form": form or {"start_date": staff.default_start_date(today_local()).isoformat()},
        "error": error,
        "vals": _vals_from_form(form),
        "default_days": auth.own_clinic.default_annual_days,
    }
    return render(request, "employees/new.html", context | _schedule_context(), status_code)


@router.get("/nouveau")
async def new_employee_page(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Creation form: identity, position, contract, first schedule."""
    return await _new_page(request, auth, db)


@router.post("")
async def create_employee(
    request: Request, auth: AdminAuth, db: DbSession, settings: AppSettings, mailer: Mailer
) -> Response:
    """Create the employee and invite them."""
    form = await _form(request)
    try:
        data = _parse_employee(form)
        week = schedules.parse_week(form)
        employee, sent = await staff.create_employee(
            db,
            auth.own_clinic,
            data,
            week,
            actor=auth.user,
            settings=settings,
            request=request,
            mailer=mailer,
        )
    except FormError as exc:
        return await _new_page(request, auth, db, form, str(exc), 400)
    await db.commit()
    response = RedirectResponse(_url(employee), status_code=303)
    if sent:
        set_flash(response, _("Employee created. The invitation has been sent."))
    else:
        set_flash(
            response,
            _("The invitation email could not be sent. Try again with “Resend the invitation”."),
            "error",
        )
    return response


# --- Employee page ----------------------------------------------------------------------


async def _employee(db: DbSession, employee_id: str) -> tuple[Employee, User]:
    employee = await get_or_404(db, Employee, employee_id)
    user = await get_or_404(db, User, employee.user_id)
    return employee, user


async def _detail(
    request: Request,
    auth: AuthContext,
    db: DbSession,
    employee: Employee,
    user: User,
    errors: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    status_code: int = 200,
    year: int | None = None,
) -> Response:
    versions = []
    for schedule in employee.schedules:
        start, end = schedules.period_of(employee, schedule)
        week = schedules.to_engine(schedule)
        locked = await schedules.is_locked(db, employee, start, end)
        versions.append(
            {
                "row": schedule,
                "week": week,
                "end": end,
                "locked": locked,
                "vals": _vals_from_week(week),
            }
        )
    today = today_local()
    years = balances.selectable_years(employee, today)
    year = balances.pick_year(year, years, today)
    context = {
        "employee": employee,
        "user": user,
        "positions": await _positions(db),
        "versions": versions,
        "start_buckets": await staff.start_buckets(db, employee),
        "bucket_kinds": {k: BUCKET_KIND_LABELS[k] for k in staff.START_KINDS},
        "balance": await balances.summary(db, employee, auth.own_clinic, year, today),
        "years": years,
        "base_url": _url(employee),
        "deletable": await staff.can_delete_employee(db, employee, user),
        "AbsenceStatus": AbsenceStatus,
        "absences": [
            a
            for a in await absences.own_absences(db, employee)
            if a.start_date.year <= year <= a.end_date.year
        ],
        "kind_labels": ABSENCE_KIND_LABELS,
        "status_labels": ABSENCE_STATUS_LABELS,
        "default_days": auth.own_clinic.default_annual_days,
        "today": today,
        "errors": errors or {},
        "form": form or {},
        "new_vals": _vals_from_form(form)
        if errors and "schedule_new" in errors
        else _vals_from_week(versions[-1]["week"]),  # type: ignore[arg-type]
    }
    return render(request, "employees/detail.html", context | _schedule_context(), status_code)


@router.get("/{employee_id}")
async def employee_page(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession, annee: int | None = None
) -> Response:
    """Record, schedules, start balances and balance of a year of an employee."""
    employee, user = await _employee(db, employee_id)
    return await _detail(request, auth, db, employee, user, year=annee)


@router.post("/{employee_id}")
async def update_employee(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Save the record."""
    employee, user = await _employee(db, employee_id)
    form = await _form(request)
    try:
        await staff.update_employee(
            db, employee, user, _parse_employee(form), actor=auth.user, request=request
        )
    except FormError as exc:
        return await _detail(request, auth, db, employee, user, {"details": str(exc)}, form, 400)
    await db.commit()
    response = RedirectResponse(_url(employee), status_code=303)
    set_flash(response, _("Employee saved."))
    return response


@router.post("/{employee_id}/invitation")
async def resend_invitation(
    request: Request,
    employee_id: str,
    auth: AdminAuth,
    db: DbSession,
    settings: AppSettings,
    mailer: Mailer,
) -> Response:
    """New invitation for an employee who has not chosen a password yet."""
    employee, user = await _employee(db, employee_id)
    response = RedirectResponse(_url(employee), status_code=303)
    if user.password_hash is not None:
        set_flash(response, _("This employee has already activated their account."), "error")
        return response
    sent = await send_invitation(db, user, settings, request, mailer, actor=auth.user)
    await db.commit()
    if sent:
        set_flash(response, _("The invitation has been sent again."))
    else:
        set_flash(response, _("The invitation email could not be sent."), "error")
    return response


@router.post("/{employee_id}/supprimer")
async def delete_employee(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Delete an employee created by mistake (never activated, no request or absence)."""
    employee, user = await _employee(db, employee_id)
    try:
        await staff.delete_employee(db, employee, user, actor=auth.user, request=request)
    except FormError as exc:
        return await _detail(request, auth, db, employee, user, {"details": str(exc)}, None, 400)
    await db.commit()
    response = RedirectResponse("/employes", status_code=303)
    set_flash(response, _("Employee deleted."))
    return response


# --- Absences recorded by the administrator ----------------------------------------------


async def _absence_page(
    request: Request,
    db: DbSession,
    auth: AdminAuth,
    employee: Employee,
    user: User,
    *,
    form: dict[str, str] | None = None,
    error: str | None = None,
    preview: absences.Preview | None = None,
    missing: Decimal | None = None,
    status_code: int = 200,
) -> Response:
    today = today_local()
    own = await absences.own_absences(db, employee)
    context = {
        "employee": employee,
        "user": user,
        "kinds": {k: ABSENCE_KIND_LABELS[k] for k in absences.ADMIN_KINDS},
        "form": form or {"kind": "vacation"},
        "error": error,
        "preview": preview,
        "missing": missing,
        "side_balance": await balances.summary(db, employee, auth.own_clinic, today.year, today),
        **datepicker.context(employee, own, today, first=datepicker.start_of_previous_year(today)),
    }
    return render(request, "employees/absence_new.html", context, status_code)


async def _record_preview(
    db: DbSession, auth: AdminAuth, employee: Employee, data: absences.AbsenceInput
) -> absences.Preview:
    return await absences.preview(
        db, employee, auth.own_clinic, data, today_local(), approved_only=True
    )


@router.get("/{employee_id}/absences/nouvelle")
async def new_absence(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Record an absence directly (any type; already approved)."""
    employee, user = await _employee(db, employee_id)
    return await _absence_page(request, db, auth, employee, user)


@router.post("/{employee_id}/absences/apercu")
async def absence_live_preview(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Summary of the form as it stands (HTMX fragment, refreshed when the dates change)."""
    employee, _user = await _employee(db, employee_id)
    form = await _form(request)
    context: dict[str, object] = {
        "confirm_label": _("Record the absence"),
        "allow_negative": True,
    }
    if form.get("start_date"):
        try:
            data = absences.parse_input(form, absences.ADMIN_KINDS)
            context["preview"] = await _record_preview(db, auth, employee, data)
        except FormError as exc:
            context["live_error"] = str(exc)
    return render(request, "partials/_live_preview.html", context)


@router.post("/{employee_id}/absences")
async def record_absence(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """First post: what it costs. Second post (confirm=1, with the values previewed):
    record it; a negative balance needs an express confirmation."""
    employee, user = await _employee(db, employee_id)
    form = await _form(request)
    today = today_local()
    try:
        data = absences.parse_input(form, absences.ADMIN_KINDS)
        if form.get("confirm") != "1" or form.get("previewed") != data.key:
            cost = await _record_preview(db, auth, employee, data)
            return await _absence_page(request, db, auth, employee, user, form=form, preview=cost)
        await absences.record(
            db,
            employee,
            user,
            auth.user,
            auth.own_clinic,
            data,
            today,
            confirm_negative=form.get("confirm_negative") == "1",
            request=request,
        )
    except absences.NegativeBalanceError as exc:
        cost = await _record_preview(db, auth, employee, data)
        return await _absence_page(
            request,
            db,
            auth,
            employee,
            user,
            form=form,
            error=str(exc),
            preview=cost,
            missing=exc.missing,
            status_code=400,
        )
    except FormError as exc:
        return await _absence_page(
            request, db, auth, employee, user, form=form, error=str(exc), status_code=400
        )
    await db.commit()
    response = RedirectResponse(_url(employee), status_code=303)
    set_flash(response, _("Absence recorded."))
    return response


# --- Schedules --------------------------------------------------------------------------


@router.post("/{employee_id}/horaires")
async def add_schedule(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """New schedule from a date (contract change)."""
    employee, user = await _employee(db, employee_id)
    form = await _form(request)
    try:
        valid_from = required_date(form.get("valid_from"), field=_("In force from"))
        await schedules.add_version(
            db, employee, valid_from, schedules.parse_week(form), actor=auth.user, request=request
        )
    except FormError as exc:
        await db.refresh(employee, ["schedules"])
        errors = {"schedule_new": str(exc)}
        return await _detail(request, auth, db, employee, user, errors, form, 400)
    await db.commit()
    response = RedirectResponse(_url(employee) + "#horaires", status_code=303)
    set_flash(response, _("Schedule added."))
    return response


def _version_or_404(employee: Employee, schedule_id: str):  # type: ignore[no-untyped-def]
    schedule = schedules.find(employee, schedule_id)
    if schedule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return schedule


@router.post("/{employee_id}/horaires/{schedule_id}")
async def correct_schedule(
    request: Request, employee_id: str, schedule_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Correct a schedule nothing depends on yet."""
    employee, user = await _employee(db, employee_id)
    schedule = _version_or_404(employee, schedule_id)
    form = await _form(request)
    try:
        await schedules.correct_version(
            db, employee, schedule, schedules.parse_week(form), actor=auth.user, request=request
        )
    except FormError as exc:
        errors = {f"schedule_{schedule.id}": str(exc)}
        return await _detail(request, auth, db, employee, user, errors, None, 400)
    await db.commit()
    response = RedirectResponse(_url(employee) + "#horaires", status_code=303)
    set_flash(response, _("Schedule corrected."))
    return response


@router.post("/{employee_id}/horaires/{schedule_id}/supprimer")
async def delete_schedule(
    request: Request, employee_id: str, schedule_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Delete a later schedule nothing depends on yet."""
    employee, user = await _employee(db, employee_id)
    schedule = _version_or_404(employee, schedule_id)
    try:
        await schedules.delete_version(db, employee, schedule, actor=auth.user, request=request)
    except FormError as exc:
        errors = {f"schedule_{schedule.id}": str(exc)}
        return await _detail(request, auth, db, employee, user, errors, None, 400)
    await db.commit()
    response = RedirectResponse(_url(employee) + "#horaires", status_code=303)
    set_flash(response, _("Schedule deleted."))
    return response


# --- Start balances ---------------------------------------------------------------------


@router.post("/{employee_id}/soldes")
async def add_start_balance(
    request: Request, employee_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Record a start balance (carryover, pending compensatory hours, vacation taken)."""
    employee, user = await _employee(db, employee_id)
    form = await _form(request)
    try:
        try:
            kind = BucketKind(form.get("kind") or "")
        except ValueError:
            raise FormError(_("Choose the kind of balance.")) from None
        hours = required_decimal(form.get("hours"), field=_("Hours"), maximum=MAX_BUCKET_HOURS)
        expires_on = parse_date(form.get("expires_on"), field=_("Expiry date"), required=False)
        staff.add_start_bucket(
            db, employee, kind, hours, expires_on, actor=auth.user, request=request
        )
    except FormError as exc:
        return await _detail(request, auth, db, employee, user, {"balance": str(exc)}, form, 400)
    await db.commit()
    response = RedirectResponse(_url(employee) + "#soldes", status_code=303)
    set_flash(response, _("Start balance added."))
    return response


@router.post("/{employee_id}/soldes/{bucket_id}/supprimer")
async def delete_start_balance(
    request: Request, employee_id: str, bucket_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Delete a start balance entered by mistake."""
    employee, _user = await _employee(db, employee_id)
    bucket = await get_or_404(db, BalanceBucket, bucket_id)
    if bucket.employee_id != employee.id or bucket.kind not in staff.START_KINDS:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    await staff.delete_start_bucket(db, employee, bucket, actor=auth.user, request=request)
    await db.commit()
    response = RedirectResponse(_url(employee) + "#soldes", status_code=303)
    set_flash(response, _("Start balance deleted."))
    return response
