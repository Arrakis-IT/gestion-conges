# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Corrections after the local test of phase 5: menu text, one line per day on the approval
screen when both half days agree, the negative-balance box outside the live refresh, wide
pages, sickness shown over a vacation, the cancellation request screen and the order of
"Mes absences"."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay
from app.models import Absence
from tests.conftest import post_form
from tests.factories import sign_in
from tests.integration.test_absences import FRI, MON, _absence, _fresh, _period, _text

pytestmark = pytest.mark.usefixtures("db")


async def test_menu_says_to_validate(client, db, team):
    await sign_in(client, db, team.admin)
    text = _text(await client.get("/"))
    assert ">À valider<" in text and "À décider" not in text
    assert "<h1>À valider</h1>" in _text(await client.get("/validation"))


async def test_same_half_days_on_one_line(client, db, team):
    """Bob away all Monday: one "Journée" line with his name once."""
    request = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    await _absence(db, team.bob, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, MON)
    await sign_in(client, db, team.admin)
    text = " ".join(_text(await client.get(f"/validation/{request.id}")).split())
    assert "Journée : 0 présent si approuvée / minimum 1" in text
    assert "Matin :" not in text and "Après-midi :" not in text
    assert text.count("Bob Fictif") == 1


async def test_different_half_days_on_two_lines(client, db, team):
    """Bob away on Monday afternoon only: the morning and the afternoon differ."""
    request = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    bob = await _absence(db, team.bob, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, MON)
    bob.start_half = HalfDay.AFTERNOON
    await db.commit()
    await sign_in(client, db, team.admin)
    text = " ".join(_text(await client.get(f"/validation/{request.id}")).split())
    assert "Matin : 1 présent si approuvée" in text
    assert "Après-midi : 0 présent si approuvée" in text
    assert "Journée :" not in text


async def test_negative_balance_box_is_not_refreshed(client, db, team):
    """The live summary only listens to the period fields: ticking the box does not redraw
    the summary (which would untick it)."""
    await sign_in(client, db, team.admin)
    page = await post_form(
        client,
        f"/employes/{team.alice.id}/absences",
        _period(date(2027, 1, 4), date(2027, 8, 31)),
    )
    text = page.text
    form = re.search(r"<form [^>]*hx-post=[^>]*>", text)
    assert form, "no live form"
    assert 'hx-trigger="rangechange, change from:#absence-fields"' in form.group(0)
    fields = text.index('id="absence-fields"')
    aside = text.index('<aside class="absence-side')
    box = text.index('name="confirm_negative"')
    # The box is in the summary, outside the fields the refresh listens to.
    assert fields < aside < box
    assert 'name="confirm_negative"' not in text[fields:aside]


@pytest.mark.parametrize(
    "url", ["/postes", "/cabinet", "/compte", "/employes/{alice}", "/", "/absences/nouvelle"]
)
async def test_wide_pages_on_desktop(client, db, team, url):
    user = team.alice_user if url in ("/", "/absences/nouvelle") else team.admin
    await sign_in(client, db, user)
    page = await client.get(url.format(alice=team.alice.id))
    assert page.status_code == 200
    assert "panel narrow" not in page.text
    assert "page-grid" in page.text or "absence-form" in page.text


async def test_sickness_shown_over_a_vacation_in_the_calendar(client, db, team):
    vacation = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, FRI
    )
    wednesday = MON + timedelta(days=2)
    sickness = await _absence(
        db, team.alice, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, wednesday, wednesday
    )
    await sign_in(client, db, team.admin)
    text = (await client.get("/calendrier?mois=2027-03")).text
    assert text.count(f'href="/validation/{vacation.id}">C<') == 4
    assert text.count(f'href="/validation/{sickness.id}">Mal<') == 1


async def test_cancellation_request_screen_has_two_buttons(client, db, team):
    approved = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, FRI
    )
    approved.cancellation_requested_at = datetime(2026, 12, 1, 9, tzinfo=UTC)
    await db.commit()
    await sign_in(client, db, team.admin)
    text = _text(await client.get(f"/validation/{approved.id}"))
    assert "Accepter l'annulation" in text and "Refuser l'annulation" in text
    assert "En cas de refus, le congé est maintenu." in text
    assert "Annuler cette absence" not in text
    assert f"/validation/{approved.id}/annuler" not in text
    # The direct cancellation is on the employee's record, behind a confirmation.
    record = _text(await client.get(f"/employes/{team.alice.id}?annee=2027"))
    assert "Annuler cette absence" in record
    assert f'action="/validation/{approved.id}/annuler"' in record
    response = await post_form(client, f"/validation/{approved.id}/annuler")
    assert response.status_code == 303
    assert response.headers["location"] == f"/employes/{team.alice.id}#absences"
    assert (await _fresh(approved.id)).status == AbsenceStatus.CANCELLED


async def test_my_absences_most_recent_request_first(client, db, team):
    early_request = await _absence(
        db,
        team.alice,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 6, 7),
        date(2027, 6, 7),
    )
    late_request = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON
    )
    early_request.submitted_at = datetime(2026, 11, 1, 9, tzinfo=UTC)
    late_request.submitted_at = datetime(2026, 12, 1, 9, tzinfo=UTC)
    await db.commit()
    await sign_in(client, db, team.alice_user)
    text = (await client.get("/absences")).text
    # Submitted last, starts first: listed first.
    assert text.index(f"/absences/{late_request.id}/") < text.index(
        f"/absences/{early_request.id}/"
    )
    assert len((await db.scalars(select(Absence))).all()) == 2
