# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Absences and requests (spec 7).

* Vacation and special leave: the employee requests, the administrator approves or rejects
  (with a reason the employee sees); or the administrator records them directly.
* Sickness: the employee declares it, the administrator confirms (and may correct or extend
  the dates); or the administrator records it. Confirmed sicknesses give back the vacation
  days they cover.
* Maternity, fostering and full-time parental leave: administrator only.

Pending vacations reserve hours, approved ones consume them. The employee cannot send a
request without enough balance nor overlapping another of their absences; the
administrator may accept a negative balance by confirming it expressly. Balance and
overlaps are checked again on approval, inside one transaction (the employee row is
locked, so two decisions on the same employee never interleave).

Every change is in the history (no absence type in it) and queues an email; emails never
name the type, except vacation (spec 10).
"""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.engine.consumption import (
    InvalidRequestError,
    VacationDay,
    VacationRequest,
    vacation_days,
)
from app.engine.enums import AbsenceKind, AbsenceStatus, HalfDay, PeerVisibility, Role
from app.engine.periods import Period
from app.engine.schedule import ZERO
from app.i18n import format_date, format_hours
from app.i18n import gettext as _
from app.models import Absence, Clinic, Employee, User, YearClosure
from app.services import audit, balances, outbox
from app.services.forms import FormError, parse_date, parse_text, required_date
from app.timeutils import now_utc

ACTIVE = (AbsenceStatus.PENDING, AbsenceStatus.APPROVED)
# What each side may enter.
EMPLOYEE_REQUEST_KINDS = (AbsenceKind.VACATION, AbsenceKind.SPECIAL_LEAVE)
ADMIN_KINDS = tuple(AbsenceKind)
# Kinds an employee may cancel or ask to cancel once approved.
CANCELLABLE_WHEN_APPROVED = (AbsenceKind.VACATION, AbsenceKind.SPECIAL_LEAVE)
# Longest absence entered at once (maternity and parental leaves included).
MAX_DAYS = 3 * 366
REASON_MAX_LENGTH = 500
NEW_ID = "new"


@dataclass(frozen=True)
class AbsenceInput:
    """A period entered in a form. The first day may start in the afternoon, the last day
    may end in the morning; a single day is a full day, a morning or an afternoon."""

    kind: AbsenceKind
    start: date
    end: date
    start_half: HalfDay = HalfDay.FULL
    end_half: HalfDay = HalfDay.FULL

    @property
    def period(self) -> Period:
        """Engine period."""
        return Period(self.start, self.end, self.start_half, self.end_half)

    @property
    def key(self) -> str:
        """Fingerprint of the values, carried by the confirm step ("previewed"): a request
        is only sent as it was last previewed."""
        return "|".join(
            (
                self.kind.value,
                self.start.isoformat(),
                self.start_half.value,
                self.end.isoformat(),
                self.end_half.value,
            )
        )


def parse_input(form: Any, kinds: tuple[AbsenceKind, ...]) -> AbsenceInput:
    """Absence fields of a form: kind, first and last day, half days."""
    raw_kind = form.get("kind") or ""
    kind = next((k for k in kinds if k.value == raw_kind), None)
    if kind is None:
        raise FormError(_("Choose the type of absence."))
    start = required_date(form.get("start_date"), field=_("First day"))
    end = parse_date(form.get("end_date"), field=_("Last day"), required=False) or start
    if end < start:
        raise FormError(_("The last day cannot be before the first day."))
    if (end - start).days >= MAX_DAYS:
        raise FormError(_("An absence cannot last more than three years."))
    start_half = HalfDay.AFTERNOON if form.get("start_half") == "afternoon" else HalfDay.FULL
    end_half = HalfDay.MORNING if form.get("end_half") == "morning" else HalfDay.FULL
    if start == end and start_half != HalfDay.FULL and end_half != HalfDay.FULL:
        raise FormError(_("A single day is a full day, a morning or an afternoon."))
    return AbsenceInput(kind, start, end, start_half, end_half)


def input_of(absence: Absence) -> AbsenceInput:
    """Form values of a stored absence."""
    return AbsenceInput(
        absence.kind, absence.start_date, absence.end_date, absence.start_half, absence.end_half
    )


class NegativeBalanceError(FormError):
    """The vacation is not covered by the balance: only the administrator may accept it,
    by confirming expressly."""

    def __init__(self, missing: Decimal) -> None:
        super().__init__(_("The balance is not enough for this vacation."))
        self.missing = missing


@dataclass
class Preview:
    """What a request costs, shown before sending and on the approval screen."""

    data: AbsenceInput
    days: list[VacationDay] = field(default_factory=list)
    hours: Decimal = ZERO  # hours of the working days covered
    by_bucket: list[tuple[str, Decimal]] = field(default_factory=list)  # vacation only
    missing: Decimal = ZERO  # hours no bucket covers (vacation only)
    remaining: Decimal | None = None  # balance left on the first day (vacation only)
    peer_notice: bool = False  # anonymous notice: an absence at the same position
    # Administrator's view (informative): the employee's other pending vacation requests and
    # the balance left on the first day if they were all approved too.
    others_count: int = 0
    others_hours: Decimal = ZERO
    remaining_if_all: Decimal | None = None

    @property
    def deducts(self) -> bool:
        """Only vacation is deducted from the balance."""
        return self.data.kind == AbsenceKind.VACATION


async def own_absences(db: AsyncSession, employee: Employee) -> list[Absence]:
    """Every absence of the employee, most recent first."""
    return list(
        (
            await db.scalars(
                select(Absence)
                .where(Absence.employee_id == employee.id)
                .order_by(Absence.start_date.desc(), Absence.submitted_at.desc())
            )
        ).all()
    )


def _check_overlaps(data: AbsenceInput, absences: list[Absence], exclude_id: Any) -> None:
    """The employee cannot have two absences on the same half day; a sickness may fall
    within a vacation (the vacation days are then given back)."""
    period = data.period
    for other in absences:
        if other.id == exclude_id or other.status not in ACTIVE:
            continue
        if other.end_date < data.start or other.start_date > data.end:
            continue
        if data.kind == AbsenceKind.SICKNESS and other.kind == AbsenceKind.VACATION:
            continue
        if period.overlaps(balances.period_of(other)):
            raise FormError(
                _(
                    "Another absence of this employee already covers part of these dates"
                    " (%(start)s to %(end)s).",
                    start=_format(other.start_date),
                    end=_format(other.end_date),
                )
            )


def _format(day: date) -> str:
    return format_date(day)


async def _check_dates(db: AsyncSession, employee: Employee, data: AbsenceInput) -> None:
    contract = await balances.contract_for(db, employee)
    if not (contract.in_contract(data.start) and contract.in_contract(data.end)):
        raise FormError(_("These dates are outside the employment contract."))
    if data.kind == AbsenceKind.VACATION and data.start < contract.managed_from:
        raise FormError(
            _(
                "Vacation before the start date in the application (%(date)s) is entered as"
                " a start balance.",
                date=_format(contract.managed_from),
            )
        )
    closed = await db.scalar(
        select(YearClosure.id).where(
            YearClosure.employee_id == employee.id,
            YearClosure.year >= data.start.year,
            YearClosure.year <= data.end.year,
        )
    )
    if closed is not None:
        raise FormError(_("This year is closed: the absence cannot be entered."))


async def preview(
    db: AsyncSession,
    employee: Employee,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    *,
    approved_only: bool,
    exclude_id: Any = None,
    peers: bool = False,
) -> Preview:
    """Check the dates and compute what the absence costs.

    `approved_only`: balance seen by the administrator approving or recording (pending
    requests of the employee are not counted); otherwise the employee's view, where
    pending requests already reserve hours. `exclude_id`: the absence itself, when stored.
    `peers`: compute the anonymous notice for the employee (spec 9).
    """
    if not approved_only and data.kind in EMPLOYEE_REQUEST_KINDS and data.start < today:
        raise FormError(_("A request cannot start in the past."))
    await _check_dates(db, employee, data)
    _check_overlaps(data, await own_absences(db, employee), exclude_id)
    contract = await balances.contract_for(db, employee)
    result = Preview(data)
    try:
        result.days = vacation_days(contract, data.period)
    except InvalidRequestError as exc:
        if data.kind in EMPLOYEE_REQUEST_KINDS:
            if exc.code == "half_day_on_partial_presence" and exc.day is not None:
                raise FormError(
                    _(
                        "On %(date)s the employee works only a morning or an afternoon:"
                        " only the full day can be requested.",
                        date=_format(exc.day),
                    )
                ) from None
            raise FormError(_("These dates are outside the employment contract.")) from None
        result.days = []  # informative only for the other kinds
    result.hours = sum((d.hours for d in result.days), ZERO)
    if data.kind in EMPLOYEE_REQUEST_KINDS and result.hours <= 0:
        raise FormError(_("These dates contain no working day (days off and holidays)."))
    if data.kind == AbsenceKind.VACATION:
        await _cost(db, employee, clinic, data, today, result, approved_only, exclude_id)
    if peers and clinic.peer_visibility == PeerVisibility.ANONYMOUS:
        result.peer_notice = await _absence_at_position(db, employee, data.period)
    return result


async def _cost(
    db: AsyncSession,
    employee: Employee,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    result: Preview,
    approved_only: bool,
    exclude_id: Any,
) -> None:
    stored = [
        r
        for r in await balances.stored_requests(db, employee)
        if r.id != str(exclude_id) and (not approved_only or r.status == AbsenceStatus.APPROVED)
    ]
    status = AbsenceStatus.APPROVED if approved_only else AbsenceStatus.PENDING
    new = VacationRequest(NEW_ID, data.period, status, order=len(stored))
    before = await balances.ledger(db, employee, clinic, today, stored)
    after = await balances.ledger(db, employee, clinic, today, [*stored, new])
    allocation = after.result.requests[NEW_ID]
    labels = {u.bucket.id: u.bucket.label for u in after.result.buckets}
    totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for part in allocation.allocations:
        if part.bucket_id is not None:
            totals[labels[part.bucket_id]] += part.hours
    result.by_bucket = list(totals.items())
    result.missing = max(after.deficit - before.deficit, ZERO)
    result.remaining = after.result.remaining_on(data.start) - result.missing
    if approved_only:
        await _with_other_pending(db, employee, clinic, data, today, result, before, exclude_id)


async def _with_other_pending(
    db: AsyncSession,
    employee: Employee,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    result: Preview,
    before: balances.Ledger,
    exclude_id: Any,
) -> None:
    """Informative only: the employee's other pending vacations and the balance if every
    one of them were approved with this one."""
    every = [r for r in await balances.stored_requests(db, employee) if r.id != str(exclude_id)]
    others = [r for r in every if r.status == AbsenceStatus.PENDING]
    if not others:
        return
    as_approved = [replace(r, status=AbsenceStatus.APPROVED) for r in every]
    new = VacationRequest(NEW_ID, data.period, AbsenceStatus.APPROVED, order=len(every))
    book = await balances.ledger(db, employee, clinic, today, [*as_approved, new])
    result.others_count = len(others)
    result.others_hours = sum((book.result.requests[r.id].hours for r in others), ZERO)
    missing = max(book.deficit - before.deficit, ZERO)
    result.remaining_if_all = book.result.remaining_on(data.start) - missing


async def _absence_at_position(db: AsyncSession, employee: Employee, period: Period) -> bool:
    """A colleague of the same position is absent or has a pending request (approved,
    confirmed, pending or declared) on one of the half days: the anonymous notice, without
    names or types. The team calendar, with names, shows approved absences only."""
    rows = (
        await db.scalars(
            select(Absence)
            .join(Employee, Employee.id == Absence.employee_id)
            .where(
                Employee.position_id == employee.position_id,
                Employee.id != employee.id,
                Absence.status.in_(ACTIVE),
                Absence.start_date <= period.end,
                Absence.end_date >= period.start,
            )
        )
    ).all()
    return any(period.overlaps(balances.period_of(a)) for a in rows)


async def _lock(db: AsyncSession, employee: Employee) -> None:
    """Serialise the changes of one employee's absences (balance and overlap checks)."""
    await db.execute(select(Employee.id).where(Employee.id == employee.id).with_for_update())


