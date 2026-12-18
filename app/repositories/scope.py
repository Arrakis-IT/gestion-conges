# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Clinic isolation in one common layer (spec 3).

When a request acts for a clinic, its database session carries that clinic
(`bind_clinic`). Then, for every ORM statement of the session:

* reads: a criteria `clinic_id = <clinic>` is added to every `ClinicScoped` model, whatever
  the query (joins, relationships, `Session.get` included): rows of another clinic simply do
  not exist for the request, so routes answer 404;
* writes: flushing a `ClinicScoped` row of another clinic raises `CrossClinicWriteError`.

Routes still look rows up through `get_or_404`, which makes the 404 explicit; the session
filter guarantees isolation even where a query forgets it. Requests without a clinic (the
superadmin panel, authentication) are unfiltered and never read employee data.
"""

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app.models.base import ClinicScoped

CLINIC_KEY = "clinic_id"


class CrossClinicWriteError(RuntimeError):
    """Attempt to write a row of another clinic."""


def bind_clinic(session: Session, clinic_id: uuid.UUID) -> None:
    """Scope every following ORM statement of `session` to `clinic_id`."""
    current = session.info.get(CLINIC_KEY)
    if current is not None and current != clinic_id:
        raise CrossClinicWriteError("session already bound to another clinic")
    session.info[CLINIC_KEY] = clinic_id


def bound_clinic(session: Session) -> uuid.UUID | None:
    """Clinic the session is bound to, if any."""
    value = session.info.get(CLINIC_KEY)
    return value if isinstance(value, uuid.UUID) else None


@event.listens_for(Session, "do_orm_execute")
def _filter_by_clinic(state: ORMExecuteState) -> None:
    clinic_id = bound_clinic(state.session)
    if clinic_id is None or not (state.is_select or state.is_update or state.is_delete):
        return
    state.statement = state.statement.options(
        with_loader_criteria(
            ClinicScoped,
            lambda cls: cls.clinic_id == clinic_id,
            include_aliases=True,
        )
    )


@event.listens_for(Session, "before_flush")
def _refuse_cross_clinic_writes(session: Session, _context: Any, _instances: Any) -> None:
    clinic_id = bound_clinic(session)
    if clinic_id is None:
        return
    for obj in (*session.new, *session.dirty, *session.deleted):
        if isinstance(obj, ClinicScoped) and getattr(obj, "clinic_id", None) != clinic_id:
            raise CrossClinicWriteError(type(obj).__name__)


async def get_or_404[T](session: Any, model: type[T], object_id: Any) -> T:
    """The row of the request's clinic with this id, or HTTP 404 (also for malformed ids
    and rows of other clinics, indistinguishable from missing ones)."""
    if isinstance(object_id, str):
        try:
            object_id = uuid.UUID(object_id)
        except ValueError:
            raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    if issubclass(model, ClinicScoped) and bound_clinic(session.sync_session) is None:
        # A clinic-scoped row looked up outside a clinic request: programming error.
        raise CrossClinicWriteError(f"unscoped lookup of {model.__name__}")
    obj = await session.get(model, object_id)
    # `Session.get` answers from the identity map without SQL: check the clinic explicitly.
    clinic_id = bound_clinic(session.sync_session)
    if obj is None or (clinic_id is not None and getattr(obj, "clinic_id", clinic_id) != clinic_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return obj  # type: ignore[no-any-return]
