# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Builders for engine tests (fictitious contracts)."""

from datetime import date
from decimal import Decimal

from app.engine.dates import DateRange
from app.engine.enums import Presence
from app.engine.schedule import Contract, ScheduleHistory, WeekSchedule

D = Decimal
# Weekly patterns, Monday first (L M X J V S D).
MON_FRI_8 = [8, 8, 8, 8, 8, 0, 0]
TUE_FRI_8 = [0, 8, 8, 8, 8, 0, 0]
MON_THU_10 = [10, 10, 10, 10, 0, 0, 0]
MON8_TUE8_THU4 = [8, 8, 0, 4, 0, 0, 0]
MON8_WED4 = [8, 0, 4, 0, 0, 0, 0]
MON_FRI_4 = [4, 4, 4, 4, 4, 0, 0]


def week(valid_from: date, hours, presence: list[Presence | None] | None = None) -> WeekSchedule:
    return WeekSchedule.from_hours(valid_from, hours, presence)


def contract(
    hours=MON_FRI_8,
    hire: date = date(2000, 1, 1),
    end: date | None = None,
    start: date | None = None,
    changes: list[tuple[date, list]] | None = None,
    parental: list[tuple[date, date]] | None = None,
    presence: list[Presence | None] | None = None,
) -> Contract:
    schedules = [week(hire, hours, presence)]
    schedules += [week(d, h) for d, h in (changes or [])]
    return Contract(
        hire_date=hire,
        end_date=end,
        start_date=start,
        schedules=ScheduleHistory(schedules),
        parental_leaves=tuple(DateRange(a, b) for a, b in (parental or [])),
    )


def q(value: Decimal) -> Decimal:
    """Rounded to 2 places, as displayed."""
    return value.quantize(Decimal("0.01"))
