# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Login (with the superadmin's TOTP step), logout, emailed links and CGU acceptance."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from app.config import Settings
from app.dependencies import (
    TERMS_ACCEPTANCE_PATH,
    AppSettings,
    CurrentAuth,
    DbSession,
    OptionalAuth,
    safe_next_url,
)
from app.engine.enums import TokenPurpose
from app.i18n import gettext as _
from app.middleware.rate_limit import limiter, login_limit, reset_limit
from app.models import User
from app.services import audit, terms, totp
from app.services.auth import (
    MFA_COOKIE_NAME,
    MFA_MAX_AGE_SECONDS,
    SESSION_COOKIE_NAME,
    NewSession,
    authenticate,
    consume_token,
    create_session,
    encode_mfa_cookie,
    find_valid_token,
    is_account_locked,
    login_error,
    record_login,
    register_failure,
    request_password_reset,
    resolve_mfa_cookie,
    revoke_session,
    set_password,
)
from app.services.mail import MailSender, get_mail_sender
from app.services.security import PASSWORD_MAX_LENGTH, validate_new_password
from app.services.turnstile import FORM_FIELD as TURNSTILE_FIELD
from app.services.turnstile import TurnstileVerifier, get_turnstile_verifier
from app.templating import render, set_flash
from app.timeutils import now_utc

router = APIRouter(tags=["auth"])

Turnstile = Annotated[TurnstileVerifier, Depends(get_turnstile_verifier)]
Mailer = Annotated[MailSender, Depends(get_mail_sender)]
EmailField = Annotated[str, Form(max_length=254)]
PasswordField = Annotated[str, Form(max_length=PASSWORD_MAX_LENGTH)]
TurnstileField = Annotated[str | None, Form(alias=TURNSTILE_FIELD, max_length=4096)]
CodeField = Annotated[str, Form(max_length=32)]

LOGIN_TEMPLATE = "auth/login.html"
TOTP_PATH = "/login/totp"
TOTP_SETUP_PATH = "/login/totp/configuration"
TOTP_QR_PATH = f"{TOTP_SETUP_PATH}/qr.svg"


def _turnstile_error() -> str:
    return _("The anti-robot check failed. Please try again.")


def _cookie(response: Response, name: str, value: str, max_age: int, settings: Settings) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        path="/",
    )


def set_session_cookie(response: Response, session: NewSession, settings: Settings) -> None:
    """Attach the signed session cookie (HttpOnly, Secure, SameSite=Lax)."""
    _cookie(response, SESSION_COOKIE_NAME, session.cookie, session.max_age, settings)


def _home_for(user: User) -> str:
    return "/admin" if user.is_superadmin else "/"


# --- Login ------------------------------------------------------------------------------


@router.get("/login")
async def login_page(request: Request, auth: OptionalAuth, next: str = "/") -> Response:
    """Login form; an authenticated user goes straight on."""
    if auth is not None:
        return RedirectResponse(safe_next_url(next, _home_for(auth.user)), status_code=303)
    return render(request, LOGIN_TEMPLATE, {"next": safe_next_url(next)})


@router.post("/login")
@limiter.limit(login_limit)
async def login(
    request: Request,
    email: EmailField,
    password: PasswordField,
    db: DbSession,
    settings: AppSettings,
    turnstile: Turnstile,
    auth: OptionalAuth,
    turnstile_token: TurnstileField = None,
    next: Annotated[str, Form(max_length=2000)] = "/",
) -> Response:
    """Password step. Clinic users get their session; a superadmin goes on to TOTP."""
    next_path = safe_next_url(next)
    context = {"next": next_path, "email": email}
    client = request.client.host if request.client else None
    if not await turnstile.verify(turnstile_token, client):
        return render(request, LOGIN_TEMPLATE, context | {"error": _turnstile_error()}, 400)

    result = await authenticate(db, email, password, settings, request)
    if result.user is None:
        await db.commit()  # keep the audit trail of the failure
        return render(request, LOGIN_TEMPLATE, context | {"error": result.error}, 401)
    user = result.user

    if user.is_superadmin:
        await db.commit()
        target = TOTP_PATH if user.totp_enabled_at else TOTP_SETUP_PATH
        response = RedirectResponse(target, status_code=303)
        _cookie(
            response,
            MFA_COOKIE_NAME,
            encode_mfa_cookie(settings, user),
            MFA_MAX_AGE_SECONDS,
            settings,
        )
        return response

    # Session rotation: drop any session the browser already had.
    if auth is not None:
        await revoke_session(db, auth.session.id)
    record_login(db, user, request, method="password")
    session = await create_session(db, user, settings, request)
    await db.commit()
    response = RedirectResponse(next_path, status_code=303)
    set_session_cookie(response, session, settings)
    return response


