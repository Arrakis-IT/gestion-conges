# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Invitation and password reset links: hash only, single use, consumed by the POST only,
expiry, CGU acceptance, identical answer whether the account exists or not."""

import hashlib
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from app.config import get_settings
from app.engine.enums import Role, TokenPurpose
from app.models import AuthToken, User, UserSession
from app.services.auth import issue_token
from app.services.terms import TERMS_VERSION
from app.timeutils import now_utc
from tests.conftest import DEFAULT_PASSWORD, post_form
from tests.factories import link_from_email, make_clinic, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")

NEW_PASSWORD = "a-brand-new-passphrase"


async def _invited_admin(client, db, mailer):
    """Superadmin creates a clinic: the admin receives an invitation."""
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    response = await post_form(
        client,
        "/admin/cabinets",
        {
            "name": "Cabinet Fictif",
            "admin_name": "Admin Fictif",
            "admin_email": "admin@example.test",
        },
    )
    assert response.status_code == 303
    client.cookies.delete("gc_session")
    [email] = mailer.sent
    return email, link_from_email(email.text)


async def _token_rows(db):
    return (await db.scalars(select(AuthToken))).all()


async def test_only_the_hash_of_the_token_is_stored(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    raw = link.rsplit("/", 1)[1]
    [row] = await _token_rows(db)
    assert row.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert row.purpose == TokenPurpose.INVITATION
    assert abs(row.expires_at - now_utc() - timedelta(days=7)) < timedelta(minutes=1)
    # The raw token appears nowhere in the database.
    dump = await db.execute(
        text(
            "SELECT string_agg(t::text, ' ') FROM (SELECT * FROM auth_token) t "
            "UNION ALL SELECT string_agg(a::text, ' ') FROM audit_log a "
            "UNION ALL SELECT string_agg(o::text, ' ') FROM email_outbox o"
        )
    )
    assert all(raw not in (value or "") for (value,) in dump.all())


async def test_opening_the_link_does_not_consume_it(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    for _ in range(3):  # mail scanners, previews, the user
        page = await client.get(link)
        assert page.status_code == 200
        assert 'type="submit"' in page.text
    [row] = await _token_rows(db)
    await db.refresh(row)
    assert row.used_at is None


async def test_invitation_sets_password_records_terms_and_is_single_use(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    data = {"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD, "accept_terms": "true"}
    response = await post_form(client, link, data)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    admin = await db.scalar(select(User).where(User.email == "admin@example.test"))
    assert admin is not None
    await db.refresh(admin)
    assert admin.password_hash and admin.password_hash.startswith("$argon2id$")
    assert admin.accepted_terms_version == TERMS_VERSION
    assert admin.accepted_terms_at is not None
    # Second use: refused, password unchanged.
    again = await post_form(
        client, link, data | {"password": "x" * 20, "password_confirm": "x" * 20}
    )
    assert again.status_code == 400
    assert (await client.get(link)).status_code == 400
    # The admin can log in with the chosen password.
    login = await post_form(client, "/login", {"email": admin.email, "password": NEW_PASSWORD})
    assert login.status_code == 303


async def test_invitation_requires_terms_acceptance(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    data = {"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD}
    response = await post_form(client, link, data)
    assert response.status_code == 400
    [row] = await _token_rows(db)
    await db.refresh(row)
    assert row.used_at is None  # an invalid form does not spend the link


async def test_weak_password_does_not_consume(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    data = {"password": "short", "password_confirm": "short", "accept_terms": "true"}
    assert (await post_form(client, link, data)).status_code in {400}
    assert (await client.get(link)).status_code == 200


async def test_expired_link_is_refused(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    [row] = await _token_rows(db)
    row.expires_at = now_utc() - timedelta(seconds=1)
    await db.commit()
    assert (await client.get(link)).status_code == 400
    data = {"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD, "accept_terms": "true"}
    assert (await post_form(client, link, data)).status_code == 400


async def test_link_purposes_are_not_interchangeable(client, db, mailer):
    _email, link = await _invited_admin(client, db, mailer)
    swapped = link.replace("/invitation/", "/reinitialisation/")
    assert (await client.get(swapped)).status_code == 400


async def test_new_link_invalidates_previous_one(client, db, mailer):
    _email, first = await _invited_admin(client, db, mailer)
    admin = await db.scalar(select(User).where(User.email == "admin@example.test"))
    await issue_token(db, admin, TokenPurpose.INVITATION, get_settings())  # type: ignore[arg-type]
    await db.commit()
    assert (await client.get(first)).status_code == 400


async def _employee(db):
    clinic = await make_clinic(db)
    user = await make_user(db, clinic=clinic, email="someone@example.test")
    await db.commit()
    return user


async def test_reset_answer_is_identical_whether_account_exists(client, db, mailer):
    await _employee(db)
    existing = await post_form(client, "/mot-de-passe-oublie", {"email": "someone@example.test"})
    missing = await post_form(client, "/mot-de-passe-oublie", {"email": "nobody@example.test"})
    assert existing.status_code == missing.status_code == 200
    assert existing.text == missing.text
    assert len(mailer.sent) == 1


async def test_reset_flow_closes_every_session(client, db, mailer):
    user = await _employee(db)
    await sign_in(client, db, user)
    client.cookies.delete("gc_session")
    await post_form(client, "/mot-de-passe-oublie", {"email": user.email})
    [email] = mailer.sent
    assert "une absence" not in email.text  # sanity: generic account email
    link = link_from_email(email.text)
    assert link.startswith("/reinitialisation/")
    [row] = await _token_rows(db)
    assert abs(row.expires_at - now_utc() - timedelta(hours=1)) < timedelta(minutes=1)
    response = await post_form(
        client, link, {"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD}
    )
    assert response.status_code == 303
    sessions = (await db.scalars(select(UserSession).where(UserSession.user_id == user.id))).all()
    assert not sessions
    old = await post_form(client, "/login", {"email": user.email, "password": DEFAULT_PASSWORD})
    assert old.status_code == 401


async def test_reset_throttled_per_account(client, db, mailer, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_reset_per_hour", 1000)
    user = await _employee(db)
    for _ in range(get_settings().reset_per_account_per_hour + 2):
        response = await post_form(client, "/mot-de-passe-oublie", {"email": user.email})
        assert response.status_code == 200
    assert len(mailer.sent) == get_settings().reset_per_account_per_hour


async def test_reset_rate_limited_per_ip(client, db):
    for _ in range(get_settings().rate_limit_reset_per_hour):
        await post_form(client, "/mot-de-passe-oublie", {"email": "nobody@example.test"})
    response = await post_form(client, "/mot-de-passe-oublie", {"email": "nobody@example.test"})
    assert response.status_code == 429


async def test_reset_requires_turnstile(client, db, mailer, turnstile):
    user = await _employee(db)
    turnstile.accept = False
    response = await post_form(client, "/mot-de-passe-oublie", {"email": user.email})
    assert response.status_code == 400
    assert not mailer.sent


async def test_mail_failure_keeps_the_clinic_and_allows_resend(client, db, mailer):
    mailer.fail = True
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    response = await post_form(
        client,
        "/admin/cabinets",
        {
            "name": "Cabinet Fictif",
            "admin_name": "Admin Fictif",
            "admin_email": "admin@example.test",
        },
    )
    assert response.status_code == 303
    admin = await db.scalar(select(User).where(User.email == "admin@example.test"))
    assert admin is not None
    mailer.fail = False
    resend = await post_form(client, f"/admin/cabinets/{admin.clinic_id}/invitation")
    assert resend.status_code == 303
    assert len(mailer.sent) == 1
