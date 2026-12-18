# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Shared FastAPI dependencies: database session, current user, role guards.

`require_user` is the common entry point of every authenticated page. For a clinic user it
binds the request's database session to the user's clinic (`bind_clinic`): from then on
every query of the request only sees that clinic's rows (app/repositories/scope.py).

Pages of another role answer 404, like rows of another clinic: nothing tells a visitor
what exists.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote, urlparse

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app import i18n
from app.config import Settings, get_settings
from app.db import get_session
from app.models import Clinic, User, UserSession
from app.observability import register_sensitive
from app.repositories.scope import bind_clinic
from app.services import terms
from app.services.auth import SESSION_COOKIE_NAME, resolve_session, touch_last_seen

DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]

TERMS_ACCEPTANCE_PATH = "/acceptation-cgu"
TERMS_ALLOWED_PATHS = frozenset({TERMS_ACCEPTANCE_PATH, "/logout"})


class RedirectError(Exception):
    """Raised by guards to send the browser elsewhere (handled in app.main)."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.url = url


@dataclass(frozen=True)
class AuthContext:
    """The authenticated session, its user and the user's clinic (None for superadmins)."""

    session: UserSession
    user: User
    clinic: Clinic | None

    @property
    def own_clinic(self) -> Clinic:
        """Clinic of a clinic user (guards guarantee it is set)."""
        if self.clinic is None:  # pragma: no cover - excluded by the guards
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return self.clinic

    @property
    def clinic_id(self) -> uuid.UUID:
        """Id of the clinic of a clinic user."""
        return self.own_clinic.id


async def get_auth(request: Request, db: DbSession, settings: AppSettings) -> AuthContext | None:
    """Resolve the session cookie (once per request); None when anonymous."""
    if hasattr(request.state, "auth"):
        cached: AuthContext | None = request.state.auth
        return cached
    resolved = await resolve_session(db, settings, request.cookies.get(SESSION_COOKIE_NAME))
    auth = AuthContext(*resolved) if resolved else None
    request.state.auth = auth
    if auth is not None:
        i18n.set_locale(auth.user.locale)
        register_sensitive(auth.user.full_name, auth.user.email)
    return auth


OptionalAuth = Annotated[AuthContext | None, Depends(get_auth)]


def safe_next_url(value: str | None, default: str = "/") -> str:
    """A redirect target from the request if it is a local absolute path, else `default`
    (open redirect protection; written as the sanitizer CodeQL documents)."""
    if not value or "\\" in value:
        return default
    target = value.replace("\\", "")
    if (
        not urlparse(target).netloc
        and not urlparse(target).scheme
        and target.startswith("/")
        and not target.startswith("//")
        and "://" not in target
        and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in target)
    ):
        return target
    return default


async def require_user(request: Request, auth: OptionalAuth, db: DbSession) -> AuthContext:
    """Authenticated user. Anonymous → login page; CGU not accepted → acceptance page.

    Binds the database session to the clinic of a clinic user and records activity."""
    if auth is None:
        target = request.url.path
        if request.url.query:
            target += f"?{request.url.query}"
        raise RedirectError(f"/login?next={quote(target)}")
    if terms.needs_acceptance(auth.user) and request.url.path not in TERMS_ALLOWED_PATHS:
        raise RedirectError(TERMS_ACCEPTANCE_PATH)
    if auth.user.clinic_id is not None:
        bind_clinic(db.sync_session, auth.user.clinic_id)
    if await touch_last_seen(db, auth.user):
        await db.commit()
    return auth


CurrentAuth = Annotated[AuthContext, Depends(require_user)]


def require_superadmin(auth: CurrentAuth) -> AuthContext:
    """Arrakis panel only."""
    if not auth.user.is_superadmin:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return auth


SuperadminAuth = Annotated[AuthContext, Depends(require_superadmin)]


def require_clinic_user(auth: CurrentAuth) -> AuthContext:
    """Administrator or employee of a clinic (the superadmin goes to its panel)."""
    if auth.user.is_superadmin or auth.clinic is None:
        raise RedirectError("/admin")
    return auth


ClinicAuth = Annotated[AuthContext, Depends(require_clinic_user)]


def require_admin(auth: ClinicAuth) -> AuthContext:
    """Administrator of the clinic."""
    if not auth.user.is_admin:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return auth


AdminAuth = Annotated[AuthContext, Depends(require_admin)]


def require_employee(auth: ClinicAuth) -> AuthContext:
    """Employee of a clinic (the administrator has no requests of their own)."""
    if auth.user.is_admin:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return auth


EmployeeAuth = Annotated[AuthContext, Depends(require_employee)]
