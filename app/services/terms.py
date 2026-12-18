# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Terms of use (CGU) acceptance, mandatory for clinic users.

Each user stores the version accepted and when. Changing TERMS_VERSION (together with the
text in templates/legal/terms.html) asks every clinic user to accept again before using
the app. Superadmins operate the service and are not asked.
"""

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.services import audit
from app.timeutils import now_utc

# Bump when the CGU or the data protection page change in substance.
TERMS_VERSION = "2026-12-draft"


def needs_acceptance(user: User) -> bool:
    """True when the user has not accepted the current version yet."""
    return not user.is_superadmin and user.accepted_terms_version != TERMS_VERSION


def accept(db: AsyncSession, user: User, request: Request | None) -> None:
    """Record the acceptance of the current version. Caller commits."""
    user.accepted_terms_version = TERMS_VERSION
    user.accepted_terms_at = now_utc()
    audit.record(
        db,
        "terms_accepted",
        actor=user,
        target_type="user",
        target_id=user.id,
        meta={"version": TERMS_VERSION},
        request=request,
    )
