# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Jinja2 environments (web pages and emails) with translations, and rendering helpers."""

import json
import logging
from pathlib import Path
from typing import Any

import jinja2
from fastapi import Request
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer
from markupsafe import Markup
from starlette.responses import Response

from app import i18n
from app.config import get_settings
from app.middleware.csrf import CSRF_FORM_FIELD, csrf_token_for
from app.services.balances import MAX_YEAR_BUTTONS
from app.services.security import derive_key
from app.services.turnstile import FORM_FIELD as TURNSTILE_FIELD
from app.static_assets import static_url

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"
FLASH_COOKIE_NAME = "flash"
FLASH_MAX_AGE_SECONDS = 60
APP_NAME = "Arrakis IT - Gestion des congés"


def _install_i18n(env: jinja2.Environment) -> None:
    """`_()`, `gettext()`, `ngettext()` and the formatting filters in templates.

    New-style gettext: `{{ _("Hello %(name)s", name=user.full_name) }}` escapes the
    variables, never the translated text itself.
    """
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(  # type: ignore[attr-defined]
        i18n.gettext, i18n.ngettext, newstyle=True, pgettext=i18n.pgettext
    )
    env.globals["get_locale"] = i18n.get_locale
    env.globals["APP_NAME"] = APP_NAME
    env.globals["MAX_YEAR_BUTTONS"] = MAX_YEAR_BUTTONS
    env.filters["hours"] = i18n.format_hours
    env.filters["hours_days"] = i18n.format_hours_with_days
    env.filters["number"] = i18n.format_number
    env.filters["date"] = i18n.format_date
    env.filters["datetime"] = i18n.format_datetime
    # Translate a msgid held in a variable (labels of app/labels.py).
    env.filters["tr"] = i18n.gettext


templates = Jinja2Templates(directory=TEMPLATES_DIR)
_install_i18n(templates.env)

# Emails: HTML parts autoescaped, plain-text parts rendered verbatim (scoped on purpose).
email_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(TEMPLATES_DIR / "email"),
    autoescape=jinja2.select_autoescape(enabled_extensions=("html",), default=False),
    undefined=jinja2.StrictUndefined,
)
_install_i18n(email_env)


def csrf_input(request: Request) -> Markup:
    """Hidden form field carrying the CSRF token."""
    token = csrf_token_for(request)
    return Markup('<input type="hidden" name="{}" value="{}">').format(CSRF_FORM_FIELD, token)


templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["csrf_token"] = csrf_token_for
templates.env.globals["turnstile_field"] = TURNSTILE_FIELD
# Versioned static URLs (cache busting through Cloudflare / browser / service worker).
templates.env.globals["static_url"] = static_url


# --- Flash messages (one-shot, signed cookie; never put secrets in them) -----------------


def _flash_serializer() -> URLSafeTimedSerializer:
    key = derive_key(get_settings().app_secret_key.get_secret_value(), "flash")
    return URLSafeTimedSerializer(key, salt="flash")


def is_htmx(request: Request) -> bool:
    """Request sent by HTMX (expects a fragment)."""
    return request.headers.get("hx-request") == "true"


def trigger_toast(response: Response, message: str, level: str = "success") -> None:
    """Show a toast on an HTMX response (HX-Trigger "toast" event, see static/js/app.js).

    JSON is ASCII-escaped: header values must stay latin-1.
    """
    response.headers["HX-Trigger"] = json.dumps({"toast": {"message": message, "level": level}})


def set_flash(response: Response, message: str, level: str = "success") -> None:
    """Attach a one-shot message displayed on the next rendered page."""
    settings = get_settings()
    response.set_cookie(
        FLASH_COOKIE_NAME,
        _flash_serializer().dumps({"m": message, "l": level}),
        max_age=FLASH_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        path="/",
    )


def _read_flash(request: Request) -> dict[str, str] | None:
    raw = request.cookies.get(FLASH_COOKIE_NAME)
    if not raw:
        return None
    try:
        data = _flash_serializer().loads(raw, max_age=FLASH_MAX_AGE_SECONDS)
    except BadSignature:
        return None
    if isinstance(data, dict) and isinstance(data.get("m"), str):
        return {"message": data["m"], "level": str(data.get("l", "success"))}
    return None


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
) -> Response:
    """Render a page template, consuming any pending flash message."""
    settings = get_settings()
    ctx: dict[str, Any] = {
        "flash": _read_flash(request),
        "auth": getattr(request.state, "auth", None),
        "turnstile_enabled": settings.turnstile_enabled,
        "turnstile_site_key": settings.turnstile_site_key,
    }
    ctx.update(context or {})
    response = templates.TemplateResponse(request, name, ctx, status_code=status_code)
    if FLASH_COOKIE_NAME in request.cookies:
        response.delete_cookie(FLASH_COOKIE_NAME, path="/")
    return response


def render_email(name: str, context: dict[str, Any], locale: str | None = None) -> str:
    """Render an email template (from templates/email/) in the recipient's locale."""
    with i18n.use_locale(locale):
        return email_env.get_template(name).render(**context)
