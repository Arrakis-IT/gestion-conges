# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Templates respect the strict CSP: no inline script, style block, style attribute or
event handler attribute (the PDF templates, rendered server-side, are exempt)."""

import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"
SERVER_SIDE = {"pdf", "email"}
WEB_TEMPLATES = [p for p in TEMPLATES.rglob("*.html") if not SERVER_SIDE & set(p.parts)]

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
STYLE_BLOCK = re.compile(r"<style\b", re.IGNORECASE)
STYLE_ATTR = re.compile(r"\sstyle\s*=", re.IGNORECASE)
HANDLER_ATTR = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)


@pytest.mark.parametrize("path", WEB_TEMPLATES, ids=lambda p: str(p.relative_to(TEMPLATES)))
def test_no_inline_code(path: Path):
    source = path.read_text(encoding="utf-8")
    assert not INLINE_SCRIPT.search(source)
    assert not STYLE_BLOCK.search(source)
    assert not STYLE_ATTR.search(source)
    assert not HANDLER_ATTR.search(source)
