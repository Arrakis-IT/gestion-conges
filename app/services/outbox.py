# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Email outbox (spec 10): an email is queued in the transaction of the operation that
triggers it, so a delivery failure never undoes the operation. A worker sends the queue,
retrying with a growing delay; after `MAIL_MAX_ATTEMPTS` the email is marked failed and
shown to the clinic's administrator, who can send it again.

Logs carry the outbox id and the exception type only: never the address, the subject or
the body (spec 12).
"""

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.engine.enums import EmailStatus
from app.models import EmailOutbox, User
from app.services.mail import MailSender, OutgoingEmail
from app.templating import render_email
from app.timeutils import now_utc

logger = logging.getLogger(__name__)

# Delay before the next attempt, after the 1st, 2nd... failure (the last one repeats).
RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
)
BATCH_SIZE = 20


def queue(
    db: AsyncSession,
    user: User,
    template: str,
    context: dict[str, Any],
    *,
    event: str,
) -> EmailOutbox:
    """Render `template` (templates/email/<template>.{subject.txt,txt,html}) in the
    recipient's locale and queue it. `event` names the email for the administrator.
    Caller commits (with the operation)."""
    ctx = {"full_name": user.full_name, **context}
    row = EmailOutbox(
        clinic_id=user.clinic_id,
        user_id=user.id,
        to_address=user.email,
        template=event,
        subject=render_email(f"{template}.subject.txt", ctx, user.locale).strip(),
        body_text=render_email(f"{template}.txt", ctx, user.locale),
        body_html=render_email(f"{template}.html", ctx, user.locale),
        status=EmailStatus.PENDING,
        attempts=0,
        next_attempt_at=now_utc(),
    )
    db.add(row)
    return row


def retry_delay(attempts: int) -> timedelta:
    """Delay after the `attempts`-th failure."""
    return RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]


async def send_due(
    sessionmaker: async_sessionmaker[AsyncSession],
    mailer: MailSender,
    settings: Settings,
    now: datetime | None = None,
) -> int:
    """Send the queued emails that are due (one batch). Rows are locked (SKIP LOCKED), so
    several workers never send the same email. Returns the number of emails handled."""
    now = now or now_utc()
    async with sessionmaker() as db:
        rows = (
            await db.scalars(
                select(EmailOutbox)
                .where(
                    EmailOutbox.status == EmailStatus.PENDING,
                    EmailOutbox.next_attempt_at <= now,
                )
                .order_by(EmailOutbox.next_attempt_at)
                .limit(BATCH_SIZE)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for row in rows:
            row.attempts += 1
            try:
                await mailer.send(
                    OutgoingEmail(
                        to=row.to_address,
                        subject=row.subject,
                        text=row.body_text,
                        html=row.body_html,
                    )
                )
            except Exception as exc:
                row.last_error = type(exc).__name__
                if row.attempts >= settings.mail_max_attempts:
                    row.status = EmailStatus.FAILED
                else:
                    row.next_attempt_at = now + retry_delay(row.attempts)
                logger.warning(
                    "Queued email not sent (outbox_id=%s, attempt=%s): %s",
                    row.id,
                    row.attempts,
                    row.last_error,
                )
            else:
                row.status = EmailStatus.SENT
                row.sent_at = now
                row.last_error = None
        await db.commit()
    return len(rows)


async def run_worker(
    sessionmaker: async_sessionmaker[AsyncSession],
    mailer: MailSender,
    settings: Settings,
) -> None:
    """Send the queue forever, every `OUTBOX_INTERVAL_SECONDS` (cancelled at shutdown)."""
    while True:
        try:
            while await send_due(sessionmaker, mailer, settings) == BATCH_SIZE:
                pass  # a full batch: there may be more
        except Exception as exc:
            logger.error("Email queue pass failed: %s", type(exc).__name__)
        await asyncio.sleep(settings.outbox_interval_seconds)


async def stop_worker(task: "asyncio.Task[None]") -> None:
    """Cancel the worker task and wait for it."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def problems(db: AsyncSession) -> list[EmailOutbox]:
    """Emails of the clinic that failed or are being retried (session bound to the clinic),
    most recent first."""
    return list(
        (
            await db.scalars(
                select(EmailOutbox)
                .where(
                    or_(
                        EmailOutbox.status == EmailStatus.FAILED,
                        (EmailOutbox.status == EmailStatus.PENDING) & (EmailOutbox.attempts > 0),
                    )
                )
                .order_by(EmailOutbox.created_at.desc())
                .limit(50)
            )
        ).all()
    )


def resend(row: EmailOutbox) -> None:
    """Queue a failed email again (the administrator asked). Caller commits."""
    row.status = EmailStatus.PENDING
    row.attempts = 0
    row.last_error = None
    row.next_attempt_at = now_utc()
