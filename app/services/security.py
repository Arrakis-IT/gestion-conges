# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Password hashing (argon2id), opaque tokens, secret encryption and password policy."""

import base64
import contextlib
import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.i18n import gettext as _

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
RECOVERY_CODE_GROUPS = 3
RECOVERY_CODE_GROUP_LENGTH = 4
# Unambiguous alphabet for codes typed by hand (no 0/O, 1/I/L).
RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

# argon2-cffi defaults follow RFC 9106 low-memory profile (argon2id).
_hasher = PasswordHasher()

# Pre-computed hash used to spend the same time when the email does not exist,
# so response timing does not reveal which accounts exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    """Hash a password with argon2id."""
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Return True if `password` matches `password_hash`. Never raises on bad input; an
    account without password (invitation not used yet) never matches, in the same time."""
    if password_hash is None:
        dummy_verify(password)
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify(password: str) -> None:
    """Burn the same CPU time as a real verification (anti user-enumeration)."""
    with contextlib.suppress(VerifyMismatchError, VerificationError, InvalidHashError):
        _hasher.verify(_DUMMY_HASH, password)


def needs_rehash(password_hash: str) -> bool:
    """True if the hash was produced with outdated parameters."""
    return _hasher.check_needs_rehash(password_hash)


def generate_token(nbytes: int = 32) -> str:
    """URL-safe random token (256 bits by default) for sessions and emailed links."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """SHA-256 hex digest of a high-entropy token (fine for random tokens, not passwords)."""
    return hashlib.sha256(token.encode()).hexdigest()


def derive_key(secret_key: str, purpose: str) -> bytes:
    """Derive an independent sub-key per purpose from APP_SECRET_KEY."""
    return hmac.new(secret_key.encode(), purpose.encode(), hashlib.sha256).digest()


def _fernet(secret_key: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive_key(secret_key, "totp-secret")))


def encrypt_secret(secret_key: str, value: str) -> str:
    """Encrypt a stored secret (TOTP) with a key derived from APP_SECRET_KEY."""
    return _fernet(secret_key).encrypt(value.encode()).decode()


def decrypt_secret(secret_key: str, value: str) -> str | None:
    """Decrypt a stored secret; None if APP_SECRET_KEY changed or the value is corrupt."""
    try:
        return _fernet(secret_key).decrypt(value.encode()).decode()
    except InvalidToken:
        return None


def generate_recovery_code() -> str:
    """One-time recovery code such as "K7QX-M2PA-9TRB" (about 64 bits)."""
    groups = [
        "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_CODE_GROUP_LENGTH))
        for _ in range(RECOVERY_CODE_GROUPS)
    ]
    return "-".join(groups)


def normalize_recovery_code(code: str) -> str:
    """Uppercase, without spaces or dashes (users type codes in any form)."""
    return "".join(ch for ch in code.upper() if ch.isalnum())


def hash_recovery_code(secret_key: str, code: str) -> str:
    """Keyed hash of a recovery code (HMAC: the codes are short, a plain hash could be
    brute-forced from a database dump)."""
    key = derive_key(secret_key, "recovery-code")
    return hmac.new(key, normalize_recovery_code(code).encode(), hashlib.sha256).hexdigest()


def validate_new_password(password: str, confirm: str, email: str) -> str | None:
    """Translated error message if the new password is not acceptable, else None."""
    if password != confirm:
        return _("The two passwords do not match.")
    if len(password) < PASSWORD_MIN_LENGTH:
        return _("The password must be at least %(min)s characters long.", min=PASSWORD_MIN_LENGTH)
    if len(password) > PASSWORD_MAX_LENGTH:
        return _("The password cannot be longer than %(max)s characters.", max=PASSWORD_MAX_LENGTH)
    if password.strip().lower() == email.strip().lower():
        return _("The password cannot be your email address.")
    return None
