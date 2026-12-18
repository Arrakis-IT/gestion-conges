# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Fixtures shared by the integration tests of the absences."""

from dataclasses import dataclass
from datetime import date

import pytest

from app.engine.enums import Role
from app.models import Clinic, Employee, Position, User
from tests.factories import make_clinic, make_employee, make_user


@dataclass
class Team:
    clinic: Clinic
    position: Position
    admin: User
    alice: Employee  # the requester
    alice_user: User
    bob: Employee  # colleague, same position
    bob_user: User


@pytest.fixture
async def team(db) -> Team:
    clinic = await make_clinic(db)
    admin = await make_user(db, role=Role.ADMIN, clinic=clinic, full_name="Admin Fictif")
    alice = await make_employee(db, clinic, full_name="Alice Fictive", hire_date=date(2026, 1, 1))
    bob = await make_employee(db, clinic, full_name="Bob Fictif", hire_date=date(2026, 1, 1))
    position = await db.get_one(Position, alice.position_id)
    position.min_present = 1
    bob.position_id = position.id
    await db.commit()
    return Team(
        clinic,
        position,
        admin,
        alice,
        await db.get_one(User, alice.user_id),
        bob,
        await db.get_one(User, bob.user_id),
    )
