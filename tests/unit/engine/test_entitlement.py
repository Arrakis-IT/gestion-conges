# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Annual entitlement (spec 6.1 and the proration cases of 6.5)."""

from datetime import date

import pytest

from app.engine.entitlement import annual_entitlement, in_waiting_period
from tests.unit.engine.helpers import (
    MON8_TUE8_THU4,
    MON8_WED4,
    MON_FRI_4,
    MON_FRI_8,
    MON_THU_10,
    TUE_FRI_8,
    D,
    contract,
    q,
)

DAYS = D(26)


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (MON_FRI_8, "208"),
        (MON_THU_10, "208"),
        (MON8_TUE8_THU4, "104"),
        (TUE_FRI_8, "166.4"),
        (MON8_WED4, "62.4"),
        (MON_FRI_4, "104"),
    ],
)
def test_full_year(hours, expected):
    result = annual_entitlement(contract(hours), DAYS, 2027)
    assert result.hours == D(expected)  # exact, not just once rounded
    assert result.months_counted == 12


@pytest.mark.parametrize(
    ("hire", "months", "expected"),
    [
        (date(2027, 3, 10), 10, "173.33"),
        (date(2027, 3, 16), 10, "173.33"),  # 16 days in March: > 15
        (date(2027, 3, 17), 9, "156.00"),  # 15 days: not counted
    ],
)
def test_proration_on_hiring(hire, months, expected):
    result = annual_entitlement(contract(MON_FRI_8, hire=hire), DAYS, 2027)
    assert result.months_counted == months
    assert q(result.hours) == D(expected)


def test_precision_kept_until_display():
    result = annual_entitlement(contract(MON_FRI_8, hire=date(2027, 3, 10)), DAYS, 2027)
    assert result.hours != D("173.33")
    assert abs(result.hours - D(520) / D(3)) < D("1e-20")


def test_end_of_contract_mid_year():
    # Ends 15 June: June has 15 days -> not counted; 5 months.
    result = annual_entitlement(contract(MON_FRI_8, end=date(2027, 6, 15)), DAYS, 2027)
    assert result.months_counted == 5
    assert q(result.hours) == D("86.67")
    # Ends 16 June: 16 days -> counted.
    result = annual_entitlement(contract(MON_FRI_8, end=date(2027, 6, 16)), DAYS, 2027)
    assert result.months_counted == 6
    assert result.hours == D(104)


def test_leap_february():
    # Hired 13 Feb 2028 (leap year): 17 days in February -> counted.
    # Hired 13 Feb 2027: 16 days -> counted; 14 Feb 2027: 15 days -> not counted.
    assert annual_entitlement(contract(hire=date(2028, 2, 13)), DAYS, 2028).months_counted == 11
    assert annual_entitlement(contract(hire=date(2027, 2, 13)), DAYS, 2027).months_counted == 11
    assert annual_entitlement(contract(hire=date(2027, 2, 14)), DAYS, 2027).months_counted == 10
    # 15 Feb 2028 leaves 15 days of a 29-day February -> not counted.
    assert annual_entitlement(contract(hire=date(2028, 2, 15)), DAYS, 2028).months_counted == 10


def test_full_time_parental_leave_does_not_accrue():
    # Parental leave 1 March - 31 May: 3 months lost.
    c = contract(MON_FRI_8, parental=[(date(2027, 3, 1), date(2027, 5, 31))])
    result = annual_entitlement(c, DAYS, 2027)
    assert result.months_counted == 9
    assert result.hours == D(156)
    # Ending 16 April: April keeps 14 active days -> not counted; leave from 17 April:
    # April keeps 16 -> counted.
    c = contract(MON_FRI_8, parental=[(date(2027, 3, 1), date(2027, 4, 16))])
    assert annual_entitlement(c, DAYS, 2027).months_counted == 10
    c = contract(MON_FRI_8, parental=[(date(2027, 4, 17), date(2027, 5, 31))])
    assert annual_entitlement(c, DAYS, 2027).months_counted == 11


def test_schedule_change_mid_year():
    # 40 h until 30 June, 20 h from 1 July: 6 x 17.33 + 6 x 8.67 = 156.
    c = contract(MON_FRI_8, changes=[(date(2027, 7, 1), MON_FRI_4)])
    assert annual_entitlement(c, DAYS, 2027).hours == D(156)


def test_schedule_change_mid_month_weighted_by_calendar_days():
    # 40 h until 15 April, 20 h from 16 April: April average = (15 x 40 + 15 x 20) / 30 = 30.
    c = contract(MON_FRI_8, changes=[(date(2027, 4, 16), MON_FRI_4)])
    result = annual_entitlement(c, DAYS, 2027)
    april = result.months[3]
    assert april.weekly_hours == D(30)
    # 3 months at 40, April at 30, 8 months at 20: 26 x (120 + 30 + 160) / 60.
    assert q(result.hours) == q(DAYS * D(310) / D(60))


def test_custom_annual_days():
    assert annual_entitlement(contract(MON_FRI_8), D(30), 2027).hours == D(240)


def test_waiting_period_warning():
    c = contract(MON_FRI_8, hire=date(2027, 3, 10))
    assert in_waiting_period(c, date(2027, 6, 9))
    assert not in_waiting_period(c, date(2027, 6, 10))
    assert not in_waiting_period(c, date(2027, 3, 9))
