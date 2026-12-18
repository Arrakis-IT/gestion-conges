# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Translations: every string of the code and templates is translated in every catalog,
and the formatting helpers render French as specified."""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.pofile import read_po

from app import i18n

ROOT = Path(__file__).resolve().parents[2]
KEYWORDS = {
    "_": None,
    "gettext": None,
    "ngettext": (1, 2),
    "pgettext": ((1, "c"), 2),
    "lazy_gettext": None,
    "gettext_noop": None,
}
PLACEHOLDER_RE = re.compile(r"%\((\w+)\)s")


def _extracted_msgids() -> set[str]:
    method_map = [
        ("**.py", "python"),
        ("templates/**.html", "jinja2"),
        ("templates/**.txt", "jinja2"),
    ]
    found: set[str] = set()
    for _filename, _lineno, message, _comments, _context in extract_from_dir(
        str(ROOT / "app"), method_map=method_map, keywords=KEYWORDS
    ):
        found.add(message[0] if isinstance(message, tuple) else message)
    return found


def _catalog(locale: str):  # type: ignore[no-untyped-def]
    path = ROOT / "app" / "locale" / locale / "LC_MESSAGES" / "messages.po"
    with path.open("rb") as fp:
        return read_po(fp, locale=locale)


def test_french_ships():
    assert "fr" in i18n.available_locales()


@pytest.mark.parametrize("locale", i18n.available_locales())
def test_every_string_is_translated(locale: str):
    catalog = _catalog(locale)
    translated = {}
    for message in catalog:
        if not message.id:
            continue
        key = message.id[0] if isinstance(message.id, tuple) else message.id
        strings = message.string if isinstance(message.string, tuple) else (message.string,)
        if all(strings) and not message.fuzzy:
            translated[key] = message
    missing = sorted(_extracted_msgids() - translated.keys())
    assert not missing, f"untranslated in {locale} (run scripts/i18n.sh extract): {missing}"


@pytest.mark.parametrize("locale", i18n.available_locales())
def test_placeholders_match(locale: str):
    for message in _catalog(locale):
        if not message.id:
            continue
        ids = message.id if isinstance(message.id, tuple) else (message.id,)
        strings = message.string if isinstance(message.string, tuple) else (message.string,)
        expected = set(PLACEHOLDER_RE.findall(ids[-1]))
        for string in strings:
            assert set(PLACEHOLDER_RE.findall(string)) == expected, message.id


def test_gettext_uses_active_locale():
    with i18n.use_locale("fr"):
        assert i18n.gettext("Page not found.") == "Page introuvable."
    # Unknown locale: falls back to the default (French).
    with i18n.use_locale("xx"):
        assert i18n.gettext("Page not found.") == "Page introuvable."


def test_lazy_gettext_resolves_at_use():
    lazy = i18n.lazy_gettext("Access denied.")
    with i18n.use_locale("fr"):
        assert str(lazy) == "Accès refusé."


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (Decimal(104), "104 h (13 jours de 8 h)"),
        (Decimal(208), "208 h (26 jours de 8 h)"),
        (Decimal(8), "8 h (1 jour de 8 h)"),
        (Decimal(4), "4 h (0,5 jour de 8 h)"),
        (Decimal("6.4"), "6,4 h (0,8 jour de 8 h)"),
        (Decimal(208) * 10 / 12, "173,33 h (21,67 jours de 8 h)"),
        (Decimal(-12), "-12 h (-1,5 jour de 8 h)"),
    ],
)
def test_hours_with_days_in_french(hours: Decimal, expected: str):
    with i18n.use_locale("fr"):
        assert i18n.format_hours_with_days(hours) == expected


def test_rounding_only_for_display():
    value = Decimal(208) * 10 / 12  # 173.333…: kept exact by the engine
    with i18n.use_locale("fr"):
        assert i18n.format_hours(value) == "173,33 h"
        assert i18n.format_number(Decimal("0.005")) == "0,01"  # half-up
    assert value != Decimal("173.33")
