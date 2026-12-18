# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Legal holidays (spec 6.2 and the mandatory cases of 6.5)."""

from datetime import date

import pytest

from app.engine.dates import easter_sunday
from app.engine.holidays import (
    HOLIDAY_DEFINITIONS,
    HolidayDefinition,
    holidays_between,
    holidays_in_year,
)


@pytest.mark.parametrize(
    ("year", "easter_monday", "ascension", "whit_monday"),
    [
        (2024, date(2024, 4, 1), date(2024, 5, 9), date(2024, 5, 20)),
        (2026, date(2026, 4, 6), date(2026, 5, 14), date(2026, 5, 25)),
        (2027, date(2027, 3, 29), date(2027, 5, 6), date(2027, 5, 17)),
        (2028, date(2028, 4, 17), date(2028, 5, 25), date(2028, 6, 5)),
        (2029, date(2029, 4, 2), date(2029, 5, 10), date(2029, 5, 21)),
    ],
)
def test_easter_based_holidays(year, easter_monday, ascension, whit_monday):
    by_key = {h.key: h.date for h in holidays_in_year(year)}
    assert by_key["easter_monday"] == easter_monday
    assert by_key["ascension"] == ascension
    assert by_key["whit_monday"] == whit_monday


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        (2000, date(2000, 4, 23)),
        (2008, date(2008, 3, 23)),  # early Easter
        (2011, date(2011, 4, 24)),  # late Easter
        (2038, date(2038, 4, 25)),  # latest possible
        (2285, date(2285, 3, 22)),  # earliest possible
    ],
)
def test_easter_sunday(year, expected):
    assert easter_sunday(year) == expected


@pytest.mark.parametrize("year", range(2019, 2041))
def test_always_eleven_entries(year):
    holidays = holidays_in_year(year)
    assert len(holidays) == 11
    assert holidays == sorted(holidays)


def test_fixed_holidays():
    dates = {(h.date.month, h.date.day) for h in holidays_in_year(2026)}
    for fixed in [(1, 1), (5, 1), (5, 9), (6, 23), (8, 15), (11, 1), (12, 25), (12, 26)]:
        assert fixed in dates


def test_coinciding_holidays_are_both_kept_2024():
    may9 = [h for h in holidays_in_year(2024) if h.date == date(2024, 5, 9)]
    assert [h.key for h in may9] == ["europe_day", "ascension"]
    assert [h.second_of_day for h in may9] == [False, True]
    assert sum(h.second_of_day for h in holidays_in_year(2026)) == 0


def test_validity_years():
    # Europe Day exists since 2019: 10 holidays before.
    assert len(holidays_in_year(2018)) == 10
    assert "europe_day" not in {h.key for h in holidays_in_year(2018)}
    definition = HolidayDefinition("x", "X", month=3, day=1, first_year=2030, last_year=2031)
    assert not definition.in_force(2029)
    assert definition.in_force(2030) and definition.in_force(2031)
    assert not definition.in_force(2032)


def test_definitions_have_unique_keys():
    keys = [d.key for d in HOLIDAY_DEFINITIONS]
    assert len(keys) == len(set(keys)) == 11


def test_holidays_between_spans_years():
    result = holidays_between(date(2026, 12, 20), date(2027, 1, 5))
    assert [h.key for h in result] == ["christmas", "st_stephen", "new_year"]
