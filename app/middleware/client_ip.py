# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Real client IP behind Cloudflare and the reverse proxy.

`X-Forwarded-For` is only believed when the TCP peer is a trusted proxy (TRUSTED_PROXIES:
the reverse proxy's network and Cloudflare's ranges). The header is then read from the
right, skipping trusted hops: the first untrusted address is the client. Anything a client
puts at the left of the header is ignored. Without trusted proxies, the TCP peer is the
client.

The result replaces `scope["client"]`, used by rate limiting, sessions and the audit log.
"""

import ipaddress
import logging

from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import IPNetwork, Settings, get_settings

logger = logging.getLogger(__name__)


def _parse(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _trusted(address: str, networks: list[IPNetwork]) -> bool:
    parsed = _parse(address)
    return parsed is not None and any(parsed in network for network in networks)


def client_ip(peer: str | None, forwarded_for: str | None, networks: list[IPNetwork]) -> str | None:
    """Client IP from the TCP peer and the X-Forwarded-For header (see module docstring)."""
    if peer is None or not networks or not _trusted(peer, networks):
        return peer
    hops = [hop.strip() for hop in (forwarded_for or "").split(",") if hop.strip()]
    for hop in reversed(hops):
        if _parse(hop) is None:
            return peer  # malformed header: do not guess
        if not _trusted(hop, networks):
            return hop
    # Every hop is trusted (or no header): the leftmost one is the best we know.
    return hops[0] if hops else peer


class ClientIPMiddleware:
    """Pure ASGI middleware rewriting `scope["client"]` with the real client IP."""

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        self.app = app
        self._networks = (settings or get_settings()).trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._networks:
            client = scope.get("client")
            peer = client[0] if client else None
            headers = dict(scope.get("headers") or [])
            forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1") or None
            real = client_ip(peer, forwarded, self._networks)
            if real is not None and real != peer:
                scope = {**scope, "client": (real, client[1] if client else 0)}
        await self.app(scope, receive, send)
