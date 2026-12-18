# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Weekly schedules (versioned by start date) and the employment contract."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.engine.dates import DateRange
from app.engine.enums import Presence

ZERO = Decimal(0)
FULL_TIME_WEEKLY_HOURS = Decimal(40)
WORKING_DAYS_PER_WEEK = Decimal(5)


@dataclass(frozen=True)
class DaySchedule:
    """Hours of a weekday and the presence on that day (None when not worked)."""

    hours: Decimal = ZERO
    presence: Presence | None = None

    def __post_init__(self) -> None:
        if self.hours < 0 or self.hours > 24:
            raise ValueError("daily hours must be between 0 and 24")
        if (self.hours > 0) != (self.presence is not None):
            raise ValueError("a worked day has a presence, a day off has none")

    @property
    def worked(self) -> bool:
        """The employee works that day."""
        return self.hours > 0


@dataclass(frozen=True)
class WeekSchedule:
    """A weekly schedule in force from `valid_from` (Monday first, 7 days)."""

    valid_from: date
    days: tuple[DaySchedule, ...]

    def __post_init__(self) -> None:
        if len(self.days) != 7:
            raise ValueError("a week has 7 days")

    @classmethod
    def from_hours(
        cls,
        valid_from: date,
        hours: Sequence[Decimal | int | str],
        presence: Sequence[Presence | None] | None = None,
    ) -> "WeekSchedule":
        """Build from 7 daily hours; worked days default to full-day presence."""
        if len(hours) != 7:
            raise ValueError("a week has 7 days")
        days = []
        for index, raw in enumerate(hours):
            value = Decimal(str(raw))
            day_presence = presence[index] if presence else None
            if value > 0 and day_presence is None:
                day_presence = Presence.FULL
            days.append(DaySchedule(value, day_presence if value > 0 else None))
        return cls(valid_from, tuple(days))

    @property
    def weekly_hours(self) -> Decimal:
        """Contractual hours per week."""
        return sum((day.hours for day in self.days), ZERO)

    @property
    def daily_average(self) -> Decimal:
        """Weekly hours / 5: the "average day" of the compensatory rules (spec 6.3)."""
        return self.weekly_hours / WORKING_DAYS_PER_WEEK

    @property
    def work_ratio(self) -> Decimal:
        """Informative share of a full-time job (weekly hours / 40)."""
        return self.weekly_hours / FULL_TIME_WEEKLY_HOURS

    def day(self, day: date) -> DaySchedule:
        """Schedule of the weekday of `day`."""
        return self.days[day.weekday()]


class ScheduleHistory:
    """Successive schedules; each is in force until the next one starts."""

    def __init__(self, schedules: Iterable[WeekSchedule]) -> None:
        self.schedules: tuple[WeekSchedule, ...] = tuple(
            sorted(schedules, key=lambda s: s.valid_from)
        )
        starts = [s.valid_from for s in self.schedules]
        if len(starts) != len(set(starts)):
            raise ValueError("two schedules start on the same day")

    def on(self, day: date) -> WeekSchedule | None:
        """Schedule in force on `day` (None before the first one)."""
        current = None
        for schedule in self.schedules:
            if schedule.valid_from > day:
                break
            current = schedule
        return current

    def day(self, day: date) -> DaySchedule:
        """Day schedule of `day` (a day off when no schedule is in force)."""
        schedule = self.on(day)
        return schedule.day(day) if schedule else DaySchedule()

    def hours_on(self, day: date) -> Decimal:
        """Contractual hours of `day`."""
        return self.day(day).hours

    def weekly_hours_on(self, day: date) -> Decimal:
        """Weekly hours of the schedule in force on `day` (0 without schedule)."""
        schedule = self.on(day)
        return schedule.weekly_hours if schedule else ZERO

    def known_until(self, day: date) -> "ScheduleHistory":
        """The history as it stood before any schedule starting after `day` existed (the
        last schedule then extends indefinitely)."""
        return ScheduleHistory(s for s in self.schedules if s.valid_from <= day)

    def change_dates(self, period: DateRange) -> list[date]:
        """Start dates of schedules beginning strictly inside `period` (after its start)."""
        return [s.valid_from for s in self.schedules if period.start < s.valid_from <= period.end]


@dataclass(frozen=True)
class Contract:
    """Everything the engine needs about an employee's employment.

    * `start_date`: onboarding date in the app (spec 8.1); compensatory hours are only
      credited for holidays from that date. None = hire date.
    * `parental_leaves`: periods of full-time parental leave (no accrual, no compensatory
      hours).
    """

    hire_date: date
    schedules: ScheduleHistory
    end_date: date | None = None
    start_date: date | None = None
    parental_leaves: tuple[DateRange, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.end_date is not None and self.end_date < self.hire_date:
            raise ValueError("contract ends before it starts")

    def in_contract(self, day: date) -> bool:
        """`day` is within the contract."""
        return self.hire_date <= day and (self.end_date is None or day <= self.end_date)

    def on_parental_leave(self, day: date) -> bool:
        """`day` is within a full-time parental leave."""
        return any(day in leave for leave in self.parental_leaves)

    @property
    def managed_from(self) -> date:
        """First day managed by the app (onboarding date, or hire date)."""
        return self.start_date or self.hire_date

    def period_in(self, period: DateRange) -> DateRange | None:
        """Part of `period` covered by the contract."""
        end = self.end_date or period.end
        return period.intersection(DateRange(self.hire_date, max(end, self.hire_date)))
