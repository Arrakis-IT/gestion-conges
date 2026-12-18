# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Weekly schedules of an employee, versioned by start date (spec 5).

* The first version starts on the hire date; each later version is in force from its own
  date until the next one. A contract change adds a version: the past is never altered.
* A version can only be corrected or deleted while nothing depends on it yet: no pending or
  approved absence in its period and no closed year it covers (data-entry mistakes are
  fixed this way; afterwards, only new versions can be added).
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from fastapi import Request
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.enums import AbsenceStatus, Presence
from app.engine.schedule import FULL_TIME_WEEKLY_HOURS, ScheduleHistory, WeekSchedule
from app.i18n import gettext as _
from app.labels import WEEKDAY_LABELS
from app.models import Absence, Employee, User, WorkSchedule, WorkScheduleDay, YearClosure
from app.services import audit
from app.services.forms import FormError, parse_decimal

DAYS_PER_WEEK = 7
MAX_DAILY_HOURS = Decimal(24)


@dataclass(frozen=True)
class DayInput:
    """Hours and presence of one weekday, as entered."""

    hours: Decimal
    presence: Presence | None


def parse_week(form: Mapping[str, str]) -> list[DayInput]:
    """Seven days from form fields `hours_0`…`hours_6` and `presence_0`…`presence_6`."""
    days = []
    for weekday in range(DAYS_PER_WEEK):
        label = _(WEEKDAY_LABELS[weekday])
        hours = parse_decimal(
            form.get(f"hours_{weekday}"), field=label, maximum=MAX_DAILY_HOURS, required=False
        ) or Decimal(0)
        presence = None
        if hours > 0:
            raw = form.get(f"presence_{weekday}") or Presence.FULL.value
            try:
                presence = Presence(raw)
            except ValueError:
                raise FormError(_("%(field)s: invalid presence.", field=label)) from None
        days.append(DayInput(hours, presence))
    if sum((d.hours for d in days), Decimal(0)) <= 0:
        raise FormError(_("The schedule must have at least one worked day."))
    return days


def week_from_days(valid_from: date, days: Sequence[DayInput]) -> WeekSchedule:
    """Engine schedule from entered days."""
    return WeekSchedule.from_hours(valid_from, [d.hours for d in days], [d.presence for d in days])


def to_engine(schedule: WorkSchedule) -> WeekSchedule:
    """Engine schedule from a stored version (A/B weeks are not implemented: week 0)."""
    by_day = {d.weekday: d for d in schedule.days if d.week == 0}
    hours = [by_day[w].hours if w in by_day else Decimal(0) for w in range(DAYS_PER_WEEK)]
    presence = [by_day[w].presence if w in by_day else None for w in range(DAYS_PER_WEEK)]
    return WeekSchedule.from_hours(schedule.valid_from, hours, presence)


def history(employee: Employee) -> ScheduleHistory:
    """Every version of the employee's schedule."""
    return ScheduleHistory(to_engine(s) for s in employee.schedules)


def work_ratio_percent(weekly_hours: Decimal) -> Decimal:
    """Informative share of a full-time job, in percent."""
    return weekly_hours * 100 / FULL_TIME_WEEKLY_HOURS


def _set_days(schedule: WorkSchedule, days: Sequence[DayInput]) -> None:
    schedule.days = [
        WorkScheduleDay(week=0, weekday=weekday, hours=day.hours, presence=day.presence)
        for weekday, day in enumerate(days)
    ]


def new_version(employee: Employee, valid_from: date, days: Sequence[DayInput]) -> WorkSchedule:
    """A schedule version (not added to the session)."""
    schedule = WorkSchedule(clinic_id=employee.clinic_id, valid_from=valid_from)
    _set_days(schedule, days)
    return schedule


def period_of(employee: Employee, schedule: WorkSchedule) -> tuple[date, date | None]:
    """Days the version is in force: from its start to the day before the next one."""
    later = [s.valid_from for s in employee.schedules if s.valid_from > schedule.valid_from]
    return schedule.valid_from, (min(later) - timedelta(days=1)) if later else None