async def admin_of(db: AsyncSession, clinic_id: Any) -> User | None:
    """The active administrator of the clinic."""
    return await db.scalar(
        select(User).where(
            User.clinic_id == clinic_id, User.role == Role.ADMIN, User.active.is_(True)
        )
    )


def _notify(
    db: AsyncSession,
    recipient: User | None,
    event: str,
    absence: Absence,
    *,
    employee_name: str,
    link: str,
    reason: str | None = None,
) -> None:
    if recipient is None:
        return
    outbox.queue(
        db,
        recipient,
        "absence_event",
        {
            "event": event,
            "vacation": absence.kind == AbsenceKind.VACATION,
            "start": absence.start_date,
            "end": absence.end_date,
            "employee_name": employee_name,
            "reason": reason,
            "link": get_settings().app_base_url.rstrip("/") + link,
        },
        event=event,
    )


def _audit(
    db: AsyncSession, action: str, absence: Absence, actor: User, request: Request | None
) -> None:
    # No absence type in the history entry (spec 12).
    audit.record(
        db,
        action,
        actor=actor,
        employee_id=absence.employee_id,
        target_type="absence",
        target_id=absence.id,
        request=request,
    )


def _new(employee: Employee, data: AbsenceInput, status: AbsenceStatus, actor: User) -> Absence:
    return Absence(
        clinic_id=employee.clinic_id,
        employee_id=employee.id,
        kind=data.kind,
        status=status,
        start_date=data.start,
        end_date=data.end,
        start_half=data.start_half,
        end_half=data.end_half,
        submitted_at=now_utc(),
        created_by_id=actor.id,
    )


