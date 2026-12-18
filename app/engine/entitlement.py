# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Annual leave entitlement in hours (spec 6.1).

* entitlement = annual days x weekly hours / 5, accrued 1/12 per month;
* a month counts entirely when it has more than 15 *active* calendar days: days within the
  contract and not on full-time parental leave (hire and end months, parental leave); other
  absences (sickness, maternity, fostering, special leave) do accrue;
* weekly hours of a month whose schedule changes: average weighted by calendar days
  (default decision, spec 17), over the active days of the month that have a schedule;
* the whole year's entitlement is available from 1 January.

Values are exact `Decimal`s (rounded for display only).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.engine.dates import DateRange, add_months, month_range
from app.engine.schedule import WORKING_DAYS_PER_WEEK, ZERO, Contract

MONTHS_PER_YEAR = 12
# A month counts when it has MORE than this many active calendar days.
MIN_ACTIVE_DAYS = 15
# Legal waiting period before taking leave, unless agreed (spec 6.1): warning only.
WAITING_MONTHS = 3


@dataclass(frozen=True)
class MonthAccrual:
    """Accrual of one month."""

    month: int
    active_days: int
    counts: bool
    weekly_hours: Decimal  # weighted average over the month's active days
    hours: Decimal  # accrued hours (0 when the month does not count)


@dataclass(frozen=True)
class Entitlement:
    """Annual entitlement of a year, month by month."""

    year: int
    annual_days: Decimal
    months: tuple[MonthAccrual, ...]

    @property
    def hours(self) -> Decimal:
        """Total hours of the year, divided once at the end so that exact results stay
        exact (a full year at 40 h is 208, not 12 x 17.333...)."""
        weekly_sum = sum((m.weekly_hours for m in self.months if m.counts), ZERO)
        return self.annual_days * weekly_sum / (WORKING_DAYS_PER_WEEK * MONTHS_PER_YEAR)

    @property
    def months_counted(self) -> int:
        """Number of months that accrue."""
        return sum(1 for m in self.months if m.counts)


def _month_accrual(contract: Contract, annual_days: Decimal, year: int, month: int) -> MonthAccrual:
    period = month_range(year, month)
    active = [
        day
        for day in period.days()
        if contract.in_contract(day) and not contract.on_parental_leave(day)
    ]
    counts = len(active) > MIN_ACTIVE_DAYS
    scheduled = [day for day in active if contract.schedules.on(day) is not None]
    weekly = (
        sum((contract.schedules.weekly_hours_on(day) for day in scheduled), ZERO)
        / Decimal(len(scheduled))
        if scheduled
        else ZERO
    )
    hours = annual_days * weekly / WORKING_DAYS_PER_WEEK / MONTHS_PER_YEAR if counts else ZERO
    return MonthAccrual(month, len(active), counts, weekly, hours)


def annual_entitlement(contract: Contract, annual_days: Decimal, year: int) -> Entitlement:
    """Entitlement of `year` for the contract (whole year, available from 1 January)."""
    months = tuple(_month_accrual(contract, annual_days, year, m) for m in range(1, 13))
    return Entitlement(year, annual_days, months)


def in_waiting_period(contract: Contract, day: date) -> bool:
    """`day` falls in the first 3 months of the contract: the administrator is warned when
    approving leave then (never blocking)."""
    return contract.hire_date <= day < add_months(contract.hire_date, WAITING_MONTHS)


def contract_year_range(contract: Contract, year: int) -> DateRange | None:
    """Part of `year` within the contract."""
    return contract.period_in(DateRange(date(year, 1, 1), date(year, 12, 31)))