# --- Superadmin second factor -----------------------------------------------------------


async def _mfa_user(request: Request, db: DbSession, settings: Settings) -> User | None:
    return await resolve_mfa_cookie(db, settings, request.cookies.get(MFA_COOKIE_NAME))


def _back_to_login() -> Response:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(MFA_COOKIE_NAME, path="/")
    return response


async def _finish_superadmin_login(
    request: Request,
    db: DbSession,
    settings: Settings,
    user: User,
    auth: OptionalAuth,
    *,
    method: str,
    response: Response,
) -> Response:
    if auth is not None:
        await revoke_session(db, auth.session.id)
    record_login(db, user, request, method=method)
    session = await create_session(db, user, settings, request)
    await db.commit()
    set_session_cookie(response, session, settings)
    response.delete_cookie(MFA_COOKIE_NAME, path="/")
    return response


@router.get(TOTP_PATH)
async def totp_page(request: Request, db: DbSession, settings: AppSettings) -> Response:
    """Code from the authenticator app (or a recovery code)."""
    user = await _mfa_user(request, db, settings)
    if user is None:
        return _back_to_login()
    if user.totp_enabled_at is None:
        return RedirectResponse(TOTP_SETUP_PATH, status_code=303)
    return render(request, "auth/totp.html")


@router.post(TOTP_PATH)
@limiter.limit(login_limit)
async def totp_submit(
    request: Request,
    code: CodeField,
    db: DbSession,
    settings: AppSettings,
    auth: OptionalAuth,
) -> Response:
    """Check the TOTP or recovery code and open the 12-hour session."""
    user = await _mfa_user(request, db, settings)
    if user is None:
        return _back_to_login()
    if user.totp_enabled_at is None:
        return RedirectResponse(TOTP_SETUP_PATH, status_code=303)
    if await is_account_locked(db, user.id, settings):
        return render(request, "auth/totp.html", {"error": login_error()}, 401)

    method = "totp"
    if totp.looks_like_recovery_code(code):
        method = "recovery_code"
        ok = await totp.use_recovery_code(db, user, code, settings)
    else:
        ok = totp.verify_code(user, code, settings)
    if not ok:
        await register_failure(db, user, settings, request, f"bad_{method}")
        await db.commit()
        return render(request, "auth/totp.html", {"error": _("Invalid code.")}, 401)

    response = RedirectResponse("/admin", status_code=303)
    if method == "recovery_code":
        remaining = await totp.remaining_recovery_codes(db, user.id)
        audit.record(
            db, "recovery_code_used", actor=user, meta={"remaining": remaining}, request=request
        )
        set_flash(
            response,
            _(
                "Recovery code used. %(count)s codes left: generate new ones from your account.",
                count=remaining,
            ),
            "warn",
        )
    return await _finish_superadmin_login(
        request, db, settings, user, auth, method=method, response=response
    )


def _setup_context(user: User, settings: Settings) -> dict[str, str]:
    return {"secret": totp.pending_secret(user, settings) or "", "qr_url": TOTP_QR_PATH}


