# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Application settings loaded from environment variables (and `.env` in development)."""

import ipaddress
from functools import lru_cache
from typing import Annotated, Literal, Self
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

SECRET_KEY_MIN_LENGTH = 32
# Prefix of the development placeholder values shipped in .env.example (refused in production).
DEV_ONLY_PREFIX = "dev-only-"
# Sentry must store events in its EU region (data of health-sector users).
SENTRY_EU_HOST_SUFFIX = ".de.sentry.io"

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class Settings(BaseSettings):
    """All runtime configuration. See `.env.example` for documentation of each variable."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Never echo raw input values (secrets) in validation errors / logs.
        hide_input_in_errors=True,
    )

    # App
    app_env: Literal["development", "production", "test"] = "development"
    app_secret_key: SecretStr = Field(min_length=SECRET_KEY_MIN_LENGTH)
    app_base_url: str = "http://localhost:8000"
    # Locale of the UI, emails and reports. Only "fr" ships; see app/i18n.py.
    default_locale: str = "fr"

    # Database
    database_url: SecretStr

    # Email (SMTP relay: MailerSend in production, Mailpit in development)
    smtp_host: str = "smtp.mailersend.net"
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    mail_sender_email: str = "conges@conges.arrakis.lu"
    mail_sender_name: str = "Arrakis IT - Gestion des congés"
    # Failed emails are retried with a growing delay, up to this many attempts.
    mail_max_attempts: int = 8
    # The app sends queued emails every this many seconds (0: no worker in this process, e.g.
    # tests; the "send-emails" command can then be run by the daily task).
    outbox_interval_seconds: int = 30

    # Dev email override (Mailpit)
    mail_dev_host: str | None = None
    mail_dev_port: int | None = None

    # Cloudflare Turnstile (login and password reset only)
    turnstile_enabled: bool = True
    turnstile_site_key: str | None = None
    turnstile_secret_key: SecretStr | None = None

    # Sentry (EU region only, see SENTRY_EU_HOST_SUFFIX)
    sentry_dsn: SecretStr | None = None
    sentry_environment: str | None = None  # defaults to APP_ENV

    # Reverse proxies whose X-Forwarded-For is trusted (comma-separated IPs / CIDR). Include
    # the reverse proxy network and Cloudflare's ranges. Empty: the TCP peer is the client.
    trusted_proxies: Annotated[list[IPNetwork], NoDecode] = Field(default_factory=list)

    # Rate limiting (per IP)
    rate_limit_login_per_minute: int = 5
    rate_limit_reset_per_hour: int = 10

    # Account lock: N failed logins within the window lock the account for the same duration.
    login_lock_threshold: int = 10
    login_lock_minutes: int = 15
    # Password reset requests per account and hour.
    reset_per_account_per_hour: int = 3

    # Session cookie
    session_cookie_secure: bool = True
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    # Session lifetimes per role.
    session_days_employee: int = 90
    session_days_admin: int = 30
    session_hours_superadmin: int = 12

    # Single-use links (only their hash is stored)
    password_reset_ttl_minutes: int = 60
    invitation_ttl_hours: int = 7 * 24

    # Logging
    log_level: str = "INFO"

    @property
    def is_production(self) -> bool:
        """True when running in the production environment."""
        return self.app_env == "production"

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_networks(cls, value: object) -> object:
        """Accept a comma-separated string of IP addresses / CIDR networks."""
        if isinstance(value, str):
            items = [item.strip() for item in value.split(",") if item.strip()]
            return [ipaddress.ip_network(item, strict=False) for item in items]
        return value

    @model_validator(mode="after")
    def _reject_weak_secret_in_production(self) -> Self:
        """Refuse to start in production with the dev placeholder secret key."""
        secret = self.app_secret_key.get_secret_value()
        if self.is_production and secret.startswith(DEV_ONLY_PREFIX):
            raise ValueError(
                'APP_SECRET_KEY must not start with "dev-only-" in production. '
                'Generate one with: python3 -c "import secrets; print(secrets.token_urlsafe(64))"'
            )
        return self

    @model_validator(mode="after")
    def _require_public_base_url_in_production(self) -> Self:
        """Emailed links are built from APP_BASE_URL: no localhost in production."""
        url = self.app_base_url.lower()
        if self.is_production and (
            not url.startswith("https://") or "localhost" in url or "127.0.0.1" in url
        ):
            raise ValueError(
                "APP_BASE_URL must be the public https:// URL in production "
                "(e.g. https://conges.arrakis.lu): it is used in emailed links."
            )
        return self

    @model_validator(mode="after")
    def _require_eu_sentry(self) -> Self:
        """A configured Sentry DSN must point to Sentry's EU region."""
        dsn = self.sentry_dsn.get_secret_value().strip() if self.sentry_dsn else ""
        if not dsn:
            return self
        host = (urlparse(dsn).hostname or "").lower()
        if not host.endswith(SENTRY_EU_HOST_SUFFIX):
            raise ValueError(
                f"SENTRY_DSN must use Sentry's EU region (host ending in {SENTRY_EU_HOST_SUFFIX})."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance (cached)."""
    return Settings()
