# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Public legal pages (linked from the footer). Texts pending to be written."""

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.services.terms import TERMS_VERSION
from app.templating import render

router = APIRouter(tags=["legal"])


@router.get("/cgu")
async def terms_of_use(request: Request) -> Response:
    """Conditions générales d'utilisation (current version)."""
    return render(request, "legal/terms.html", {"terms_version": TERMS_VERSION})


@router.get("/protection-des-donnees")
async def data_protection(request: Request) -> Response:
    """Information about the processing of personal data (GDPR)."""
    return render(request, "legal/privacy.html", {"terms_version": TERMS_VERSION})
