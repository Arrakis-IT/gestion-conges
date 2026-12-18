# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""TOTP second factor (mandatory for superadmins) and one-time recovery codes.

* The TOTP secret is stored encrypted (Fernet, key derived from APP_SECRET_KEY). It is
  written when enrolment starts and only enabled (`totp_enabled_at`) once a first code from
  the authenticator app is verified.
* A code is accepted in the current 30-second step or the adjacent ones (clock drift), and
  only if its step is later than the last accepted one: a code cannot be replayed.
* Recovery codes (RECOVERY_CODE_COUNT) are shown once and stored as keyed hashes (HMAC).
  Each works once; generating new codes replaces all the previous ones.
"""

import hmac
import io
import uuid

import pyotp
import segno
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import RecoveryCode, User
from app.services.security import (
    decrypt_secret,
    encrypt_secret,
    generate_recovery_code,
    hash_recovery_code,
)
from app.templating import APP_NAME
from app.timeutils import now_utc

RECOVERY_CODE_COUNT = 10
VALID_WINDOW = 1  # steps accepted before / after the current one
TOTP_DIGITS = 6


def _secret_key(settings: Settings) -> str:
    return settings.app_secret_key.get_secret_value()


def start_enrolment(user: User, settings: Settings) -> str:
    """Generate and store (encrypted, not yet enabled) a new secret; return it."""
    secret = pyotp.random_base32()
    user.totp_secret_encrypted = encrypt_secret(_secret_key(settings), secret)
    user.totp_enabled_at = None
    user.totp_last_step = None
    return secret


def pending_secret(user: User, settings: Settings) -> str | None:
    """Decrypted secret of the user (enrolled or being enrolled)."""
    if not user.totp_secret_encrypted:
        return None
    return decrypt_secret(_secret_key(settings), user.totp_secret_encrypted)


def provisioning_uri(user: User, secret: str) -> str:
    """otpauth:// URI for authenticator apps."""
    return pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=APP_NAME)


def qr_svg(uri: str) -> bytes:
    """QR code of the URI as a standalone SVG document, served from our own origin (no
    external service, no `data:` source in the CSP). Standalone means with the SVG
    namespace: `svg_inline()` omits it, and browsers then refuse to render the file as an
    image."""
    buffer = io.BytesIO()
    segno.make(uri, error="m").save(buffer, kind="svg", scale=5, border=2, xmldecl=False)
    return buffer.getvalue()


def _normalize_code(code: str) -> str:
    return "".join(ch for ch in code if ch.isdigit())


def verify_code(user: User, code: str, settings: Settings) -> bool:
    """Check a TOTP code (current step ± VALID_WINDOW, never a step already used) and
    remember its step. Caller commits."""
    digits = _normalize_code(code)
    secret = pending_secret(user, settings)
    if secret is None or len(digits) != TOTP_DIGITS:
        return False
    totp = pyotp.TOTP(secret)
    current = totp.timecode(now_utc())
    for step in range(current - VALID_WINDOW, current + VALID_WINDOW + 1):
        if user.totp_last_step is not None and step <= user.totp_last_step:
            continue
        if hmac.compare_digest(totp.generate_otp(step), digits):
            user.totp_last_step = step
            return True
    return False


def looks_like_recovery_code(code: str) -> bool:
    """Recovery codes contain letters; TOTP codes are digits only."""
    return any(ch.isalpha() for ch in code)


async def regenerate_recovery_codes(db: AsyncSession, user: User, settings: Settings) -> list[str]:
    """Replace every recovery code of the user; return the new ones (shown once)."""
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes = [generate_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    db.add_all(
        RecoveryCode(user_id=user.id, code_hash=hash_recovery_code(_secret_key(settings), code))
        for code in codes
    )
    await db.flush()
    return codes


async def use_recovery_code(db: AsyncSession, user: User, code: str, settings: Settings) -> bool:
    """Consume a recovery code (atomically). Caller commits."""
    code_hash = hash_recovery_code(_secret_key(settings), code)
    result = await db.execute(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user.id,
            RecoveryCode.code_hash == code_hash,
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=now_utc())
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


async def remaining_recovery_codes(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Number of unused recovery codes."""
    count = await db.scalar(
        select(func.count(RecoveryCode.id)).where(
            RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None)
        )
    )
    return int(count or 0)
