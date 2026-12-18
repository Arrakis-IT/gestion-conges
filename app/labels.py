# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Translatable labels of the domain enumerations (msgids; translate with `gettext`)."""

from app.engine.enums import (
    AbsenceKind,
    AbsenceStatus,
    BucketKind,
    CarryoverReason,
    HolidayMethod,
    PeerVisibility,
    Presence,
)


def gettext_noop(message: str) -> str:
    """Mark a string for extraction (scripts/i18n.sh) without translating it here."""
    return message


# Absence types. Only the administrator and the employee concerned ever see them; colleagues
# and emails only get "absent(e)" / "une absence" (spec 9 and 10).
ABSENCE_KIND_LABELS: dict[AbsenceKind, str] = {
    AbsenceKind.VACATION: gettext_noop("Vacation"),
    AbsenceKind.SPECIAL_LEAVE: gettext_noop("Special leave"),
    AbsenceKind.SICKNESS: gettext_noop("Sickness or accident"),
    AbsenceKind.MATERNITY: gettext_noop("Maternity leave"),
    AbsenceKind.FOSTERING: gettext_noop("Fostering leave"),
    AbsenceKind.PARENTAL_FULL: gettext_noop("Full-time parental leave"),
}

ABSENCE_STATUS_LABELS: dict[AbsenceStatus, str] = {
    AbsenceStatus.PENDING: gettext_noop("Pending"),
    AbsenceStatus.APPROVED: gettext_noop("Approved"),
    AbsenceStatus.REJECTED: gettext_noop("Rejected"),
    AbsenceStatus.CANCELLED: gettext_noop("Cancelled"),
}

CARRYOVER_REASON_LABELS: dict[CarryoverReason, str] = {
    CarryoverReason.FIRST_YEAR: gettext_noop("First year of work"),
    CarryoverReason.FAMILY_LEAVE: gettext_noop("Maternity, fostering or parental leave"),
    CarryoverReason.SICKNESS: gettext_noop("Sickness or accident"),
    CarryoverReason.SERVICE_NEEDS: gettext_noop("Service needs or other employees' wishes"),
    CarryoverReason.NONE: gettext_noop("No legal reason"),
}

PRESENCE_LABELS: dict[Presence, str] = {
    Presence.FULL: gettext_noop("Full day"),
    Presence.MORNING: gettext_noop("Morning only"),
    Presence.AFTERNOON: gettext_noop("Afternoon only"),
}

HOLIDAY_METHOD_LABELS: dict[HolidayMethod, str] = {
    HolidayMethod.CAPPED: gettext_noop("With cap (ITM method)"),
    HolidayMethod.UNCAPPED: gettext_noop("Without cap (more favourable)"),
}

PEER_VISIBILITY_LABELS: dict[PeerVisibility, str] = {
    PeerVisibility.ANONYMOUS: gettext_noop(
        "Anonymous notice: “there is already an absence at your position”"
    ),
    PeerVisibility.TEAM_CALENDAR: gettext_noop("Team calendar: names and dates, never the type"),
    PeerVisibility.NONE: gettext_noop("Nothing"),
}

BUCKET_KIND_LABELS: dict[BucketKind, str] = {
    BucketKind.CARRYOVER: gettext_noop("Carryover from the previous year"),
    BucketKind.COMPENSATORY: gettext_noop("Pending compensatory hours"),
    BucketKind.TAKEN_BEFORE_START: gettext_noop("Vacation taken before the start date"),
    BucketKind.ADJUSTMENT: gettext_noop("Adjustment"),
}

WEEKDAY_LABELS: tuple[str, ...] = (
    gettext_noop("Monday"),
    gettext_noop("Tuesday"),
    gettext_noop("Wednesday"),
    gettext_noop("Thursday"),
    gettext_noop("Friday"),
    gettext_noop("Saturday"),
    gettext_noop("Sunday"),
)
