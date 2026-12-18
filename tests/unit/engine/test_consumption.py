# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Vacation consumption against buckets (spec 6.4)."""

from datetime import date

import pytest

from app.engine.consumption import (
    Bucket,
    BucketCategory,
    InvalidRequestError,
    VacationRequest,
    allocate,
    vacation_days,
)
from app.engine.enums import AbsenceStatus, HalfDay, Presence
from app.engine.periods import Period
from tests.unit.engine.helpers import MON_FRI_8, D, contract

APPROVED, PENDING = AbsenceStatus.APPROVED, AbsenceStatus.PENDING


def annual(year: int, hours, bucket_id: str | None = None) -> Bucket:
    return Bucket(
        bucket_id or f"annual-{year}",
        BucketCategory.ANNUAL,
        D(hours),
        date(year, 1, 1),
        date(year, 12, 31),
    )


def request(rid: str, start: date, end: date, status=APPROVED, **halves) -> VacationRequest:
    return VacationRequest(rid, Period(start, end, **halves), status)


def test_only_worked_days_and_no_holidays():
    # Mon 4 May - Sun 17 May 2026: 10 weekdays, minus Ascension (Thu 14 May): 9 days.
    days = vacation_days(contract(), Period(date(2026, 5, 4), date(2026, 5, 17)))
    assert len(days) == 9
    assert date(2026, 5, 14) not in {d.date for d in days}
    assert sum(d.hours for d in days) == D(72)


def test_half_days_first_and_last():
    period = Period(
        date(2026, 3, 2), date(2026, 3, 6), start_half=HalfDay.AFTERNOON, end_half=HalfDay.MORNING
    )
    days = vacation_days(contract(), period)
    assert [d.hours for d in days] == [D(4), D(8), D(8), D(8), D(4)]


def test_single_half_day():
    morning = Period(date(2026, 3, 2), date(2026, 3, 2), end_half=HalfDay.MORNING)
    assert [d.hours for d in vacation_days(contract(), morning)] == [D(4)]
    with pytest.raises(ValueError):
        Period(date(2026, 3, 2), date(2026, 3, 2), HalfDay.AFTERNOON, HalfDay.MORNING)


def test_half_day_refused_on_partial_presence_day():
    presence = [
        Presence.MORNING,
        Presence.FULL,
        Presence.FULL,
        Presence.FULL,
        Presence.FULL,
        None,
        None,
    ]
    c = contract([4, 8, 8, 8, 8, 0, 0], presence=presence)
    # Monday is morning only: only the full day can be requested.
    with pytest.raises(InvalidRequestError) as error:
        vacation_days(c, Period(date(2026, 3, 2), date(2026, 3, 2), end_half=HalfDay.MORNING))
    assert error.value.code == "half_day_on_partial_presence"
    days = vacation_days(c, Period(date(2026, 3, 2), date(2026, 3, 2)))
    assert [d.hours for d in days] == [D(4)]


def test_outside_contract_refused():
    with pytest.raises(InvalidRequestError) as error:
        vacation_days(contract(end=date(2026, 3, 3)), Period(date(2026, 3, 2), date(2026, 3, 4)))
    assert error.value.code == "outside_contract"


def test_expiring_first_and_combining_buckets_on_one_day():
    # Spec example: a 4 h half day = 2.4 h of compensatory + 1.6 h of vacation.
    compensatory = Bucket(
        "comp", BucketCategory.COMPENSATORY, D("2.4"), date(2026, 5, 1), date(2026, 8, 1)
    )
    result = allocate(
        contract(),
        [annual(2026, 208), compensatory],
        [request("r1", date(2026, 6, 1), date(2026, 6, 1), end_half=HalfDay.MORNING)],
    )
    allocations = result.requests["r1"].allocations
    assert [(a.bucket_id, a.hours) for a in allocations] == [
        ("comp", D("2.4")),
        ("annual-2026", D("1.6")),
    ]


def test_bucket_only_covers_days_within_its_validity():
    # Carryover valid until 31 March; vacation Mon 29 Mar - Fri 2 Apr 2027 (Easter Monday 29/03
    # is a holiday): 30-31 March from the carryover, 1-2 April from the annual bucket.
    carryover = Bucket(
        "carry", BucketCategory.CARRYOVER, D(40), date(2027, 1, 1), date(2027, 3, 31)
    )
    result = allocate(
        contract(),
        [annual(2027, 208), carryover],
        [request("r", date(2027, 3, 29), date(2027, 4, 2))],
    )
    per_day = [(a.date.day, a.bucket_id, a.hours) for a in result.requests["r"].allocations]
    assert per_day == [
        (30, "carry", D(8)),
        (31, "carry", D(8)),
        (1, "annual-2027", D(8)),
        (2, "annual-2027", D(8)),
    ]
    carry = next(u for u in result.buckets if u.bucket.id == "carry")
    assert carry.remaining == D(24)  # left unused, expires


