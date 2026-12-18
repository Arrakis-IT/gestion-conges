# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Absence periods with half days, and the parts of a day they cover."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from app.engine.dates import daterange
from app.engine.enums import HalfDay, Presence
from app.engine.schedule import ZERO, DaySchedule


class Slot(StrEnum):
    """Half of a day. Morning and afternoon never overlap (spec 7.3)."""

    MORNING = "morning"
    AFTERNOON = "afternoon"


BOTH = frozenset({Slot.MORNING, Slot.AFTERNOON})
_HALF_TO_SLOTS = {
    HalfDay.FULL: BOTH,
    HalfDay.MORNING: frozenset({Slot.MORNING}),
    HalfDay.AFTERNOON: frozenset({Slot.AFTERNOON}),
}
_PRESENCE_TO_SLOTS = {
    Presence.FULL: BOTH,
    Presence.MORNING: frozenset({Slot.MORNING}),
    Presence.AFTERNOON: frozenset({Slot.AFTERNOON}),
}


@dataclass(frozen=True)
class Period:
    """An absence period: the first day may start in the afternoon, the last day may end in
    the morning; a single day is a full day, a morning or an afternoon."""

    start: date
    end: date
    start_half: HalfDay = HalfDay.FULL
    end_half: HalfDay = HalfDay.FULL

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("period ends before it starts")
        if self.start_half not in (HalfDay.FULL, HalfDay.AFTERNOON):
            raise ValueError("the first day can only start in the afternoon")
        if self.end_half not in (HalfDay.FULL, HalfDay.MORNING):
            raise ValueError("the last day can only end in the morning")
        if (
            self.start == self.end
            and self.start_half != HalfDay.FULL
            and self.end_half != HalfDay.FULL
        ):
            raise ValueError("a single day cannot start in the afternoon and end in the morning")

    def half_of(self, day: date) -> HalfDay:
        """Part of `day` covered (`day` must be within the period)."""
        if self.start == self.end:
            if self.start_half == HalfDay.AFTERNOON:
                return HalfDay.AFTERNOON
            return self.end_half
        if day == self.start:
            return self.start_half
        if day == self.end:
            return self.end_half
        return HalfDay.FULL

    def slots_of(self, day: date) -> frozenset[Slot]:
        """Slots of `day` covered (empty outside the period)."""
        if not self.start <= day <= self.end:
            return frozenset()
        return _HALF_TO_SLOTS[self.half_of(day)]

    def days(self) -> Iterator[date]:
        """Calendar days of the period."""
        return daterange(self.start, self.end)

    def overlaps(self, other: "Period") -> bool:
        """Some slot of some day is covered by both periods."""
        start, end = max(self.start, other.start), min(self.end, other.end)
        return any(self.slots_of(d) & other.slots_of(d) for d in daterange(start, end))


def worked_slots(day_schedule: DaySchedule) -> frozenset[Slot]:
    """Slots in which the employee works on a day."""
    if day_schedule.presence is None or day_schedule.hours <= 0:
        return frozenset()
    return _PRESENCE_TO_SLOTS[day_schedule.presence]


def hours_for_slots(day_schedule: DaySchedule, slots: frozenset[Slot]) -> Decimal:
    """Contractual hours of a day falling in `slots`: a full-presence day splits in two
    equal halves; a morning-only or afternoon-only day is all in its slot."""
    worked = worked_slots(day_schedule)
    covered = worked & slots
    if not covered:
        return ZERO
    return day_schedule.hours * Decimal(len(covered)) / Decimal(len(worked))
