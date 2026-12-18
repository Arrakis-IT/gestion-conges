# Arrakis IT - Gestion des congés

[![CI](https://github.com/Arrakis-IT/gestion-conges/actions/workflows/ci.yml/badge.svg)](https://github.com/Arrakis-IT/gestion-conges/actions/workflows/ci.yml)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue)](LICENSE)

Multi-clinic web application that manages the vacations and absences of the staff of medical
practices in Luxembourg: annual entitlement in hours, compensatory hours for public holidays
(ITM method for part-time staff), requests and approvals with a staffing traffic light, sickness
declarations, year-end carryover, reports and data retention.

*Application web multi-cabinets de gestion des congés et absences du personnel des cabinets
médicaux au Luxembourg.*

> **Status:** under development (phase 4 of 8: clinic and employees). The functional
> specification is in [docs/SPECIFICATION.md](docs/SPECIFICATION.md).

## Stack

- **Python 3.12**, **FastAPI 0.143** (async), **SQLAlchemy 2.1** (asyncpg), **Alembic 1.20**,
  **Pydantic 2.14**
- **PostgreSQL 16** (own container)
- Server-rendered **Jinja2** pages + **HTMX 2.0.4** (self-hosted), vanilla JavaScript, PWA
- **Babel** (translations), **WeasyPrint** (PDF), **openpyxl** (Excel), **pyotp** + **segno**
  (TOTP and its QR code), SMTP via **MailerSend** (Mailpit in development)
- **Sentry** (optional, EU region), **Cloudflare Turnstile** on login / password reset
- Tooling: Poetry 2, ruff, mypy (strict), pytest, Docker / Docker Compose

Sister application and architecture reference:
[planificateur-gardes](https://github.com/Arrakis-IT/planificateur-gardes).

## Local development

Requirements: Docker with Docker Compose.

```bash
git clone https://github.com/Arrakis-IT/gestion-conges.git
cd gestion-conges
cp .env.example .env
docker compose up --build
```

`.env.example` ships with working **development** values (secrets prefixed `dev-only-` are
refused in production). Host ports differ from planificateur-gardes so both stacks can run side
by side:

| Service | URL |
|---|---|
| Application | http://localhost:8001 (health: http://localhost:8001/healthz) |
| Mailpit (captured e-mails) | http://localhost:8026 |

The code is mounted into the container with auto-reload. Migrations run at container start
(`alembic upgrade head`).

### First superadmin

There is no open registration. The first Arrakis superadmin is created from the command line
(the password is typed twice at the prompt, never on the command line):

```bash
docker compose exec app python -m app.cli create-superadmin --email ops@example.lu --name "Ops Arrakis"
```

At the first login the superadmin must enrol an authenticator app (TOTP, mandatory) and is then
shown 10 one-time recovery codes. From the panel (`/admin`) the superadmin creates clinics and
their administrator, who receives an invitation e-mail (visible in Mailpit in development).

## Testing

```bash
docker compose exec -e TEST_DATABASE_URL=postgresql+asyncpg://gestion_conges:gestion_conges@db:5432/gestion_conges_test app pytest
docker compose exec app ruff check .
docker compose exec app ruff format --check .
docker compose exec app mypy app
docker compose exec app alembic check
# JavaScript component tests (date-range picker; no dependencies, any node ≥ 20)
docker run --rm -v "$PWD":/w:ro -w /w node:22-alpine node --test tests/js/range-picker.test.js
```

Tests use a separate database (`gestion_conges_test`, created by `docker/postgres-init`).
Coverage must stay ≥ 70 %. There is no browser (E2E) test infrastructure: the date-range
picker is tested through its pure functions with node, and its server side (data, plain
date fields kept without JavaScript, live summary fragments) with pytest.

## Translations

Every user-facing text (pages, e-mails, PDF, Excel, errors) goes through gettext
(`app/i18n.py`). Source strings are English; French is the catalog
`app/locale/fr/LC_MESSAGES/messages.po`, loaded directly from the `.po` file (nothing to
compile). Adding a language needs no code change:

```bash
docker compose exec app scripts/i18n.sh init de      # new catalog
docker compose exec app scripts/i18n.sh extract      # refresh after changing strings
```

`tests/unit/test_i18n.py` fails when a string is missing or untranslated in any catalog.
Hours are `Decimal` / `NUMERIC` everywhere and rounded to 2 decimals only for display
(`104 h (13 jours de 8 h)`).

## Default decisions

Not taken from the law nor from an explicit request; kept easy to change
(specification §17):

- Weekly hours of a month whose schedule changes: average weighted by calendar days.
- Half-day compensatory value: `average / 2` (the ITM recognises half days, the example
  consulted does not give their value in hours).
- "First year of work" carryover reason: the calendar year of hiring.
- Hours awaiting the year-end decision cannot be spent until the decision.
- Cancelling an approved vacation needs the administrator's validation.
- Link lifetimes (invitation 7 days, reset 1 hour) and superadmin session (12 hours).
- **ITM cap and a schedule change during the year:** the compensatory hours of holidays before
  the new schedule's start date are frozen; only later holidays are recalculated, with the
  remaining quota. The cap applies to holidays on days with less than 40 weekly hours.
- **Compensatory validity:** usable from the holiday until the same date three months later,
  inclusive (1 January → 1 April; clamped at month end).
- **Full-time parental leave and holidays:** holidays during the leave generate no compensatory
  hours and are left out of the ITM quota.
- **Traffic light:** RED (below the position's minimum) takes precedence over GREEN / AMBER,
  even when no colleague coincides (the requester alone may break the minimum).
- **Buckets expiring the same day:** compensatory hours are used first, then carryovers, then
  the annual entitlement.
- **Monthly average of weekly hours:** weighted over the month's active days (in contract, not
  on full-time parental leave) that have a schedule.
- **E-mails carrying a link** (invitation, password reset) are sent directly and never stored
  in the e-mail outbox, where the raw token would sit in the database. A failed invitation is
  shown to the superadmin and can be resent; a failed reset is asked again by the user.
- **CGU:** asked of clinic users (administrators and employees), not of the superadmin, who
  operates the service. The current version is `TERMS_VERSION` in `app/services/terms.py`.
- **Pages of another role** answer 404, like rows of another clinic.
- **Schedules:** the first version starts on the hire date; a contract change adds a version
  from its date. A version can be corrected or deleted only while no pending or approved
  absence falls in its period and no closed year covers it (data-entry mistakes); afterwards,
  only new versions can be added. Moving the hire date moves the first version, under the
  same condition.
- **Start date in the application:** required when the hire date is before the day the
  employee is added (proposed: 1 January of the current year, editable, never before the hire
  date). For a hire on that day or later, the start date is the hire date and is not asked.
  The app never computes years it did not follow. Employees created earlier without one got
  1 January of the current year (or the hire date when later, or when start balances were
  already entered against it) through a data migration; their record shows a warning until
  the administrator saves it.
- **Start balances** (onboarding, §8.1) are usable from the start date: a
  carryover belongs to the year before the start, pending compensatory hours to the start
  year, and vacation taken before the start is deducted from the start year's entitlement
  (only with a start date after 1 January and after the hire date). The start date cannot change while start
  balances exist.
- **Before the start year** no annual entitlement or compensatory hours are computed: only the
  start balances count. With a future start date the balance available today is 0 and the
  record says from when the employee is followed. In the start year the entitlement is the
  full year's (minus the vacation already taken) and compensatory hours count from the start
  date, with the ITM cap computed on the whole year.
- **Year selector** (record and home page): from the start year to the year
  after the current one, with no lower limit (data retention bounds it). Past years are view
  only, with the balance on 31 December. No selector for a single year, buttons up to 4 years,
  a drop-down list beyond. A year outside the range shows the current year, or the start year
  when the employee is only followed from a later year (available today: 0).
- **Deleting an employee** is possible only for a record created by mistake: the account was
  never activated and there is no request or absence of any status. The deletion stays in the
  history without personal data, invalidates the invitation and removes schedules and start
  balances. Otherwise, use the end of contract.
- **Clinic settings** (default vacation days, holiday method) apply to every year not closed
  yet: derived figures are recomputed, closed years keep their snapshot. Changing them asks
  for a confirmation warning about the recalculation and possible negative balances.
- **Arrakis panel:** shows each clinic's administrator (name, e-mail, invitation pending), the
  number of non-archived employees and the last activity (latest page view of any account of
  the clinic). Nothing else about employees.
- **Requests:** the employee requests vacation or special leave from today on (the cost and
  the balance left on the first day are shown before sending) and declares a sickness for any
  day of the contract. Half days (first day from the afternoon, last day until the morning)
  for every type. An absence lasts three years at most. Vacation before the start date is a
  start balance, not an absence; closed years refuse new absences.
- **Overlaps:** an employee never has two absences on the same half day, except a sickness
  within a vacation (pending or approved): once the sickness is confirmed, those vacation days
  are given back.
- **Cancellations:** the employee cancels a pending request or declared sickness, and asks
  the administrator to cancel an approved vacation or special leave not over yet; a confirmed
  sickness or a family leave is cancelled by the administrator only. The administrator can
  cancel any approved absence.
- **Administrator entries** (any type, past dates included) are approved directly (a sickness
  is confirmed) and the employee gets an e-mail. Approving or recording beyond the balance
  needs an express checkbox; the balance left the administrator sees ignores the employee's
  other pending requests, which the approval screen lists next to it (count, hours and the
  balance if they were all approved, for information only).
- **What colleagues see:** in "anonymous notice" mode, the notice ("Il y a déjà une absence
  ou une demande à votre poste ces jours-là") counts approved and confirmed absences and the
  pending requests or declared sicknesses of colleagues of the same position; in "team
  calendar" mode, the calendar (whole team, names, "absent(e)" only) shows approved or
  confirmed absences only.
- **E-mail queue:** absence e-mails are queued in the transaction of the operation and sent
  by a worker in the app process every `OUTBOX_INTERVAL_SECONDS` (30 s; `python -m app.cli
  send-emails` does one pass). A failure is retried after 1 min, 5 min, 15 min, 1 h, 3 h,
  6 h, then every 12 h, up to `MAIL_MAX_ATTEMPTS` (8); the e-mail is then shown as failed on
  the administrator's home page, with "Renvoyer".

## Calculation engine

`app/engine/` is pure Python (no database, no web), exact `Decimal` arithmetic:
holidays with their years in force (`holidays.py`), versioned schedules and the contract
(`schedule.py`), annual entitlement by month (`entitlement.py`), compensatory hours with the
ITM cap (`compensatory.py`), half-day periods (`periods.py`), consumption against buckets,
expiring first (`consumption.py`) and the approval traffic light (`staffing.py`). Every
mandatory case of the specification (§6.5) is a test in `tests/unit/engine/`.

## Security and privacy (summary)

- Argon2id passwords, server-side revocable sessions (hash of the token only), signed
  double-submit CSRF, strict CSP without `unsafe-inline`, security headers, `no-store` on every
  page and download.
- Every clinic-scoped query is filtered by clinic in a common layer
  (`app/repositories/scope.py`): the request's database session is bound to the user's clinic
  and SQLAlchemy adds the clinic criteria to every ORM read, update and delete; flushing a row
  of another clinic raises. `tests/integration/test_isolation.py` calls every route with an
  identifier in its path with identifiers of another clinic and expects 404; a route without
  such a case fails the test suite.
- One email = one account platform-wide: the check before creating an account reads the
  `user` table at Core level (`staff.email_in_use`), the only deliberate read outside the
  clinic filter, and it returns a yes/no answer only.
- Single-use links: only the SHA-256 hash is stored; opening the link shows a form, the token
  is consumed by its POST; invitation 7 days, reset 1 hour; issuing a link invalidates the
  previous one. Password recovery answers the same whether the account exists or not.
- Sessions: 90 days (employees), 30 days (administrators), 12 hours (superadmin); "close all
  sessions"; a password change closes the other sessions. Superadmin: mandatory TOTP (secret
  encrypted, replay refused) and HMAC-hashed recovery codes.
- Limits: account lock after 10 failures in 15 minutes (password or TOTP), per-IP limits on
  login and reset (slowapi), Turnstile. The client IP is read from `X-Forwarded-For` only
  behind `TRUSTED_PROXIES` (`app/middleware/client_ip.py`).
- Health data: the absence type is only visible to the clinic administrator and the employee
  concerned; colleagues and e-mails only see "absent(e)" / "une absence".
- Technical logs contain no names, e-mails, absence types or tokens.
- Third parties: Cloudflare Turnstile (login and password reset only) and optional server-side
  Sentry in the EU region: sentry-sdk 3 `data_collection` entirely off, plus a `before_send`
  filter (`app/observability.py`); a test checks the effective client configuration and that a
  real error carrying personal data sends none of it. No analytics, no external fonts or
  scripts.

## License

[GNU Affero General Public License v3.0 or later](LICENSE) (AGPL-3.0-or-later)
© 2026 Juan Manuel Suárez – Arrakis IT Services.

## Credits

- Fonts: [Inter](https://rsms.me/inter/), [Fraunces](https://github.com/undercasetype/Fraunces)
  and [JetBrains Mono](https://www.jetbrains.com/lp/mono/) — SIL Open Font License 1.1
  (`app/static/fonts/README.md`).
- [HTMX](https://htmx.org) 2.0.4 — Zero-Clause BSD (0BSD), self-hosted in `app/static/js/`.
- [FastAPI](https://fastapi.tiangolo.com) (MIT), [SQLAlchemy](https://www.sqlalchemy.org) (MIT),
  [Pydantic](https://docs.pydantic.dev) (MIT), [Alembic](https://alembic.sqlalchemy.org) (MIT),
  [Babel](https://babel.pocoo.org) (BSD), [WeasyPrint](https://weasyprint.org) (BSD).
