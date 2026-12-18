# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""ORM models. Importing this package registers every table on `Base.metadata`."""

from app.models.absence import Absence
from app.models.audit_log import AuditLog
from app.models.balance import BalanceBucket, CarryoverRequest, CompensatoryExtension, YearClosure
from app.models.base import Base
from app.models.clinic import Clinic, Position
from app.models.employee import Employee, WorkSchedule, WorkScheduleDay
from app.models.outbox import EmailOutbox, JobMarker
from app.models.user import AuthToken, RecoveryCode, User, UserSession

__all__ = [
    "Absence",
    "AuditLog",
    "AuthToken",
    "BalanceBucket",
    "Base",
    "CarryoverRequest",
    "Clinic",
    "CompensatoryExtension",
    "EmailOutbox",
    "Employee",
    "JobMarker",
    "Position",
    "RecoveryCode",
    "User",
    "UserSession",
    "WorkSchedule",
    "WorkScheduleDay",
    "YearClosure",
]
