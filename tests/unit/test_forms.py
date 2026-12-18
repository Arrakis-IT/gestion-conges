# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Parsing of typed form values."""

from datetime import date
from decimal import Decimal

import pytest

from app.services.forms import (
    NARROW_NBSP,
    FormError,
    parse_date,
    parse_decimal,
    parse_email,
    parse_int,
    parse_text,
)
from app.services.schedules import parse_week


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("7,5", Decimal("7.5")),
        ("7.25", Decimal("7.25")),
        (" 8 ", Decimal(8)),
        ("1" + NARROW_NBSP + "000", Decimal(1000)),
    ],
)
def test_decimal(raw, expected):
    assert parse_decimal(raw, field="x") == expected


@pytest.mark.parametrize("raw", ["", "abc", "1,234", "-1", "NaN", "Infinity", "1e3x"])
def test_decimal_refused(raw):
    with pytest.raises(FormError):
        parse_decimal(raw, field="x", maximum=Decimal(100))


def test_optional_values():
    assert parse_decimal("", field="x", required=False) is None
    assert parse_date("", field="x", required=False) is None
    assert parse_int("", field="x", minimum=0, maximum=3, required=False) is None


def test_dates_ints_texts_emails():
    assert parse_date("2026-02-01", field="x") == date(2026, 2, 1)
    for bad in ("01/02/2026", "1900-01-01"):
        with pytest.raises(FormError):
            parse_date(bad, field="x")
    assert parse_int("3", field="x", minimum=1, maximum=30) == 3
    with pytest.raises(FormError):
        parse_int("31", field="x", minimum=1, maximum=30)
    assert parse_text("  Cabinet   du  Parc ", field="x") == "Cabinet du Parc"
    with pytest.raises(FormError):
        parse_text("x" * 201, field="x")
    assert parse_email(" a@example.test ") == "a@example.test"
    for bad in ("a@b", "@example.test", "a b@example.test", "a@.test"):
        with pytest.raises(FormError):
            parse_email(bad)


def test_week():
    days = parse_week(
        {"hours_0": "8", "hours_1": "4", "presence_1": "afternoon", "presence_6": "morning"}
    )
    assert [d.hours for d in days] == [8, 4, 0, 0, 0, 0, 0]
    assert days[0].presence == "full" and days[1].presence == "afternoon"
    assert days[6].presence is None  # a day off has no presence
    with pytest.raises(FormError):
        parse_week({})
