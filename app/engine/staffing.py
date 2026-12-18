# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Staffing traffic light of the approval screen (spec 7.3).

Evaluated per half day (morning and afternoon never overlap), for the colleagues of the
**same position**:

* GREEN: no colleague's absence or request coincides;
* AMBER: someone coincides, but the minimum is respected (or the position has none);
* RED: approving would leave fewer people present than the position's minimum.

RED takes precedence: approving below the minimum is RED even without a coincidence (the
requester may be the one who makes the count drop). The minimum is compared with the people
who work that half day by their schedule, minus approved absences of any type and declared
sicknesses. Pending vacations (and other pending requests) are coincidences, not
absences. It never blocks: the administrator decides.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import IntEnum

from app.engine.display import day_rank
from app.engine.enums import AbsenceKind, AbsenceStatus
from app.engine.holidays import holiday_dates_between
from app.engine.periods import Period, Slot, worked_slots
from app.engine.schedule import ScheduleHistory


class Light(IntEnum):
    """Traffic light colours, ordered by severity."""

    GREEN = 0
    AMBER = 1
    RED = 2


@dataclass(frozen=True)
class ColleagueAbsence:
    """An absence or request of a colleague."""

    id: str
    period: Period
    kind: AbsenceKind
    status: AbsenceStatus
    submitted_at: datetime

    @property
    def counts_as_absent(self) -> bool:
        """Approved absences of any type and declared (even unconfirmed) sicknesses."""
        return self.status == AbsenceStatus.APPROVED or (
            self.kind == AbsenceKind.SICKNESS and self.status == AbsenceStatus.PENDING
        )

    @property
    def is_active(self) -> bool:
        """Pending or approved (rejected and cancelled ones are ignored)."""
        return self.status in (AbsenceStatus.PENDING, AbsenceStatus.APPROVED)


@dataclass(frozen=True)
class Colleague:
    """A colleague of the same position (never the requester)."""

    id: str
    schedules: ScheduleHistory
    absences: tuple[ColleagueAbsence, ...] = ()
    active_from: date | None = None  # contract start
    active_until: date | None = None  # contract end

    def employed_on(self, day: date) -> bool:
        """Within the colleague's contract."""
        return (self.active_from is None or day >= self.active_from) and (
            self.active_until is None or day <= self.active_until
        )


@dataclass(frozen=True)
class Coincidence:
    """A colleague's absence covering a half day of the request."""

    colleague_id: str
    absence_id: str
    confirmed: bool  # "validée" (absent) vs "en attente"
    submitted_at: datetime


@dataclass(frozen=True)
class SlotResult:
    """Traffic light of one half day."""

    date: date
    slot: Slot
    light: Light
    scheduled: int  # people of the position working that half day (requester included)
    present_after: int  # present if the request is approved
    minimum: int | None
    coincidences: tuple[Coincidence, ...]


@dataclass
class DayResult:
    """Traffic light of one day (worst of its half days)."""

    date: date
    slots: list[SlotResult] = field(default_factory=list)

    @property
    def light(self) -> Light:
        """Worst light of the day."""
        return max((s.light for s in self.slots), default=Light.GREEN)


@dataclass
class StaffingResult:
    """Per-day lights and the overall light of the request."""

    days: list[DayResult]

    @property
    def light(self) -> Light:
        """Worst light of the request."""
        return max((d.light for d in self.days), default=Light.GREEN)

    @property
    def coincidences(self) -> list[Coincidence]:
        """Every distinct coinciding absence, in submission order."""
        seen: dict[str, Coincidence] = {}
        for day in self.days:
            for slot in day.slots:
                for c in slot.coincidences:
                    seen.setdefault(c.absence_id, c)
        return sorted(seen.values(), key=lambda c: c.submitted_at)


def evaluate_request(
    requester_schedules: ScheduleHistory,
    period: Period,
    colleagues: Sequence[Colleague],
    minimum: int | None,
    exclude_absence_id: str | None = None,
) -> StaffingResult:
    """Traffic light of a request over the half days the requester would actually miss
    (worked by schedule, not a legal holiday). `exclude_absence_id`: the request itself,
    when it is already stored."""
    holidays = holiday_dates_between(period.start, period.end)
    days: list[DayResult] = []
    for day in period.days():
        if day in holidays:
            continue
        requester_slots = period.slots_of(day) & worked_slots(requester_schedules.day(day))
        if not requester_slots:
            continue
        result = DayResult(day)
        for slot in (Slot.MORNING, Slot.AFTERNOON):
            if slot in requester_slots:
                result.slots.append(
                    _evaluate_slot(day, slot, colleagues, minimum, exclude_absence_id)
                )
        days.append(result)
    return StaffingResult(days)


def _evaluate_slot(
    day: date,
    slot: Slot,
    colleagues: Sequence[Colleague],
    minimum: int | None,
    exclude_absence_id: str | None,
) -> SlotResult:
    scheduled = 1  # the requester works this half day
    absent = 0
    coincidences: list[Coincidence] = []
    for colleague in colleagues:
        if not colleague.employed_on(day) or slot not in worked_slots(colleague.schedules.day(day)):
            continue
        scheduled += 1
        covering = [
            a
            for a in colleague.absences
            if a.is_active and a.id != exclude_absence_id and slot in a.period.slots_of(day)
        ]
        if not covering:
            continue
        if any(a.counts_as_absent for a in covering):
            absent += 1
        # One line per colleague: the absence the day shows (a sickness inside a vacation).
        shown = min(covering, key=day_rank)
        coincidences.append(
            Coincidence(colleague.id, shown.id, shown.counts_as_absent, shown.submitted_at)
        )
    present_after = scheduled - absent - 1
    if minimum is not None and present_after < minimum:
        light = Light.RED
    elif coincidences:
        light = Light.AMBER
    else:
        light = Light.GREEN
    return SlotResult(day, slot, light, scheduled, present_after, minimum, tuple(coincidences))
