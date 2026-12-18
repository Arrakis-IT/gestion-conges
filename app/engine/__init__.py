# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Calculation engine: pure Python, no database, no web (spec 6).

All balances are hours, exact `Decimal`s, rounded only for display.

* `holidays`: Luxembourg legal holidays with their years in force.
* `schedule`: weekly schedules (versioned) and the contract.
* `entitlement`: annual entitlement, accrued by month.
* `compensatory`: compensatory hours of holidays, ITM cap, validity.
* `periods`: absence periods with half days.
* `consumption`: vacation days against balance buckets (expiring first).
* `staffing`: traffic light of the approval screen.
"""
