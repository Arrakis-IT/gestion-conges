# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Translatable labels of the domain enumerations (msgids; translate with `gettext`)."""

from app.engine.enums import AbsenceKind, AbsenceStatus, CarryoverReason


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
