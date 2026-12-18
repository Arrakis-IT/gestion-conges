# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Settings validation (production safeguards, Sentry EU region, trusted proxies)."""

import ipaddress

import pytest
from pydantic import ValidationError

from app.config import Settings

BASE = {
    "app_secret_key": "a-real-secret-key-0123456789-abcdefghijklmnop",
    "database_url": "postgresql+asyncpg://u:p@db/x",
}
PROD = {**BASE, "app_env": "production", "app_base_url": "https://conges.example.lu"}


def make(**overrides: object) -> Settings:
    return Settings(_env_file=None, **{**BASE, **overrides})  # type: ignore[arg-type]


def test_defaults_match_the_specification():
    settings = make()
    assert settings.session_days_employee == 90
    assert settings.session_days_admin == 30
    assert settings.session_hours_superadmin == 12
    assert settings.invitation_ttl_hours == 7 * 24
    assert settings.password_reset_ttl_minutes == 60
    assert settings.mail_sender_email == "conges@conges.arrakis.lu"
    assert settings.default_locale == "fr"


def test_dev_secret_refused_in_production():
    with pytest.raises(ValidationError):
        make(**{**PROD, "app_secret_key": "dev-only-" + "x" * 40})


def test_short_secret_refused():
    with pytest.raises(ValidationError):
        make(app_secret_key="short")


@pytest.mark.parametrize("url", ["http://conges.example.lu", "https://localhost:8000"])
def test_public_https_base_url_required_in_production(url: str):
    with pytest.raises(ValidationError):
        make(**{**PROD, "app_base_url": url})


def test_production_settings_accepted():
    assert make(**PROD).is_production


def test_sentry_must_use_the_eu_region():
    with pytest.raises(ValidationError):
        make(sentry_dsn="https://key@o1.ingest.us.sentry.io/1")
    settings = make(sentry_dsn="https://key@o1.ingest.de.sentry.io/1")
    assert settings.sentry_dsn is not None
    assert make(sentry_dsn="").sentry_dsn is not None  # empty = disabled, accepted


def test_trusted_proxies_parsed_from_comma_separated_list():
    settings = make(trusted_proxies="172.18.0.0/16, 173.245.48.0/20,2400:cb00::/32, 10.0.0.1")
    assert settings.trusted_proxies == [
        ipaddress.ip_network("172.18.0.0/16"),
        ipaddress.ip_network("173.245.48.0/20"),
        ipaddress.ip_network("2400:cb00::/32"),
        ipaddress.ip_network("10.0.0.1/32"),
    ]
    assert make(trusted_proxies="").trusted_proxies == []


def test_invalid_trusted_proxy_refused():
    with pytest.raises(ValidationError):
        make(trusted_proxies="not-an-ip")
