# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Parsing of form values typed by users (French decimal comma accepted).

Each parser raises `FormError` with a translated message; routes show it next to the form.
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from app.i18n import gettext as _

HOURS_PLACES = Decimal("0.01")
# Thousands separator of French number formatting.
NARROW_NBSP = "\u202f"


class FormError(ValueError):
    """Invalid value; the message is translated and shown to the user."""


def parse_decimal(
    raw: str | None,
    *,
    field: str,
    minimum: Decimal = Decimal(0),
    maximum: Decimal | None = None,
    required: bool = True,
) -> Decimal | None:
    """A number with at most 2 decimals ("7,5" or "7.5"), within bounds."""
    text = (raw or "").strip().replace(" ", "").replace(NARROW_NBSP, "").replace(",", ".")
    if not text:
        if required:
            raise FormError(_("%(field)s: a value is required.", field=field))
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise FormError(_("%(field)s: enter a number.", field=field)) from None
    if not value.is_finite() or value != value.quantize(HOURS_PLACES):
        raise FormError(_("%(field)s: at most two decimals.", field=field))
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise FormError(_("%(field)s: must be at least %(min)s.", field=field, min=minimum))
        raise FormError(
            _(
                "%(field)s: must be between %(min)s and %(max)s.",
                field=field,
                min=minimum,
                max=maximum,
            )
        )
    return value


def parse_date(raw: str | None, *, field: str, required: bool = True) -> date | None:
    """An ISO date (as sent by <input type="date">)."""
    text = (raw or "").strip()
    if not text:
        if required:
            raise FormError(_("%(field)s: a date is required.", field=field))
        return None
    try:
        value = date.fromisoformat(text)
    except ValueError:
        raise FormError(_("%(field)s: invalid date.", field=field)) from None
    if not 2000 <= value.year <= 2100:
        raise FormError(_("%(field)s: invalid date.", field=field))
    return value


def parse_int(
    raw: str | None, *, field: str, minimum: int, maximum: int, required: bool = True
) -> int | None:
    """A whole number within bounds."""
    text = (raw or "").strip()
    if not text:
        if required:
            raise FormError(_("%(field)s: a value is required.", field=field))
        return None
    if not text.isdigit() or not minimum <= int(text) <= maximum:
        raise FormError(
            _(
                "%(field)s: must be between %(min)s and %(max)s.",
                field=field,
                min=minimum,
                max=maximum,
            )
        )
    return int(text)


def parse_text(raw: str | None, *, field: str, min_length: int = 1, max_length: int = 200) -> str:
    """Trimmed text within length bounds."""
    text = " ".join((raw or "").split())
    if not min_length <= len(text) <= max_length:
        raise FormError(
            _(
                "%(field)s: between %(min)s and %(max)s characters.",
                field=field,
                min=min_length,
                max=max_length,
            )
        )
    return text


def parse_email(raw: str | None) -> str:
    """A plausible email address (the invitation proves it)."""
    text = (raw or "").strip()
    local, _sep, domain = text.partition("@")
    if not local or "." not in domain or " " in text or len(text) > 254 or domain.startswith("."):
        raise FormError(_("Enter a valid email address."))
    return text


def required_decimal(raw: str | None, *, field: str, maximum: Decimal | None = None) -> Decimal:
    """`parse_decimal` for a mandatory value."""
    value = parse_decimal(raw, field=field, maximum=maximum)
    if value is None:  # pragma: no cover - parse_decimal raises first
        raise FormError(_("%(field)s: a value is required.", field=field))
    return value


def required_date(raw: str | None, *, field: str) -> date:
    """`parse_date` for a mandatory date."""
    value = parse_date(raw, field=field)
    if value is None:  # pragma: no cover - parse_date raises first
        raise FormError(_("%(field)s: a date is required.", field=field))
    return value
