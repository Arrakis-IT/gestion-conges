# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Date-range picker of the absence forms (phase 5 review): the data it receives (never the
type of an absence), the fallback without JavaScript (plain date fields), the live summary
(HTMX fragments) and the confirm step bound to the values previewed. The component itself
is tested with node (tests/js/range-picker.test.js)."""

import html
import json
import re
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.engine.enums import AbsenceKind, AbsenceStatus, Presence
from app.models import Absence
from app.services import datepicker
from tests.conftest import post_form
from tests.factories import add_schedule, sign_in
from tests.integration.test_absences import (
    FORBIDDEN_IN_EMAILS,
    FRI,
    MON,
    _absence,
    _confirm,
    _period,
    _text,
)

pytestmark = pytest.mark.usefixtures("db")

TYPE_WORDS = (*FORBIDDEN_IN_EMAILS, "acances", "vacation", "sickness", "special")


def _picker(response) -> dict:  # type: ignore[no-untyped-def,type-arg]
    """data-config of the picker in a page."""
    match = re.search(r"data-config='([^']*)'", response.text)
    assert match, "no picker in the page"
    return json.loads(html.unescape(match.group(1)))


def test_end_of_month_after():
    assert datepicker.end_of_month_after(date(2026, 12, 18), 18) == date(2028, 6, 30)
    assert datepicker.end_of_month_after(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert datepicker.start_of_previous_year(date(2026, 12, 18)) == date(2025, 1, 1)


async def test_form_keeps_the_plain_fields_without_javascript(client, db, team):
    """The picker is hidden in the HTML (shown by the script) and the date fields stay: a
    browser without JavaScript posts them as before."""
    await sign_in(client, db, team.alice_user)
    page = await client.get("/absences/nouvelle")
    assert page.status_code == 200
    text = page.text
    assert re.search(r'<div id="rp-dates" class="range-picker" data-range-picker hidden', text)
    assert 'type="date" id="start_date" name="start_date"' in text
    assert 'type="date" id="end_date" name="end_date"' in text
    assert "data-date-fields" in text and "data-half-fields" in text
    assert "/static/js/range-picker.js" in text
    # Served from 'self', no inline script (CSP unchanged).
    assert "<script>" not in text and "onclick" not in text
    assert page.headers["content-security-policy"].count("'unsafe-inline'") == 0
    # The plain two-step flow still works.
    data = _period(MON, FRI)
    preview = await post_form(client, "/absences", data)
    assert preview.status_code == 200 and "Récapitulatif" in _text(preview)
    assert f'name="previewed" value="vacation|{MON}|full|{FRI}|full"' in preview.text
    assert (await post_form(client, "/absences", _confirm(data))).status_code == 303


async def test_picker_data_of_the_employee(client, db, team):
    """Bounds, holidays, days off, half-worked days and own absences by status only."""
    # From 2027: Wednesday worked in the morning only.
    schedule = await add_schedule(db, team.alice, valid_from=date(2027, 1, 1))
    schedule.days[2].presence = Presence.MORNING
    schedule.days[2].hours = 4
    await _absence(db, team.alice, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, MON, MON)
    await _absence(
        db,
        team.alice,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 4, 5),
        FRI + timedelta(days=35),
    )
    await _absence(
        db,
        team.alice,
        AbsenceKind.SPECIAL_LEAVE,
        AbsenceStatus.REJECTED,
        date(2027, 5, 3),
        date(2027, 5, 3),
    )
    await _absence(db, team.bob, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, FRI)
    await sign_in(client, db, team.alice_user)
    config = _picker(await client.get("/absences/nouvelle"))
    today = date.fromisoformat(config["today"])
    assert config["min"] == today.isoformat()  # a request cannot start in the past
    assert config["max"] == datepicker.end_of_month_after(today, 18).isoformat()
    assert "2027-05-01" in config["holidays"]  # Labour Day
    assert "2027-03-06" in config["off"] and "2027-03-07" in config["off"]  # weekend
    assert "2027-03-03" in config["partial"] and "2027-03-01" not in config["partial"]
    # Alice's own pending / approved absences, not the rejected one, not Bob's; no type.
    assert sorted(config["absences"], key=lambda a: a["start"]) == [
        {"start": "2027-03-01", "end": "2027-03-01", "status": "approved"},
        {"start": "2027-04-05", "end": "2027-04-09", "status": "pending"},
    ]
    raw = json.dumps(config).lower()
    for word in TYPE_WORDS:
        assert word not in raw
    # A sickness can be declared afterwards: the picker starts on 1 January last year, not
    # before the hire date.
    sickness = _picker(await client.get("/absences/nouvelle?type=maladie"))
    first = max(date(today.year - 1, 1, 1), team.alice.hire_date)
    assert sickness["min"] == first.isoformat()


async def test_picker_of_the_administrator_and_of_the_sickness_screen(client, db, team):
    sickness = await _absence(
        db, team.alice, AbsenceKind.SICKNESS, AbsenceStatus.PENDING, MON, MON + timedelta(days=1)
    )
    await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, FRI, FRI)
    await sign_in(client, db, team.admin)
    record = _picker(await client.get(f"/employes/{team.alice.id}/absences/nouvelle"))
    assert record["min"] == team.alice.hire_date.isoformat()  # hired 1 Jan 2026
    assert {a["start"] for a in record["absences"]} == {MON.isoformat(), FRI.isoformat()}
    # The sickness being confirmed is not marked as an absence of its own.
    screen = _picker(await client.get(f"/validation/{sickness.id}"))
    assert screen["absences"] == [
        {"start": FRI.isoformat(), "end": FRI.isoformat(), "status": "approved"}
    ]
    # A vacation request has no date fields on its screen.
    request = await _absence(
        db,
        team.alice,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 6, 7),
        date(2027, 6, 7),
    )
    assert "data-range-picker" not in (await client.get(f"/validation/{request.id}")).text


async def test_live_summary_of_the_employee(client, db, team):
    await sign_in(client, db, team.alice_user)
    url = "/absences/apercu"
    hint = await post_form(client, url, {"kind": "vacation", "start_date": "", "end_date": ""})
    assert hint.status_code == 200 and "Choisissez les dates" in _text(hint)
    assert "<html" not in hint.text  # a fragment
    ok = await post_form(client, url, _period(MON, FRI))
    assert ok.status_code == 200 and "Récapitulatif" in _text(ok)
    assert 'name="confirm" value="1"' in ok.text and "Envoyer la demande" in _text(ok)
    assert f'value="vacation|{MON}|full|{FRI}|full"' in ok.text
    # The same checks as the form, shown as an alert.
    past = await post_form(client, url, _period(date(2026, 1, 5)))
    assert past.status_code == 200 and 'role="alert"' in past.text
    assert "dans le passé" in _text(past)
    # Beyond the balance: no confirm button.
    big = await post_form(client, url, _period(date(2027, 1, 4), date(2027, 8, 31)))
    assert "Il manque" in _text(big) and 'name="confirm"' not in big.text
    # Only the employee's own form: another kind is refused.
    other = await post_form(client, url, {**_period(MON), "kind": "maternity"})
    assert "Choisissez le type" in _text(other)
    assert not (await db.scalars(select(Absence))).all()


async def test_confirm_sends_only_what_was_previewed(client, db, team):
    """Dates changed after the summary: the confirm shows the new summary, sends nothing."""
    await sign_in(client, db, team.alice_user)
    stale = _confirm(_period(MON, FRI)) | {"end_date": (FRI + timedelta(days=7)).isoformat()}
    response = await post_form(client, "/absences", stale)
    assert response.status_code == 200 and "Récapitulatif" in _text(response)
    assert not (await db.scalars(select(Absence))).all()
    missing = _period(MON, FRI) | {"confirm": "1"}
    assert (await post_form(client, "/absences", missing)).status_code == 200
    assert not (await db.scalars(select(Absence))).all()


async def test_live_summary_of_the_administrator(client, db, team):
    await sign_in(client, db, team.admin)
    url = f"/employes/{team.alice.id}/absences/apercu"
    big = await post_form(client, url, _period(date(2027, 1, 4), date(2027, 8, 31)))
    assert big.status_code == 200 and "Il manque" in _text(big)
    # The administrator may record it, with the express confirmation.
    assert 'name="confirm_negative"' in big.text and "Enregistrer l'absence" in _text(big)
    maternity = await post_form(client, url, {**_period(MON, FRI), "kind": "maternity"})
    assert "n'est pas décomptée" in _text(maternity)


async def test_employee_cannot_use_the_administrator_summary(client, db, team):
    await sign_in(client, db, team.alice_user)
    response = await post_form(
        client, f"/employes/{team.alice.id}/absences/apercu", _period(MON, FRI)
    )
    assert response.status_code in (403, 404)


async def test_validation_texts(client, db, team):
    await sign_in(client, db, team.admin)
    for page in ("/validation", "/"):
        text = _text(await client.get(page))
        assert "Demandes à valider" in text and "Maladies à confirmer" in text
        assert "Annulations à valider" in text