def _set_period(absence: Absence, data: AbsenceInput) -> None:
    absence.start_date, absence.end_date = data.start, data.end
    absence.start_half, absence.end_half = data.start_half, data.end_half


# --- Employee ----------------------------------------------------------------------------


async def submit(
    db: AsyncSession,
    employee: Employee,
    user: User,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    *,
    request: Request,
) -> Absence:
    """The employee requests a vacation or special leave, or declares a sickness. Caller
    commits."""
    if data.kind not in (*EMPLOYEE_REQUEST_KINDS, AbsenceKind.SICKNESS):
        raise FormError(_("Choose the type of absence."))
    await _lock(db, employee)
    cost = await preview(db, employee, clinic, data, today, approved_only=False)
    if cost.missing > 0:
        raise FormError(
            _(
                "Your balance is not enough for this request: %(hours)s missing.",
                hours=_hours(cost.missing),
            )
        )
    absence = _new(employee, data, AbsenceStatus.PENDING, user)
    db.add(absence)
    await db.flush()
    sickness = data.kind == AbsenceKind.SICKNESS
    _audit(db, "absence_declared" if sickness else "absence_requested", absence, user, request)
    _notify(
        db,
        await admin_of(db, employee.clinic_id),
        "absence_declared" if sickness else "request_submitted",
        absence,
        employee_name=user.full_name,
        link=f"/validation/{absence.id}",
    )
    return absence


