# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Error reporting (Sentry) and application version.

Sentry is optional: nothing happens unless SENTRY_DSN is set. Only unhandled exceptions and
HTTP 500 responses are reported; no performance tracing, no request/log noise.

Events go to Sentry's EU region only (enforced on SENTRY_DSN, see app/config.py).

Privacy (`scrub_event`, the `before_send` hook) — health-sector users, so the policy is
"drop rather than redact" wherever a field could carry personal data:

Two layers:

1. Collection (sentry-sdk 3 `data_collection`, `DATA_COLLECTION`): everything off. The SDK
   collects nothing beyond the exception itself: no user info, cookies, request or response
   headers, query parameters, HTTP bodies, stack frame variables, source context lines,
   database query data, queue, GraphQL, gen-AI or MCP payloads. (sentry-sdk 3 replaced
   `send_default_pii` / `include_local_variables` by this option and collects *everything*
   by default: the explicit dict is mandatory.) No tracing, no profiling.
2. Scrubbing (`scrub_event`, the `before_send` hook), in case an integration still attaches
   something:

* request: cookies, body (`data`), query string, env and *all* headers removed;
  single-use tokens in the URL path (`/invitation/<token>`, `/reinitialisation/<token>`)
  replaced by `[token]`.
* user: removed entirely (no id, email, username or IP).
* `server_name` removed.
* Database query breadcrumbs are dropped (their parameters may carry names).
* Remaining strings (exception messages, breadcrumbs, logentry, tags, extra):
  - email addresses → `[email]`, IPv4/IPv6 addresses → `[ip]`;
  - absence types (enum values and their labels in every catalog, e.g. "maladie") →
    `[absence]`;
  - names: quoted values ('…', "…") and PostgreSQL `Key (col)=(value)` details →
    `[redacted]`, and the names / emails registered for the current request
    (`register_sensitive`, called with the logged-in user) → `[redacted]`.
"""

import ipaddress
import logging
import os
import re
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import Settings
from app.engine.enums import AbsenceKind
from app.labels import ABSENCE_KIND_LABELS

logger = logging.getLogger(__name__)

VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"

# Extra stems of absence types, whatever the language of the message.
ABSENCE_STEMS = ("malad", "sick", "accident", "maternit", "accueil", "foster", "parental")
# Masking patterns, written to run in linear time on hostile input (no backtracking):
# * e-mail: unambiguous structure — the local part stops at "@" (not in its class) and domain
#   labels are always separated by a "." that no label class contains, so no two repetitions
#   can compete for the same characters (works without possessive quantifiers);
# * look-behinds only let a match start at the beginning of a run, so a long run without "@"
#   (or ":") is scanned once instead of once per position;
# * possessive quantifiers (`{m,n}+`, Python ≥ 3.11) where repetitions are bounded.
_EMAIL_RE = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}+\.){3}\d{1,3}+(?!\.?\d)")
# IPv6 candidates (incl. compressed "::" forms), confirmed with the ipaddress module so that
# e.g. clock times like "12:30:45" are left alone.
_IPV6_CANDIDATE_RE = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}+(?::[0-9A-Fa-f]{0,4}+){2,7}+(?![\w:])")
_RESET_PATH_RE = re.compile(r"(/(?:invitation|reinitialisation)/)[^/?#\s]++")
# Quoted values and PostgreSQL "Key (email)=(x@example.lu)" details may hold names.
_QUOTED_RE = re.compile(r"'[^'\n]{0,200}+'|\"[^\"\n]{0,200}+\"")
_PG_DETAIL_RE = re.compile(r"(\([^()\n]{0,100}+\)=)\([^()\n]{0,500}+\)")

# Names / emails of the current request (set by the auth layer), masked in events.
_sensitive_terms: ContextVar[tuple[str, ...]] = ContextVar("sensitive_terms", default=())


def register_sensitive(*terms: str | None) -> None:
    """Mask these values (e.g. the logged-in user's name and email) in Sentry events
    raised during the current request."""
    current = _sensitive_terms.get()
    _sensitive_terms.set(current + tuple(t for t in terms if t and len(t) >= 3))


@lru_cache
def _absence_re() -> re.Pattern[str]:
    """Absence types: enum values, labels in every catalog, and language-neutral stems."""
    from app.i18n import available_locales, get_translations

    words: set[str] = {kind.value for kind in AbsenceKind}
    for label in ABSENCE_KIND_LABELS.values():
        words.add(label)
        for locale in available_locales():
            words.add(get_translations(locale).gettext(label))
    alternatives = sorted((re.escape(w) for w in words), key=len, reverse=True)
    alternatives += [rf"{re.escape(stem)}\w*+" for stem in ABSENCE_STEMS]
    return re.compile("|".join(alternatives), re.IGNORECASE)


def app_version() -> str:
    """Release identifier: APP_VERSION / GIT_SHA env, else the VERSION file of the image."""
    for name in ("APP_VERSION", "GIT_SHA"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    try:
        value = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return "dev"
    return value or "dev"


def _ipv6_or_text(match: re.Match[str]) -> str:
    try:
        ipaddress.IPv6Address(match.group(0))
    except ValueError:
        return match.group(0)
    return "[ip]"


def _scrub_text(value: str) -> str:
    for term in _sensitive_terms.get():
        value = re.sub(re.escape(term), "[redacted]", value, flags=re.IGNORECASE)
    value = _EMAIL_RE.sub("[email]", value)
    value = _IPV6_CANDIDATE_RE.sub(_ipv6_or_text, value)
    value = _IPV4_RE.sub("[ip]", value)
    value = _RESET_PATH_RE.sub(r"\1[token]", value)
    value = _PG_DETAIL_RE.sub(r"\1([redacted])", value)
    value = _QUOTED_RE.sub("[redacted]", value)
    return _absence_re().sub("[absence]", value)


def _scrub(value: Any) -> Any:
    """Recursively scrub strings inside dicts / lists."""
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(v) for v in value]
    return value


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sentry `before_send`: remove personal data from an event (see module docstring)."""
    event.pop("user", None)
    event.pop("server_name", None)

    request = event.get("request")
    if isinstance(request, dict):
        for key in ("cookies", "data", "query_string", "env", "headers"):
            request.pop(key, None)
        if isinstance(request.get("url"), str):
            request["url"] = _scrub_text(request["url"])

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict) and isinstance(breadcrumbs.get("values"), list):
        breadcrumbs["values"] = [
            crumb
            for crumb in breadcrumbs["values"]
            if not (isinstance(crumb, dict) and crumb.get("category") == "query")
        ]

    for key in ("exception", "logentry", "message", "breadcrumbs", "extra", "tags", "contexts"):
        if key in event:
            event[key] = _scrub(event[key])
    if isinstance(event.get("transaction"), str):
        event["transaction"] = _scrub_text(event["transaction"])
    return event