@router.get(TOTP_SETUP_PATH)
async def totp_setup_page(request: Request, db: DbSession, settings: AppSettings) -> Response:
    """First login of a superadmin: enrol the authenticator app (mandatory)."""
    user = await _mfa_user(request, db, settings)
    if user is None:
        return _back_to_login()
    if user.totp_enabled_at is not None:
        return RedirectResponse(TOTP_PATH, status_code=303)
    if totp.pending_secret(user, settings) is None:
        totp.start_enrolment(user, settings)
        await db.commit()
    return render(request, "auth/totp_setup.html", _setup_context(user, settings))


@router.get(TOTP_QR_PATH)
async def totp_setup_qr(request: Request, db: DbSession, settings: AppSettings) -> Response:
    """QR code of the enrolment being set up (same origin; never cached: it holds the
    secret). Only during the enrolment of the superadmin who passed the password step."""
    user = await _mfa_user(request, db, settings)
    secret = totp.pending_secret(user, settings) if user else None
    if user is None or user.totp_enabled_at is not None or secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return Response(
        totp.qr_svg(totp.provisioning_uri(user, secret)),
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store"},
    )


@router.post(TOTP_SETUP_PATH)
@limiter.limit(login_limit)
async def totp_setup_submit(
    request: Request,
    code: CodeField,
    db: DbSession,
    settings: AppSettings,
    auth: OptionalAuth,
) -> Response:
    """Enable TOTP with a first valid code, show the recovery codes once, open the session."""
    user = await _mfa_user(request, db, settings)
    if user is None:
        return _back_to_login()
    if user.totp_enabled_at is not None:
        return RedirectResponse(TOTP_PATH, status_code=303)
    if not totp.verify_code(user, code, settings):
        await register_failure(db, user, settings, request, "bad_totp_setup")
        await db.commit()
        context = _setup_context(user, settings)
        return render(request, "auth/totp_setup.html", context | {"error": _("Invalid code.")}, 400)
    user.totp_enabled_at = now_utc()
    codes = await totp.regenerate_recovery_codes(db, user, settings)
    audit.record(
        db, "totp_enabled", actor=user, target_type="user", target_id=user.id, request=request
    )
    response = render(
        request, "auth/recovery_codes.html", {"codes": codes, "continue_url": "/admin"}
    )
    return await _finish_superadmin_login(
        request, db, settings, user, auth, method="totp_setup", response=response
    )


# --- Logout -----------------------------------------------------------------------------


@router.post("/logout")
async def logout(request: Request, db: DbSession, auth: OptionalAuth) -> Response:
    """Revoke the current session and clear the cookie."""
    if auth is not None:
        await revoke_session(db, auth.session.id)
        audit.record(db, "logout", actor=auth.user, target_type="user", target_id=auth.user.id)
        await db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response


# --- Password reset request -------------------------------------------------------------


@router.get("/mot-de-passe-oublie")
async def reset_request_page(request: Request) -> Response:
    """Form asking for the account email."""
    return render(request, "auth/reset_request.html")


@router.post("/mot-de-passe-oublie")
@limiter.limit(reset_limit)
async def reset_request(
    request: Request,
    email: EmailField,
    db: DbSession,
    settings: AppSettings,
    turnstile: Turnstile,
    mailer: Mailer,
    turnstile_token: TurnstileField = None,
) -> Response:
    """Send a link if possible. The answer is the same whether the account exists or not."""
    client = request.client.host if request.client else None
    if not await turnstile.verify(turnstile_token, client):
        context = {"error": _turnstile_error(), "email": email}
        return render(request, "auth/reset_request.html", context, 400)
    await request_password_reset(db, email, settings, request, mailer)
    await db.commit()
    return render(request, "auth/reset_sent.html")


# --- Emailed links: the GET shows a form, only the POST consumes the token -------------------


def _link_context(purpose: TokenPurpose, token: str) -> dict[str, object]:
    path = "/invitation" if purpose == TokenPurpose.INVITATION else "/reinitialisation"
    return {"invitation": purpose == TokenPurpose.INVITATION, "action": f"{path}/{token}"}


