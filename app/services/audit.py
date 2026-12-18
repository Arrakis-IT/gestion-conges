# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""History of who did what and when (spec 7.5). Written in the caller's transaction."""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, User

USER_AGENT_MAX = 300


def record(
    db: AsyncSession,
    action: str,
    *,
    actor: User | None = None,
    clinic_id: uuid.UUID | None = None,
    employee_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: object | None = None,
    meta: dict[str, Any] | None = None,
    request: Request | None = None,
) -> AuditLog:
    """Add an audit entry. `actor` keeps the actor's name at the time (survives the
    replacement of an administrator). Never put passwords or tokens in `meta`."""
    entry = AuditLog(
        action=action,
        user_id=actor.id if actor else None,
        actor_name=actor.full_name if actor else None,
        clinic_id=clinic_id if clinic_id is not None else (actor.clinic_id if actor else None),
        employee_id=employee_id,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        meta=meta,
        ip_address=request.client.host if request and request.client else None,
        user_agent=(request.headers.get("user-agent") or "")[:USER_AGENT_MAX] or None
        if request
        else None,
    )
    db.add(entry)
    return entry
