# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Account page of every user: password, open sessions, recovery codes (superadmin)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from starlette.responses import Response

from app.dependencies import AppSettings, CurrentAuth, DbSession
from app.i18n import gettext as _
from app.models import UserSession
from app.services import audit, totp
from app.services.auth import (
    SESSION_COOKIE_NAME,
    revoke_session,
    revoke_user_sessions,
    set_password,
)
from app.services.security import PASSWORD_MAX_LENGTH, validate_new_password, verify_password
from app.templating import render, set_flash
from app.timeutils import now_utc

router = APIRouter(prefix="/compte", tags=["account"])

PasswordField = Annotated[str, Form(max_length=PASSWORD_MAX_LENGTH)]
ACCOUNT_PATH = "/compte"


async def _page(
    request: Request,
    auth: CurrentAuth,
    db: DbSession,
    extra: dict[str, object] | None = None,
    status_code: int = 200,
) -> Response:
    sessions = (
        await db.scalars(
            select(UserSession)
            .where(UserSession.user_id == auth.user.id, UserSession.expires_at > now_utc())
            .order_by(UserSession.created_at.desc())
        )
    ).all()
    context: dict[str, object] = {
        "sessions": sessions,
        "current_session_id": auth.session.id,
        "recovery_left": (
            await totp.remaining_recovery_codes(db, auth.user.id)
            if auth.user.is_superadmin
            else None
        ),
    }
    context.update(extra or {})
    return render(request, "account/settings.html", context, status_code)


@router.get("")
async def account_page(request: Request, auth: CurrentAuth, db: DbSession) -> Response:
    """Password change, sessions, recovery codes."""
    return await _page(request, auth, db)


@router.post("/mot-de-passe")
async def change_password(
    request: Request,
    auth: CurrentAuth,
    db: DbSession,
    current_password: PasswordField,
    password: PasswordField,
    password_confirm: PasswordField,
) -> Response:
    """Change the password; every other session is closed."""
    if not verify_password(auth.user.password_hash, current_password):
        error = _("The current password is incorrect.")
        return await _page(request, auth, db, {"password_error": error}, 400)
    error_message = validate_new_password(password, password_confirm, auth.user.email)
    if error_message:
        return await _page(request, auth, db, {"password_error": error_message}, 400)
    await set_password(db, auth.user, password, request, via="self", keep_session=auth.session.id)
    await db.commit()
    response = RedirectResponse(ACCOUNT_PATH, status_code=303)
    set_flash(response, _("Password changed. Your other sessions have been closed."))
    return response


@router.post("/sessions/{session_id}/fermer")
async def close_session(
    request: Request, session_id: str, auth: CurrentAuth, db: DbSession
) -> Response:
    """Close one of the user's own sessions (any other id: 404)."""
    try:
        parsed = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    target = await db.scalar(
        select(UserSession).where(UserSession.id == parsed, UserSession.user_id == auth.user.id)
    )
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    await revoke_session(db, target.id)
    audit.record(db, "session_closed", actor=auth.user, target_type="session", target_id=target.id)
    await db.commit()
    if target.id == auth.session.id:
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE_NAME, path="/")
        return response
    response = RedirectResponse(ACCOUNT_PATH, status_code=303)
    set_flash(response, _("Session closed."))
    return response


@router.post("/sessions/fermer-tout")
async def close_all_sessions(request: Request, auth: CurrentAuth, db: DbSession) -> Response:
    """Close every session of the user, this one included."""
    await revoke_user_sessions(db, auth.user.id)
    audit.record(
        db, "sessions_closed_all", actor=auth.user, target_type="user", target_id=auth.user.id
    )
    await db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    set_flash(response, _("All your sessions have been closed."))
    return response


@router.post("/codes-de-recuperation")
async def new_recovery_codes(
    request: Request,
    auth: CurrentAuth,
    db: DbSession,
    settings: AppSettings,
    code: Annotated[str, Form(max_length=32)],
) -> Response:
    """Superadmin: replace the recovery codes (a current TOTP code is required)."""
    if not auth.user.is_superadmin:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if not totp.verify_code(auth.user, code, settings):
        await db.commit()
        return await _page(request, auth, db, {"codes_error": _("Invalid code.")}, 400)
    codes = await totp.regenerate_recovery_codes(db, auth.user, settings)
    audit.record(db, "recovery_codes_regenerated", actor=auth.user, request=request)
    await db.commit()
    return render(
        request, "auth/recovery_codes.html", {"codes": codes, "continue_url": ACCOUNT_PATH}
    )
