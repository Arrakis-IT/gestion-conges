# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Security headers on every response.

Content-Security-Policy notes
-----------------------------
* No inline scripts anywhere: HTMX and app.js are self-hosted files, HTMX indicator styles
  are disabled and there are no `on*=` handlers. `script-src 'self'` is enough.
* `style-src 'self'` forbids <style> blocks (the PDF template has one, but it is rendered by
  WeasyPrint server-side and never served to browsers).
  No `style` attributes either: no 'unsafe-inline' anywhere.
* Cloudflare Turnstile (when enabled, login and password reset only) needs its script and
  iframe origin. It is the only third-party origin.
* Sentry runs server-side only (Python SDK, no browser SDK): nothing to allow.
* `upgrade-insecure-requests` and HSTS are production only (local dev runs over HTTP).
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings, get_settings

SELF_SOURCE = "'self'"
TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"
HSTS = "max-age=63072000; includeSubDomains; preload"
PERMISSIONS_POLICY = "geolocation=(), microphone=(), camera=(), payment=(), usb=()"


def content_security_policy(settings: Settings) -> str:
    """The CSP header value for the current configuration."""
    script_src = [SELF_SOURCE]
    directives: dict[str, list[str]] = {
        "default-src": [SELF_SOURCE],
        "script-src": script_src,
        "style-src": [SELF_SOURCE],
        "img-src": [SELF_SOURCE],  # the TOTP QR code is served from our own origin
        "font-src": [SELF_SOURCE],
        "connect-src": [SELF_SOURCE],  # HTMX requests
        "form-action": [SELF_SOURCE],
        "frame-ancestors": ["'none'"],
        "base-uri": [SELF_SOURCE],
        "object-src": ["'none'"],
        "manifest-src": [SELF_SOURCE],
        "worker-src": [SELF_SOURCE],
    }
    if settings.turnstile_enabled:
        script_src.append(TURNSTILE_ORIGIN)
        directives["frame-src"] = [TURNSTILE_ORIGIN]
    policy = "; ".join(f"{name} {' '.join(values)}" for name, values in directives.items())
    if settings.is_production:
        policy += "; upgrade-insecure-requests"
    return policy


def security_headers(settings: Settings) -> dict[str, str]:
    """Headers added to every response."""
    headers = {
        "Content-Security-Policy": content_security_policy(settings),
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": PERMISSIONS_POLICY,
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if settings.is_production:
        headers["Strict-Transport-Security"] = HSTS
    return headers


class SecurityHeadersMiddleware:
    """Pure ASGI middleware (does not buffer streaming responses)."""

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        self.app = app
        self._headers = list(security_headers(settings or get_settings()).items())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = self._headers

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in extra:
                    if name not in headers:
                        headers[name] = value
                # Pages and downloads carry personal data: never stored by browsers or
                # shared caches. Static files and the PWA files set their own policy.
                if "cache-control" not in headers and not scope["path"].startswith("/static/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)
