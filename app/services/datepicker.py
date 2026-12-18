# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Data of the date-range picker (static/js/range-picker.js).

The picker shows, for one employee: the selectable span (within the contract), the public
holidays, the days the employee does not work (not selectable as first or last day), the
days worked only in the morning or the afternoon (no half day there) and the employee's own
pending or approved absences. It never carries the type of an absence: only its status.
Without JavaScript the plain date fields are used and none of this is needed.
"""

from datetime import date, timedelta
from typing import Any

from app.engine.dates import daterange
from app.engine.enums import AbsenceStatus
from app.engine.holidays import holidays_between
from app.engine.periods import BOTH, worked_slots
from app.i18n import gettext as _
from app.models import Absence, Employee
from app.services import schedules

# How far ahead the picker goes (months after the current one).
MONTHS_AHEAD = 18


def end_of_month_after(today: date, months: int) -> date:
    """Last day of the month `months` after the current one."""
    year, month = divmod(today.month - 1 + months + 1, 12)
    return date(today.year + year, month + 1, 1) - timedelta(days=1)


def config(
    employee: Employee,
    absences: list[Absence],
    today: date,
    *,
    first: date,
    exclude_id: Any = None,
) -> dict[str, Any]:
    """Picker data for `employee` from `first` (clamped to the contract) to 18 months
    ahead. `absences`: the employee's absences; `exclude_id`: the one being edited."""
    low = max(first, employee.hire_date)
    high = end_of_month_after(today, MONTHS_AHEAD)
    if employee.end_date is not None:
        high = min(high, employee.end_date)
    high = max(high, low)
    history = schedules.history(employee)
    off: list[str] = []
    partial: list[str] = []
    for day in daterange(low, high):
        worked = worked_slots(history.day(day))
        if not worked:
            off.append(day.isoformat())
        elif worked != BOTH:
            partial.append(day.isoformat())
    own = [
        {
            "start": a.start_date.isoformat(),
            "end": a.end_date.isoformat(),
            "status": "approved" if a.status == AbsenceStatus.APPROVED else "pending",
        }
        for a in absences
        if a.id != exclude_id
        and a.status in (AbsenceStatus.PENDING, AbsenceStatus.APPROVED)
        and a.end_date >= low
        and a.start_date <= high
    ]
    return {
        "min": low.isoformat(),
        "max": high.isoformat(),
        "today": today.isoformat(),
        "holidays": {h.date.isoformat(): _(h.name) for h in holidays_between(low, high)},
        "off": off,
        "partial": partial,
        "absences": own,
    }


def labels() -> dict[str, str]:
    """Texts of the picker, in the current locale (month and weekday names come from the
    browser's Intl API in the page's language)."""
    return {
        "choose": _("Choose the dates"),
        "change": _("Change the dates"),
        "done": _("Done"),
        "clear": _("Clear"),
        "previous": _("Previous month"),
        "next": _("Next month"),
        "pickFirst": _("Select the first day."),
        "pickLast": _("Select the last day (the same day again for a single day)."),
        "single": _("%(date)s (one day)"),
        "range": _("%(start)s to %(end)s"),
        "holiday": _("public holiday"),
        "off": _("day off"),
        "partial": _("worked half a day only: full day only"),
        "pending": _("pending request"),
        "approved": _("approved absence"),
        "selected": _("selected"),
        "first": _("first day"),
        "last": _("last day"),
        "dialog": _("Dates of the absence"),
    }


def context(
    employee: Employee,
    absences: list[Absence],
    today: date,
    *,
    first: date,
    exclude_id: Any = None,
) -> dict[str, Any]:
    """Template variables of a form with the picker (partials/_absence_fields.html)."""
    return {
        "picker": config(employee, absences, today, first=first, exclude_id=exclude_id),
        "picker_labels": labels(),
    }


def start_of_previous_year(today: date) -> date:
    """First day the administrator's picker and the sickness declaration show."""
    return date(today.year - 1, 1, 1)
