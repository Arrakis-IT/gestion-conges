# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Arrakis panel (superadmin): clinics, their administrator, suspension.

No route here reads employee data: only the aggregates of app/services/clinics.py.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from app.dependencies import AppSettings, DbSession, SuperadminAuth, require_superadmin
from app.i18n import gettext as _
from app.models import Clinic
from app.repositories.scope import get_or_404
from app.services import clinics
from app.services.auth import send_invitation
from app.services.mail import MailSender, get_mail_sender
from app.templating import render, set_flash

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_superadmin)])

Mailer = Annotated[MailSender, Depends(get_mail_sender)]
NameField = Annotated[str, Form(min_length=2, max_length=200)]
EmailField = Annotated[
    str, Form(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
]


def _clinic_url(clinic: Clinic) -> str:
    return f"/admin/cabinets/{clinic.id}"


def _email_taken() -> str:
    return _("This email address is already used by an account.")


def _invitation_flash(response: Response, sent: bool, success: str) -> None:
    if sent:
        set_flash(response, success)
    else:
        set_flash(
            response,
            _("The invitation email could not be sent. Try again with “Resend the invitation”."),
            "error",
        )


@router.get("")
async def clinics_page(request: Request, auth: SuperadminAuth, db: DbSession) -> Response:
    """Every clinic: status, administrator, number of employees, last activity."""
    return render(request, "admin/clinics.html", {"rows": await clinics.list_summaries(db)})


@router.post("/cabinets")
async def create_clinic(
    request: Request,
    auth: SuperadminAuth,
    db: DbSession,
    settings: AppSettings,
    mailer: Mailer,
    name: NameField,
    admin_name: NameField,
    admin_email: EmailField,
) -> Response:
    """Create a clinic and invite its administrator."""
    try:
        clinic, sent = await clinics.create_clinic(
            db,
            name=name,
            admin_name=admin_name,
            admin_email=admin_email,
            actor=auth.user,
            settings=settings,
            request=request,
            mailer=mailer,
        )
    except clinics.EmailTakenError:
        context = {
            "rows": await clinics.list_summaries(db),
            "error": _email_taken(),
            "form": {"name": name, "admin_name": admin_name, "admin_email": admin_email},
        }
        return render(request, "admin/clinics.html", context, 400)
    await db.commit()
    response = RedirectResponse(_clinic_url(clinic), status_code=303)
    _invitation_flash(response, sent, _("Clinic created. The invitation has been sent."))
    return response


async def _clinic_page(
    request: Request,
    db: DbSession,
    clinic: Clinic,
    extra: dict[str, object] | None = None,
    status_code: int = 200,
) -> Response:
    summary = (await clinics.list_summaries(db, clinic.id))[0]
    return render(request, "admin/clinic.html", {"row": summary, **(extra or {})}, status_code)


@router.get("/cabinets/{clinic_id}")
async def clinic_page(
    request: Request, clinic_id: str, auth: SuperadminAuth, db: DbSession
) -> Response:
    """One clinic: administrator and actions."""
    return await _clinic_page(request, db, await get_or_404(db, Clinic, clinic_id))


@router.post("/cabinets/{clinic_id}/suspendre")
async def suspend_clinic(
    request: Request, clinic_id: str, auth: SuperadminAuth, db: DbSession
) -> Response:
    """Suspend: nobody of the clinic can log in any more; data is kept."""
    clinic = await get_or_404(db, Clinic, clinic_id)
    await clinics.suspend(db, clinic, auth.user, request)
    await db.commit()
    response = RedirectResponse(_clinic_url(clinic), status_code=303)
    set_flash(response, _("Clinic suspended."))
    return response


@router.post("/cabinets/{clinic_id}/reactiver")
async def reactivate_clinic(
    request: Request, clinic_id: str, auth: SuperadminAuth, db: DbSession
) -> Response:
    """Lift the suspension."""
    clinic = await get_or_404(db, Clinic, clinic_id)
    clinics.reactivate(db, clinic, auth.user, request)
    await db.commit()
    response = RedirectResponse(_clinic_url(clinic), status_code=303)
    set_flash(response, _("Clinic reactivated."))
    return response


@router.post("/cabinets/{clinic_id}/administrateur")
async def replace_admin(
    request: Request,
    clinic_id: str,
    auth: SuperadminAuth,
    db: DbSession,
    settings: AppSettings,
    mailer: Mailer,
    full_name: NameField,
    email: EmailField,
) -> Response:
    """Replace the administrator: the previous one is deactivated, the new one invited."""
    clinic = await get_or_404(db, Clinic, clinic_id)
    try:
        _admin, sent = await clinics.replace_admin(
            db,
            clinic,
            full_name=full_name,
            email=email,
            actor=auth.user,
            settings=settings,
            request=request,
            mailer=mailer,
        )
    except clinics.EmailTakenError:
        context: dict[str, object] = {
            "error": _email_taken(),
            "form": {"full_name": full_name, "email": email},
        }
        return await _clinic_page(request, db, clinic, context, 400)
    await db.commit()
    response = RedirectResponse(_clinic_url(clinic), status_code=303)
    _invitation_flash(response, sent, _("Administrator replaced. The invitation has been sent."))
    return response


@router.post("/cabinets/{clinic_id}/invitation")
async def resend_invitation(
    request: Request,
    clinic_id: str,
    auth: SuperadminAuth,
    db: DbSession,
    settings: AppSettings,
    mailer: Mailer,
) -> Response:
    """Send a new invitation to an administrator who has not chosen a password yet (the
    previous link stops working)."""
    clinic = await get_or_404(db, Clinic, clinic_id)
    admin = await clinics.active_admin(db, clinic.id)
    response = RedirectResponse(_clinic_url(clinic), status_code=303)
    if admin is None or admin.password_hash is not None:
        set_flash(response, _("This administrator has already activated their account."), "error")
        return response
    sent = await send_invitation(db, admin, settings, request, mailer, actor=auth.user)
    await db.commit()
    _invitation_flash(response, sent, _("The invitation has been sent again."))
    return response
