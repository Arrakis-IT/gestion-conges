# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Balances of an employee: database rows → calculation engine → buckets.

Derived figures (annual entitlement, compensatory hours of holidays) are never stored: they
are recomputed from the schedules, the holidays and the administrator's decisions (initial
balances, extensions, closures).

Vacation requests are not allocated yet (phase 5): every bucket is shown whole.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.compensatory import compensatory_entries
from app.engine.consumption import Bucket, BucketCategory, allocate
from app.engine.dates import DateRange
from app.engine.entitlement import Entitlement, annual_entitlement
from app.engine.enums import AbsenceKind, AbsenceStatus, BucketKind
from app.engine.schedule import ZERO, Contract
from app.i18n import gettext as _
from app.models import Absence, BalanceBucket, Clinic, CompensatoryExtension, Employee
from app.services import schedules


def annual_days(employee: Employee, clinic: Clinic) -> Decimal:
    """Vacation days per year: the employee's own figure or the clinic's default."""
    return employee.annual_days if employee.annual_days is not None else clinic.default_annual_days


async def contract_for(db: AsyncSession, employee: Employee) -> Contract:
    """Engine contract of the employee (schedules, dates, full-time parental leaves)."""
    leaves = (
        await db.execute(
            select(Absence.start_date, Absence.end_date).where(
                Absence.employee_id == employee.id,
                Absence.kind == AbsenceKind.PARENTAL_FULL,
                Absence.status == AbsenceStatus.APPROVED,
            )
        )
    ).all()
    return Contract(
        hire_date=employee.hire_date,
        schedules=schedules.history(employee),
        end_date=employee.end_date,
        start_date=employee.start_date,
        parental_leaves=tuple(DateRange(start, end) for start, end in leaves),
    )


@dataclass(frozen=True)
class BalanceLine:
    """One bucket as shown to the administrator and the employee."""

    category: BucketCategory
    label: str
    hours: Decimal
    remaining: Decimal
    valid_from: date
    expires_on: date | None
    holiday: bool = False  # compensatory hours of a public holiday (computed)

    def status(self, on: date) -> str:
        """ "upcoming" (not usable yet) or "available"."""
        return "upcoming" if self.valid_from > on else "available"


@dataclass(frozen=True)
class BalanceSummary:
    """Balance of an employee for a year, seen on a reference day.

    * `on`: today for the current year, 1 January for a later year; never before the day the
      app starts following the employee (`managed_from`).
    * Before the start year (spec 8.1) there is no entitlement: only the start balances,
      which are usable from the start date, count.
    """

    year: int
    on: date
    today: date
    managed_from: date
    entitlement: Entitlement | None  # None for a year before the start year
    annual_days: Decimal
    taken_before_start: Decimal
    lines: list[BalanceLine]

    @property
    def available(self) -> Decimal:
        """Hours usable on `on`."""
        return sum((line.remaining for line in self.lines if line.valid_from <= self.on), ZERO)

    @property
    def upcoming(self) -> Decimal:
        """Hours usable later in the year (start balances not usable yet, compensatory
        hours of holidays still to come)."""
        return sum((line.remaining for line in self.lines if line.valid_from > self.on), ZERO)

    @property
    def is_past(self) -> bool:
        """A past year: view only."""
        return self.year < self.today.year

    @property
    def not_followed_yet(self) -> bool:
        """The app starts following the employee after today."""
        return self.managed_from > self.today

    @property
    def compensatory_hours(self) -> Decimal:
        """Compensatory hours of the year's holidays (credited ones)."""
        return sum(
            (
                line.hours
                for line in self.lines
                if line.category == BucketCategory.COMPENSATORY
                and line.holiday
                and line.valid_from.year == self.year
            ),
            ZERO,
        )


# Up to this many years the selector shows buttons, beyond it a drop-down list.
MAX_YEAR_BUTTONS = 4


def selectable_years(employee: Employee, today: date) -> list[int]:
    """Years of the year selector: from the year the app starts following the employee
    (start date, or hire date) to the year after the current one. No lower limit: data
    retention bounds it."""
    first = (employee.start_date or employee.hire_date).year
    last = max(today.year + 1, first)
    return list(range(first, last + 1))


