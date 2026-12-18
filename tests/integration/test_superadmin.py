# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Superadmin: creation from the command line, mandatory TOTP with recovery codes,
12-hour session, and an Arrakis panel that shows no employee data."""

import asyncio
import re
import subprocess
import sys
from datetime import timedelta
from xml.etree import ElementTree

import pyotp
import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.engine.enums import Role
from app.models import Clinic, RecoveryCode, User, UserSession
from app.services import totp as totp_service
from app.services.auth import MFA_COOKIE_NAME, SESSION_COOKIE_NAME
from app.services.security import decrypt_secret
from app.timeutils import now_utc
from tests.conftest import DEFAULT_PASSWORD, post_form
from tests.factories import (
    make_clinic,
    make_employee,
    make_user,
    sign_in,
    totp_code,
)

pytestmark = pytest.mark.usefixtures("db")

OPS_EMAIL = "ops@example.test"


# --- Command line ---------------------------------------------------------------------


async def test_cli_creates_superadmin_without_totp_yet(db):
    result = await _run_cli("--email", OPS_EMAIL, "--name", "Ops Fictif", stdin=DEFAULT_PASSWORD)
    assert result.returncode == 0, result.stderr
    user = await db.scalar(select(User).where(User.email == OPS_EMAIL))
    assert user is not None
    assert user.role == Role.SUPERADMIN and user.clinic_id is None
    assert user.password_hash and user.password_hash.startswith("$argon2id$")
    assert user.totp_enabled_at is None  # enrolled at the first login, cannot be skipped
    assert DEFAULT_PASSWORD not in result.stdout + result.stderr


async def test_cli_refuses_existing_email_and_weak_password(db):
    await make_user(db, email=OPS_EMAIL, clinic=await make_clinic(db))
    await db.commit()
    taken = await _run_cli("--email", OPS_EMAIL, "--name", "Ops", stdin=DEFAULT_PASSWORD)
    assert taken.returncode == 1
    weak = await _run_cli("--email", "x@example.test", "--name", "Ops", stdin="short")
    assert weak.returncode != 0
    assert await db.scalar(select(func.count(User.id)).where(User.role == Role.SUPERADMIN)) == 0


async def _run_cli(*args: str, stdin: str) -> subprocess.CompletedProcess[str]:
    """Run the real command (as JuanMa does in the container), on the test database."""
    command = [sys.executable, "-m", "app.cli", "create-superadmin", *args, "--password-stdin"]
    return await asyncio.to_thread(
        subprocess.run, command, input=stdin + "\n", capture_output=True, text=True, timeout=60
    )


# --- Mandatory TOTP ---------------------------------------------------------------------


async def _password_step(client, email=OPS_EMAIL):
    return await post_form(client, "/login", {"email": email, "password": DEFAULT_PASSWORD})


async def test_first_login_forces_totp_enrolment_then_shows_recovery_codes(client, db):
    await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL)
    await db.commit()
    response = await _password_step(client)
    assert response.headers["location"] == "/login/totp/configuration"
    assert SESSION_COOKIE_NAME not in response.headers.get("set-cookie", "")
    # The pending step gives no access to the panel.
    assert (await client.get("/admin")).status_code == 303
    # Skipping enrolment is impossible: the TOTP page sends back to enrolment.
    assert (await client.get("/login/totp")).headers["location"] == "/login/totp/configuration"

    page = await client.get("/login/totp/configuration")
    assert page.status_code == 200
    assert 'src="/login/totp/configuration/qr.svg"' in page.text
    user = await db.scalar(select(User).where(User.email == OPS_EMAIL))
    await db.refresh(user)
    key = get_settings().app_secret_key.get_secret_value()
    secret = decrypt_secret(key, user.totp_secret_encrypted)
    assert secret and secret not in (user.totp_secret_encrypted or "")  # stored encrypted

    bad = await post_form(client, "/login/totp/configuration", {"code": "000000"})
    assert bad.status_code == 400
    code = pyotp.TOTP(secret).now()
    done = await post_form(client, "/login/totp/configuration", {"code": code})
    assert done.status_code == 200
    codes = re.findall(r"\b[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}\b", done.text)
    assert len(codes) == totp_service.RECOVERY_CODE_COUNT
    stored = (await db.scalars(select(RecoveryCode.code_hash))).all()
    assert len(stored) == totp_service.RECOVERY_CODE_COUNT
    assert not set(codes) & set(stored)  # hashes only
    await db.refresh(user)
    assert user.totp_enabled_at is not None
    assert (await client.get("/admin")).status_code == 200


async def test_qr_code_is_served_and_allowed_by_the_csp(client, db):
    """Regression: the QR showed only its alt text. It is a standalone SVG (with the SVG
    namespace, without which browsers refuse to render it as an image), served from our own
    origin, which the CSP's img-src allows."""
    await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL)
    await db.commit()
    qr_path = "/login/totp/configuration/qr.svg"
    assert (await client.get(qr_path)).status_code == 404  # not before the password step
    await _password_step(client)
    page = await client.get("/login/totp/configuration")
    [src] = re.findall(r'<img src="([^"]+)"', page.text)
    assert src == qr_path

    # The page's CSP allows the image: same-origin path and img-src limited to 'self'.
    csp = dict(
        (d.split()[0], d.split()[1:])
        for d in page.headers["content-security-policy"].split(";")
        if d.strip()
    )
    assert csp["img-src"] == ["'self'"]
    assert src.startswith("/") and not src.startswith("//")

    response = await client.get(src)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"
    assert response.headers["cache-control"] == "no-store"  # it holds the secret
    assert response.headers["x-content-type-options"] == "nosniff"
    root = ElementTree.fromstring(response.content)  # noqa: S314 - our own SVG, in a test
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    # It encodes the provisioning URI of the pending secret.
    user = await db.scalar(select(User).where(User.email == OPS_EMAIL))
    await db.refresh(user)
    secret = totp_service.pending_secret(user, get_settings())
    assert secret
    expected = totp_service.qr_svg(totp_service.provisioning_uri(user, secret))
    assert response.content == expected

    # Gone once the enrolment is done.
    await post_form(client, "/login/totp/configuration", {"code": pyotp.TOTP(secret).now()})
    assert (await client.get(src)).status_code == 404