async def _link_form(
    request: Request, db: DbSession, purpose: TokenPurpose, token: str
) -> Response:
    context = _link_context(purpose, token)
    if await find_valid_token(db, token, purpose) is None:
        return render(request, "auth/link_invalid.html", context, 400)
    return render(request, "auth/password_link.html", context)


async def _link_submit(
    request: Request,
    db: DbSession,
    purpose: TokenPurpose,
    token: str,
    password: str,
    password_confirm: str,
    accept_terms: bool,
) -> Response:
    context = _link_context(purpose, token)
    found = await find_valid_token(db, token, purpose)
    if found is None:
        return render(request, "auth/link_invalid.html", context, 400)
    auth_token, user = found
    is_invitation = purpose == TokenPurpose.INVITATION
    error = validate_new_password(password, password_confirm, user.email)
    if error is None and is_invitation and not accept_terms:
        error = _("You must accept the terms of use to continue.")
    if error:
        return render(request, "auth/password_link.html", context | {"error": error}, 400)
    if not await consume_token(db, auth_token):
        return render(request, "auth/link_invalid.html", context, 400)
    await set_password(db, user, password, request, via=purpose.value)
    if is_invitation:
        terms.accept(db, user, request)
    await db.commit()
    response = RedirectResponse("/login", status_code=303)
    message = (
        _("Your password is saved. You can now log in.")
        if is_invitation
        else _("Your password has been changed. You can now log in.")
    )
    set_flash(response, message)
    return response


@router.get("/invitation/{token}")
async def invitation_form(request: Request, token: str, db: DbSession) -> Response:
    """First password form of an invited user (the link is not consumed by opening it)."""
    return await _link_form(request, db, TokenPurpose.INVITATION, token)


@router.post("/invitation/{token}")
async def invitation_submit(
    request: Request,
    token: str,
    password: PasswordField,
    password_confirm: PasswordField,
    db: DbSession,
    accept_terms: Annotated[bool, Form()] = False,
) -> Response:
    """Consume the invitation, set the first password and record the CGU acceptance."""
    return await _link_submit(
        request, db, TokenPurpose.INVITATION, token, password, password_confirm, accept_terms
    )


@router.get("/reinitialisation/{token}")
async def reset_form(request: Request, token: str, db: DbSession) -> Response:
    """New password form (the link is not consumed by opening it)."""
    return await _link_form(request, db, TokenPurpose.RESET, token)


@router.post("/reinitialisation/{token}")
async def reset_submit(
    request: Request,
    token: str,
    password: PasswordField,
    password_confirm: PasswordField,
    db: DbSession,
) -> Response:
    """Consume the link and set the new password (every session is closed)."""
    return await _link_submit(
        request, db, TokenPurpose.RESET, token, password, password_confirm, False
    )


# --- CGU acceptance (version changed since the last acceptance) -------------------------------


@router.get(TERMS_ACCEPTANCE_PATH)
async def terms_page(request: Request, auth: CurrentAuth) -> Response:
    """Ask for the acceptance of the current CGU version."""
    if not terms.needs_acceptance(auth.user):
        return RedirectResponse(_home_for(auth.user), status_code=303)
    return render(request, "auth/accept_terms.html", {"terms_pending": True})


@router.post(TERMS_ACCEPTANCE_PATH)
async def terms_submit(
    request: Request,
    auth: CurrentAuth,
    db: DbSession,
    accept_terms: Annotated[bool, Form()] = False,
) -> Response:
    """Record the acceptance (version and date)."""
    if not terms.needs_acceptance(auth.user):
        return RedirectResponse(_home_for(auth.user), status_code=303)
    if not accept_terms:
        context = {
            "terms_pending": True,
            "error": _("You must accept the terms of use to continue."),
        }
        return render(request, "auth/accept_terms.html", context, 400)
    terms.accept(db, auth.user, request)
    await db.commit()
    return RedirectResponse("/", status_code=303)
