# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Per-IP rate limiting (slowapi, in-memory: the app runs a single worker).

The client IP is `request.client`, which `ClientIPMiddleware` rewrites from
X-Forwarded-For only when the request comes through trusted proxies (TRUSTED_PROXIES).
Per-account limits (login lock, reset requests) live in the auth service.
"""

from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import get_settings

limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")


def login_limit() -> str:
    """Login attempts per IP (RATE_LIMIT_LOGIN_PER_MINUTE)."""
    return f"{get_settings().rate_limit_login_per_minute}/minute"


def reset_limit() -> str:
    """Password reset requests per IP (RATE_LIMIT_RESET_PER_HOUR)."""
    return f"{get_settings().rate_limit_reset_per_hour}/hour"
