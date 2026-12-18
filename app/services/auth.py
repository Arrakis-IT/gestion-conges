# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Authentication: login with account lock, server-side sessions, single-use links.

Sessions
--------
The browser holds a signed cookie (itsdangerous) wrapping a random 256-bit token; the
database stores only its SHA-256 hash (`session` table), so sessions are revocable: logout,
"close all sessions", password change, deactivation and clinic suspension end them at once.
Lifetime per role: SESSION_DAYS_EMPLOYEE, SESSION_DAYS_ADMIN, SESSION_HOURS_SUPERADMIN.

Account lock
------------
After LOGIN_LOCK_THRESHOLD failed attempts (password or TOTP) within LOGIN_LOCK_MINUTES, an
`account_locked` audit entry is written and the account refuses logins for
LOGIN_LOCK_MINUTES. Counting restarts after a lock or a success. Per-IP limits are applied
by the routes (slowapi).

Single-use links (invitation, password reset)
---------------------------------------------
Only the SHA-256 hash of the token is stored. Opening the link (GET) only checks it; the
token is consumed by the POST of the form, so mail scanners following links cannot spend
it. Issuing a link invalidates the user's previous unused links. Emails carrying a link are
sent directly, never stored in the outbox (the raw token would sit in the database).
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import Request
from itsdangerous import BadSignature, URLSafeSerializer, URLSafeTimedSerializer
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.engine.enums import Role, TokenPurpose
from app.i18n import gettext as _
from app.models import AuditLog, AuthToken, Clinic, User, UserSession
from app.services import audit
from app.services.mail import MailSender, OutgoingEmail
from app.services.security import (
    derive_key,
    dummy_verify,
    generate_token,
    hash_password,
    hash_token,
    needs_rehash,
    verify_password,
)
from app.templating import render_email
from app.timeutils import now_utc

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "gc_session"
# Between the password and the TOTP step of a superadmin login (signed, short-lived).
MFA_COOKIE_NAME = "gc_mfa"
MFA_MAX_AGE_SECONDS = 5 * 60
USER_AGENT_MAX = 300
# last_seen_at ("last activity" in the Arrakis panel) is written at most this often.
LAST_SEEN_RESOLUTION = timedelta(minutes=5)


def login_error() -> str:
    """Same message for every refusal (unknown email, bad password, lock, suspension)."""
    return _("Invalid credentials or account temporarily locked.")


# --- Sessions --------------------------------------------------------------------------


def _cookie_serializer(settings: Settings) -> URLSafeSerializer:
    key = derive_key(settings.app_secret_key.get_secret_value(), "session-cookie")
    return URLSafeSerializer(key, salt="session")


def decode_session_cookie(settings: Settings, cookie: str) -> str | None:
    """Raw token if the cookie signature is valid, else None."""
    try:
        token = _cookie_serializer(settings).loads(cookie)
    except BadSignature:
        return None
    return token if isinstance(token, str) else None


def session_lifetime(user: User, settings: Settings) -> timedelta:
    """Session lifetime of the user's role."""
    if user.role == Role.SUPERADMIN:
        return timedelta(hours=settings.session_hours_superadmin)
    if user.role == Role.ADMIN:
        return timedelta(days=settings.session_days_admin)
    return timedelta(days=settings.session_days_employee)


@dataclass(frozen=True)
class NewSession:
    """A session just created: the database row and the signed cookie value."""

    row: UserSession
    cookie: str
    max_age: int


async def create_session(
    db: AsyncSession, user: User, settings: Settings, request: Request | None = None
) -> NewSession:
    """Create a session for `user`. Caller commits."""
    token = generate_token()
    lifetime = session_lifetime(user, settings)
    row = UserSession(
        token_hash=hash_token(token),
        user_id=user.id,
        expires_at=now_utc() + lifetime,
        ip_address=request.client.host if request and request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:USER_AGENT_MAX] or None
        if request
        else None,
    )
    db.add(row)
    await db.flush()
    cookie = _cookie_serializer(settings).dumps(token)
    return NewSession(row, cookie, int(lifetime.total_seconds()))


def is_user_allowed(user: User, clinic: Clinic | None) -> bool:
    """Active account and, for clinic users, a clinic that is not suspended."""
    if not user.active:
        return False
    if user.is_superadmin:
        return True
    return clinic is not None and clinic.is_active


