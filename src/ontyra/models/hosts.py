"""Which `Host` headers name this machine. Pure string logic, no I/O.

An open daemon trusts whoever can reach it, and a web page can reach it through DNS rebinding:
the browser connects to 127.0.0.1 while sending the page's own hostname. Checking the `Host`
header is what tells the two apart.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Collection
from urllib.parse import urlsplit


def host_name(header: str) -> str | None:
    """The lowercase host of a `Host` header, without port or brackets; `None` if malformed."""
    if not header or any(c in header for c in "@/\\?#"):
        return None
    try:
        parts = urlsplit("//" + header)
        _ = parts.port  # raises on a port that is not a number
    except ValueError:
        return None
    return parts.hostname


def is_loopback_host(header: str, extra: Collection[str] = ()) -> bool:
    """Is this `localhost`, a loopback address, or one of the names in `extra`?"""
    name = host_name(header)
    if name is None:
        return False
    if name == "localhost" or name in {e.lower() for e in extra}:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