def _hours(value: Decimal) -> str:
    return format_hours(value)


async def cancel_by_employee(
    db: AsyncSession, absence: Absence, user: User, today: date, *, request: Request
) -> str:
    """Cancel a pending request (or declared sickness), or ask the administrator to cancel
    an approved vacation or special leave. Returns "cancelled" or "requested". Caller
    commits."""
    admin = await admin_of(db, absence.clinic_id)
    if absence.status == AbsenceStatus.PENDING:
        absence.status = AbsenceStatus.CANCELLED
        absence.decided_at = now_utc()
        absence.decided_by_id = user.id
        _audit(db, "absence_cancelled", absence, user, request)
        _notify(
            db,
            admin,
            "cancelled_by_employee",
            absence,
            employee_name=user.full_name,
            link=f"/validation/{absence.id}",
        )
        return "cancelled"
    if not can_ask_cancellation(absence, today):
        raise FormError(_("This absence cannot be cancelled from here."))
    absence.cancellation_requested_at = now_utc()
    _audit(db, "cancellation_requested", absence, user, request)
    _notify(
        db,
        admin,
        "cancellation_requested",
        absence,
        employee_name=user.full_name,
        link=f"/validation/{absence.id}",
    )
    return "requested"


def can_cancel(absence: Absence, today: date) -> bool:
    """The employee may cancel it (pending) or ask to cancel it (approved, not over)."""
    return absence.status == AbsenceStatus.PENDING or can_ask_cancellation(absence, today)


