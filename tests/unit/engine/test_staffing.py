# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Staffing traffic light (spec 7.3)."""

from datetime import date, datetime, timedelta

from app.engine.display import day_rank
from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay, Presence
from app.engine.periods import Period, Slot
from app.engine.schedule import ScheduleHistory
from app.engine.staffing import Colleague, ColleagueAbsence, Light, evaluate_request
from tests.unit.engine.helpers import MON_FRI_8, week

FULL_WEEK = ScheduleHistory([week(date(2020, 1, 1), MON_FRI_8)])
MONDAY = date(2026, 3, 2)
SENT = datetime(2026, 2, 1, 9, 0)


def absence(aid, start, end, status=AbsenceStatus.APPROVED, kind=AbsenceKind.VACATION, **halves):
    return ColleagueAbsence(aid, Period(start, end, **halves), kind, status, SENT)


def colleague(cid, *absences, schedules=FULL_WEEK) -> Colleague:
    return Colleague(cid, schedules, tuple(absences))


def evaluate(period, colleagues, minimum=None):
    return evaluate_request(FULL_WEEK, period, colleagues, minimum)


def test_green_without_coincidence():
    result = evaluate(Period(MONDAY, MONDAY), [colleague("b"), colleague("c")], minimum=1)
    assert result.light == Light.GREEN
    assert [s.slot for s in result.days[0].slots] == [Slot.MORNING, Slot.AFTERNOON]
    assert result.days[0].slots[0].present_after == 2


def test_amber_when_someone_coincides_but_minimum_respected():
    b = colleague("b", absence("x", MONDAY, MONDAY))
    result = evaluate(Period(MONDAY, MONDAY), [b, colleague("c")], minimum=1)
    assert result.light == Light.AMBER
    assert result.coincidences[0].confirmed


def test_amber_without_minimum():
    b = colleague("b", absence("x", MONDAY, MONDAY))
    assert evaluate(Period(MONDAY, MONDAY), [b], minimum=None).light == Light.AMBER


def test_red_below_minimum():
    b = colleague("b", absence("x", MONDAY, MONDAY))
    result = evaluate(Period(MONDAY, MONDAY), [b, colleague("c")], minimum=2)
    assert result.light == Light.RED
    assert result.days[0].slots[0].present_after == 1


def test_red_takes_precedence_without_coincidence():
    # Two people, minimum 2: the requester leaving breaks the minimum on its own.
    assert evaluate(Period(MONDAY, MONDAY), [colleague("b")], minimum=2).light == Light.RED


def test_pending_vacation_is_a_coincidence_not_an_absence():
    b = colleague("b", absence("x", MONDAY, MONDAY, status=AbsenceStatus.PENDING))
    result = evaluate(Period(MONDAY, MONDAY), [b], minimum=1)
    assert result.light == Light.AMBER  # b still counted as present
    assert not result.coincidences[0].confirmed


def test_declared_sickness_counts_as_absent():
    b = colleague(
        "b", absence("s", MONDAY, MONDAY, status=AbsenceStatus.PENDING, kind=AbsenceKind.SICKNESS)
    )
    assert evaluate(Period(MONDAY, MONDAY), [b], minimum=1).light == Light.RED


def test_rejected_and_cancelled_are_ignored():
    b = colleague(
        "b",
        absence("r", MONDAY, MONDAY, status=AbsenceStatus.REJECTED),
        absence("c", MONDAY, MONDAY, status=AbsenceStatus.CANCELLED),
    )
    assert evaluate(Period(MONDAY, MONDAY), [b], minimum=1).light == Light.GREEN


def test_morning_and_afternoon_do_not_overlap():
    b = colleague("b", absence("x", MONDAY, MONDAY, end_half=HalfDay.MORNING))
    afternoon = Period(MONDAY, MONDAY, start_half=HalfDay.AFTERNOON)
    assert evaluate(afternoon, [b], minimum=1).light == Light.GREEN
    full = evaluate(Period(MONDAY, MONDAY), [b], minimum=1)
    lights = {s.slot: s.light for s in full.days[0].slots}
    assert lights == {Slot.MORNING: Light.RED, Slot.AFTERNOON: Light.GREEN}
    assert full.days[0].light == Light.RED


def test_colleague_not_working_that_half_day_is_ignored():
    presence = [Presence.MORNING, None, None, None, None, None, None]
    morning_only = ScheduleHistory([week(date(2020, 1, 1), [4, 0, 0, 0, 0, 0, 0], presence)])
    b = colleague("b", absence("x", MONDAY, MONDAY), schedules=morning_only)
    result = evaluate(Period(MONDAY, MONDAY), [b], minimum=0)
    lights = {s.slot: s.light for s in result.days[0].slots}
    assert lights[Slot.AFTERNOON] == Light.GREEN
    assert lights[Slot.MORNING] == Light.AMBER


def test_only_days_the_requester_would_miss():
    # Mon 4 - Sun 17 May 2026: weekends and Ascension (14 May) are not evaluated.
    result = evaluate(Period(date(2026, 5, 4), date(2026, 5, 17)), [colleague("b")])
    assert len(result.days) == 9


def test_overall_light_is_the_worst_day():
    b = colleague("b", absence("x", date(2026, 3, 3), date(2026, 3, 3)))
    result = evaluate(Period(MONDAY, date(2026, 3, 4)), [b, colleague("c")], minimum=2)
    assert [d.light for d in result.days] == [Light.GREEN, Light.RED, Light.GREEN]
    assert result.light == Light.RED


def test_request_itself_excluded_and_colleague_contract_respected():
    b = Colleague(
        "b", FULL_WEEK, (absence("self", MONDAY, MONDAY),), active_until=date(2026, 2, 28)
    )
    result = evaluate_request(FULL_WEEK, Period(MONDAY, MONDAY), [b], 1, exclude_absence_id="self")
    assert result.light == Light.RED  # b has left: only the requester works
    assert result.days[0].slots[0].scheduled == 1


def test_one_line_per_colleague_sickness_shown_inside_vacation():
    """A confirmed sickness inside a vacation: the colleague counts once, and the day shows
    the sickness (engine.display.day_rank)."""
    later = datetime(2026, 2, 20, 9, 0)
    b = colleague(
        "b",
        absence("vac", MONDAY, MONDAY + timedelta(days=4)),
        ColleagueAbsence(
            "sick", Period(MONDAY, MONDAY), AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, later
        ),
    )
    result = evaluate(Period(MONDAY, MONDAY), [b, colleague("c")], minimum=1)
    for slot in result.days[0].slots:
        assert [c.absence_id for c in slot.coincidences] == ["sick"]
        assert slot.present_after == 1


def test_day_rank():
    def row(kind, status, sent=SENT):
        return ColleagueAbsence("x", Period(MONDAY, MONDAY), kind, status, sent)

    approved_vac = row(AbsenceKind.VACATION, AbsenceStatus.APPROVED)
    approved_sick = row(AbsenceKind.SICKNESS, AbsenceStatus.APPROVED, datetime(2026, 3, 1))
    pending_sick = row(AbsenceKind.SICKNESS, AbsenceStatus.PENDING)
    pending_vac = row(AbsenceKind.VACATION, AbsenceStatus.PENDING, datetime(2026, 1, 1))
    ranked = sorted([pending_vac, approved_vac, pending_sick, approved_sick], key=day_rank)
    assert ranked == [approved_sick, approved_vac, pending_sick, pending_vac]
