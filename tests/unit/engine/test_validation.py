# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Input validation and small helpers of the engine."""

from datetime import date

import pytest

from app.engine.dates import DateRange, add_months
from app.engine.enums import HalfDay, Presence
from app.engine.periods import Period
from app.engine.schedule import Contract, DaySchedule, ScheduleHistory, WeekSchedule
from tests.unit.engine.helpers import MON_FRI_4, MON_FRI_8, D, contract, week


def test_date_range():
    with pytest.raises(ValueError):
        DateRange(date(2026, 1, 2), date(2026, 1, 1))
    r = DateRange(date(2026, 1, 1), date(2026, 1, 10))
    assert date(2026, 1, 5) in r and "x" not in r
    assert r.length == 10
    assert r.intersection(DateRange(date(2026, 2, 1), date(2026, 2, 2))) is None
    assert r.intersection(DateRange(date(2026, 1, 8), date(2026, 2, 2))) == DateRange(
        date(2026, 1, 8), date(2026, 1, 10)
    )


def test_add_months():
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2027, 11, 15), 3) == date(2028, 2, 15)
    assert add_months(date(2027, 3, 31), -1) == date(2027, 2, 28)


def test_day_schedule_validation():
    with pytest.raises(ValueError):
        DaySchedule(D(25), Presence.FULL)
    with pytest.raises(ValueError):
        DaySchedule(D(8), None)  # worked day without presence
    with pytest.raises(ValueError):
        DaySchedule(D(0), Presence.FULL)


def test_week_schedule_validation_and_ratios():
    with pytest.raises(ValueError):
        WeekSchedule(date(2026, 1, 1), (DaySchedule(),) * 6)
    with pytest.raises(ValueError):
        WeekSchedule.from_hours(date(2026, 1, 1), [8] * 6)
    schedule = week(date(2026, 1, 1), MON_FRI_4)
    assert schedule.weekly_hours == D(20)
    assert schedule.daily_average == D(4)
    assert schedule.work_ratio == D("0.5")


def test_schedule_history():
    with pytest.raises(ValueError):
        ScheduleHistory([week(date(2026, 1, 1), MON_FRI_8), week(date(2026, 1, 1), MON_FRI_4)])
    history = ScheduleHistory(
        [week(date(2026, 3, 1), MON_FRI_4), week(date(2026, 1, 1), MON_FRI_8)]
    )
    assert history.on(date(2025, 12, 31)) is None
    assert history.hours_on(date(2025, 12, 31)) == 0  # no schedule: day off
    assert history.weekly_hours_on(date(2025, 12, 31)) == 0
    assert history.weekly_hours_on(date(2026, 2, 27)) == D(40)
    assert history.weekly_hours_on(date(2026, 3, 2)) == D(20)
    assert history.known_until(date(2026, 2, 1)).weekly_hours_on(date(2026, 6, 1)) == D(40)


def test_contract_validation():
    with pytest.raises(ValueError):
        Contract(date(2026, 2, 1), ScheduleHistory([]), end_date=date(2026, 1, 1))
    c = contract(hire=date(2026, 3, 10), end=date(2026, 6, 30), start=date(2026, 4, 1))
    assert c.managed_from == date(2026, 4, 1)
    assert c.period_in(DateRange(date(2026, 1, 1), date(2026, 12, 31))) == DateRange(
        date(2026, 3, 10), date(2026, 6, 30)
    )


@pytest.mark.parametrize(
    ("start_half", "end_half"),
    [(HalfDay.MORNING, HalfDay.FULL), (HalfDay.FULL, HalfDay.AFTERNOON)],
)
def test_period_half_day_rules(start_half, end_half):
    with pytest.raises(ValueError):
        Period(date(2026, 3, 2), date(2026, 3, 4), start_half, end_half)


def test_period_end_before_start():
    with pytest.raises(ValueError):
        Period(date(2026, 3, 2), date(2026, 3, 1))
