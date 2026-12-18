# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- Recording an absence over the balance: ticking the negative balance box no longer triggers the live
  summary refresh, which redrew it and unticked the box (the refresh only listens to the
  period fields now).
- A confirmed sickness inside a vacation shows as sickness ("Mal") in the administrator's
  calendar; the same order (approved first, then sickness, then the earliest submitted;
  `app/engine/display.py`) applies to every per-day view, and a colleague counts once per
  half day on the approval screen.
- Balance: no annual entitlement before the start year (a future start date showed the
  current year's entitlement); only the start balances count until the start date.
- TOTP enrolment QR code not displayed: it is now a standalone SVG (with the SVG namespace)
  served from `/login/totp/configuration/qr.svg` with `no-store`; `data:` removed from the
  CSP `img-src`.

### Changed

- Menu and approval list: "À valider".
- Approval screen, "Même poste, jour par jour": one "Journée" line when the morning and the
  afternoon give the same result with the same colleagues.
- Cancellation request: only "Accepter l'annulation" / "Refuser l'annulation" (the leave is
  kept if refused); the administrator's direct cancellation is on the employee's record,
  behind a confirmation.
- "Mes absences": the most recently submitted request first.
- Wide layout on desktop for Postes, Cabinet, Mon compte and the employee's record (two
  columns from 1024 px); date-range picker on mobile: prompt and legend inside the
  full-screen calendar.
- Wider employee pages on desktop: balance and summary beside the calendar from 1024 px on
  the absence forms, two columns on the employee home page; mobile layout unchanged.
- Approval list and administrator home: "Demandes à valider", "Maladies à confirmer",
  "Annulations à valider".
- sentry-sdk 3: collection configured through `data_collection` with everything off (the SDK
  collects everything by default); a failing Sentry initialisation no longer stops the app.
- fastapi 0.168, uvicorn 0.57, httpx 0.29.
- uvicorn runs with `--no-proxy-headers`: the client IP comes from `TRUSTED_PROXIES` only.

### Removed

- `python-dateutil` dependency (Easter is computed by the engine).

### Added

- Date-range picker on every absence form (employee request and sickness, administrator
  entry, sickness confirmation): tap the first then the last day (the same day twice for a
  single day, a third tap starts again); public holidays, days off (grey, not selectable as
  first or last day), half-worked days and the employee's own pending / approved absences
  are marked (never the type). Two months side by side on desktop, a full-screen sheet with
  the months scrolled vertically on mobile (44 px cells). ARIA grid, keyboard navigation.
  Own JavaScript served from 'self', no library, CSP unchanged; without JavaScript the plain
  date fields are used.
- Live summary (HTMX) beside the calendar: it is refreshed when the dates, the half days or
  the type change and carries the confirm button; the confirm only sends the values last
  previewed (otherwise the new summary is shown).
- Requests and absences (phase 5): vacation and special leave requests with the cost and
  the balance left shown before sending; sickness declaration with the reminder that it does
  not replace the employer notice nor the medical certificate; pending requests reserve
  hours, approved ones consume them, confirmed sicknesses give vacation days back.
- Approval screen: days, hours, balance left, submission date, colleagues of the same position
  day by day ("validée" / "en attente", with their submission date) and the traffic light per
  half day and overall (colour, icon and text); approval re-checks balance and overlaps in one
  transaction; a negative balance needs an express confirmation; rejection with a proposed,
  editable reason that names neither the colleague nor the type.
- Sickness confirmation with date correction or extension; cancellations (employee, request
  to cancel an approved absence, administrator); administrator entries of every type.
- E-mail queue with retries and failures shown to the administrator (resend); e-mails never
  name the absence type except vacation.
- Monthly calendar for the administrator (filter by position, holidays) and team calendar for
  employees ("absent(e)" only, approved absences), or the anonymous notice (absences and
  pending requests at the same position), as configured.
- Approval screen: the employee's other pending requests and the balance if all were
  approved, for information.
- Holiday method explained under "En savoir plus" in the clinic settings.
- Start date in the application required for an employee hired before being added (proposed
  1 January of the current year), the hire date otherwise. Migration `0003` sets it for the
  existing employees and flags the defaulted ones for review on their record.
- Year selector on the employee record and the employee home page, from the start (or hire)
  year to next year; past years view only; drop-down list beyond 4 years.
- Deletion of an employee created by mistake (never activated, no request or absence).
- Confirmation before changing the default vacation days or the holiday method.
- Clinic administration: settings (name, default vacation days, holiday method for part-time
  staff, what colleagues see, retention period), positions with an optional minimum present.
- Employees: creation with invitation, record edition, versioned weekly schedules (hours and
  presence per day, informative work ratio), corrections allowed only while nothing depends
  on a version.
- Start balances (carryover, pending compensatory hours, vacation taken before the start)
  and the balance by bucket, computed by the engine, for the administrator and the employee.
- Access: login with account lock and per-IP limits, Turnstile, server-side sessions with a
  lifetime per role, "close all sessions", password change closing the other sessions,
  invitation and password reset links (hash only, single use, consumed by the form's POST).
- Superadmin: creation from the command line (`python -m app.cli create-superadmin`),
  mandatory TOTP with one-time recovery codes, 12-hour session.
- Arrakis panel: create, suspend and reactivate clinics, create or replace their
  administrator, resend the invitation; number of employees and last activity only.
- Clinic isolation layer: database sessions bound to the clinic of the request, criteria on
  every ORM statement, cross-clinic writes refused; isolation test over every route.
- CGU acceptance (version and date per user, asked again when the version changes); legal
  pages with texts pending to be written.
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
