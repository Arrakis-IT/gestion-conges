# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Application shell: health, pages in French, security headers, PWA."""


async def test_liveness(client):
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_with_database(client, db):
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}


async def test_anonymous_home_goes_to_login(client):
    response = await client.get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/"


async def test_login_page_in_french(client):
    response = await client.get("/login")
    assert response.status_code == 200
    assert '<html lang="fr">' in response.text
    assert "Gestion des congés" in response.text
    assert "Aller au contenu" in response.text


async def test_not_found_page_in_french(client):
    response = await client.get("/nope")
    assert response.status_code == 404
    assert "Page introuvable." in response.text


async def test_security_headers(client):
    response = await client.get("/login")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "data:" not in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in response.headers  # production only


async def test_csrf_required_on_post(client):
    client.cookies.clear()
    response = await client.post("/", data={})
    assert response.status_code in {403, 405}


async def test_manifest_and_service_worker(client):
    manifest = await client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["lang"] == "fr"
    assert manifest.json()["name"] == "Arrakis IT - Gestion des congés"
    worker = await client.get("/sw.js")
    assert worker.status_code == 200
    # Static shell only: pages carry personal data and are never cached.
    assert "conges-static-" in worker.text
