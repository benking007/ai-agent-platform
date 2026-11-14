"""出站请求的公网目的地校验。

一个主机名的 DNS 结果必须全部是公网地址（混合答案整体拒绝），连接按校验过的
IP 建立，不做第二次解析，DNS rebinding 无法在校验与连接之间换地址。
TLS 的 SNI / 证书校验仍用原主机名。
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import socket
import ssl
import urllib.error
import urllib.request
from typing import Callable, Iterable
from urllib.parse import urlsplit

import httpx

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Blocked = Callable[[IpAddress], bool]

# 这些前缀在目的网络里会被还原成内嵌的 IPv4，公网外观不代表公网目的地。
_TRANSITION_NETS = tuple(
    ipaddress.ip_network(prefix)
    for prefix in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".test", ".invalid")


class BlockedDestination(OSError):
    """目的地不是公网地址。继承 OSError，调用方按网络错误处理即可。"""


def ip_blocked(ip: IpAddress) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return ip_blocked(mapped)
    if isinstance(ip, ipaddress.IPv6Address) and any(ip in net for net in _TRANSITION_NETS):
        return True
    return bool(
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def host_name_blocked(host: str) -> bool:
    low = (host or "").strip().strip("[]").lower().rstrip(".")
    return not low or low == "localhost" or low.endswith(_LOCAL_SUFFIXES)


def _vet(addresses: Iterable[str], blocked: Blocked) -> list[str]:
    out: list[str] = []
    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError:
            raise BlockedDestination("禁止访问内网地址") from None
        if blocked(ip):
            raise BlockedDestination("禁止访问内网地址")
        if str(ip) not in out:
            out.append(str(ip))
    if not out:
        raise BlockedDestination("无法解析主机")
    return out


def _literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return None


def resolve_public(host: str, port: int, *, blocked: Blocked | None = None) -> list[str]:
    check = blocked or ip_blocked
    name = (host or "").strip().strip("[]")
    literal = _literal(name)
    if literal is not None:
        return _vet([literal], check)
    if host_name_blocked(name):
        raise BlockedDestination("禁止访问内网地址")
    try:
        infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except OSError:
        raise BlockedDestination("无法解析主机") from None
    return _vet((info[4][0] for info in infos), check)


async def resolve_public_async(host: str, port: int, *, blocked: Blocked | None = None) -> list[str]:
    check = blocked or ip_blocked
    name = host.decode("ascii") if isinstance(host, bytes) else str(host or "")
    name = name.strip().strip("[]")
    literal = _literal(name)
    if literal is not None:
        return _vet([literal], check)
    if host_name_blocked(name):
        raise BlockedDestination("禁止访问内网地址")
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(name, port, type=socket.SOCK_STREAM),
            5,
        )
    except (OSError, asyncio.TimeoutError):
        raise BlockedDestination("无法解析主机") from None
    return _vet((info[4][0] for info in infos), check)


def public_url_error(
    url: str,
    *,
    schemes: frozenset[str] = frozenset({"https"}),
    blocked: Blocked | None = None,
) -> str | None:
    """静态校验 + 解析校验；通过返回 None。连接时仍需用 pinned 传输再校验一次。"""

    raw = (url or "").strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return "地址无效"
    if parts.scheme not in schemes or not parts.hostname or parts.username or parts.password:
        return "地址无效"
    try:
        resolve_public(parts.hostname, port or (443 if parts.scheme == "https" else 80), blocked=blocked)
    except BlockedDestination as exc:
        return str(exc)
    return None


def pinned_async_transport(*, blocked: Blocked | None = None, **kwargs) -> httpx.AsyncHTTPTransport:
    """每次建 TCP 连接都重新解析并校验，然后按 IP 连接。"""

    from httpcore._backends.auto import AutoBackend

    check = blocked

    class _PinnedBackend(AutoBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            addresses = await resolve_public_async(host, port, blocked=check)
            return await super().connect_tcp(
                addresses[0],
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        async def connect_unix_socket(self, *args, **kwargs):
            raise BlockedDestination("禁止访问本地 socket")

    kwargs.setdefault("retries", 0)
    kwargs.setdefault("trust_env", False)
    transport = httpx.AsyncHTTPTransport(**kwargs)
    # httpx 0.28 / httpcore 1.x：TCP 连接全部经过连接池的 network backend。
    transport._pool._network_backend = _PinnedBackend()
    return transport


def pinned_sync_transport(*, blocked: Blocked | None = None, **kwargs) -> httpx.HTTPTransport:
    from httpcore._backends.sync import SyncBackend

    check = blocked

    class _PinnedBackend(SyncBackend):
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            addresses = resolve_public(host, port, blocked=check)
            return super().connect_tcp(
                addresses[0],
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        def connect_unix_socket(self, *args, **kwargs):
            raise BlockedDestination("禁止访问本地 socket")

    kwargs.setdefault("retries", 0)
    kwargs.setdefault("trust_env", False)
    transport = httpx.HTTPTransport(**kwargs)
    transport._pool._network_backend = _PinnedBackend()
    return transport


def _pinned_socket(host: str, port: int, timeout, blocked: Blocked | None) -> socket.socket:
    last: OSError | None = None
    for address in resolve_public(host, port, blocked=blocked):
        try:
            return socket.create_connection((address, port), timeout)
        except OSError as exc:
            last = exc
    raise last or BlockedDestination("无法连接主机")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    blocked: Blocked | None = None

    def connect(self) -> None:
        sock = _pinned_socket(self.host, self.port, self.timeout, self.blocked)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    blocked: Blocked | None = None

    def connect(self) -> None:
        self.sock = _pinned_socket(self.host, self.port, self.timeout, self.blocked)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def pinned_opener(*, blocked: Blocked | None = None, allow_http: bool = False) -> urllib.request.OpenerDirector:
    """urllib opener：不跟随重定向、不读代理环境变量、连接按校验过的 IP 建立。"""

    https_cls = type("PinnedHTTPS", (_PinnedHTTPSConnection,), {"blocked": staticmethod(blocked) if blocked else None})
    http_cls = type("PinnedHTTP", (_PinnedHTTPConnection,), {"blocked": staticmethod(blocked) if blocked else None})
    context = ssl.create_default_context()

    class _HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):  # noqa: ANN001
            return self.do_open(https_cls, req, context=context)

    handlers: list = [urllib.request.ProxyHandler({}), _NoRedirect, _HTTPS()]
    if allow_http:
        class _HTTP(urllib.request.HTTPHandler):
            def http_open(self, req):  # noqa: ANN001
                return self.do_open(http_cls, req)

        handlers.append(_HTTP())
    else:
        class _NoHTTP(urllib.request.HTTPHandler):
            def http_open(self, req):  # noqa: ANN001
                raise urllib.error.URLError(BlockedDestination("只允许 https"))

        handlers.append(_NoHTTP())
    return urllib.request.build_opener(*handlers)
