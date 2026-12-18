# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic administrator: clinic settings and positions."""

from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from app.dependencies import AdminAuth, DbSession, require_admin
from app.engine.enums import HolidayMethod, PeerVisibility
from app.i18n import gettext as _
from app.labels import HOLIDAY_METHOD_LABELS, PEER_VISIBILITY_LABELS
from app.models import Position
from app.repositories.scope import get_or_404
from app.services import staff
from app.services.forms import FormError, parse_decimal, parse_int, parse_text
from app.templating import render, set_flash

router = APIRouter(tags=["clinic"], dependencies=[Depends(require_admin)])

MAX_ANNUAL_DAYS = 60
MAX_MIN_PRESENT = 99


def _settings_context(
    form: dict[str, str] | None = None, error: str | None = None
) -> dict[str, object]:
    return {
        "holiday_methods": HOLIDAY_METHOD_LABELS,
        "visibilities": PEER_VISIBILITY_LABELS,
        "form": form,
        "error": error,
    }


@router.get("/cabinet")
async def settings_page(request: Request, auth: AdminAuth) -> Response:
    """Clinic settings form."""
    return render(request, "clinic/settings.html", _settings_context())


@router.post("/cabinet")
async def save_settings(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Save the clinic settings."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        data = staff.ClinicSettingsInput(
            name=parse_text(form.get("name"), field=_("Name of the clinic"), min_length=2),
            default_annual_days=parse_decimal(
                form.get("default_annual_days"),
                field=_("Vacation days per year"),
                maximum=Decimal(MAX_ANNUAL_DAYS),
            )
            or Decimal(0),
            holiday_method=_enum(HolidayMethod, form.get("holiday_method")),
            peer_visibility=_enum(PeerVisibility, form.get("peer_visibility")),
            retention_years=parse_int(
                form.get("retention_years"), field=_("Retention period"), minimum=1, maximum=30
            )
            or 3,
        )
    except FormError as exc:
        return render(request, "clinic/settings.html", _settings_context(form, str(exc)), 400)
    clinic = auth.own_clinic
    recalculates = (
        data.default_annual_days != clinic.default_annual_days
        or data.holiday_method != clinic.holiday_method
    )
    if recalculates and form.get("confirm") != "1":
        # Balances of every year not closed are recomputed: ask for confirmation first.
        context = _settings_context(form) | {"confirm_needed": True}
        return render(request, "clinic/settings.html", context)
    staff.update_clinic(db, clinic, data, actor=auth.user, request=request)
    await db.commit()
    response = RedirectResponse("/cabinet", status_code=303)
    set_flash(response, _("Settings saved."))
    return response


def _enum[E: (HolidayMethod, PeerVisibility)](enum: type[E], raw: str | None) -> E:
    try:
        return enum(raw or "")
    except ValueError:
        raise FormError(_("Invalid choice.")) from None


# --- Positions --------------------------------------------------------------------------


async def _positions_page(
    request: Request, db: DbSession, error: str | None = None, status_code: int = 200
) -> Response:
    rows = await staff.positions_with_counts(db)
    return render(request, "clinic/positions.html", {"rows": rows, "error": error}, status_code)


@router.get("/postes")
async def positions_page(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Positions with their optional minimum staffing."""
    return await _positions_page(request, db)


def _parse_position(form: dict[str, str]) -> tuple[str, int | None]:
    name = parse_text(form.get("name"), field=_("Name of the position"), max_length=100)
    minimum = parse_int(
        form.get("min_present"),
        field=_("Minimum present"),
        minimum=0,
        maximum=MAX_MIN_PRESENT,
        required=False,
    )
    return name, minimum


@router.post("/postes")
async def create_position(request: Request, auth: AdminAuth, db: DbSession) -> Response:
    """Add a position."""
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        name, minimum = _parse_position(form)
        await staff.save_position(
            db, auth.clinic_id, None, name, minimum, actor=auth.user, request=request
        )
    except FormError as exc:
        return await _positions_page(request, db, str(exc), 400)
    await db.commit()
    response = RedirectResponse("/postes", status_code=303)
    set_flash(response, _("Position added."))
    return response


@router.post("/postes/{position_id}")
async def update_position(
    request: Request, position_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Rename a position or change its minimum."""
    position = await get_or_404(db, Position, position_id)
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        name, minimum = _parse_position(form)
        await staff.save_position(
            db, auth.clinic_id, position, name, minimum, actor=auth.user, request=request
        )
    except FormError as exc:
        await db.refresh(position)
        return await _positions_page(request, db, str(exc), 400)
    await db.commit()
    response = RedirectResponse("/postes", status_code=303)
    set_flash(response, _("Position saved."))
    return response


@router.post("/postes/{position_id}/supprimer")
async def delete_position(
    request: Request, position_id: str, auth: AdminAuth, db: DbSession
) -> Response:
    """Delete a position nobody holds."""
    position = await get_or_404(db, Position, position_id)
    try:
        await staff.delete_position(db, position, actor=auth.user, request=request)
    except FormError as exc:
        return await _positions_page(request, db, str(exc), 400)
    await db.commit()
    response = RedirectResponse("/postes", status_code=303)
    set_flash(response, _("Position deleted."))
    return response
