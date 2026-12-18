# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Project base: FastAPI application shell, Docker (development and production images),
  CI (lint, types, migration round-trip, tests, production image), release workflow to ghcr.io.
- Data model: clinics, positions, users, sessions, single-use links, TOTP recovery codes,
  employees, versioned weekly schedules, absences, balance buckets, compensatory extensions,
  carryover requests, year closures, audit log, e-mail outbox and daily-job markers.
- Translations: gettext catalogs loaded from `.po` files, French catalog, locale-aware hours
  formatting ("104 h (13 jours de 8 h)").
- Security baseline: strict CSP, security headers, CSRF, Sentry EU-only with personal data
  filtering.
