# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Domain enumerations shared by the calculation engine and the database models.

Values are stored as-is in the database: never rename a value without a migration.
"""

from enum import StrEnum


class Role(StrEnum):
    """Account role."""

    SUPERADMIN = "superadmin"
    ADMIN = "admin"
    EMPLOYEE = "employee"


class HolidayMethod(StrEnum):
    """How compensatory days are computed for part-time employees (spec 6.3)."""

    CAPPED = "capped"  # ITM method, default
    UNCAPPED = "uncapped"  # more favourable to the employee


class PeerVisibility(StrEnum):
    """What employees see of their colleagues' absences (spec 9)."""

    ANONYMOUS = "anonymous"  # "there is already an absence at your position"
    TEAM_CALENDAR = "team_calendar"  # names and dates, never the type
    NONE = "none"


class Presence(StrEnum):
    """Presence on a worked day of a schedule."""

    FULL = "full"
    MORNING = "morning"
    AFTERNOON = "afternoon"


class HalfDay(StrEnum):
    """Part of a day covered by an absence."""

    FULL = "full"
    MORNING = "morning"
    AFTERNOON = "afternoon"


class AbsenceKind(StrEnum):
    """Absence types (spec 7.1). Only VACATION consumes balance."""

    VACATION = "vacation"  # includes compensatory days
    SPECIAL_LEAVE = "special_leave"  # wedding, moving, bereavement…
    SICKNESS = "sickness"  # sickness or accident (health data)
    MATERNITY = "maternity"
    FOSTERING = "fostering"  # congé d'accueil
    PARENTAL_FULL = "parental_full"  # full-time parental leave (no accrual)


class AbsenceStatus(StrEnum):
    """Lifecycle of an absence. For sickness, PENDING means declared, APPROVED confirmed."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class BucketKind(StrEnum):
    """Manually created balance entries (the annual entitlement and compensatory days are
    computed by the engine, never stored)."""

    CARRYOVER = "carryover"  # hours carried over from a previous year
    COMPENSATORY = "compensatory"  # compensatory hours entered at onboarding
    TAKEN_BEFORE_START = "taken_before_start"  # vacation hours taken before onboarding
    ADJUSTMENT = "adjustment"  # explicit, motivated correction


class CarryoverReason(StrEnum):
    """Reason of a year-end carryover (spec 8.2)."""

    FIRST_YEAR = "first_year"
    FAMILY_LEAVE = "family_leave"  # maternity, fostering or parental leave
    SICKNESS = "sickness"
    SERVICE_NEEDS = "service_needs"  # requests refused for service needs / colleagues
    NONE = "none"


class EmailStatus(StrEnum):
    """Delivery state of a queued email."""

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"  # gave up after the maximum number of attempts


class TokenPurpose(StrEnum):
    """Purpose of a single-use emailed link."""

    INVITATION = "invitation"
    RESET = "reset"
