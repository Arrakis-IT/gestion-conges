# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""FastAPI application factory."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from app import i18n
from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker
from app.dependencies import RedirectError
from app.i18n import gettext as _
from app.middleware.client_ip import ClientIPMiddleware
from app.middleware.csrf import CSRFCookieMiddleware, verify_csrf
from app.middleware.rate_limit import limiter
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.observability import app_version, init_sentry
from app.routers import (
    absences,
    account,
    admin,
    approvals,
    auth,
    clinic,
    employees,
    health,
    legal,
    pages,
    pwa,
)
from app.services import outbox
from app.services.mail import get_mail_sender
from app.templating import APP_NAME, render
from app.utils.logging import configure_logging

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown hooks."""
    settings = get_settings()
    logger.info("Application starting (env=%s)", settings.app_env)
    worker = None
    if settings.outbox_interval_seconds > 0:
        worker = asyncio.create_task(
            outbox.run_worker(get_sessionmaker(), get_mail_sender(), settings)
        )
    yield
    if worker is not None:
        await outbox.stop_worker(worker)
    await dispose_engine()
    logger.info("Application stopped")


def _error_page(request: Request, status_code: int, message: str) -> Response:
    return render(
        request, "errors/error.html", {"status_code": status_code, "message": message}, status_code
    )


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def handle_http(request: Request, exc: StarletteHTTPException) -> Response:
        # Framework details are never shown as such: generic, translated messages.
        messages = {
            403: _("Access denied."),
            404: _("Page not found."),
            405: _("Method not allowed."),
        }
        detail = exc.detail if isinstance(exc.detail, str) else ""
        if exc.status_code in messages and detail in {"Not Found", "Method Not Allowed", ""}:
            detail = messages[exc.status_code]
        return _error_page(request, exc.status_code, detail or _("Error."))

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, _exc: RequestValidationError) -> Response:
        return _error_page(request, 400, _("Invalid data sent."))

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, _exc: Exception) -> Response:
        # Starlette's ServerErrorMiddleware re-raises the exception afterwards: it is still
        # logged and reported to Sentry.
        try:
            return _error_page(request, 500, _("An unexpected error occurred. Please try again."))
        except Exception:
            logger.exception("Error page rendering failed")
            return PlainTextResponse(_("Internal server error."), status_code=500)

    @app.exception_handler(RedirectError)
    async def handle_redirect(request: Request, exc: RedirectError) -> Response:
        # HTMX follows plain redirects inside the swap target: ask for a full navigation.
        if request.headers.get("hx-request") == "true":
            return Response(status_code=204, headers={"HX-Redirect": exc.url})
        return RedirectResponse(exc.url, status_code=303)

    @app.exception_handler(RateLimitExceeded)
    async def handle_rate_limit(request: Request, _exc: RateLimitExceeded) -> Response:
        logger.warning("Rate limit exceeded on %s", request.url.path)
        return _error_page(request, 429, _("Too many attempts. Please wait before trying again."))


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.is_production)
    init_sentry(settings)

    app = FastAPI(
        title=APP_NAME,
        version=app_version(),
        lifespan=lifespan,
        # No public API docs in production.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
        dependencies=[Depends(verify_csrf)],
    )
    app.state.limiter = limiter

    @app.middleware("http")
    async def default_locale(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Every request starts in the default locale (the user's preference is applied
        once authenticated)."""
        i18n.set_locale(None)
        return await call_next(request)

    app.add_middleware(CSRFCookieMiddleware)
    # Added last = outermost: headers also land on error pages and redirects.
    app.add_middleware(SecurityHeadersMiddleware, settings=settings)
    # Outermost: everything below (rate limits, sessions, audit) sees the real client IP.
    app.add_middleware(ClientIPMiddleware, settings=settings)
    _register_error_handlers(app)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(health.router)
    app.include_router(pwa.router)
    app.include_router(auth.router)
    app.include_router(account.router)
    app.include_router(admin.router)
    app.include_router(clinic.router)
    app.include_router(employees.router)
    app.include_router(absences.router)
    app.include_router(approvals.router)
    app.include_router(legal.router)
    app.include_router(pages.router)
    return app


app = create_app()
