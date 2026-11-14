"""Outbound URL checks for user-supplied (BYOK) model endpoints."""
from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

Resolver = Callable[[str], list[str]]


class UnsafeURL(ValueError):
    pass


def system_resolver(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


class URLGuard:
    """HTTPS to public addresses only, unless private endpoints are allowed.

    Every resolved address must be public; a mixed DNS answer is rejected.
    """

    def __init__(self, *, allow_private: bool, resolver: Resolver = system_resolver) -> None:
        self.allow_private = allow_private
        self._resolve = resolver

    def check(self, url: str) -> str:
        parts = urlsplit(str(url or "").strip())
        if parts.scheme not in {"https", "http"} or not parts.hostname:
            raise UnsafeURL("provider URL must be an http(s) URL")
        if parts.username or parts.password:
            raise UnsafeURL("provider URL must not embed credentials")
        if self.allow_private:
            return parts.geturl()
        if parts.scheme != "https":
            raise UnsafeURL("provider URL must use https")
        try:
            addresses = self._resolve(parts.hostname)
        except OSError:
            raise UnsafeURL(f"cannot resolve {parts.hostname}") from None
        if not addresses:
            raise UnsafeURL(f"cannot resolve {parts.hostname}")
        for address in addresses:
            if not ipaddress.ip_address(address.split("%")[0]).is_global:
                raise UnsafeURL(f"{parts.hostname} resolves to a non-public address")
        return parts.geturl()
