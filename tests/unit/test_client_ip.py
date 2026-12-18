# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Juan Manuel Suárez – Arrakis IT Services

"""Real client IP: X-Forwarded-For believed only from trusted proxies."""

import ipaddress

import pytest

from app.middleware.client_ip import client_ip

PROXIES = [ipaddress.ip_network("172.20.0.0/16"), ipaddress.ip_network("173.245.48.0/20")]


@pytest.mark.parametrize(
    ("peer", "header", "expected"),
    [
        # No trusted proxy in front: the TCP peer, whatever the header says.
        ("198.51.100.7", "203.0.113.9", "198.51.100.7"),
        # Reverse proxy -> client.
        ("172.20.0.2", "203.0.113.9", "203.0.113.9"),
        # Reverse proxy <- Cloudflare <- client.
        ("172.20.0.2", "203.0.113.9, 173.245.48.10", "203.0.113.9"),
        # A client forging the left of the header is ignored.
        ("172.20.0.2", "1.2.3.4, 203.0.113.9, 173.245.48.10", "203.0.113.9"),
        # Malformed header: do not guess.
        ("172.20.0.2", "203.0.113.9, garbage", "172.20.0.2"),
        # Only trusted hops: the leftmost.
        ("172.20.0.2", "173.245.48.10", "173.245.48.10"),
        ("172.20.0.2", None, "172.20.0.2"),
        ("2001:db8::1", "203.0.113.9", "2001:db8::1"),
    ],
)
def test_client_ip(peer, header, expected):
    assert client_ip(peer, header, PROXIES) == expected


def test_without_configured_proxies_the_peer_is_the_client():
    assert client_ip("172.20.0.2", "203.0.113.9", []) == "172.20.0.2"
