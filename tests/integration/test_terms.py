# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""CGU acceptance: version and date stored per user, asked again when the version changes."""

import pytest

from app.engine.enums import Role
from app.services import terms
from tests.conftest import post_form
from tests.factories import make_clinic, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")


async def test_new_version_is_asked_before_anything_else(client, db, monkeypatch):
    user = await make_user(db, clinic=await make_clinic(db))
    await sign_in(client, db, user)
    assert (await client.get("/")).status_code == 200
    previous_at = user.accepted_terms_at

    monkeypatch.setattr(terms, "TERMS_VERSION", "2027-01")
    for path in ("/", "/compte"):
        response = await client.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/acceptation-cgu"
    page = await client.get("/acceptation-cgu")
    assert page.status_code == 200
    assert 'name="accept_terms"' in page.text

    refused = await post_form(client, "/acceptation-cgu")
    assert refused.status_code == 400
    accepted = await post_form(client, "/acceptation-cgu", {"accept_terms": "true"})
    assert accepted.status_code == 303
    await db.refresh(user)
    assert user.accepted_terms_version == "2027-01"
    assert user.accepted_terms_at is not None and user.accepted_terms_at > previous_at
    assert (await client.get("/")).status_code == 200


async def test_user_without_acceptance_can_still_log_out(client, db):
    user = await make_user(db, clinic=await make_clinic(db), terms=False)
    await sign_in(client, db, user)
    assert (await client.get("/")).headers["location"] == "/acceptation-cgu"
    assert (await post_form(client, "/logout")).headers["location"] == "/login"


async def test_superadmin_is_not_asked(client, db):
    superadmin = await make_user(db, role=Role.SUPERADMIN, totp=True)
    await sign_in(client, db, superadmin)
    assert (await client.get("/admin")).status_code == 200


async def test_legal_pages_are_public_and_marked_pending(client):
    for path in ("/cgu", "/protection-des-donnees"):
        response = await client.get(path)
        assert response.status_code == 200
        assert "Texte en cours de rédaction." in response.text
    assert terms.TERMS_VERSION in (await client.get("/cgu")).text
