# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Requests and absences (spec 7): employee requests with the cost shown before sending,
approval screen with the traffic light, sickness, cancellations, administrator entries,
emails through the queue (never naming the type except vacation) and the team calendar
(never showing the type)."""

import html
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import get_sessionmaker
from app.engine.enums import AbsenceKind, AbsenceStatus, EmailStatus, PeerVisibility, Role
from app.models import Absence, AuditLog, Clinic, EmailOutbox, Employee, Position, User
from app.services import balances, outbox
from app.timeutils import today_local
from tests.conftest import FakeMailer, post_form
from tests.factories import make_clinic, make_employee, make_user, sign_in

pytestmark = pytest.mark.usefixtures("db")

# A week of March 2027 (Monday to Friday), always in the future in these tests.
MON, FRI = date(2027, 3, 1), date(2027, 3, 5)
# Type names that must never reach an email or a colleague (French catalog).
FORBIDDEN_IN_EMAILS = ("aladie", "ccident", "aternité", "ccueil", "arental", "xtraordinaire")


@dataclass
class Team:
    clinic: Clinic
    position: Position
    admin: User
    alice: Employee  # the requester
    alice_user: User
    bob: Employee  # colleague, same position
    bob_user: User


@pytest.fixture
async def team(db) -> Team:
    clinic = await make_clinic(db)
    admin = await make_user(db, role=Role.ADMIN, clinic=clinic, full_name="Admin Fictif")
    alice = await make_employee(db, clinic, full_name="Alice Fictive", hire_date=date(2026, 1, 1))
    bob = await make_employee(db, clinic, full_name="Bob Fictif", hire_date=date(2026, 1, 1))
    position = await db.get_one(Position, alice.position_id)
    position.min_present = 1
    bob.position_id = position.id
    await db.commit()
    return Team(
        clinic,
        position,
        admin,
        alice,
        await db.get_one(User, alice.user_id),
        bob,
        await db.get_one(User, bob.user_id),
    )


def _period(start: date, end: date | None = None, **extra: str) -> dict[str, str]:
    return {
        "kind": "vacation",
        "start_date": start.isoformat(),
        "end_date": (end or start).isoformat(),
        **extra,
    }


async def _absence(db, employee, kind, status, start, end) -> Absence:  # type: ignore[no-untyped-def]
    row = Absence(
        clinic_id=employee.clinic_id,
        employee_id=employee.id,
        kind=kind,
        status=status,
        start_date=start,
        end_date=end,
        rejection_reason="Motif" if status == AbsenceStatus.REJECTED else None,
    )
    db.add(row)
    await db.commit()
    return row


async def _emails(db) -> list[EmailOutbox]:  # type: ignore[no-untyped-def]
    async with get_sessionmaker()() as raw:
        return list((await raw.scalars(select(EmailOutbox).order_by(EmailOutbox.created_at))).all())


async def _fresh(absence_id) -> Absence:  # type: ignore[no-untyped-def]
    async with get_sessionmaker()() as raw:
        return await raw.get_one(Absence, absence_id)


async def _summary(team: Team) -> balances.BalanceSummary:
    """Balance of Alice for 2027, read in a fresh session (the routes changed rows)."""
    async with get_sessionmaker()() as raw:
        employee = await raw.get_one(Employee, team.alice.id)
        clinic = await raw.get_one(Clinic, team.clinic.id)
        return await balances.summary(raw, employee, clinic, 2027, today_local())


def _text(response) -> str:  # type: ignore[no-untyped-def]
    """Page text with HTML entities decoded (apostrophes are escaped)."""
    return html.unescape(response.text)


def _assert_no_type(rows: list[EmailOutbox]) -> None:
    for row in rows:
        for text in (row.subject, row.body_text, row.body_html or ""):
            for word in FORBIDDEN_IN_EMAILS:
                assert word not in text, (row.template, word)


# --- Employee requests -------------------------------------------------------------------


async def test_request_shows_the_cost_then_is_sent(client, db, team):
    await sign_in(client, db, team.alice_user)
    assert "Demander un congé" in (await client.get("/")).text
    form = await client.get("/absences/nouvelle")
    assert form.status_code == 200
    preview = await post_form(client, "/absences", _period(MON, FRI))
    assert preview.status_code == 200
    assert "Récapitulatif" in preview.text and "40 h" in preview.text
    assert "Droit annuel 2027" in preview.text  # taken from the 2027 entitlement
    assert not (await db.scalars(select(Absence))).all()  # nothing sent yet

    sent = await post_form(client, "/absences", _period(MON, FRI, confirm="1"))
    assert sent.status_code == 303
    [absence] = (await db.scalars(select(Absence))).all()
    assert absence.status == AbsenceStatus.PENDING and absence.created_by_id == team.alice_user.id
    [email] = await _emails(db)
    assert email.to_address == team.admin.email and email.template == "request_submitted"
    assert "Alice Fictive demande un congé du 1 mars 2027 au 5 mars 2027" in email.body_text
    assert f"/validation/{absence.id}" in email.body_text
    # Pending requests reserve hours.
    summary = await _summary(team)
    assert summary.reserved == Decimal(40)
    page = await client.get("/absences")
    assert "En attente" in page.text
    entry = await db.scalar(select(AuditLog).where(AuditLog.action == "absence_requested"))
    assert entry is not None and entry.target_id == str(absence.id)


async def test_half_days_cost_half_the_hours(client, db, team):
    await sign_in(client, db, team.alice_user)
    one = await post_form(client, "/absences", _period(MON, start_half="afternoon"))
    assert "4 h" in one.text
    two = await post_form(
        client, "/absences", _period(MON, FRI, start_half="afternoon", end_half="morning")
    )
    assert "32 h" in two.text


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_period(date(2026, 1, 5)), "dans le passé"),
        (_period(FRI, MON), "ne peut pas précéder"),
        (_period(date(2027, 3, 6), date(2027, 3, 7)), "aucun jour travaillé"),
        ({**_period(MON), "kind": "maternity"}, "Choisissez le type"),  # administrator only
    ],
)
async def test_invalid_requests(client, db, team, data, message):
    await sign_in(client, db, team.alice_user)
    for step in ({}, {"confirm": "1"}):
        response = await post_form(client, "/absences", data | step)
        assert response.status_code == 400, data
        assert message in _text(response)
    assert not (await db.scalars(select(Absence))).all()


async def test_request_beyond_the_balance(client, db, team):
    """The cost is shown (with what is missing), but the request cannot be sent."""
    await sign_in(client, db, team.alice_user)
    data = _period(date(2027, 1, 4), date(2027, 8, 31))
    preview = await post_form(client, "/absences", data)
    assert preview.status_code == 200 and "Il manque" in _text(preview)
    assert "Envoyer la demande" not in preview.text
    sent = await post_form(client, "/absences", data | {"confirm": "1"})
    assert sent.status_code == 400 and "il manque" in _text(sent)
    assert not (await db.scalars(select(Absence))).all()


async def test_no_overlap_with_own_absences(client, db, team):
    await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    await sign_in(client, db, team.alice_user)
    response = await post_form(client, "/absences", _period(MON, FRI, confirm="1"))
    assert response.status_code == 400 and "couvre déjà" in _text(response)
    # A rejected or cancelled one does not count; the afternoon does not overlap a morning.
    ok = await post_form(
        client, "/absences", _period(date(2027, 3, 8), start_half="afternoon", confirm="1")
    )
    assert ok.status_code == 303


async def test_half_day_refused_on_a_partial_presence_day(client, db, team):
    from tests.factories import add_schedule

    await add_schedule(db, team.alice, date(2027, 1, 1))
    schedule = sorted(team.alice.schedules, key=lambda s: s.valid_from)[-1]
    schedule.days[0].presence = "morning"
    await db.commit()
    await sign_in(client, db, team.alice_user)
    response = await post_form(client, "/absences", _period(MON, start_half="afternoon"))
    assert response.status_code == 400 and "journée entière" in _text(response)


# --- Approval screen and traffic light ---------------------------------------------------


async def test_approval_screen_with_traffic_light(client, db, team):
    bob_absence = await _absence(
        db, team.bob, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, MON, date(2027, 3, 2)
    )
    request = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, FRI)
    await sign_in(client, db, team.admin)
    page = await client.get(f"/validation/{request.id}")
    assert page.status_code == 200
    # Red: with Bob absent, approving leaves nobody (minimum 1) on Monday and Tuesday.
    assert "Rouge : sous le minimum du poste si approuvée" in page.text
    assert "Bob Fictif" in page.text and "validée" in page.text
    assert "Maladie" not in page.text.split("Même poste")[1]  # never the colleague's type
    assert "40 h" in page.text and "Solde restant si approuvée" in page.text
    # The proposed reason names neither the colleague nor the type.
    assert "Autre absence au même poste du 1 mars 2027 au 2 mars 2027" in _text(page)
    assert str(bob_absence.id) not in page.text

    team.position.min_present = None
    await db.commit()
    amber = await client.get(f"/validation/{request.id}")
    assert "Orange : quelqu'un coïncide" in _text(amber)
    bob_absence.status = AbsenceStatus.CANCELLED
    await db.commit()
    green = await client.get(f"/validation/{request.id}")
    assert "Vert : personne du même poste ne coïncide" in green.text


async def test_approve_and_reject(client, db, team):
    first = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, FRI)
    second = await _absence(
        db,
        team.alice,
        AbsenceKind.SPECIAL_LEAVE,
        AbsenceStatus.PENDING,
        date(2027, 4, 5),
        date(2027, 4, 5),
    )
    await sign_in(client, db, team.admin)
    assert (await post_form(client, f"/validation/{first.id}/approuver")).status_code == 303
    approved = await _fresh(first.id)
    assert approved.status == AbsenceStatus.APPROVED and approved.decided_by_id == team.admin.id
    summary = await _summary(team)
    assert sum(line.consumed for line in summary.lines) == Decimal(40)

    empty = await post_form(client, f"/validation/{second.id}/refuser", {"reason": " "})
    assert empty.status_code == 400
    response = await post_form(
        client, f"/validation/{second.id}/refuser", {"reason": "Fermeture du cabinet"}
    )
    assert response.status_code == 303
    rejected = await _fresh(second.id)
    assert rejected.status == AbsenceStatus.REJECTED
    assert rejected.rejection_reason == "Fermeture du cabinet"
    # Deciding twice is refused.
    again = await post_form(client, f"/validation/{first.id}/approuver")
    assert again.status_code == 400

    emails = await _emails(db)
    assert [e.template for e in emails] == ["approved", "rejected"]
    assert (
        "Votre demande de congé du 1 mars 2027 au 5 mars 2027 a été approuvée."
        in emails[0].body_text
    )
    assert "Votre demande d'absence du 5 avr. 2027" in emails[1].body_text
    assert "Fermeture du cabinet" in emails[1].body_text
    _assert_no_type(emails)
    await sign_in(client, db, team.alice_user)
    assert "Motif : Fermeture du cabinet" in (await client.get("/absences")).text


async def test_approval_rechecks_the_balance(client, db, team):
    """Two pending requests that each fit but not together: the second approval needs an
    express confirmation of the negative balance."""
    big = await _absence(
        db,
        team.alice,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 5, 3),
        date(2027, 8, 27),
    )  # 17 weeks: 680 h requested, far beyond 208 h + compensatory hours
    await sign_in(client, db, team.admin)
    refused = await post_form(client, f"/validation/{big.id}/approuver")
    assert refused.status_code == 400
    assert "J'accepte un solde négatif" in _text(refused)
    assert (await _fresh(big.id)).status == AbsenceStatus.PENDING
    accepted = await post_form(client, f"/validation/{big.id}/approuver", {"confirm_negative": "1"})
    assert accepted.status_code == 303
    row = await _fresh(big.id)
    assert row.status == AbsenceStatus.APPROVED and row.negative_balance_confirmed


# --- Sickness ----------------------------------------------------------------------------


async def test_sickness_declared_confirmed_and_gives_back_vacation(client, db, team):
    vacation = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, FRI
    )
    await sign_in(client, db, team.alice_user)
    form = await client.get("/absences/nouvelle?type=maladie")
    assert "ne remplace pas" in form.text and "certificat médical" in form.text
    data = {**_period(date(2027, 3, 3), date(2027, 3, 4)), "kind": "sickness", "confirm": "1"}
    assert (await post_form(client, "/absences", data)).status_code == 303
    sickness = await db.scalar(select(Absence).where(Absence.kind == AbsenceKind.SICKNESS))
    assert sickness.status == AbsenceStatus.PENDING
    [declared] = await _emails(db)
    assert declared.template == "absence_declared"
    assert "Alice Fictive a déclaré une absence" in declared.body_text
    # Declared, not confirmed yet: the vacation still costs 40 h.
    before = await _summary(team)
    assert sum(line.consumed for line in before.lines) == Decimal(40)

    await sign_in(client, db, team.admin)
    page = await client.get(f"/validation/{sickness.id}")
    assert "À confirmer" in page.text and "Confirmer" in page.text
    extended = {**_period(date(2027, 3, 3), FRI), "kind": "sickness"}
    assert (
        await post_form(client, f"/validation/{sickness.id}/confirmer", extended)
    ).status_code == 303
    confirmed = await _fresh(sickness.id)
    assert confirmed.status == AbsenceStatus.APPROVED and confirmed.end_date == FRI
    # Wednesday to Friday are given back: 16 h left of the 40.
    after = await _summary(team)
    assert sum(line.consumed for line in after.lines) == Decimal(16)
    assert (await _fresh(vacation.id)).status == AbsenceStatus.APPROVED
    emails = await _emails(db)
    assert emails[-1].template == "updated"  # dates corrected
    _assert_no_type(emails)


# --- Cancellations -----------------------------------------------------------------------


async def test_employee_cancels_pending_and_asks_to_cancel_approved(client, db, team):
    pending = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    approved = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, FRI, FRI
    )
    sickness = await _absence(
        db,
        team.alice,
        AbsenceKind.SICKNESS,
        AbsenceStatus.APPROVED,
        date(2027, 3, 3),
        date(2027, 3, 3),
    )
    await sign_in(client, db, team.alice_user)
    assert (await post_form(client, f"/absences/{pending.id}/annuler")).status_code == 303
    assert (await _fresh(pending.id)).status == AbsenceStatus.CANCELLED
    assert (await post_form(client, f"/absences/{approved.id}/annuler")).status_code == 303
    asked = await _fresh(approved.id)
    assert asked.status == AbsenceStatus.APPROVED and asked.cancellation_requested_at
    # A confirmed sickness cannot be cancelled by the employee.
    await post_form(client, f"/absences/{sickness.id}/annuler")
    assert (await _fresh(sickness.id)).status == AbsenceStatus.APPROVED

    await sign_in(client, db, team.admin)
    listing = await client.get("/validation")
    assert "Annulations à décider" in listing.text and "Alice Fictive" in listing.text
    response = await post_form(client, f"/validation/{approved.id}/annulation", {"accept": "1"})
    assert response.status_code == 303
    assert (await _fresh(approved.id)).status == AbsenceStatus.CANCELLED
    cancel = await post_form(client, f"/validation/{sickness.id}/annuler")
    assert cancel.status_code == 303
    assert (await _fresh(sickness.id)).status == AbsenceStatus.CANCELLED
    templates = [e.template for e in await _emails(db)]
    assert templates == [
        "cancelled_by_employee",
        "cancellation_requested",
        "cancellation_accepted",
        "cancelled_by_admin",
    ]
    _assert_no_type(await _emails(db))


async def test_cancellation_can_be_refused(client, db, team):
    approved = await _absence(
        db, team.alice, AbsenceKind.VACATION, AbsenceStatus.APPROVED, MON, MON
    )
    await sign_in(client, db, team.alice_user)
    await post_form(client, f"/absences/{approved.id}/annuler")
    await sign_in(client, db, team.admin)
    await post_form(client, f"/validation/{approved.id}/annulation", {"accept": "0"})
    row = await _fresh(approved.id)
    assert row.status == AbsenceStatus.APPROVED and row.cancellation_requested_at is None


# --- Administrator entries ---------------------------------------------------------------


async def test_admin_records_absences_of_any_type(client, db, team):
    await sign_in(client, db, team.admin)
    url = f"/employes/{team.alice.id}/absences"
    assert (await client.get(f"{url}/nouvelle")).status_code == 200
    maternity = {**_period(date(2027, 6, 1), date(2027, 9, 30)), "kind": "maternity"}
    preview = await post_form(client, url, maternity)
    assert "n'est pas décomptée" in _text(preview)
    assert (await post_form(client, url, maternity | {"confirm": "1"})).status_code == 303
    row = await db.scalar(select(Absence).where(Absence.kind == AbsenceKind.MATERNITY))
    assert row.status == AbsenceStatus.APPROVED and row.created_by_id == team.admin.id
    # A vacation in the past is possible for the administrator; beyond the balance it needs
    # an express confirmation.
    big = _period(date(2027, 1, 4), date(2027, 5, 28), confirm="1")
    refused = await post_form(client, url, big)
    assert refused.status_code == 400 and "J'accepte un solde négatif" in _text(refused)
    assert (await post_form(client, url, big | {"confirm_negative": "1"})).status_code == 303
    emails = await _emails(db)
    assert [e.template for e in emails] == ["recorded", "recorded"]
    assert emails[0].to_address == team.alice_user.email
    assert (
        "Une absence du 1 juin 2027 au 30 sept. 2027 a été enregistrée pour vous."
        in emails[0].body_text
    )
    _assert_no_type(emails)
    detail = await client.get(f"/employes/{team.alice.id}?annee=2027")
    assert "Congé de maternité" in detail.text  # the administrator sees the type


# --- What colleagues see -----------------------------------------------------------------


async def test_team_calendar_never_shows_the_type(client, db, team):
    team.clinic.peer_visibility = PeerVisibility.TEAM_CALENDAR
    await _absence(db, team.bob, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, MON, FRI)
    await _absence(
        db,
        team.bob,
        AbsenceKind.SPECIAL_LEAVE,
        AbsenceStatus.APPROVED,
        date(2027, 3, 8),
        date(2027, 3, 8),
    )
    await _absence(  # pending: not shown to colleagues
        db,
        team.bob,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 3, 15),
        date(2027, 3, 15),
    )
    await sign_in(client, db, team.alice_user)
    page = await client.get("/equipe?mois=2027-03")
    assert page.status_code == 200
    assert "Bob Fictif" in page.text and page.text.count('class="absent"') == 6
    html = page.text.lower()
    for word in ("maladie", "sickness", "extraordinaire", "special", "en attente", "pending"):
        assert word not in html, word
    # HTMX request: same fragment rules.
    partial = await client.get("/equipe?mois=2027-03", headers={"HX-Request": "true"})
    assert "maladie" not in partial.text.lower()


async def test_anonymous_notice_and_no_calendar(client, db, team):
    await _absence(db, team.bob, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, MON, MON)
    await sign_in(client, db, team.alice_user)
    assert (await client.get("/equipe")).status_code == 404  # anonymous by default
    preview = await post_form(client, "/absences", _period(MON, FRI))
    assert "Il y a déjà une absence ou une demande à votre poste ces jours-là." in _text(preview)
    assert "Bob" not in preview.text and "aladie" not in preview.text
    team.clinic.peer_visibility = PeerVisibility.NONE
    await db.commit()
    quiet = await post_form(client, "/absences", _period(MON, FRI))
    assert "déjà une absence ou une demande" not in _text(quiet)


@pytest.mark.parametrize(
    ("status", "notice"),
    [
        (AbsenceStatus.PENDING, True),  # a colleague's pending request counts
        (AbsenceStatus.REJECTED, False),
        (AbsenceStatus.CANCELLED, False),
    ],
)
async def test_anonymous_notice_counts_pending_requests(client, db, team, status, notice):
    await _absence(db, team.bob, AbsenceKind.VACATION, status, FRI, FRI)
    await sign_in(client, db, team.alice_user)
    preview = await post_form(client, "/absences", _period(MON, FRI))
    assert ("déjà une absence ou une demande" in _text(preview)) is notice
    other_week = await post_form(client, "/absences", _period(date(2027, 3, 8)))
    assert "déjà une absence ou une demande" not in _text(other_week)


async def test_approval_screen_shows_other_pending_requests(client, db, team):
    first = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, FRI)
    await sign_in(client, db, team.admin)
    alone = await client.get(f"/validation/{first.id}")
    assert "Solde restant si toutes" not in _text(alone)
    await _absence(
        db,
        team.alice,
        AbsenceKind.VACATION,
        AbsenceStatus.PENDING,
        date(2027, 4, 5),
        date(2027, 4, 9),
    )
    page = _text(await client.get(f"/validation/{first.id}"))
    # On 1 March 2027: 208 h of 2027 + 8 h for Saturday 26 December 2026 (valid until
    # 26 March) = 216 h; 176 h left after this week, 136 h if the other pending week (40 h)
    # were approved too. Informative only.
    assert "Solde restant si approuvée</dt><dd>176 h" in page
    assert "Autre demande en attente de l'employé" in page and "1 demande, 40 h" in page
    assert "Solde restant si toutes étaient approuvées</dt><dd>136 h" in page
    assert (await post_form(client, f"/validation/{first.id}/approuver")).status_code == 303


async def test_admin_calendar(client, db, team):
    await _absence(db, team.bob, AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, MON, MON)
    pending = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, FRI, FRI)
    other = await make_employee(db, team.clinic, full_name="Chloé Autreposte")
    await db.commit()
    await sign_in(client, db, team.admin)
    page = await client.get("/calendrier?mois=2027-03")
    assert page.status_code == 200
    assert "Mal" in page.text and f"/validation/{pending.id}" in page.text and "C?" in page.text
    assert "Chloé Autreposte" in page.text
    filtered = await client.get(f"/calendrier?mois=2027-03&poste={team.position.id}")
    assert "Chloé Autreposte" not in filtered.text and "Alice Fictive" in filtered.text
    may = await client.get("/calendrier?mois=2027-05")
    assert "Fête du Travail" in may.text or "travail" in may.text.lower()
    assert other.id


# --- Email queue -------------------------------------------------------------------------


async def test_queue_sends_retries_and_shows_failures(client, db, team):
    request = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    await sign_in(client, db, team.admin)
    await post_form(client, f"/validation/{request.id}/approuver")
    settings = get_settings()
    failing = FakeMailer(fail=True)
    now = today_local()
    from app.timeutils import now_utc

    moment = now_utc()
    assert await outbox.send_due(get_sessionmaker(), failing, settings, moment) == 1
    [row] = await _emails(db)
    assert row.status == EmailStatus.PENDING and row.attempts == 1
    assert row.last_error == "ConnectionError"
    # Not due yet: nothing happens.
    assert await outbox.send_due(get_sessionmaker(), failing, settings, moment) == 0
    for _attempt in range(2, settings.mail_max_attempts + 1):
        moment += timedelta(days=1)
        await outbox.send_due(get_sessionmaker(), failing, settings, moment)
    [row] = await _emails(db)
    assert row.status == EmailStatus.FAILED and row.attempts == settings.mail_max_attempts
    # The decision itself stayed.
    assert (await _fresh(request.id)).status == AbsenceStatus.APPROVED
    home = await client.get("/")
    assert "Emails non distribués" in home.text and "Demande approuvée" in home.text
    assert (await post_form(client, f"/emails/{row.id}/renvoyer")).status_code == 303
    working = FakeMailer()
    assert await outbox.send_due(get_sessionmaker(), working, settings) == 1
    [row] = await _emails(db)
    assert row.status == EmailStatus.SENT and row.sent_at is not None
    [message] = working.sent
    assert message.to == team.alice_user.email and message.subject == "Congé approuvé"
    assert now


# --- Roles -------------------------------------------------------------------------------


async def test_pages_of_the_other_role_are_404(client, db, team):
    await sign_in(client, db, team.admin)
    for path in ("/absences", "/absences/nouvelle", "/equipe"):
        assert (await client.get(path)).status_code == 404, path
    await sign_in(client, db, team.alice_user)
    for path in ("/validation", "/calendrier", f"/employes/{team.alice.id}/absences/nouvelle"):
        assert (await client.get(path)).status_code == 404, path


async def test_worker_sends_the_queue_until_stopped(db, team):
    import asyncio

    request = await _absence(db, team.alice, AbsenceKind.VACATION, AbsenceStatus.PENDING, MON, MON)
    async with get_sessionmaker()() as raw:
        absence = await raw.get_one(Absence, request.id)
        outbox.queue(
            raw,
            team.alice_user,
            "absence_event",
            {
                "event": "approved",
                "vacation": True,
                "start": absence.start_date,
                "end": absence.end_date,
                "employee_name": "",
                "reason": None,
                "link": "http://x/",
            },
            event="approved",
        )
        await raw.commit()
    mailer = FakeMailer()
    settings = get_settings().model_copy(update={"outbox_interval_seconds": 1})
    task = asyncio.create_task(outbox.run_worker(get_sessionmaker(), mailer, settings))
    for _ in range(50):
        if mailer.sent:
            break
        await asyncio.sleep(0.05)
    await outbox.stop_worker(task)
    assert len(mailer.sent) == 1 and task.cancelled()
