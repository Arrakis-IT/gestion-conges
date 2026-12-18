#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services
#
# Translation catalogs (run inside the dev container: docker compose exec app scripts/i18n.sh …)
#
#   scripts/i18n.sh extract        refresh app/locale/messages.pot and update every catalog
#   scripts/i18n.sh init <lang>    create the catalog of a new language (e.g. de, en, lb)
#
# Then translate the empty msgstr of app/locale/<lang>/LC_MESSAGES/messages.po. Catalogs are
# loaded from the .po files: nothing to compile. tests/unit/test_i18n.py checks that every
# string is translated in every catalog.
set -euo pipefail
cd "$(dirname "$0")/.."

POT=app/locale/messages.pot
KEYWORDS=(-k _ -k gettext -k ngettext:1,2 -k pgettext:1c,2 -k lazy_gettext -k gettext_noop)

extract() {
    mkdir -p app/locale
    pybabel extract -F babel.cfg "${KEYWORDS[@]}" --no-location --sort-output \
        --project "gestion-conges" --copyright-holder "Arrakis IT Services" \
        -o "$POT" app
}

case "${1:-}" in
    extract)
        extract
        for po in app/locale/*/LC_MESSAGES/messages.po; do
            lang="$(basename "$(dirname "$(dirname "$po")")")"
            pybabel update -i "$POT" -d app/locale -l "$lang" --no-fuzzy-matching --ignore-obsolete
        done
        ;;
    init)
        [[ -n "${2:-}" ]] || { echo "usage: $0 init <lang>" >&2; exit 2; }
        extract
        pybabel init -i "$POT" -d app/locale -l "$2"
        ;;
    *)
        echo "usage: $0 extract | init <lang>" >&2
        exit 2
        ;;
esac
