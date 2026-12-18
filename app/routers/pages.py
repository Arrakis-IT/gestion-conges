# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Home page: each role lands on its own dashboard."""

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.dependencies import ClinicAuth
from app.templating import render

router = APIRouter(tags=["pages"])


@router.get("/")
async def home(request: Request, auth: ClinicAuth) -> Response:
    """Dashboard of the clinic administrator or of the employee (filled in later phases).
    Anonymous visitors go to the login page, the superadmin to the Arrakis panel."""
    template = "dashboard/admin.html" if auth.user.is_admin else "dashboard/employee.html"
    return render(request, template)
