# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services
"""employee start date required

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18 18:00:00

The app never computes years it did not follow: every employee gets a start date.

* Hired on or after the day the record was created: the start date is the hire date.
* Hired before: 1 January of the current year (not before the hire date), flagged for the
  administrator to check. When start balances exist they were entered against the hire
  date: the start date stays the hire date (flagged too), so they remain consistent.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "employee",
        sa.Column("start_date_to_review", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute(
        """
        UPDATE employee AS e
        SET start_date = CASE
                WHEN EXISTS (
                    SELECT 1 FROM balance_bucket AS b
                    WHERE b.employee_id = e.id
                      AND b.kind IN ('carryover', 'compensatory', 'taken_before_start')
                ) THEN e.hire_date
                ELSE GREATEST(
                    date_trunc('year', (now() AT TIME ZONE 'Europe/Luxembourg'))::date,
                    e.hire_date
                )
            END,
            start_date_to_review = true
        WHERE e.start_date IS NULL
          AND e.hire_date < (e.created_at AT TIME ZONE 'Europe/Luxembourg')::date
        """
    )
    op.execute("UPDATE employee SET start_date = hire_date WHERE start_date IS NULL")
    op.alter_column("employee", "start_date", existing_type=sa.Date(), nullable=False)
    op.drop_constraint(op.f("ck_employee_start_after_hire"), "employee", type_="check")
    op.create_check_constraint(
        op.f("ck_employee_start_after_hire"), "employee", "start_date >= hire_date"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_employee_start_after_hire"), "employee", type_="check")
    op.create_check_constraint(
        op.f("ck_employee_start_after_hire"),
        "employee",
        "start_date IS NULL OR start_date >= hire_date",
    )
    op.alter_column("employee", "start_date", existing_type=sa.Date(), nullable=True)
    op.drop_column("employee", "start_date_to_review")
