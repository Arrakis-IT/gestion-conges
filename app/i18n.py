# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Translations and locale-aware formatting.

Every user-facing text (pages, emails, PDF, Excel, errors) goes through `gettext`. Source
strings (msgids) are English; each language is a catalog `app/locale/<lang>/LC_MESSAGES/
messages.po`. Only French ships: adding a language means adding a catalog, no code change.

Catalogs are read from the `.po` files at first use (no compiled `.mo` to keep in sync).
The active locale lives in a context variable: set per request from the user's preference
(`set_locale`), or around the rendering of an email with `use_locale`.

Workflow (see CONTRIBUTING.md): `scripts/i18n.sh extract` refreshes `messages.pot` and the
catalogs; `tests/unit/test_i18n.py` fails if a string is missing or untranslated.
"""

import io
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from babel import Locale
from babel.dates import format_date as babel_format_date
from babel.dates import format_datetime as babel_format_datetime
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.numbers import format_decimal as babel_format_decimal
from babel.support import LazyProxy, NullTranslations, Translations

from app.config import get_settings

LOCALE_DIR = Path(__file__).resolve().parent / "locale"
DOMAIN = "messages"
# Hours of a reference working day: balances are also shown in days of 8 h.
HOURS_PER_DAY = Decimal(8)
TWO_PLACES = Decimal("0.01")

_current_locale: ContextVar[str | None] = ContextVar("current_locale", default=None)


def available_locales() -> list[str]:
    """Locales that have a catalog."""
    return sorted(p.parent.parent.name for p in LOCALE_DIR.glob(f"*/LC_MESSAGES/{DOMAIN}.po"))


@lru_cache
def get_translations(locale: str) -> NullTranslations:
    """Translations of `locale` (falls back to the msgids when there is no catalog)."""
    po_file = LOCALE_DIR / locale / "LC_MESSAGES" / f"{DOMAIN}.po"
    if not po_file.is_file():
        return NullTranslations()
    with po_file.open("rb") as fp:
        catalog = read_po(fp, locale=locale)
    buffer = io.BytesIO()
    write_mo(buffer, catalog, use_fuzzy=False)
    buffer.seek(0)
    return Translations(buffer, domain=DOMAIN)


def default_locale() -> str:
    """The platform's default locale (DEFAULT_LOCALE)."""
    return get_settings().default_locale


def resolve_locale(preferred: str | None) -> str:
    """`preferred` if it has a catalog, else the default locale."""
    if preferred and preferred in available_locales():
        return preferred
    return default_locale()


def get_locale() -> str:
    """The active locale."""
    return _current_locale.get() or default_locale()


def set_locale(locale: str | None) -> None:
    """Set the active locale of the current context (request)."""
    _current_locale.set(resolve_locale(locale))


@contextmanager
def use_locale(locale: str | None) -> Iterator[str]:
    """Temporarily switch locale (e.g. to render an email in the recipient's language)."""
    token = _current_locale.set(resolve_locale(locale))
    try:
        yield get_locale()
    finally:
        _current_locale.reset(token)


def gettext(message: str, **variables: Any) -> str:
    """Translate `message` in the active locale, then substitute `%(name)s` variables."""
    text = get_translations(get_locale()).gettext(message)
    return text % variables if variables else text


def ngettext(singular: str, plural: str, num: int, **variables: Any) -> str:
    """Plural-aware translation; `num` is also available as `%(num)s`."""
    text = get_translations(get_locale()).ngettext(singular, plural, num)
    return text % {"num": num, **variables}


def pgettext(context: str, message: str, **variables: Any) -> str:
    """Translation with a disambiguating context."""
    text = str(get_translations(get_locale()).pgettext(context, message))
    return text % variables if variables else text


def lazy_gettext(message: str) -> LazyProxy:
    """Translation evaluated when the string is used (module-level constants)."""
    return LazyProxy(gettext, message, enable_cache=False)


_ = gettext


# --- Formatting --------------------------------------------------------------------------


def _babel_locale() -> Locale:
    return Locale.parse(get_locale())


def format_number(value: Decimal | int, places: int = 2) -> str:
    """Decimal rounded half-up to `places` for display only ("173,33" in French); trailing
    zeros dropped ("104", "6,4")."""
    quantum = Decimal(1).scaleb(-places)
    rounded = Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)
    return babel_format_decimal(rounded, format=f"#,##0.{'#' * places}", locale=_babel_locale())


def format_hours(value: Decimal | int) -> str:
    """Hours for display: "104 h", "173,33 h"."""
    return gettext("%(hours)s h", hours=format_number(value))


def format_hours_with_days(value: Decimal | int) -> str:
    """Hours with their equivalent in days of 8 h: "104 h (13 jours de 8 h)"."""
    days = Decimal(value) / HOURS_PER_DAY
    rounded_days = days.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    # Plural form from the integer part: the catalog's plural rule decides (in French,
    # "1,5 jour" but "2 jours").
    count = int(abs(rounded_days))
    days_text = ngettext(
        "%(days)s day of 8 h", "%(days)s days of 8 h", count, days=format_number(days)
    )
    return gettext("%(hours)s (%(days)s)", hours=format_hours(value), days=days_text)


def format_date(value: date, fmt: str = "medium") -> str:
    """Localised date ("18 déc. 2026"; fmt: short, medium, long, full or a pattern)."""
    return babel_format_date(value, format=fmt, locale=_babel_locale())


def format_datetime(value: datetime, fmt: str = "medium") -> str:
    """Localised date and time in the clinics' time zone."""
    from app.timeutils import CLINIC_TZ

    return babel_format_datetime(
        value.astimezone(CLINIC_TZ), format=fmt, tzinfo=CLINIC_TZ, locale=_babel_locale()
    )
