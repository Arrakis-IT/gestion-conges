# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Shared pytest fixtures.

Environment is set up *before* the app is imported so settings resolve to test values.
Tests always run against TEST_DATABASE_URL, never against the dev/prod database.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest

os.environ["APP_ENV"] = "test"
os.environ.setdefault("APP_SECRET_KEY", "test-secret-key-not-for-production-0123456789")
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://gestion_conges:gestion_conges@localhost:5433/gestion_conges_test",
)
os.environ["TURNSTILE_ENABLED"] = "false"
os.environ["SESSION_COOKIE_SECURE"] = "false"
os.environ["APP_BASE_URL"] = "http://testserver"
os.environ["SENTRY_DSN"] = ""
os.environ["TRUSTED_PROXIES"] = ""
os.environ["DEFAULT_LOCALE"] = "fr"
os.environ["OUTBOX_INTERVAL_SECONDS"] = "0"  # tests run the queue explicitly

from alembic.config import Config
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.db import check_database, get_sessionmaker
from app.main import create_app
from app.middleware.csrf import CSRF_COOKIE_NAME, CSRF_FORM_FIELD, form_token
from app.middleware.rate_limit import limiter
from app.models import Base
from app.services.mail import OutgoingEmail, get_mail_sender
from app.services.turnstile import get_turnstile_verifier

TEST_CSRF_COOKIE = "test-csrf-cookie-value-0123456789abcdef"
DEFAULT_PASSWORD = "correct-horse-battery-staple"


# --- Fakes ----------------------------------------------------------------------------


@dataclass
class FakeMailer:
    """Captures outgoing emails instead of sending them."""

    sent: list[OutgoingEmail] = field(default_factory=list)
    fail: bool = False

    async def send(self, message: OutgoingEmail) -> None:
        if self.fail:
            raise ConnectionError("SMTP down")
        self.sent.append(message)


@dataclass
class FakeTurnstile:
    """Accepts any token unless `accept` is False."""

    accept: bool = True
    calls: int = 0

    async def verify(self, token: str | None, remote_ip: str | None) -> bool:
        self.calls += 1
        return self.accept


# --- App / client -----------------------------------------------------------------------


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture
def turnstile() -> FakeTurnstile:
    return FakeTurnstile()


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def app(mailer, turnstile):  # type: ignore[no-untyped-def]
    """A fresh FastAPI app per test with mail and Turnstile faked."""
    application = create_app()
    application.dependency_overrides[get_mail_sender] = lambda: mailer
    application.dependency_overrides[get_turnstile_verifier] = lambda: turnstile
    return application


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:  # type: ignore[no-untyped-def]
    """HTTP client talking to the app in-process, with a known CSRF cookie."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        ac.cookies.set(CSRF_COOKIE_NAME, TEST_CSRF_COOKIE)
        yield ac


def with_csrf(data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Form data including the CSRF token matching TEST_CSRF_COOKIE."""
    return {CSRF_FORM_FIELD: form_token(TEST_CSRF_COOKIE), **(data or {})}


async def post_form(client: AsyncClient, url: str, data: dict[str, Any] | None = None) -> Response:
    """POST a form with a valid CSRF token."""
    return await client.post(url, data=with_csrf(data))


# --- Database ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
async def migrated_db() -> None:
    """Apply migrations once. Mandatory in CI (TEST_DATABASE_URL set), skipped locally if down."""
    if not await check_database():
        if os.environ.get("TEST_DATABASE_URL"):
            pytest.fail("TEST_DATABASE_URL is set but the database is unreachable")
        pytest.skip("No test database available")
    config = Config("alembic.ini")
    # env.py runs its own event loop; keep it off the test loop.
    await asyncio.to_thread(command.upgrade, config, "head")


@pytest.fixture
async def db(migrated_db) -> AsyncIterator[AsyncSession]:  # type: ignore[no-untyped-def]
    """A session on a clean database (every table truncated after each test)."""
    async with get_sessionmaker()() as session:
        yield session
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with get_sessionmaker()() as cleanup:
        await cleanup.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await cleanup.commit()