# sentry-sdk 3 `data_collection`: collect nothing (see module docstring). Checked against the
# client's resolved options by tests/unit/test_observability.py.
DATA_COLLECTION: dict[str, Any] = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
    "frame_context_lines": 0,
}


def sentry_options(settings: Settings, dsn: str) -> dict[str, Any]:
    """Keyword arguments of `sentry_sdk.init` (without integrations)."""
    return {
        "dsn": dsn,
        "environment": settings.sentry_environment or settings.app_env,
        "release": app_version(),
        "data_collection": dict(DATA_COLLECTION),
        "max_request_body_size": "never",
        # Tracing and profiling stay disabled (no sample rates set).
        "max_breadcrumbs": 30,
        "before_send": scrub_event,
    }


def init_sentry(settings: Settings, transport: Any = None) -> bool:
    """Initialise Sentry when SENTRY_DSN is configured. Returns True if enabled.

    `transport`: tests pass a capturing transport (nothing is sent over the network).
    """
    if settings.sentry_dsn is None or not settings.sentry_dsn.get_secret_value().strip():
        return False
    dsn = settings.sentry_dsn.get_secret_value().strip()
    if not dsn.startswith(("https://", "http://")):
        # A malformed DSN must never prevent the app from starting.
        logger.warning("SENTRY_DSN is not a valid DSN URL: Sentry disabled")
        return False

    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    only_500 = {500}
    try:
        sentry_sdk.init(
            **sentry_options(settings, dsn),
            **({"transport": transport} if transport is not None else {}),
            integrations=[
                StarletteIntegration(failed_request_status_codes=only_500),
                FastApiIntegration(failed_request_status_codes=only_500),
                # Log records become breadcrumbs only, never events of their own.
                LoggingIntegration(level=logging.INFO, event_level=None),
            ],
        )
    except Exception as exc:
        # Error reporting must never prevent the app from starting.
        logger.warning("Sentry initialisation failed (%s): Sentry disabled", type(exc).__name__)
        return False
    logger.info("Sentry enabled (environment=%s)", settings.sentry_environment or settings.app_env)
    return True