def can_ask_cancellation(absence: Absence, today: date) -> bool:
    """An approved vacation or special leave not over yet, not already asked."""
    return (
        absence.status == AbsenceStatus.APPROVED
        and absence.kind in CANCELLABLE_WHEN_APPROVED
        and absence.cancellation_requested_at is None
        and absence.end_date >= today
    )


# --- Administrator -----------------------------------------------------------------------


def _check_negative(cost: Preview, confirm_negative: bool) -> bool:
    """True when a negative balance is accepted; raises when it is not confirmed."""
    if cost.missing <= 0:
        return False
    if not confirm_negative:
        raise NegativeBalanceError(cost.missing)
    return True


async def record(
    db: AsyncSession,
    employee: Employee,
    employee_user: User,
    admin: User,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    *,
    confirm_negative: bool,
    request: Request,
) -> Absence:
    """The administrator records an absence directly (approved, or confirmed for a
    sickness). Caller commits."""
    await _lock(db, employee)
    cost = await preview(db, employee, clinic, data, today, approved_only=True)
    negative = _check_negative(cost, confirm_negative)
    absence = _new(employee, data, AbsenceStatus.APPROVED, admin)
    absence.decided_at = absence.submitted_at
    absence.decided_by_id = admin.id
    absence.negative_balance_confirmed = negative
    db.add(absence)
    await db.flush()
    _audit(db, "absence_recorded", absence, admin, request)
    _notify(
        db,
        employee_user,
        "recorded",
        absence,
        employee_name=employee_user.full_name,
        link="/absences",
    )
    return absence


async def approve(
    db: AsyncSession,
    absence: Absence,
    employee: Employee,
    employee_user: User,
    admin: User,
    clinic: Clinic,
    today: date,
    *,
    confirm_negative: bool,
    request: Request,
) -> None:
    """Approve a pending vacation or special leave, checking balance and overlaps again.
    Caller commits."""
    if absence.status != AbsenceStatus.PENDING or absence.kind not in EMPLOYEE_REQUEST_KINDS:
        raise FormError(_("This request is no longer pending."))
    await _lock(db, employee)
    cost = await preview(
        db, employee, clinic, input_of(absence), today, approved_only=True, exclude_id=absence.id
    )
    absence.negative_balance_confirmed = _check_negative(cost, confirm_negative)
    absence.status = AbsenceStatus.APPROVED
    absence.decided_at = now_utc()
    absence.decided_by_id = admin.id
    _audit(db, "absence_approved", absence, admin, request)
    _notify(
        db,
        employee_user,
        "approved",
        absence,
        employee_name=employee_user.full_name,
        link="/absences",
    )


async def reject(
    db: AsyncSession,
    absence: Absence,
    employee_user: User,
    admin: User,
    raw_reason: str | None,
    *,
    request: Request,
) -> None:
    """Reject a pending vacation or special leave, with a reason the employee sees.
    Caller commits."""
    if absence.status != AbsenceStatus.PENDING or absence.kind not in EMPLOYEE_REQUEST_KINDS:
        raise FormError(_("This request is no longer pending."))
    reason = parse_text(raw_reason, field=_("Reason"), max_length=REASON_MAX_LENGTH)
    absence.status = AbsenceStatus.REJECTED
    absence.rejection_reason = reason
    absence.decided_at = now_utc()
    absence.decided_by_id = admin.id
    _audit(db, "absence_rejected", absence, admin, request)
    _notify(
        db,
        employee_user,
        "rejected",
        absence,
        employee_name=employee_user.full_name,
        link="/absences",
        reason=reason,
    )