async def test_login_with_totp_opens_12_hour_session(client, db):
    user = await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL, totp=True)
    await db.commit()
    response = await _password_step(client)
    assert response.headers["location"] == "/login/totp"
    assert MFA_COOKIE_NAME in response.headers["set-cookie"]
    assert (await post_form(client, "/login/totp", {"code": "123456"})).status_code == 401
    ok = await post_form(client, "/login/totp", {"code": totp_code()})
    assert ok.status_code == 303 and ok.headers["location"] == "/admin"
    [session] = (await db.scalars(select(UserSession).where(UserSession.user_id == user.id))).all()
    assert abs(session.expires_at - now_utc() - timedelta(hours=12)) < timedelta(minutes=1)


async def test_totp_code_cannot_be_replayed(client, db):
    await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL, totp=True)
    await db.commit()
    code = totp_code()
    await _password_step(client)
    assert (await post_form(client, "/login/totp", {"code": code})).status_code == 303
    client.cookies.delete(SESSION_COOKIE_NAME)
    await _password_step(client)
    assert (await post_form(client, "/login/totp", {"code": code})).status_code == 401


async def test_recovery_code_works_once(client, db):
    user = await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL, totp=True)
    codes = await totp_service.regenerate_recovery_codes(db, user, get_settings())
    await db.commit()
    await _password_step(client)
    used = codes[0].lower().replace("-", " ")  # typed in any form
    ok = await post_form(client, "/login/totp", {"code": used})
    assert ok.status_code == 303
    client.cookies.delete(SESSION_COOKIE_NAME)
    await _password_step(client)
    assert (await post_form(client, "/login/totp", {"code": codes[0]})).status_code == 401
    assert await totp_service.remaining_recovery_codes(db, user.id) == len(codes) - 1


async def test_totp_step_requires_password_step(client, db):
    await make_user(db, role=Role.SUPERADMIN, email=OPS_EMAIL, totp=True)
    await db.commit()
    response = await post_form(client, "/login/totp", {"code": totp_code()})
    assert response.headers["location"] == "/login"
    client.cookies.set(MFA_COOKIE_NAME, "forged")
    response = await post_form(client, "/login/totp", {"code": totp_code()})
    assert response.headers["location"] == "/login"


async def test_regenerate_recovery_codes_needs_totp(client, db):
    user = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await totp_service.regenerate_recovery_codes(db, user, get_settings())
    await sign_in(client, db, user)
    bad = await post_form(client, "/compte/codes-de-recuperation", {"code": "000000"})
    assert bad.status_code == 400
    ok = await post_form(client, "/compte/codes-de-recuperation", {"code": totp_code()})
    assert ok.status_code == 200
    assert await totp_service.remaining_recovery_codes(db, user.id) == 10


