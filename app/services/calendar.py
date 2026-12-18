# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Monthly team calendar.

* Administrator (spec 13): every employee, filterable by position, with the type of each
  absence and pending requests marked as such.
* One absence per employee and day, chosen by `engine.display.day_rank` (a confirmed
  sickness inside a vacation shows as sickness).
* Employees, when the clinic chose the team calendar (spec 9): names and dates of approved
  or confirmed absences only, never their type. The view model built for them carries no
  type at all, so no template or HTMX fragment can leak it.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.dates import daterange
from app.engine.display import day_rank
from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay
from app.engine.holidays import holidays_between
from app.models import Absence, Employee, Position, User
from app.services import balances


@dataclass(frozen=True)
class Cell:
    """An absence on a day. `kind` is None in the employees' view."""

    kind: AbsenceKind | None
    pending: bool
    half: HalfDay  # FULL, MORNING or AFTERNOON
    absence_id: uuid.UUID | None  # None in the employees' view


@dataclass
class Row:
    """One employee's month."""

    employee_id: uuid.UUID
    name: str
    position: str
    cells: dict[date, Cell] = field(default_factory=dict)


@dataclass
class Month:
    """A month of the calendar."""

    first: date
    days: list[date]
    holidays: dict[date, str]  # date → holiday name (msgid)
    rows: list[Row]

    @property
    def previous(self) -> date:
        """First day of the previous month."""
        return (self.first - timedelta(days=1)).replace(day=1)

    @property
    def next(self) -> date:
        """First day of the next month."""
        return (self.first + timedelta(days=32)).replace(day=1)


def parse_month(raw: str | None, today: date) -> date:
    """First day of the month "YYYY-MM" (the current month when invalid)."""
    try:
        year, month = (int(part) for part in (raw or "").split("-"))
        if 2000 <= year <= 2100:
            return date(year, month, 1)
    except ValueError:
        pass
    return today.replace(day=1)


async def month(
    db: AsyncSession,
    first: date,
    *,
    for_admin: bool,
    position_id: uuid.UUID | None = None,
) -> Month:
    """The month starting on `first` (session bound to the clinic)."""
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    query = (
        select(Employee, User, Position)
        .join(User, User.id == Employee.user_id)
        .join(Position, Position.id == Employee.position_id)
        .where(Employee.archived_at.is_(None))
        .order_by(Position.name, User.full_name)
    )
    if position_id is not None:
        query = query.where(Employee.position_id == position_id)
    rows = {e.id: Row(e.id, u.full_name, p.name) for e, u, p in (await db.execute(query)).all()}
    statuses = (
        (AbsenceStatus.APPROVED, AbsenceStatus.PENDING) if for_admin else (AbsenceStatus.APPROVED,)
    )
    found = (
        (
            await db.scalars(
                select(Absence).where(
                    Absence.employee_id.in_(list(rows)),
                    Absence.status.in_(statuses),
                    Absence.start_date <= last,
                    Absence.end_date >= first,
                )
            )
        ).all()
        if rows
        else []
    )
    # A day shows one absence: approved first, a sickness before a vacation it falls in.
    for absence in sorted(found, key=day_rank):
        period = balances.period_of(absence)
        row = rows[absence.employee_id]
        for day in daterange(max(first, absence.start_date), min(last, absence.end_date)):
            row.cells.setdefault(
                day,
                Cell(
                    kind=absence.kind if for_admin else None,
                    pending=absence.status == AbsenceStatus.PENDING,
                    half=period.half_of(day),
                    absence_id=absence.id if for_admin else None,
                ),
            )
    holidays = {h.date: h.name for h in holidays_between(first, last)}
    return Month(first, list(daterange(first, last)), holidays, list(rows.values()))