async def confirm_sickness(
    db: AsyncSession,
    absence: Absence,
    employee: Employee,
    employee_user: User,
    admin: User,
    clinic: Clinic,
    data: AbsenceInput,
    today: date,
    *,
    request: Request,
) -> None:
    """Confirm a declared sickness, possibly correcting or extending its dates; or change
    the dates of a confirmed one. Vacation days it covers are given back. Caller commits."""
    if absence.kind != AbsenceKind.SICKNESS or absence.status not in ACTIVE:
        raise FormError(_("This absence cannot be confirmed."))
    data = replace(data, kind=AbsenceKind.SICKNESS)
    await _lock(db, employee)
    await preview(db, employee, clinic, data, today, approved_only=True, exclude_id=absence.id)
    changed = input_of(absence) != data
    was_pending = absence.status == AbsenceStatus.PENDING
    _set_period(absence, data)
    absence.status = AbsenceStatus.APPROVED
    absence.decided_at = now_utc()
    absence.decided_by_id = admin.id
    if was_pending:
        _audit(db, "sickness_confirmed", absence, admin, request)
    if changed:
        _audit(db, "absence_dates_changed", absence, admin, request)
    if was_pending or changed:
        _notify(
            db,
            employee_user,
            "updated" if changed else "confirmed",
            absence,
            employee_name=employee_user.full_name,
            link="/absences",
        )


async def decide_cancellation(
    db: AsyncSession,
    absence: Absence,
    employee_user: User,
    admin: User,
    *,
    accept: bool,
    request: Request,
) -> None:
    """Accept or refuse the employee's request to cancel an approved absence. Caller
    commits."""
    if absence.status != AbsenceStatus.APPROVED or absence.cancellation_requested_at is None:
        raise FormError(_("No cancellation is awaiting a decision."))
    absence.cancellation_requested_at = None
    if accept:
        absence.status = AbsenceStatus.CANCELLED
        absence.decided_at = now_utc()
        absence.decided_by_id = admin.id
    _audit(
        db,
        "cancellation_accepted" if accept else "cancellation_refused",
        absence,
        admin,
        request,
    )
    _notify(
        db,
        employee_user,
        "cancellation_accepted" if accept else "cancellation_refused",
        absence,
        employee_name=employee_user.full_name,
        link="/absences",
    )


async def cancel_by_admin(
    db: AsyncSession, absence: Absence, employee_user: User, admin: User, *, request: Request
) -> None:
    """The administrator cancels an approved (or confirmed) absence. Caller commits."""
    if absence.status != AbsenceStatus.APPROVED:
        raise FormError(_("Only an approved absence can be cancelled."))
    absence.status = AbsenceStatus.CANCELLED
    absence.cancellation_requested_at = None
    absence.decided_at = now_utc()
    absence.decided_by_id = admin.id
    _audit(db, "absence_cancelled", absence, admin, request)
    _notify(
        db,
        employee_user,
        "cancelled_by_admin",
        absence,
        employee_name=employee_user.full_name,
        link="/absences",
    )


async def pending_for_admin(db: AsyncSession) -> dict[str, list[tuple[Absence, User]]]:
    """What awaits the administrator (session bound to the clinic): requests to decide,
    sicknesses to confirm, cancellations to decide; oldest first."""
    rows = (
        await db.execute(
            select(Absence, User)
            .join(Employee, Employee.id == Absence.employee_id)
            .join(User, User.id == Employee.user_id)
            .where(
                (Absence.status == AbsenceStatus.PENDING)
                | (
                    (Absence.status == AbsenceStatus.APPROVED)
                    & Absence.cancellation_requested_at.is_not(None)
                )
            )
            .order_by(Absence.submitted_at)
        )
    ).all()
    groups: dict[str, list[tuple[Absence, User]]] = {
        "requests": [],
        "sicknesses": [],
        "cancellations": [],
    }
    for absence, user in rows:
        if absence.status == AbsenceStatus.APPROVED:
            groups["cancellations"].append((absence, user))
        elif absence.kind == AbsenceKind.SICKNESS:
            groups["sicknesses"].append((absence, user))
        else:
            groups["requests"].append((absence, user))
    return groups
