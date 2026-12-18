# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Command line tasks, run inside the app container.

    python -m app.cli create-superadmin --email ops@example.lu --name "Ops Arrakis"

The password is typed twice at the prompt (never on the command line, where it would land
in the shell history and the process list), or read from stdin with --password-stdin. The
TOTP second factor is enrolled at the first login: the superadmin cannot skip it.
"""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Coroutine, Sequence
from typing import Any

from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker
from app.engine.enums import Role
from app.models import User
from app.services import audit, outbox
from app.services.clinics import email_taken
from app.services.mail import get_mail_sender
from app.services.security import hash_password, validate_new_password


def _read_password(from_stdin: bool, email: str) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
        confirm = password
    else:
        password = getpass.getpass("Password: ")
        confirm = getpass.getpass("Password (again): ")
    error = validate_new_password(password, confirm, email)
    if error:
        raise SystemExit(f"error: {error}")
    return password


async def create_superadmin(email: str, full_name: str, password: str) -> int:
    """Create a superadmin account. Returns a process exit code."""
    async with get_sessionmaker()() as db:
        if await email_taken(db, email):
            print("error: this email already belongs to an account", file=sys.stderr)
            return 1
        user = User(
            email=email.strip(),
            full_name=full_name.strip(),
            role=Role.SUPERADMIN,
            clinic_id=None,
            password_hash=hash_password(password),
        )
        db.add(user)
        await db.flush()
        audit.record(
            db, "superadmin_created", target_type="user", target_id=user.id, meta={"via": "cli"}
        )
        await db.commit()
    print("Superadmin created. Log in to enrol the authenticator app (TOTP).")
    return 0


async def send_emails() -> int:
    """Send every queued email that is due (for a process without the worker)."""
    settings = get_settings()
    sent = 0
    while handled := await outbox.send_due(get_sessionmaker(), get_mail_sender(), settings):
        sent += handled
        if handled < outbox.BATCH_SIZE:
            break
    print(f"{sent} queued email(s) handled.")
    return 0


async def _run(task: Coroutine[Any, Any, int]) -> int:
    try:
        return await task
    finally:
        await dispose_engine()


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of `python -m app.cli`."""
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-superadmin", help="create an Arrakis superadmin")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True, help="full name")
    create.add_argument(
        "--password-stdin", action="store_true", help="read the password from stdin"
    )
    commands.add_parser("send-emails", help="send the queued emails that are due")
    args = parser.parse_args(argv)
    if args.command == "send-emails":
        return asyncio.run(_run(send_emails()))
    if args.command == "create-superadmin":
        if "@" not in args.email or len(args.name.strip()) < 2:
            parser.error("a valid --email and --name are required")
        password = _read_password(args.password_stdin, args.email)
        return asyncio.run(_run(create_superadmin(args.email, args.name, password)))
    return 2  # pragma: no cover - argparse refuses unknown commands


if __name__ == "__main__":
    raise SystemExit(main())
