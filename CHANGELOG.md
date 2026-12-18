# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- sentry-sdk 3: collection configured through `data_collection` with everything off (the SDK
  collects everything by default); a failing Sentry initialisation no longer stops the app.
- fastapi 0.168, uvicorn 0.57, httpx 0.29.

### Removed

- `python-dateutil` dependency (Easter is computed by the engine).

### Added

- Project base: FastAPI application shell, Docker (development and production images),
  CI (lint, types, migration round-trip, tests, production image), release workflow to ghcr.io.
- Data model: clinics, positions, users, sessions, single-use links, TOTP recovery codes,
  employees, versioned weekly schedules, absences, balance buckets, compensatory extensions,
  carryover requests, year closures, audit log, e-mail outbox and daily-job markers.
- Translations: gettext catalogs loaded from `.po` files, French catalog, locale-aware hours
  formatting ("104 h (13 jours de 8 h)").
- Calculation engine (pure Python, exact decimals): Luxembourg holidays with years in force
  and own Easter computation, annual entitlement accrued by month, compensatory hours with the
  ITM cap and frozen allocations on schedule changes, half-day periods, consumption against
  buckets expiring first, staffing traffic light; all mandatory cases of the specification.
- Security baseline: strict CSP, security headers, CSRF, Sentry EU-only with personal data
  filtering.