async def resolve_session(
    db: AsyncSession, settings: Settings, cookie: str | None
) -> tuple[UserSession, User, Clinic | None] | None:
    """(session, user, clinic) for a valid, unexpired session of an allowed user."""
    if not cookie:
        return None
    token = decode_session_cookie(settings, cookie)
    if token is None:
        return None
    stmt = (
        select(UserSession, User, Clinic)
        .join(User, User.id == UserSession.user_id)
        .outerjoin(Clinic, Clinic.id == User.clinic_id)
        .where(UserSession.token_hash == hash_token(token), UserSession.expires_at > now_utc())
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    session, user, clinic = row
    if not is_user_allowed(user, clinic):
        return None
    return session, user, clinic


async def touch_last_seen(db: AsyncSession, user: User) -> bool:
    """Record activity (throttled). Returns True when something was written."""
    now = now_utc()
    if user.last_seen_at is not None and now - user.last_seen_at < LAST_SEEN_RESOLUTION:
        return False
    user.last_seen_at = now
    return True


async def revoke_session(db: AsyncSession, session_id: uuid.UUID) -> None:
    """Delete one session (logout)."""
    await db.execute(delete(UserSession).where(UserSession.id == session_id))


async def revoke_user_sessions(
    db: AsyncSession, user_id: uuid.UUID, *, keep: uuid.UUID | None = None
) -> None:
    """Delete every session of a user, except `keep` (the current one) if given."""
    stmt = delete(UserSession).where(UserSession.user_id == user_id)
    if keep is not None:
        stmt = stmt.where(UserSession.id != keep)
    await db.execute(stmt)


async def revoke_clinic_sessions(db: AsyncSession, clinic_id: uuid.UUID) -> None:
    """Delete the sessions of every user of a clinic (suspension)."""
    users = select(User.id).where(User.clinic_id == clinic_id)
    await db.execute(delete(UserSession).where(UserSession.user_id.in_(users)))


# --- Pending MFA (superadmin, between password and TOTP) --------------------------------


def _mfa_serializer(settings: Settings) -> URLSafeTimedSerializer:
    key = derive_key(settings.app_secret_key.get_secret_value(), "mfa-pending")
    return URLSafeTimedSerializer(key, salt="mfa")


def encode_mfa_cookie(settings: Settings, user: User) -> str:
    """Signed proof that `user` passed the password step (valid MFA_MAX_AGE_SECONDS).

    Bound to the password hash: changing the password invalidates pending logins."""
    return _mfa_serializer(settings).dumps(
        {"u": str(user.id), "p": hash_token(user.password_hash or "")[:16]}
    )


async def resolve_mfa_cookie(
    db: AsyncSession, settings: Settings, cookie: str | None
) -> User | None:
    """Superadmin who passed the password step, or None (missing, expired, tampered)."""
    if not cookie:
        return None
    try:
        data = _mfa_serializer(settings).loads(cookie, max_age=MFA_MAX_AGE_SECONDS)
        user_id = uuid.UUID(str(data["u"]))
    except (BadSignature, KeyError, TypeError, ValueError):
        return None
    user = await db.get(User, user_id)
    if user is None or not user.is_superadmin or not user.active:
        return None
    if hash_token(user.password_hash or "")[:16] != data.get("p"):
        return None
    return user


# --- Login + account lock ---------------------------------------------------------------


@dataclass(frozen=True)
class LoginResult:
    """Outcome of the password step. `user` is set only on success."""

    user: User | None
    error: str | None = None


async def get_user_by_email(db: AsyncSession, email: str) -> tuple[User, Clinic | None] | None:
    """Account with this email (case-insensitive, CITEXT) and its clinic."""
    stmt = (
        select(User, Clinic)
        .outerjoin(Clinic, Clinic.id == User.clinic_id)
        .where(User.email == email.strip())
    )
    row = (await db.execute(stmt)).one_or_none()
    return (row[0], row[1]) if row else None


async def _last_action_time(db: AsyncSession, user_id: uuid.UUID, action: str) -> datetime | None:
    stmt = select(func.max(AuditLog.created_at)).where(
        AuditLog.user_id == user_id, AuditLog.action == action
    )
    return await db.scalar(stmt)


async def is_account_locked(db: AsyncSession, user_id: uuid.UUID, settings: Settings) -> bool:
    """True while the last `account_locked` event is younger than the lock duration."""
    locked_at = await _last_action_time(db, user_id, "account_locked")
    return locked_at is not None and locked_at > now_utc() - timedelta(
        minutes=settings.login_lock_minutes
    )


async def register_failure(
    db: AsyncSession, user: User, settings: Settings, request: Request, reason: str
) -> None:
    """Audit a failed attempt (password or TOTP) and lock the account past the threshold."""
    audit.record(
        db,
        "login_failed",
        actor=user,
        target_type="user",
        target_id=user.id,
        meta={"reason": reason},
        request=request,
    )
    await db.flush()
    candidates = [
        now_utc() - timedelta(minutes=settings.login_lock_minutes),
        await _last_action_time(db, user.id, "account_locked"),
        await _last_action_time(db, user.id, "login"),
    ]
    since = max(t for t in candidates if t is not None)
    failures = await db.scalar(
        select(func.count(AuditLog.id)).where(
            AuditLog.user_id == user.id,
            AuditLog.action == "login_failed",
            AuditLog.created_at > since,
        )
    )
    if (failures or 0) >= settings.login_lock_threshold:
        audit.record(
            db,
            "account_locked",
            actor=user,
            target_type="user",
            target_id=user.id,
            meta={"failures": failures, "minutes": settings.login_lock_minutes},
            request=request,
        )
        logger.warning("Account locked after %s failed attempts (user_id=%s)", failures, user.id)


async def authenticate(
    db: AsyncSession, email: str, password: str, settings: Settings, request: Request
) -> LoginResult:
    """Password step: credentials, lock, account state. Caller commits (audit trail)."""
    found = await get_user_by_email(db, email)
    if found is None:
        dummy_verify(password)
        # No email in the audit log either: nothing ties the attempt to a person.
        audit.record(db, "login_failed", meta={"reason": "unknown_email"}, request=request)
        logger.info("Login failed: unknown email")
        return LoginResult(None, login_error())
    user, clinic = found

    if await is_account_locked(db, user.id, settings):
        dummy_verify(password)
        audit.record(
            db,
            "login_failed",
            actor=user,
            target_type="user",
            target_id=user.id,
            meta={"reason": "locked"},
            request=request,
        )
        logger.info("Login refused: account locked (user_id=%s)", user.id)
        return LoginResult(None, login_error())

    if not verify_password(user.password_hash, password):
        await register_failure(db, user, settings, request, "bad_password")
        logger.info("Login failed: bad password (user_id=%s)", user.id)
        return LoginResult(None, login_error())

    if not is_user_allowed(user, clinic):
        await register_failure(db, user, settings, request, "inactive")
        logger.info("Login refused: inactive user or suspended clinic (user_id=%s)", user.id)
        return LoginResult(None, login_error())

    if user.password_hash and needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return LoginResult(user)


def record_login(db: AsyncSession, user: User, request: Request, *, method: str) -> None:
    """Audit a completed login (after TOTP for a superadmin). Resets the failure count."""
    user.last_login_at = now_utc()
    user.last_seen_at = user.last_login_at
    audit.record(
        db,
        "login",
        actor=user,
        target_type="user",
        target_id=user.id,
        meta={"method": method},
        request=request,
    )
    logger.info("Login success (user_id=%s)", user.id)


# --- Passwords --------------------------------------------------------------------------


async def set_password(
    db: AsyncSession,
    user: User,
    new_password: str,
    request: Request | None,
    *,
    via: str,
    keep_session: uuid.UUID | None = None,
) -> None:
    """Set a new password, close the other sessions and audit. Caller commits.

    `via`: "self" (account page, keeps the current session), "reset" or "invitation"."""
    user.password_hash = hash_password(new_password)
    await revoke_user_sessions(db, user.id, keep=keep_session)
    audit.record(
        db,
        "password_changed",
        actor=user,
        target_type="user",
        target_id=user.id,
        meta={"via": via},
        request=request,
    )


# --- Single-use links -------------------------------------------------------------------

LINK_PATHS = {TokenPurpose.INVITATION: "/invitation", TokenPurpose.RESET: "/reinitialisation"}


async def invalidate_tokens(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Mark every unused link of the user as used."""
    await db.execute(
        update(AuthToken)
        .where(AuthToken.user_id == user_id, AuthToken.used_at.is_(None))
        .values(used_at=now_utc())
    )


async def issue_token(
    db: AsyncSession, user: User, purpose: TokenPurpose, settings: Settings
) -> str:
    """Create a single-use link token (hash stored) and return the raw token. Only the most
    recent link of a user is valid."""
    await invalidate_tokens(db, user.id)
    ttl = (
        timedelta(hours=settings.invitation_ttl_hours)
        if purpose == TokenPurpose.INVITATION
        else timedelta(minutes=settings.password_reset_ttl_minutes)
    )
    token = generate_token()
    db.add(
        AuthToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=now_utc() + ttl,
        )
    )
    await db.flush()
    return token


def link_url(settings: Settings, purpose: TokenPurpose, token: str) -> str:
    """Absolute URL of an emailed link."""
    return f"{settings.app_base_url.rstrip('/')}{LINK_PATHS[purpose]}/{token}"


async def find_valid_token(
    db: AsyncSession, raw_token: str, purpose: TokenPurpose
) -> tuple[AuthToken, User] | None:
    """(token, user) if the link exists, has this purpose, is unused, unexpired and its
    user is allowed. Does not consume it."""
    if not raw_token or len(raw_token) > 128:
        return None
    stmt = (
        select(AuthToken, User, Clinic)
        .join(User, User.id == AuthToken.user_id)
        .outerjoin(Clinic, Clinic.id == User.clinic_id)
        .where(
            AuthToken.token_hash == hash_token(raw_token),
            AuthToken.purpose == purpose,
            AuthToken.used_at.is_(None),
            AuthToken.expires_at > now_utc(),
        )
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    token, user, clinic = row
    if not is_user_allowed(user, clinic):
        return None
    return token, user


async def consume_token(db: AsyncSession, token: AuthToken) -> bool:
    """Mark the link used, atomically (a concurrent POST with the same link loses)."""
    result = await db.execute(
        update(AuthToken)
        .where(AuthToken.id == token.id, AuthToken.used_at.is_(None))
        .values(used_at=now_utc())
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def _link_email(user: User, purpose: TokenPurpose, link: str, settings: Settings) -> OutgoingEmail:
    name = "invitation" if purpose == TokenPurpose.INVITATION else "password_reset"
    context = {
        "full_name": user.full_name,
        "link": link,
        "ttl_hours": settings.invitation_ttl_hours,
        "ttl_minutes": settings.password_reset_ttl_minutes,
    }
    subject = render_email(f"{name}.subject.txt", context, user.locale).strip()
    return OutgoingEmail(
        to=user.email,
        subject=subject,
        text=render_email(f"{name}.txt", context, user.locale),
        html=render_email(f"{name}.html", context, user.locale),
    )


async def send_invitation(
    db: AsyncSession,
    user: User,
    settings: Settings,
    request: Request,
    mailer: MailSender,
    *,
    actor: User,
) -> bool:
    """Email a link to choose a first password (new account, or resent).

    Returns False when the email could not be sent: the account and the token are kept and
    the invitation can be resent. Caller commits either way."""
    token = await issue_token(db, user, TokenPurpose.INVITATION, settings)
    audit.record(
        db,
        "invitation_sent",
        actor=actor,
        clinic_id=user.clinic_id,
        target_type="user",
        target_id=user.id,
        request=request,
    )
    try:
        await mailer.send(
            _link_email(
                user,
                TokenPurpose.INVITATION,
                link_url(settings, TokenPurpose.INVITATION, token),
                settings,
            )
        )
    except Exception as exc:
        logger.warning("Invitation email not sent (user_id=%s): %s", user.id, type(exc).__name__)
        audit.record(
            db,
            "invitation_failed",
            actor=actor,
            clinic_id=user.clinic_id,
            target_type="user",
            target_id=user.id,
            meta={"error": type(exc).__name__},
        )
        return False
    return True


async def request_password_reset(
    db: AsyncSession, email: str, settings: Settings, request: Request, mailer: MailSender
) -> None:
    """Email a reset link if the account exists, is allowed, has a password and is not
    throttled. The caller answers the same in every case (no account enumeration)."""
    found = await get_user_by_email(db, email)
    if found is None or not is_user_allowed(*found) or found[0].password_hash is None:
        logger.info("Password reset requested for an unknown or unusable account")
        return
    user = found[0]
    recent = await db.scalar(
        select(func.count(AuditLog.id)).where(
            AuditLog.user_id == user.id,
            AuditLog.action == "password_reset_requested",
            AuditLog.created_at > now_utc() - timedelta(hours=1),
        )
    )
    if (recent or 0) >= settings.reset_per_account_per_hour:
        audit.record(
            db, "password_reset_throttled", actor=user, target_type="user", target_id=user.id
        )
        logger.warning("Password reset throttled (user_id=%s)", user.id)
        return
    token = await issue_token(db, user, TokenPurpose.RESET, settings)
    audit.record(
        db,
        "password_reset_requested",
        actor=user,
        target_type="user",
        target_id=user.id,
        request=request,
    )
    try:
        await mailer.send(
            _link_email(
                user, TokenPurpose.RESET, link_url(settings, TokenPurpose.RESET, token), settings
            )
        )
    except Exception as exc:
        # The visitor sees the generic confirmation either way; ops see the error type.
        logger.warning(
            "Password reset email not sent (user_id=%s): %s", user.id, type(exc).__name__
        )
