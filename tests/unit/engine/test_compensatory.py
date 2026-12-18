# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Compensatory hours (spec 6.3 and the mandatory cases of 6.5)."""

from datetime import date
from decimal import Decimal

import pytest

from app.engine.compensatory import (
    compensatory_entries,
    default_expiry,
    max_extension,
    raw_value,
    total_credited,
)
from app.engine.enums import HolidayMethod
from app.engine.holidays import Holiday
from tests.unit.engine.helpers import (
    MON8_TUE8_THU4,
    MON8_WED4,
    MON_FRI_4,
    MON_FRI_8,
    MON_THU_10,
    TUE_FRI_8,
    D,
    contract,
)

CAPPED, UNCAPPED = HolidayMethod.CAPPED, HolidayMethod.UNCAPPED


def total(hours, year, method, **kwargs) -> Decimal:
    return total_credited(compensatory_entries(contract(hours, **kwargs), year, method))


@pytest.mark.parametrize(
    ("year", "hours", "capped", "uncapped"),
    [
        (2026, MON_FRI_8, "32", "32"),
        (2027, MON_FRI_8, "40", "40"),
        (2024, MON_FRI_8, "16", "16"),
        (2027, MON_THU_10, "48", "48"),
        (2027, MON8_TUE8_THU4, "16", "30"),
        (2027, TUE_FRI_8, "46.4", "51.2"),
        (2024, TUE_FRI_8, "22.4", "32"),
        (2027, MON8_WED4, "0", "18"),
        (2027, MON_FRI_4, "20", "32"),
    ],
)
def test_full_year_totals(year, hours, capped, uncapped):
    assert total(hours, year, CAPPED) == D(capped)
    assert total(hours, year, UNCAPPED) == D(uncapped)


def _by_date(entries):
    return [(e.holiday.date.strftime("%d/%m"), e.hours) for e in entries]


def test_exact_capped_distribution_2024_tue_fri():
    entries = compensatory_entries(contract(TUE_FRI_8), 2024, CAPPED)
    allocated = [(d, h) for d, h in _by_date(entries) if h or d == "23/06"]
    assert allocated == [
        ("01/01", D("6.4")),
        ("01/04", D("6.4")),
        ("09/05", D("6.4")),
        ("20/05", D("3.2")),
        ("23/06", D(0)),
    ]


def test_exact_capped_distribution_2027_mon_tue_thu():
    entries = compensatory_entries(contract(MON8_TUE8_THU4), 2027, CAPPED)
    by_date = _by_date(entries)
    assert by_date[:7] == [
        ("01/01", D(4)),
        ("29/03", D(0)),  # worked 8 h
        ("01/05", D(4)),
        ("06/05", D(2)),  # worked 4 h: half
        ("09/05", D(4)),
        ("17/05", D(0)),  # worked 8 h
        ("23/06", D(2)),  # quota exhausted: partial
    ]
    assert all(hours == 0 for _, hours in by_date[7:])


def test_coinciding_holidays_2024_full_time():
    entries = compensatory_entries(contract(MON_FRI_8), 2024, UNCAPPED)
    may9 = [e for e in entries if e.holiday.date == date(2024, 5, 9)]
    # Works 8 h: first holiday is a paid day off, the second one gives an average day.
    assert [e.hours for e in may9] == [D(0), D(8)]


def _holiday(second: bool) -> Holiday:
    return Holiday(date(2024, 5, 9), 0, "x", "X", second_of_day=second)


@pytest.mark.parametrize(
    ("second", "worked", "expected"),
    [
        (False, "0", "6.4"),  # day off: average
        (False, "8", "0"),  # works > 4 h: nothing
        (False, "4", "3.2"),  # works <= 4 h: half
        (False, "2", "3.2"),
        (True, "8", "6.4"),  # second holiday, works > 4 h: average
        (True, "4", "3.2"),  # second holiday, works <= 4 h: half
        (True, "0", "6.4"),  # second holiday, day off: average (two in total)
    ],
)
def test_rule_table(second, worked, expected):
    assert raw_value(_holiday(second), D("6.4"), D(worked)) == D(expected)


def test_full_time_never_capped():
    entries = compensatory_entries(contract(MON_THU_10), 2027, CAPPED)
    assert not any(e.capped for e in entries)


def test_hire_mid_year_counts_only_holidays_in_contract():
    # Hired 1 July 2027, Tue-Fri 8 h: holidays 15/08 (Sun), 01/11 (Mon), 25/12 (Sat),
    # 26/12 (Sun) all fall on days off. Quota = 4 x 6.4 = 25.6, nothing worked.
    entries = compensatory_entries(contract(TUE_FRI_8, hire=date(2027, 7, 1)), 2027, CAPPED)
    assert [e.holiday.key for e in entries] == [
        "assumption",
        "all_saints",
        "christmas",
        "st_stephen",
    ]
    assert total_credited(entries) == D("25.6")


def test_end_of_contract_mid_year():
    entries = compensatory_entries(contract(MON_FRI_8, end=date(2027, 5, 31)), 2027, UNCAPPED)
    assert [e.holiday.key for e in entries] == [
        "new_year",
        "easter_monday",
        "labour_day",
        "ascension",
        "europe_day",
        "whit_monday",
    ]
    assert total_credited(entries) == D(16)  # 01/05 (Sat) and 09/05 (Sun)


