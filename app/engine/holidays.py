# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Luxembourg legal public holidays (spec 6.2), computed, never fetched.

Each holiday is defined once in `HOLIDAY_DEFINITIONS` with the years it is in force, so a
change of the law is adapted here only. Two holidays may fall on the same day (9 May 2024:
Europe Day and Ascension): both entries are always kept; the second one of a day is marked
`second_of_day` (it matters for compensatory hours, spec 6.3).

Sources: guichet.public.lu (travail les jours fériés); Europe Day since 2019.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from app.engine.dates import easter_sunday


def gettext_noop(message: str) -> str:
    """Mark a holiday name for translation extraction (translated by the caller)."""
    return message


@dataclass(frozen=True)
class HolidayDefinition:
    """A legal holiday: fixed date (month, day) or offset from Easter Sunday."""

    key: str
    name: str  # msgid, translated by the presentation layer
    month: int | None = None
    day: int | None = None
    easter_offset: int | None = None
    first_year: int | None = None  # inclusive; None = since always
    last_year: int | None = None  # inclusive; None = still in force

    def in_force(self, year: int) -> bool:
        """Whether the holiday exists in `year`."""
        return (self.first_year is None or year >= self.first_year) and (
            self.last_year is None or year <= self.last_year
        )

    def date_in(self, year: int) -> date:
        """Date of the holiday in `year`."""
        if self.easter_offset is not None:
            return easter_sunday(year) + timedelta(days=self.easter_offset)
        if self.month is None or self.day is None:  # pragma: no cover - definition error
            raise ValueError(f"holiday {self.key} has no date rule")
        return date(year, self.month, self.day)


# Order matters only between holidays of the same day: the first listed is the "first".
HOLIDAY_DEFINITIONS: tuple[HolidayDefinition, ...] = (
    HolidayDefinition("new_year", gettext_noop("New Year's Day"), month=1, day=1),
    HolidayDefinition("easter_monday", gettext_noop("Easter Monday"), easter_offset=1),
    HolidayDefinition("labour_day", gettext_noop("Labour Day"), month=5, day=1),
    HolidayDefinition("europe_day", gettext_noop("Europe Day"), month=5, day=9, first_year=2019),
    HolidayDefinition("ascension", gettext_noop("Ascension Day"), easter_offset=39),
    HolidayDefinition("whit_monday", gettext_noop("Whit Monday"), easter_offset=50),
    HolidayDefinition("national_day", gettext_noop("National Day"), month=6, day=23),
    HolidayDefinition("assumption", gettext_noop("Assumption Day"), month=8, day=15),
    HolidayDefinition("all_saints", gettext_noop("All Saints' Day"), month=11, day=1),
    HolidayDefinition("christmas", gettext_noop("Christmas Day"), month=12, day=25),
    HolidayDefinition("st_stephen", gettext_noop("St Stephen's Day"), month=12, day=26),
)


@dataclass(frozen=True, order=True)
class Holiday:
    """A holiday occurrence. Sorted by date, then definition order."""

    date: date
    order: int
    key: str
    name: str
    second_of_day: bool = False


def holidays_in_year(year: int) -> list[Holiday]:
    """All legal holidays of `year` (11 entries today), chronological; coinciding holidays
    are kept as separate entries, the later-defined one marked `second_of_day`."""
    entries = sorted(
        Holiday(definition.date_in(year), order, definition.key, definition.name)
        for order, definition in enumerate(HOLIDAY_DEFINITIONS)
        if definition.in_force(year)
    )
    result: list[Holiday] = []
    for entry in entries:
        second = bool(result) and result[-1].date == entry.date
        result.append(Holiday(entry.date, entry.order, entry.key, entry.name, second_of_day=second))
    return result


def holidays_between(start: date, end: date) -> list[Holiday]:
    """Legal holidays within [start, end], chronological."""
    return [
        holiday
        for year in range(start.year, end.year + 1)
        for holiday in holidays_in_year(year)
        if start <= holiday.date <= end
    ]


def holiday_dates_between(start: date, end: date) -> set[date]:
    """Dates that are a legal holiday within [start, end]."""
    return {holiday.date for holiday in holidays_between(start, end)}
