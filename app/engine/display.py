# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Which absence a day shows when several cover it.

A sickness may fall inside a vacation (spec 7.4): once confirmed, it gives the vacation days
back, so the day is a sickness day. Every view listing absences day by day (calendars, the
yearly record, the Excel export, colleagues on the approval screen) uses this order:

1. approved (a confirmed sickness included) before pending;
2. then sickness before any other type;
3. then the earliest submitted.
"""

from datetime import datetime
from typing import Protocol

from app.engine.enums import AbsenceKind, AbsenceStatus


class Shown(Protocol):
    """What the order needs from an absence (database row or engine value)."""

    @property
    def kind(self) -> AbsenceKind: ...

    @property
    def status(self) -> AbsenceStatus: ...

    @property
    def submitted_at(self) -> datetime: ...


def day_rank(absence: Shown) -> tuple[int, int, datetime]:
    """Sort key: the smallest is the absence shown on a day."""
    return (
        0 if absence.status == AbsenceStatus.APPROVED else 1,
        0 if absence.kind == AbsenceKind.SICKNESS else 1,
        absence.submitted_at,
    )