def test_full_time_parental_leave_generates_nothing():
    # 2027 full time: 40 h normally; parental leave covering 01/05 to 30/09 removes
    # 01/05, 09/05 and 15/08 (days off): 40 - 24 = 16.
    entries = compensatory_entries(
        contract(MON_FRI_8, parental=[(date(2027, 5, 1), date(2027, 9, 30))]), 2027, CAPPED
    )
    assert total_credited(entries) == D(16)
    assert all(not (date(2027, 5, 1) <= e.holiday.date <= date(2027, 9, 30)) for e in entries)


def test_onboarding_credits_only_later_holidays_but_caps_on_whole_year():
    # 2024 Tue-Fri 8 h, onboarded on 1 May: the whole-year distribution is
    # 01/01 6.4, 01/04 6.4, 09/05 6.4, 20/05 3.2; only May onwards is credited.
    entries = compensatory_entries(contract(TUE_FRI_8, start=date(2024, 5, 1)), 2024, CAPPED)
    credited = [(e.holiday.date, e.credited_hours) for e in entries if e.credited_hours]
    assert credited == [(date(2024, 5, 9), D("6.4")), (date(2024, 5, 20), D("3.2"))]
    assert total_credited(entries) == D("9.6")


def test_schedule_change_freezes_earlier_holidays():
    # 2027: Mon8/Tue8/Thu4 (20 h) until 30 June, then Mon8/Wed4 (12 h) from 1 July.
    # Before the change, with the schedule known then, same as the full-year case:
    # 01/01 4, 01/05 4, 06/05 2, 09/05 4, 23/06 2 = 16 -> frozen.
    # From 1 July the quota is recomputed with both schedules: averages 7 x 4 + 4 x 2.4 =
    # 37.6, minus worked holidays 29/03 8, 06/05 4, 17/05 8, 01/11 8 = 9.6, minus the 16
    # already allocated: nothing left for later holidays.
    c = contract(MON8_TUE8_THU4, hire=date(2020, 1, 1), changes=[(date(2027, 7, 1), MON8_WED4)])
    entries = compensatory_entries(c, 2027, CAPPED)
    by_key = {e.holiday.key: e.hours for e in entries}
    assert by_key["new_year"] == D(4)
    assert by_key["labour_day"] == D(4)
    assert by_key["ascension"] == D(2)
    assert by_key["europe_day"] == D(4)
    assert by_key["national_day"] == D(2)
    assert by_key["assumption"] == D(0)
    assert total_credited(entries) == D(16)


def test_schedule_change_to_more_hours_gives_later_holidays_the_new_remainder():
    # 2027: Mon8/Wed4 (12 h) until 30 June: quota exhausted at 0 for every H1 holiday.
    # From 1 July Mon-Fri 4 h (20 h): quota recomputed with the new schedule:
    #   H1 holidays (old schedule) average 2.4 x 7 = 16.8, H2 holidays average 4 x 4 = 16
    #   -> 32.8; worked: H1 29/03 8, 17/05 8, 23/06 4; H2 01/11 4 -> 24; remaining 8.8.
    #   H2 holidays: 15/08 Sun 4, 01/11 Mon worked 4 h -> 2, 25/12 4 -> capped to 2.8,
    #   26/12 -> 0.
    c = contract(MON8_WED4, hire=date(2020, 1, 1), changes=[(date(2027, 7, 1), MON_FRI_4)])
    entries = compensatory_entries(c, 2027, CAPPED)
    by_key = {e.holiday.key: e.hours for e in entries}
    assert all(by_key[k] == 0 for k in ["new_year", "labour_day", "europe_day", "national_day"])
    assert by_key["assumption"] == D(4)
    assert by_key["all_saints"] == D(2)
    assert by_key["christmas"] == D("2.8")
    assert by_key["st_stephen"] == D(0)
    assert total_credited(entries) == D("8.8")


def test_change_to_full_time_mid_year_uncaps_later_holidays():
    c = contract(MON8_WED4, hire=date(2020, 1, 1), changes=[(date(2027, 7, 1), MON_FRI_8)])
    entries = compensatory_entries(c, 2027, CAPPED)
    later = [e for e in entries if e.holiday.date >= date(2027, 7, 1)]
    assert later and not any(e.capped for e in later)
    # 15/08 Sun, 25/12 Sat, 26/12 Sun: 3 x 8; 01/11 Mon worked: 0.
    assert sum(e.hours for e in later) == D(24)


def test_validity_and_extension_limits():
    assert default_expiry(date(2027, 1, 1)) == date(2027, 4, 1)
    assert default_expiry(date(2027, 11, 30)) == date(2028, 2, 29)  # clamped, leap year
    assert max_extension(date(2027, 6, 23)) == date(2027, 12, 31)
    assert max_extension(date(2027, 11, 1)) == date(2028, 3, 31)
    assert max_extension(date(2027, 12, 26)) == date(2028, 3, 31)


def test_extension_applied():
    extensions = {(date(2027, 5, 1), "labour_day"): date(2027, 12, 31)}
    entries = compensatory_entries(contract(MON_FRI_8), 2027, CAPPED, extensions)
    labour = next(e for e in entries if e.holiday.key == "labour_day")
    assert labour.expires_on == date(2027, 12, 31)
    assert labour.extended
    assert labour.valid_from == date(2027, 5, 1)
