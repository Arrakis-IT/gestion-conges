# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Staffing traffic light of a request (spec 7.3): database rows → engine.

Only colleagues of the **same position** count. The administrator sees their names and
whether each coinciding absence is approved ("validée") or pending ("en attente"), with
its submission date; never the type of their absence.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.periods import Period
from app.engine.staffing import (
    Coincidence,
    Colleague,
    ColleagueAbsence,
    DayResult,
    Light,
    SlotResult,
    StaffingResult,
    evaluate_request,
)
from app.i18n import format_date
from app.i18n import gettext as _
from app.models import Absence, Employee, Position, User
from app.services import absences, balances, schedules


@dataclass
class StaffingView:
    """Traffic light of a request with what the screen shows next to it."""

    result: StaffingResult
    position: Position
    names: dict[str, str]  # colleague id → full name

    @property
    def light(self) -> Light:
        """Overall light."""
        return self.result.light

    def name(self, coincidence: Coincidence) -> str:
        """Name of the colleague of a coincidence."""
        return self.names.get(coincidence.colleague_id, "")

    @staticmethod
    def lines(day: DayResult) -> list[tuple[str, SlotResult]]:
        """Lines of a day on the screen: ("day", slot) when the morning and the afternoon
        give the same result with the same colleagues, else one line per half day
        ("morning" / "afternoon")."""
        slots = day.slots
        if len(slots) == 2 and _same(slots[0], slots[1]):
            return [("day", slots[0])]
        return [(s.slot.value, s) for s in slots]

    @property
    def coinciding_days(self) -> list[date]:
        """Days on which a colleague's absence or request coincides."""
        return [d.date for d in self.result.days if any(s.coincidences for s in d.slots)]

    def proposed_reason(self) -> str:
        """Editable rejection reason proposed when something coincides, without naming the
        colleague or the type (spec 7.3)."""
        days = self.coinciding_days
        if not days:
            return ""
        return _(
            "Another absence at the same position from %(start)s to %(end)s",
            start=format_date(min(days)),
            end=format_date(max(days)),
        )


def _same(a: SlotResult, b: SlotResult) -> bool:
    return (a.light, a.present_after, a.minimum, a.coincidences) == (
        b.light,
        b.present_after,
        b.minimum,
        b.coincidences,
    )


async def evaluate(
    db: AsyncSession, employee: Employee, period: Period, exclude_id: object = None
) -> StaffingView:
    """Traffic light of `period` for `employee` (session bound to the clinic)."""
    position = await db.get_one(Position, employee.position_id)
    rows = (
        await db.execute(
            select(Employee, User)
            .join(User, User.id == Employee.user_id)
            .where(
                Employee.position_id == employee.position_id,
                Employee.id != employee.id,
                Employee.archived_at.is_(None),
            )
        )
    ).all()
    ids = [e.id for e, _u in rows]
    found = (
        (
            await db.scalars(
                select(Absence).where(
                    Absence.employee_id.in_(ids),
                    Absence.status.in_(absences.ACTIVE),
                    Absence.start_date <= period.end,
                    Absence.end_date >= period.start,
                )
            )
        ).all()
        if ids
        else []
    )
    by_employee: dict[object, list[ColleagueAbsence]] = {i: [] for i in ids}
    for a in found:
        by_employee[a.employee_id].append(
            ColleagueAbsence(str(a.id), balances.period_of(a), a.kind, a.status, a.submitted_at)
        )
    colleagues = [
        Colleague(
            id=str(e.id),
            schedules=schedules.history(e),
            absences=tuple(by_employee[e.id]),
            active_from=e.hire_date,
            active_until=e.end_date,
        )
        for e, _u in rows
    ]
    result = evaluate_request(
        schedules.history(employee),
        period,
        colleagues,
        position.min_present,
        exclude_absence_id=str(exclude_id) if exclude_id is not None else None,
    )
    return StaffingView(result, position, {str(e.id): u.full_name for e, u in rows})