async def is_locked(db: AsyncSession, employee: Employee, start: date, end: date | None) -> bool:
    """Something depends on the employee's schedules between `start` and `end`: a pending
    or approved absence, or a closed year."""
    absence = select(Absence.id).where(
        Absence.employee_id == employee.id,
        Absence.status.in_([AbsenceStatus.PENDING, AbsenceStatus.APPROVED]),
        Absence.end_date >= start,
    )
    closure = select(YearClosure.id).where(
        YearClosure.employee_id == employee.id, YearClosure.year >= start.year
    )
    if end is not None:
        absence = absence.where(Absence.start_date <= end)
        closure = closure.where(YearClosure.year <= end.year)
    return bool(await db.scalar(select(exists(absence) | exists(closure))))


async def add_version(
    db: AsyncSession,
    employee: Employee,
    valid_from: date,
    days: Sequence[DayInput],
    *,
    actor: User,
    request: Request,
) -> WorkSchedule:
    """Add a version starting after the hire date (contract change). Caller commits."""
    if valid_from <= employee.hire_date:
        raise FormError(_("A new schedule must start after the hire date."))
    if any(s.valid_from == valid_from for s in employee.schedules):
        raise FormError(_("A schedule already starts on this date."))
    following = [s for s in employee.schedules if s.valid_from > valid_from]
    previous = [s for s in employee.schedules if s.valid_from < valid_from]
    # Inserting a version shortens the previous one: allowed only if nothing depends on
    # the days it takes over.
    if previous and await is_locked(
        db,
        employee,
        valid_from,
        min(s.valid_from for s in following) - timedelta(days=1) if following else None,
    ):
        raise FormError(
            _("Absences or a closed year already depend on the schedule from this date.")
        )
    schedule = new_version(employee, valid_from, days)
    employee.schedules.append(schedule)
    await db.flush()
    audit.record(
        db,
        "schedule_added",
        actor=actor,
        employee_id=employee.id,
        target_type="work_schedule",
        target_id=schedule.id,
        meta={"valid_from": valid_from.isoformat()},
        request=request,
    )
    return schedule


async def correct_version(
    db: AsyncSession,
    employee: Employee,
    schedule: WorkSchedule,
    days: Sequence[DayInput],
    *,
    actor: User,
    request: Request,
) -> None:
    """Fix the hours of a version nothing depends on yet. Caller commits."""
    if await is_locked(db, employee, *period_of(employee, schedule)):
        raise FormError(
            _(
                "Absences or a closed year already depend on this schedule: add a new "
                "schedule from the date of the change instead."
            )
        )
    before = {d.weekday: str(d.hours) for d in schedule.days}
    _set_days(schedule, days)
    audit.record(
        db,
        "schedule_corrected",
        actor=actor,
        employee_id=employee.id,
        target_type="work_schedule",
        target_id=schedule.id,
        meta={"before": before},
        request=request,
    )


async def delete_version(
    db: AsyncSession,
    employee: Employee,
    schedule: WorkSchedule,
    *,
    actor: User,
    request: Request,
) -> None:
    """Delete a later version nothing depends on (the first one always stays)."""
    if schedule.valid_from <= employee.hire_date:
        raise FormError(_("The first schedule cannot be deleted."))
    # Deleting extends the previous version over this one's period.
    if await is_locked(db, employee, *period_of(employee, schedule)):
        raise FormError(_("Absences or a closed year already depend on this schedule."))
    employee.schedules.remove(schedule)
    await db.delete(schedule)
    audit.record(
        db,
        "schedule_deleted",
        actor=actor,
        employee_id=employee.id,
        target_type="work_schedule",
        target_id=schedule.id,
        meta={"valid_from": schedule.valid_from.isoformat()},
        request=request,
    )


def find(employee: Employee, schedule_id: str) -> WorkSchedule | None:
    """A version of this employee (None for any other id: the route answers 404)."""
    try:
        wanted = uuid.UUID(schedule_id)
    except ValueError:
        return None
    return next((s for s in employee.schedules if s.id == wanted), None)
