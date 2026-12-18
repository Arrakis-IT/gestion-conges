# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Login, account lock, rate limits, sessions (lifetime per role, revocation)."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.engine.enums import Role
from app.models import AuditLog, UserSession
from app.services.auth import SESSION_COOKIE_NAME
from app.timeutils import now_utc
from tests.conftest import DEFAULT_PASSWORD, post_form
from tests.factories import make_clinic, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")


async def _login(client, email, password=DEFAULT_PASSWORD, **extra):
    return await post_form(client, "/login", {"email": email, "password": password, **extra})


async def _sessions(db, user_id):
    return (await db.scalars(select(UserSession).where(UserSession.user_id == user_id))).all()


@pytest.mark.parametrize(
    ("role", "lifetime"),
    [(Role.EMPLOYEE, timedelta(days=90)), (Role.ADMIN, timedelta(days=30))],
)
async def test_login_creates_session_with_role_lifetime(client, db, role, lifetime):
    clinic = await make_clinic(db)
    user = await make_user(db, role=role, clinic=clinic)
    await db.commit()
    response = await _login(client, user.email.upper())  # email is case-insensitive
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert f"{SESSION_COOKIE_NAME}=" in cookie
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    [session] = await _sessions(db, user.id)
    assert abs(session.expires_at - now_utc() - lifetime) < timedelta(minutes=1)
    # Only the hash of the token is stored.
    assert session.token_hash not in cookie
    home = await client.get("/")
    assert home.status_code == 200


async def test_secure_cookie_flag_follows_settings(client, db, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_cookie_secure", True)
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await db.commit()
    response = await _login(client, user.email)
    assert "Secure" in response.headers["set-cookie"]


async def test_wrong_password_unknown_email_and_suspended_clinic_look_the_same(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    suspended = await make_clinic(db)
    suspended.suspended_at = now_utc()
    other = await make_user(db, clinic=suspended)
    await db.commit()
    responses = [
        await _login(client, user.email, "wrong-password-123"),
        await _login(client, "nobody@example.test"),
        await _login(client, other.email),
    ]
    assert {r.status_code for r in responses} == {401}
    assert all("Identifiants invalides" in r.text for r in responses)
    # No email or name in the audit trail of an unknown email.
    entry = await db.scalar(select(AuditLog).where(AuditLog.user_id.is_(None)))
    assert entry is not None and entry.meta == {"reason": "unknown_email"}


async def test_account_locks_after_repeated_failures(client, db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_login_per_minute", 1000)
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await db.commit()
    for _ in range(settings.login_lock_threshold):
        assert (await _login(client, user.email, "wrong-password-123")).status_code == 401
    # Even the right password is refused while locked.
    assert (await _login(client, user.email)).status_code == 401
    locks = await db.scalar(
        select(func.count(AuditLog.id)).where(
            AuditLog.user_id == user.id, AuditLog.action == "account_locked"
        )
    )
    assert locks == 1


async def test_login_rate_limited_per_ip(client, db):
    limit = get_settings().rate_limit_login_per_minute
    for _ in range(limit):
        await _login(client, "nobody@example.test")
    response = await _login(client, "nobody@example.test")
    assert response.status_code == 429


async def test_turnstile_failure_refuses_login(client, db, turnstile):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await db.commit()
    turnstile.accept = False
    response = await _login(client, user.email)
    assert response.status_code == 400
    assert not await _sessions(db, user.id)


async def test_open_redirect_refused(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await db.commit()
    response = await _login(client, user.email, next="//evil.example/x")
    assert response.headers["location"] == "/"


async def test_logout_revokes_session(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await sign_in(client, db, user)
    assert (await client.get("/")).status_code == 200
    await post_form(client, "/logout")
    assert not await _sessions(db, user.id)


async def test_expired_session_is_refused(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await sign_in(client, db, user)
    [session] = await _sessions(db, user.id)
    session.expires_at = now_utc() - timedelta(seconds=1)
    await db.commit()
    assert (await client.get("/")).status_code == 303


async def test_tampered_cookie_is_refused(client, db):
    client.cookies.set(SESSION_COOKIE_NAME, "forged.value")
    assert (await client.get("/")).status_code == 303


async def test_password_change_closes_other_sessions(client, db, app):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    other_device = await _login_elsewhere(db, user)
    await sign_in(client, db, user)
    new = "another-long-passphrase"
    response = await post_form(
        client,
        "/compte/mot-de-passe",
        {"current_password": DEFAULT_PASSWORD, "password": new, "password_confirm": new},
    )
    assert response.status_code == 303
    remaining = {s.id for s in await _sessions(db, user.id)}
    assert other_device not in remaining
    assert len(remaining) == 1  # the current one
    assert (await client.get("/compte")).status_code == 200


async def test_password_change_requires_current_password(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await sign_in(client, db, user)
    new = "another-long-passphrase"
    response = await post_form(
        client,
        "/compte/mot-de-passe",
        {"current_password": "wrong-password", "password": new, "password_confirm": new},
    )
    assert response.status_code == 400


async def test_close_all_sessions(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await _login_elsewhere(db, user)
    await sign_in(client, db, user)
    response = await post_form(client, "/compte/sessions/fermer-tout")
    assert response.headers["location"] == "/login"
    assert not await _sessions(db, user.id)


async def test_close_one_own_session(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    other = await _login_elsewhere(db, user)
    await sign_in(client, db, user)
    response = await post_form(client, f"/compte/sessions/{other}/fermer")
    assert response.status_code == 303
    assert other not in {s.id for s in await _sessions(db, user.id)}


async def test_deactivated_user_loses_access(client, db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic)
    await sign_in(client, db, user)
    user.active = False
    await db.commit()
    assert (await client.get("/")).status_code == 303


async def test_superadmin_is_sent_to_panel_and_clinic_users_get_404_there(client, db):
    clinic = await make_clinic(db)
    employee = await make_user(db, clinic=clinic)
    await sign_in(client, db, employee)
    assert (await client.get("/admin")).status_code == 404
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    response = await client.get("/")
    assert response.headers["location"] == "/admin"


async def _login_elsewhere(db, user):
    from app.services.auth import create_session

    session = await create_session(db, user, get_settings())
    await db.commit()
    return session.row.id
