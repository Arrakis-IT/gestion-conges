# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Vacation consumption against balance buckets (spec 6.4).

* Only days the employee would work are deducted; legal holidays are not.
* A full day costs that day's hours, a half day half of them. On morning-only or
  afternoon-only days only the full day can be requested.
* Balances are buckets with a validity period (annual entitlement, carryovers,
  compensatory hours). Each vacation day is covered by the buckets valid **on that date**,
  the one expiring first first; one day may combine several buckets.
* Pending requests reserve hours, approved ones consume them. Days covered by a confirmed
  sickness are given back.
* Hours no bucket can cover are reported as a deficit (negative balance, which only the
  administrator may accept explicitly).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum

from app.engine.enums import AbsenceStatus
from app.engine.holidays import holiday_dates_between
from app.engine.periods import BOTH, Period, Slot, hours_for_slots, worked_slots
from app.engine.schedule import ZERO, Contract

FAR_FUTURE = date.max


class BucketCategory(StrEnum):
    """Kinds of balance buckets seen by the engine."""

    COMPENSATORY = "compensatory"
    CARRYOVER = "carryover"
    ANNUAL = "annual"


# Tie-break between buckets expiring the same day: compensatory hours first.
_CATEGORY_ORDER = {
    BucketCategory.COMPENSATORY: 0,
    BucketCategory.CARRYOVER: 1,
    BucketCategory.ANNUAL: 2,
}


@dataclass(frozen=True)
class Bucket:
    """Hours usable from `valid_from` to `expires_on` (inclusive; None = no expiry).

    `usable=False`: shown but not spendable (hours awaiting the year-end decision).
    """

    id: str
    category: BucketCategory
    hours: Decimal
    valid_from: date
    expires_on: date | None
    usable: bool = True
    label: str = ""

    def valid_on(self, day: date) -> bool:
        """The bucket can cover `day`."""
        return self.usable and self.valid_from <= day <= (self.expires_on or FAR_FUTURE)

    def sort_key(self) -> tuple[date, int, date, str]:
        """Expiring first, then compensatory before carryover before annual."""
        return (
            self.expires_on or FAR_FUTURE,
            _CATEGORY_ORDER[self.category],
            self.valid_from,
            self.id,
        )


class InvalidRequestError(ValueError):
    """A vacation request that cannot be made as such (message code in `code`)."""

    def __init__(self, code: str, day: date | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.day = day


@dataclass(frozen=True)
class VacationDay:
    """One deductible day (or half day) of a vacation."""

    date: date
    slots: frozenset[Slot]
    hours: Decimal


@dataclass(frozen=True)
class VacationRequest:
    """A vacation (pending or approved) to allocate. `order` breaks ties between requests
    on the same day (e.g. submission order)."""

    id: str
    period: Period
    status: AbsenceStatus
    order: int = 0


def vacation_days(
    contract: Contract,
    period: Period,
    returned: Iterable[Period] = (),
) -> list[VacationDay]:
    """Deductible days of a vacation period.

    `returned`: confirmed sicknesses; the slots they cover are given back (spec 7.4).
    Raises InvalidRequestError for days outside the contract or half days on a day with
    morning-only / afternoon-only presence.
    """
    returned = list(returned)
    holidays = holiday_dates_between(period.start, period.end)
    days: list[VacationDay] = []
    for day in period.days():
        if not contract.in_contract(day):
            raise InvalidRequestError("outside_contract", day)
        schedule = contract.schedules.day(day)
        requested = period.slots_of(day)
        worked = worked_slots(schedule)
        if requested != BOTH and worked and worked != BOTH:
            raise InvalidRequestError("half_day_on_partial_presence", day)
        if day in holidays or not worked:
            continue  # not deducted
        slots = requested
        for sickness in returned:
            slots = slots - sickness.slots_of(day)
        hours = hours_for_slots(schedule, slots)
        if hours > 0:
            days.append(VacationDay(day, frozenset(slots), hours))
    return days


@dataclass
class BucketUsage:
    """A bucket with what is consumed (approved) and reserved (pending) from it."""

    bucket: Bucket
    consumed: Decimal = ZERO
    reserved: Decimal = ZERO

    @property
    def remaining(self) -> Decimal:
        """Hours left after approved and pending vacations."""
        return self.bucket.hours - self.consumed - self.reserved


@dataclass(frozen=True)
class Allocation:
    """Hours of one vacation day taken from one bucket (bucket None = deficit)."""

    date: date
    bucket_id: str | None
    hours: Decimal


@dataclass
class RequestAllocation:
    """How one vacation request is covered."""

    request: VacationRequest
    days: list[VacationDay] = field(default_factory=list)
    allocations: list[Allocation] = field(default_factory=list)

    @property
    def hours(self) -> Decimal:
        """Hours the request costs."""
        return sum((d.hours for d in self.days), ZERO)

    @property
    def deficit(self) -> Decimal:
        """Hours no bucket could cover."""
        return sum((a.hours for a in self.allocations if a.bucket_id is None), ZERO)


@dataclass
class BalanceResult:
    """Buckets with their usage, and every request with its allocation."""

    buckets: list[BucketUsage]
    requests: dict[str, RequestAllocation]

    def remaining_on(self, day: date) -> Decimal:
        """Spendable hours left among the buckets valid on `day`."""
        return sum(
            (u.remaining for u in self.buckets if u.bucket.valid_on(day) and u.remaining > 0),
            ZERO,
        )

    @property
    def deficit(self) -> Decimal:
        """Total uncovered hours."""
        return sum((r.deficit for r in self.requests.values()), ZERO)


def allocate(
    contract: Contract,
    buckets: Sequence[Bucket],
    requests: Sequence[VacationRequest],
    sicknesses: Sequence[Period] = (),
) -> BalanceResult:
    """Cover every pending or approved vacation day with buckets, day by day in date order
    (approved before pending on the same day), the bucket expiring first first."""
    usages = [BucketUsage(b) for b in sorted(buckets, key=Bucket.sort_key)]
    results: dict[str, RequestAllocation] = {}
    work: list[tuple[date, int, int, VacationRequest, VacationDay]] = []
    for request in requests:
        if request.status not in (AbsenceStatus.PENDING, AbsenceStatus.APPROVED):
            continue
        days = vacation_days(contract, request.period, sicknesses)
        results[request.id] = RequestAllocation(request, days)
        rank = 0 if request.status == AbsenceStatus.APPROVED else 1
        work.extend((d.date, rank, request.order, request, d) for d in days)

    for day, _rank, _order, request, vacation_day in sorted(work, key=lambda w: w[:3]):
        needed = vacation_day.hours
        result = results[request.id]
        for usage in usages:
            if needed <= 0:
                break
            if not usage.bucket.valid_on(day) or usage.remaining <= 0:
                continue
            taken = min(needed, usage.remaining)
            if request.status == AbsenceStatus.APPROVED:
                usage.consumed += taken
            else:
                usage.reserved += taken
            result.allocations.append(Allocation(day, usage.bucket.id, taken))
            needed -= taken
        if needed > 0:
            result.allocations.append(Allocation(day, None, needed))
    return BalanceResult(usages, results)
