# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Sentry event scrubbing: no email, name, absence type, token, header or body leaves."""

from app.observability import register_sensitive, scrub_event


def _exception_event(message: str) -> dict:
    return {"exception": {"values": [{"type": "IntegrityError", "value": message}]}}


def _value(event: dict) -> str:
    return event["exception"]["values"][0]["value"]


def test_request_data_removed():
    event = {
        "user": {"email": "a@example.lu"},
        "server_name": "host",
        "request": {
            "url": "https://conges.example.lu/invitation/abcDEF123",
            "headers": {"Cookie": "session=1", "User-Agent": "x"},
            "cookies": {"session": "1"},
            "data": {"password": "secret"},
            "query_string": "email=a@example.lu",
        },
    }
    scrubbed = scrub_event(event)
    assert "user" not in scrubbed
    assert "server_name" not in scrubbed
    request = scrubbed["request"]
    assert set(request) == {"url"}
    assert request["url"] == "https://conges.example.lu/invitation/[token]"


def test_emails_and_ips_masked():
    event = scrub_event(_exception_event("mail to marie@example.lu from 192.168.1.20 failed"))
    assert _value(event) == "mail to [email] from [ip] failed"


def test_absence_types_masked_in_any_language():
    event = scrub_event(_exception_event("kind=sickness label Maladie ou accident, maternité"))
    value = _value(event)
    assert "sickness" not in value.lower()
    assert "maladie" not in value.lower()
    assert "maternit" not in value.lower()
    assert "[absence]" in value


def test_quoted_values_and_postgres_details_masked():
    event = scrub_event(
        _exception_event(
            'duplicate key: Key (full_name)=(Marie Dupont) already exists; name "Jean Martin"'
        )
    )
    value = _value(event)
    assert "Marie" not in value
    assert "Jean" not in value
    assert "(full_name)=([redacted])" in value


def test_registered_names_masked():
    register_sensitive("Anne Muller", None, "x")
    event = scrub_event(_exception_event("could not process request of Anne Muller"))
    assert _value(event) == "could not process request of [redacted]"


def test_query_breadcrumbs_dropped():
    event = {
        "breadcrumbs": {
            "values": [
                {"category": "query", "message": "SELECT … WHERE full_name = 'X'"},
                {"category": "log", "message": "Email sent"},
            ]
        }
    }
    scrubbed = scrub_event(event)
    assert scrubbed["breadcrumbs"]["values"] == [{"category": "log", "message": "Email sent"}]
