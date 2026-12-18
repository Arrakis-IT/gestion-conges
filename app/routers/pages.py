# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Public pages."""

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.templating import render

router = APIRouter(tags=["pages"])


@router.get("/")
async def home(request: Request) -> Response:
    """Home page (replaced by the dashboards in later phases)."""
    return render(request, "home.html")
