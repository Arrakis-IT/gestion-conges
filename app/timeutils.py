# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Time zone helpers: dates are business dates in Europe/Luxembourg."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

CLINIC_TZ = ZoneInfo("Europe/Luxembourg")


def now_utc() -> datetime:
    """Current instant (aware, UTC)."""
    return datetime.now(UTC)


def today_local() -> date:
    """Today's date in Luxembourg."""
    return datetime.now(CLINIC_TZ).date()
