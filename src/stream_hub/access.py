"""Request access rules.

- Loopback clients are always allowed.
- Other clients are allowed only when LAN dashboard access is on and they
  present the LAN token (``?token=`` once, then a cookie).
- The Host header must be a loopback name, or a private IP when LAN access is
  on. This blocks DNS-rebinding attacks from web pages in your browser.
  Loopback names include any ``*.localhost`` name, like ``stream.localhost``:
  browsers always resolve those to this PC (RFC 6761), so they can't be
  pointed at an attacker's server.
"""

from __future__ import annotations

import ipaddress
import socket
from hmac import compare_digest

TOKEN_COOKIE = "hub_token"
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_private_ip(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def host_header_allowed(host_header: str | None, lan_enabled: bool) -> bool:
    if not host_header:
        return False
    host = host_header.strip()
    if host.startswith("["):  # [::1]:3000
        host = host[1 : host.find("]")] if "]" in host else host
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    host = host.lower().rstrip(".")
    if is_loopback(host) or host.endswith(".localhost"):
        return True
    return lan_enabled and _is_private_ip(host)


def origin_allowed(origin: str | None, lan_enabled: bool) -> bool:
    """Browsers send Origin on WebSocket upgrades; reject cross-site pages."""
    if origin is None:
        return True  # non-browser clients
    if "://" not in origin:
        return False
    return host_header_allowed(origin.split("://", 1)[1], lan_enabled)


def token_valid(provided: str | None, expected: str | None) -> bool:
    return bool(provided and expected and compare_digest(provided, expected))


def lan_urls(port: int) -> list[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if not ip.startswith("127.") and _is_private_ip(ip):
                ips.add(ip)
    except OSError:
        pass
    return [f"http://{ip}:{port}" for ip in sorted(ips)]
