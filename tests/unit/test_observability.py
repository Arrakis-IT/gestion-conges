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


# --- Effective configuration (sentry-sdk 3) -----------------------------------------------

import json  # noqa: E402

import pytest  # noqa: E402
import sentry_sdk  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sentry_sdk.transport import Transport  # noqa: E402

from app.config import Settings  # noqa: E402
from app.observability import init_sentry  # noqa: E402

TEST_DSN = "https://publickey@o0.ingest.de.sentry.io/0"
PII = {
    "name": "Marie Dupont",
    "email": "marie.dupont@example.lu",
    "cookie": "cookie-value-123456",
    "authorization": "Bearer abcdef123456",
    "forwarded_ip": "203.0.113.77",
    "query": "query-email-zz@example.lu",
    "body": "body-password-987654",
    "local": "local-variable-value-4242",
    "absence": "maladie",
}


class CapturingTransport(Transport):
    """Keeps the events instead of sending them."""

    def __init__(self, options=None):
        super().__init__(options)
        self.events: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "event":
                self.events.append(item.payload.json)


@pytest.fixture
def captured():
    transport = CapturingTransport()
    settings = Settings(
        _env_file=None,
        app_secret_key="a-real-secret-key-0123456789-abcdefghijklmnop",
        database_url="postgresql+asyncpg://u:p@db/x",
        sentry_dsn=TEST_DSN,
    )
    assert init_sentry(settings, transport=transport)
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.init()  # back to a disabled client


def test_effective_data_collection_is_all_off(captured):
    options = sentry_sdk.get_client().options
    dc = options["data_collection"]
    assert dc["user_info"] is False
    assert dc["cookies"]["mode"] == "off"
    assert dc["http_headers"]["request"]["mode"] == "off"
    assert dc["http_bodies"] == []
    assert dc["url_query_params"]["mode"] == "off"
    assert dc["database_query_data"] is False
    assert dc["queues"] is False
    assert dc["stack_frame_variables"] is False
    assert dc["frame_context_lines"] == 0
    assert dc["graphql"] == {"document": False, "variables": False}
    assert dc["gen_ai"]["inputs"] is False and dc["gen_ai"]["outputs"] is False
    assert dc["mcp"]["inputs"] is False and dc["mcp"]["outputs"] is False
    assert options["max_request_body_size"] == "never"
    assert options["traces_sample_rate"] is None  # no tracing
    assert options["before_send"] is scrub_event


async def test_no_personal_data_leaves_with_an_unhandled_error(captured):
    app = FastAPI()

    @app.post("/boom")
    async def boom() -> None:
        register_sensitive(PII["name"], PII["email"])
        local_value = PII["local"]  # must not be sent (no frame variables)
        raise RuntimeError(
            f"failed for {PII['name']} <{PII['email']}>: {PII['absence']} {local_value!r}"
        )

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            f"/boom?email={PII['query']}",
            content=f"password={PII['body']}",
            headers={
                "Authorization": PII["authorization"],
                "Cookie": f"session={PII['cookie']}",
                "X-Forwarded-For": PII["forwarded_ip"],
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
    assert response.status_code == 500
    sentry_sdk.get_client().flush()

    assert len(captured.events) == 1
    event = captured.events[0]
    serialized = json.dumps(event).lower()
    for label, value in PII.items():
        assert value.lower() not in serialized, f"{label} leaked to Sentry"
    assert "user" not in event
    assert set(event.get("request", {})) <= {"url", "method"}
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    for frame in event["exception"]["values"][-1]["stacktrace"]["frames"]:
        assert "vars" not in frame
        assert not frame.get("context_line")