def test_bucket_expiring_in_the_middle_of_a_vacation_is_used_then_dropped():
    comp = Bucket("comp", BucketCategory.COMPENSATORY, D(24), date(2027, 1, 1), date(2027, 4, 1))
    result = allocate(
        contract(), [annual(2027, 208), comp], [request("r", date(2027, 3, 30), date(2027, 4, 6))]
    )
    used = {}
    for a in result.requests["r"].allocations:
        used.setdefault(a.bucket_id, []).append(a.date.day)
    assert used["comp"] == [30, 31, 1]
    assert used["annual-2027"] == [2, 5, 6]


def test_vacation_spanning_two_years():
    result = allocate(
        contract(),
        [annual(2026, 8), annual(2027, 208)],
        [request("r", date(2026, 12, 28), date(2027, 1, 8))],
    )
    alloc = result.requests["r"]
    # 2026: 28-31 Dec (4 days) against 8 h left -> 24 h deficit; 2027: 2-8 Jan minus the
    # 1 January holiday: 5 days from the 2027 bucket.
    assert alloc.hours == D(72)
    assert alloc.deficit == D(24)
    year_2027 = sum(a.hours for a in alloc.allocations if a.bucket_id == "annual-2027")
    assert year_2027 == D(40)


def test_pending_reserves_and_approved_consumes():
    result = allocate(
        contract(),
        [annual(2026, 40)],
        [
            request("a", date(2026, 3, 2), date(2026, 3, 3), APPROVED),
            request("p", date(2026, 3, 4), date(2026, 3, 4), PENDING),
            request("x", date(2026, 3, 5), date(2026, 3, 5), AbsenceStatus.REJECTED),
        ],
    )
    usage = result.buckets[0]
    assert usage.consumed == D(16)
    assert usage.reserved == D(8)
    assert usage.remaining == D(16)
    assert "x" not in result.requests
    assert result.remaining_on(date(2026, 6, 1)) == D(16)


def test_insufficient_balance_is_a_deficit():
    result = allocate(
        contract(), [annual(2026, 12)], [request("r", date(2026, 3, 2), date(2026, 3, 3), PENDING)]
    )
    assert result.requests["r"].deficit == D(4)
    assert result.deficit == D(4)


def test_unusable_bucket_is_not_spent():
    pending_decision = Bucket(
        "left-2026", BucketCategory.CARRYOVER, D(40), date(2027, 1, 1), None, usable=False
    )
    result = allocate(
        contract(), [pending_decision], [request("r", date(2027, 1, 4), date(2027, 1, 4))]
    )
    assert result.requests["r"].deficit == D(8)


def test_confirmed_sickness_gives_vacation_days_back():
    sickness = Period(date(2026, 3, 4), date(2026, 3, 5))
    result = allocate(
        contract(),
        [annual(2026, 208)],
        [request("r", date(2026, 3, 2), date(2026, 3, 6))],
        sicknesses=[sickness],
    )
    assert result.requests["r"].hours == D(24)
    half_sick = Period(date(2026, 3, 4), date(2026, 3, 4), end_half=HalfDay.MORNING)
    days = vacation_days(contract(), Period(date(2026, 3, 2), date(2026, 3, 6)), [half_sick])
    assert sum(d.hours for d in days) == D(36)


def test_schedule_change_inside_a_vacation():
    # 8 h days until Tuesday 3 March 2026, 4 h days from Wednesday.
    c = contract(
        MON_FRI_8, hire=date(2020, 1, 1), changes=[(date(2026, 3, 4), [4, 4, 4, 4, 4, 0, 0])]
    )
    days = vacation_days(c, Period(date(2026, 3, 2), date(2026, 3, 6)))
    assert [d.hours for d in days] == [D(8), D(8), D(4), D(4), D(4)]


def test_leap_day_is_a_normal_working_day():
    # 29 February 2028 is a Tuesday.
    days = vacation_days(contract(), Period(date(2028, 2, 28), date(2028, 3, 1)))
    assert [d.date.day for d in days] == [28, 29, 1]


def test_overlap_detection_by_half_day():
    morning = Period(date(2026, 3, 2), date(2026, 3, 2), end_half=HalfDay.MORNING)
    afternoon = Period(date(2026, 3, 2), date(2026, 3, 3), start_half=HalfDay.AFTERNOON)
    assert not morning.overlaps(afternoon)
    assert afternoon.overlaps(Period(date(2026, 3, 3), date(2026, 3, 3)))