async def test_clinic_users_cannot_regenerate_codes(client, db):
    user = await make_user(db, clinic=await make_clinic(db))
    await sign_in(client, db, user)
    response = await post_form(client, "/compte/codes-de-recuperation", {"code": "000000"})
    assert response.status_code == 404


# --- Arrakis panel ----------------------------------------------------------------------


async def test_panel_shows_counts_and_activity_but_no_employee_data(client, db):
    clinic = await make_clinic(db, "Cabinet Visible")
    await make_user(
        db, role=Role.ADMIN, clinic=clinic, full_name="Admin Visible", email="admin@example.test"
    )
    employees = [
        await make_employee(
            db, clinic, full_name=f"Secret Employee {i}", email=f"secret{i}@example.test"
        )
        for i in range(3)
    ]
    archived = await make_employee(
        db, clinic, full_name="Archived Secret", email="arch@example.test"
    )
    archived.archived_at = now_utc()
    employee_user = await db.get(User, employees[0].user_id)
    assert employee_user is not None
    employee_user.last_seen_at = now_utc() - timedelta(hours=2)
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)

    pages = [await client.get("/admin"), await client.get(f"/admin/cabinets/{clinic.id}")]
    for page in pages:
        assert page.status_code == 200
        assert "Cabinet Visible" in page.text and "Admin Visible" in page.text
        assert "Secret" not in page.text and "secret" not in page.text
        assert "@example.test" not in page.text.replace("admin@example.test", "")
    assert re.search(r'<td class="num">\s*3\s*</td>', pages[0].text)  # archived not counted


async def test_panel_has_no_route_to_employee_data(app):
    paths = {path for path in app.openapi()["paths"] if path.startswith("/admin")}
    assert paths  # the panel routes are listed
    assert not any(
        word in path for path in paths for word in ("employ", "absence", "solde", "conge")
    )


async def test_create_clinic_with_admin_invitation(client, db, mailer):
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    data = {"name": "Cabinet Neuf", "admin_name": "Admin Neuf", "admin_email": "neuf@example.test"}
    response = await post_form(client, "/admin/cabinets", data)
    assert response.status_code == 303
    clinic = await db.scalar(select(Clinic).where(Clinic.name == "Cabinet Neuf"))
    admin = await db.scalar(select(User).where(User.email == "neuf@example.test"))
    assert clinic and admin and admin.clinic_id == clinic.id and admin.role == Role.ADMIN
    assert admin.password_hash is None  # the superadmin never knows it
    [email] = mailer.sent
    assert email.to == "neuf@example.test"
    assert "/invitation/" in email.text and "/invitation/" in (email.html or "")
    assert "Votre compte" in email.subject
    # One email = one account: the same address is refused, nothing is created.
    again = await post_form(client, "/admin/cabinets", data | {"name": "Autre"})
    assert again.status_code == 400
    assert await db.scalar(select(func.count(Clinic.id))) == 1


async def test_replace_admin_deactivates_previous(client, db, mailer):
    clinic = await make_clinic(db)
    old = await make_user(db, role=Role.ADMIN, clinic=clinic, full_name="Ancien Admin")
    old_client_session = await _session_for(db, old)
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    response = await post_form(
        client,
        f"/admin/cabinets/{clinic.id}/administrateur",
        {"full_name": "Nouvel Admin", "email": "nouvel@example.test"},
    )
    assert response.status_code == 303
    await db.refresh(old)
    assert old.active is False and old.deactivated_at is not None
    assert old.full_name == "Ancien Admin"  # kept for the history
    assert await db.get(UserSession, old_client_session) is None
    active = (
        await db.scalars(
            select(User).where(User.clinic_id == clinic.id, User.role == Role.ADMIN, User.active)
        )
    ).all()
    assert [a.email for a in active] == ["nouvel@example.test"]
    assert len(mailer.sent) == 1


async def test_suspend_and_reactivate(client, db):
    clinic = await make_clinic(db)
    employee = await make_user(db, clinic=clinic)
    employee_session = await _session_for(db, employee)
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    await post_form(client, f"/admin/cabinets/{clinic.id}/suspendre")
    await db.refresh(clinic)
    assert clinic.suspended_at is not None
    assert await db.get(UserSession, employee_session) is None
    login = await post_form(
        client, "/login", {"email": employee.email, "password": DEFAULT_PASSWORD}
    )
    assert login.status_code == 401
    await post_form(client, f"/admin/cabinets/{clinic.id}/reactiver")
    await db.refresh(clinic)
    assert clinic.suspended_at is None


async def _session_for(db, user):
    from app.services.auth import create_session

    session = await create_session(db, user, get_settings())
    await db.commit()
    return session.row.id