def pick_year(requested: int | None, years: list[int], today: date) -> int:
    """Year to show: the requested one if selectable, otherwise the current year (or, when
    the employee is only followed from a later year, the first selectable one)."""
    if requested in years:
        return requested
    return today.year if today.year in years else years[0]


def reference_day(year: int, today: date, managed_from: date) -> date:
    """Day the balance of `year` is looked at (see BalanceSummary): today for the current
    year, 1 January for a later year, 31 December for a past year (view only)."""
    if year == today.year:
        day = today
    elif year > today.year:
        day = date(year, 1, 1)
    else:
        day = date(year, 12, 31)
    if managed_from.year == year:
        day = max(day, managed_from)
    return day


async def summary(
    db: AsyncSession, employee: Employee, clinic: Clinic, year: int, today: date
) -> BalanceSummary:
    """Buckets of the employee for `year` not expired on the reference day."""
    contract = await contract_for(db, employee)
    managed_from = contract.managed_from
    on = reference_day(year, today, managed_from)
    year_start, year_end = date(year, 1, 1), date(year, 12, 31)
    days = annual_days(employee, clinic)
    stored = (
        await db.scalars(select(BalanceBucket).where(BalanceBucket.employee_id == employee.id))
    ).all()
    extensions = {
        (e.holiday_date, e.holiday_key): e.expires_on
        for e in await db.scalars(
            select(CompensatoryExtension).where(CompensatoryExtension.employee_id == employee.id)
        )
    }

    taken = sum(
        (b.hours for b in stored if b.kind == BucketKind.TAKEN_BEFORE_START and b.year == year),
        ZERO,
    )
    adjustments = sum(
        (b.hours for b in stored if b.kind == BucketKind.ADJUSTMENT and b.year == year), ZERO
    )
    buckets: list[Bucket] = []
    holiday_ids: set[str] = set()
    # No entitlement before the start year: the start balances stand for it.
    entitlement = annual_entitlement(contract, days, year) if year >= managed_from.year else None
    if entitlement is not None:
        buckets.append(
            Bucket(
                id=f"annual:{year}",
                category=BucketCategory.ANNUAL,
                hours=max(entitlement.hours - taken + adjustments, ZERO),
                valid_from=year_start,
                expires_on=year_end,
                label=_("Annual entitlement %(year)s", year=year),
            )
        )
    # Compensatory hours of the previous year's holidays may still be valid (3 months);
    # the engine credits only holidays from the start date (the ITM cap uses the whole year).
    for entry_year in (year - 1, year):
        for entry in compensatory_entries(contract, entry_year, clinic.holiday_method, extensions):
            if entry.credited_hours > 0:
                bucket_id = f"holiday:{entry.holiday.date.isoformat()}:{entry.holiday.key}"
                holiday_ids.add(bucket_id)
                buckets.append(
                    Bucket(
                        id=bucket_id,
                        category=BucketCategory.COMPENSATORY,
                        hours=entry.credited_hours,
                        valid_from=entry.valid_from,
                        expires_on=entry.expires_on,
                        label=_("Compensatory: %(holiday)s", holiday=_(entry.holiday.name)),
                    )
                )
    for row in stored:
        if row.kind == BucketKind.CARRYOVER:
            category, label = BucketCategory.CARRYOVER, _("Carryover from %(year)s", year=row.year)
        elif row.kind == BucketKind.COMPENSATORY:
            category, label = BucketCategory.COMPENSATORY, _("Compensatory hours (start balance)")
        else:
            continue
        buckets.append(
            Bucket(
                id=str(row.id),
                category=category,
                hours=row.hours,
                valid_from=row.valid_from,
                expires_on=row.expires_on,
                label=label,
            )
        )

    current = [
        b
        for b in buckets
        if b.valid_from <= year_end and (b.expires_on is None or b.expires_on >= on)
    ]
    result = allocate(contract, current, [])
    lines = [
        BalanceLine(
            category=usage.bucket.category,
            label=usage.bucket.label,
            hours=usage.bucket.hours,
            remaining=usage.remaining,
            valid_from=usage.bucket.valid_from,
            expires_on=usage.bucket.expires_on,
            holiday=usage.bucket.id in holiday_ids,
        )
        for usage in result.buckets
    ]
    return BalanceSummary(year, on, today, managed_from, entitlement, days, taken, lines)
