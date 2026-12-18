# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Passwords, secrets encryption and recovery codes."""

import re

from app.services.security import (
    decrypt_secret,
    encrypt_secret,
    generate_recovery_code,
    hash_password,
    hash_recovery_code,
    validate_new_password,
    verify_password,
)

KEY = "unit-test-secret-key-0123456789abcdef"


def test_argon2id_and_no_password():
    hashed = hash_password("long enough passphrase")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "long enough passphrase")
    assert not verify_password(hashed, "wrong")
    assert not verify_password(None, "anything")  # invitation not used yet


def test_secret_encryption_round_trip_and_key_change():
    token = encrypt_secret(KEY, "JBSWY3DPEHPK3PXP")
    assert "JBSWY3DPEHPK3PXP" not in token
    assert decrypt_secret(KEY, token) == "JBSWY3DPEHPK3PXP"
    assert decrypt_secret(KEY + "x", token) is None


def test_recovery_codes():
    code = generate_recovery_code()
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}", code)
    assert hash_recovery_code(KEY, code) == hash_recovery_code(KEY, code.lower().replace("-", " "))
    assert hash_recovery_code(KEY, code) != hash_recovery_code(KEY + "x", code)


def test_password_policy():
    assert validate_new_password("a" * 12, "b" * 12, "x@example.test")
    assert validate_new_password("short", "short", "x@example.test")
    assert validate_new_password("x" * 129, "x" * 129, "x@example.test")
    assert validate_new_password(
        "Someone@Example.test", "Someone@Example.test", "someone@example.test"
    )
    assert validate_new_password("a fine passphrase", "a fine passphrase", "x@example.test") is None
