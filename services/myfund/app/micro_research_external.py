"""Public web and explicitly approved read-only MCP access for micro apps.

No URL is fetched by the iframe. DNS is checked at socket creation and pinned
to the checked address, including redirects and page subresources. Browser
requests are fulfilled by that broker; its own context remains offline.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import tempfile
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException

from .micro_research_browser_pool import POOL as BROWSER_POOL, BrowserPoolError
from .micro_research_validation import browser_preflight, launch_micro_browser, playwright_browsers_dir

MAX_BODY = 2 * 1024 * 1024
MAX_TEXT = 20_000
_MAX_MCP_DISCOVERY_BYTES = 250_000
_SLOTS = asyncio.Semaphore(3)
_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


class ExternalPolicyError(ValueError):
    pass


def validate_public_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url):
        raise ExternalPolicyError("invalid_public_url")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ExternalPolicyError("invalid_public_url") from None
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or port not in {None, 80, 443} or parsed.fragment or "\\" in url):
        raise ExternalPolicyError("invalid_public_url")
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid")):
        raise ExternalPolicyError("private_destination_forbidden")
    try:
        _assert_public_ip(host)
    except ValueError as exc:
        if isinstance(exc, ExternalPolicyError):
            raise
        # A DNS name is checked by the pinned backend at connection time.
    return url


def _assert_public_ip(value: str) -> str:
    address = ipaddress.ip_address(value)
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    # Public-looking translation addresses can still route to embedded private
    # IPv4 peers at the destination network. Do not admit transitional tunnels.
    if address.version == 6 and any(address in ipaddress.ip_network(prefix) for prefix in
            ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")):
        raise ExternalPolicyError("private_destination_forbidden")
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ExternalPolicyError("private_destination_forbidden")
    return str(address)


async def public_addresses(host: str, port: int) -> list[str]:
    # Reject mixed public/private DNS answers rather than selecting the public
    # entry. The socket is then opened by IP: no second DNS lookup/rebinding.
    host = host.decode("ascii") if isinstance(host, bytes) else host
    try:
        return [_assert_public_ip(host)]
    except ValueError as exc:
        if isinstance(exc, ExternalPolicyError):
            raise
    records = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM), 5)
    addresses = list(dict.fromkeys(_assert_public_ip(row[4][0]) for row in records))
    if not addresses:
        raise ExternalPolicyError("public_dns_unavailable")
    return addresses


def public_client() -> httpx.AsyncClient:
    from httpcore._backends.auto import AutoBackend

    class PublicBackend(AutoBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            if port not in {80, 443}:
                raise ExternalPolicyError("destination_port_forbidden")
            addresses = await public_addresses(host, port)
            # Keep the URL/TLS server name untouched; pin only the TCP peer.
            return await super().connect_tcp(addresses[0], port, timeout=timeout,
                local_address=local_address, socket_options=socket_options)

        async def connect_unix_socket(self, *args, **kwargs):
            raise ExternalPolicyError("unix_socket_forbidden")

    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4))
    # httpx is pinned to 0.28.1. Its HTTP transport delegates TCP to httpcore;
    # this is the single network boundary, tested against DNS rebinding.
    transport._pool._network_backend = PublicBackend()
    return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                             timeout=httpx.Timeout(12, connect=6))


async def bounded_request(client, method, url, *, headers=None, body=None, redirects=3, rpc_id=None):
    url = validate_public_url(url)
    # Avoid unbounded decompression inside httpx before our size-limited iterator
    # sees a chunk. Identity is supported by ordinary HTML and MCP endpoints.
    headers = {**(headers or {}), "Accept-Encoding": "identity"}
    for hop in range(redirects + 1):
        async with client.stream(method, url, headers=headers, content=body) as response:
            if response.is_redirect:
                if method != "GET" or hop == redirects:
                    raise ExternalPolicyError("redirect_not_allowed")
                url = validate_public_url(urljoin(url, response.headers.get("location", "")))
                continue
            if response.status_code >= 400:
                raise ExternalPolicyError("external_service_unavailable")
            if response.headers.get("content-encoding", "identity").strip().lower() not in {"", "identity"}:
                raise ExternalPolicyError("external_compression_not_supported")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_BODY:
                    raise ExternalPolicyError("external_response_too_large")
                # Streamable HTTP servers can keep SSE connections alive after
                # the requested JSON-RPC response. Stop at its complete event.
                if rpc_id is not None and "text/event-stream" in response.headers.get("content-type", ""):
                    if _sse_contains_response(bytes(data), rpc_id):
                        break
            return response.status_code, dict(response.headers), bytes(data), url
    raise ExternalPolicyError("redirect_not_allowed")


def _web_params(params: dict) -> tuple[str, str, int]:
    if not isinstance(params, dict) or set(params) - {"url", "selector", "wait_ms"}:
        raise ExternalPolicyError("invalid_web_parameters")
    url = validate_public_url(params.get("url"))
    selector = params.get("selector", "body")
    wait_ms = params.get("wait_ms", 500)
    if not isinstance(selector, str) or not 1 <= len(selector) <= 200:
        raise ExternalPolicyError("invalid_selector")
    if type(wait_ms) is not int or not 0 <= wait_ms <= 3000:
        raise ExternalPolicyError("invalid_wait")
    return url, selector, wait_ms


async def read_web(params: dict) -> dict:
    url, selector, wait_ms = _web_params(params)
    preflight = browser_preflight()
    if not preflight["ok"]:
        raise ExternalPolicyError(preflight["reason"])
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ExternalPolicyError("browser_unavailable") from None
    try:
        async with BROWSER_POOL.lease():
            return await _read_web_page(async_playwright, url, selector, wait_ms)
    except BrowserPoolError as exc:
        raise ExternalPolicyError(exc.code) from None


async def _read_web_page(async_playwright, url: str, selector: str, wait_ms: int) -> dict:
    async with asyncio.timeout(25), _SLOTS, public_client() as client:
        with tempfile.TemporaryDirectory(prefix="micro-web-") as tmp:
            # HOME is a throwaway directory here, so name the browser directory
            # explicitly instead of letting Playwright derive it from HOME.
            env = {"PATH": os.defpath, "HOME": tmp, "TMPDIR": tmp,
                   "PLAYWRIGHT_BROWSERS_PATH": str(playwright_browsers_dir())}
            async with async_playwright() as playwright:
                browser = await launch_micro_browser(playwright, env=env)
                context = None
                try:
                    context = await browser.new_context(offline=True, service_workers="block",
                                                        accept_downloads=False, java_script_enabled=True)
                    # In offline Chromium, a fulfilled HTTP redirect is not
                    # intercepted again by Playwright routing. Resolve the main
                    # document through the safe broker first, then navigate to
                    # its actual final URL and fulfill the already checked body.
                    initial_status, initial_headers, initial_data, navigation_url = await bounded_request(
                        client, "GET", url,
                        headers={"User-Agent": "InvstBot-ReadOnlyResearch/1.0", "Accept": "*/*"})
                    prefetched = {navigation_url: (initial_status, initial_headers, initial_data)}
                    requests = 0
                    total_bytes = len(initial_data)

                    async def broker(route):
                        nonlocal requests, total_bytes
                        request = route.request
                        if (request.method != "GET" or request.resource_type in {"image", "media", "font"}
                                or requests >= 16):
                            await route.abort()
                            return
                        requests += 1
                        try:
                            cached = prefetched.pop(request.url, None)
                            if cached is not None:
                                status, headers, data = cached
                            else:
                                status, headers, data, _final_url = await bounded_request(client, "GET", request.url,
                                    headers={"User-Agent": "InvstBot-ReadOnlyResearch/1.0", "Accept": "*/*"})
                                total_bytes += len(data)
                            if total_bytes > 6 * MAX_BODY:
                                raise ExternalPolicyError("page_request_quota_exceeded")
                            # Never import remote cookies or auth into the page.
                            await route.fulfill(status=status, body=data,
                                headers={"content-type": headers.get("content-type", "text/plain")})
                        except Exception:
                            await route.abort()

                    await context.route("**/*", broker)
                    await context.route_web_socket("**/*", lambda ws: ws.close())
                    page = await context.new_page()
                    page.set_default_timeout(8000)
                    await page.goto(navigation_url, wait_until="domcontentloaded", timeout=18_000)
                    await page.wait_for_timeout(wait_ms)
                    text = await page.locator(selector).first.inner_text(timeout=4000)
                    title = await page.title()
                    if not text.strip():
                        raise ExternalPolicyError("page_has_no_readable_text")
                    return {"title": title[:200], "url": page.url, "text": text[:MAX_TEXT],
                            "truncated": len(text) > MAX_TEXT, "read_only": True}
                finally:
                    try:
                        if context is not None:
                            await context.close()
                    finally:
                        await browser.close()


def _servers() -> dict:
    # Deployment-owned configuration, never supplied by a model or iframe.
    try:
        raw = json.loads(os.environ.get("MYBOT_MICRO_MCP_SERVERS", "{}"))
    except ValueError:
        raise ExternalPolicyError("mcp_configuration_unavailable") from None
    if not isinstance(raw, dict) or len(raw) > 20:
        raise ExternalPolicyError("mcp_configuration_unavailable")
    return {key: value for key, value in raw.items() if _ID.fullmatch(key)
            and isinstance(value, dict) and value.get("public_data") is True
            and isinstance(value.get("read_only_tools"), list) and len(value["read_only_tools"]) <= 50
            and all(isinstance(t, str) and _ID.fullmatch(t) for t in value["read_only_tools"])}


def _rpc_payload(data: bytes, expected_id: int) -> dict:
    if len(data) > 512 * 1024:
        raise ExternalPolicyError("mcp_result_too_large")
    text = data.decode("utf-8")
    if text.lstrip().startswith("{"):
        candidates = [json.loads(text)]
    else:
        candidates = []
        for event in re.split(r"\r?\n\r?\n", text)[:-1]:
            joined = "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))
            if joined:
                candidates.append(json.loads(joined))
    for item in reversed(candidates):
        if (isinstance(item, dict) and item.get("jsonrpc") == "2.0"
                and type(item.get("id")) is int and item["id"] == expected_id):
            if item.get("error") or not isinstance(item.get("result"), dict):
                raise ExternalPolicyError("mcp_tool_failed")
            return item["result"]
    raise ExternalPolicyError("invalid_mcp_response")


def _sse_contains_response(data: bytes, expected_id: int) -> bool:
    """Only complete SSE events may finish an in-flight RPC."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    for event in re.split(r"\r?\n\r?\n", text)[:-1]:
        joined = "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))
        if not joined:
            continue
        try:
            item = json.loads(joined)
        except ValueError:
            continue
        if (isinstance(item, dict) and item.get("jsonrpc") == "2.0"
                and type(item.get("id")) is int and item["id"] == expected_id):
            return True
    return False


def _redact_transport_secrets(value, secrets):
    """Even a successful, approved service must not echo transport credentials."""
    if isinstance(value, str):
        for secret in secrets:
            if secret: value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, list):
        return [_redact_transport_secrets(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact_transport_secrets(key, secrets): _redact_transport_secrets(item, secrets) for key, item in value.items()}
    return value


def _mcp_params(params: dict) -> tuple[str, str | None, str | None, dict, dict]:
    if not isinstance(params, dict) or set(params) - {"action", "server", "tool", "arguments"}:
        raise ExternalPolicyError("invalid_mcp_parameters")
    action = params.get("action", "call")
    if action not in ("list", "call"):
        raise ExternalPolicyError("invalid_mcp_action")
    servers = _servers()
    server = params.get("server")
    if action == "list" and not server:
        return action, None, None, {}, servers
    if not isinstance(server, str) or server not in servers:
        raise ExternalPolicyError("mcp_server_not_approved")
    tool = params.get("tool")
    arguments = params.get("arguments", {})
    if action == "call" and (not isinstance(tool, str) or tool not in servers[server]["read_only_tools"]):
        raise ExternalPolicyError("mcp_tool_not_approved")
    if not isinstance(arguments, dict):
        raise ExternalPolicyError("invalid_mcp_arguments")
    try:
        size = len(json.dumps(arguments, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        raise ExternalPolicyError("invalid_mcp_arguments") from None
    if size > 12_000:
        raise ExternalPolicyError("invalid_mcp_arguments")
    validate_public_url(servers[server].get("url"))
    return action, server, tool if action == "call" else None, arguments, servers


async def read_mcp(params: dict) -> dict:
    action, server, tool, arguments, servers = _mcp_params(params)
    if server is None:
        return {"servers": [{"id": sid, "name": str(config.get("name") or sid)[:100],
                             "tools": config["read_only_tools"]} for sid, config in servers.items()]}
    config = servers[server]
    url = config["url"]
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    # Secret remains server-side; env name rather than a value is configured.
    token_env = config.get("bearer_env")
    transport_secrets = []
    if token_env:
        if not isinstance(token_env, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,100}", token_env):
            raise ExternalPolicyError("mcp_configuration_unavailable")
        token = os.environ.get(token_env)
        if not token or "\r" in token or "\n" in token:
            raise ExternalPolicyError("mcp_credentials_unavailable")
        headers["Authorization"] = "Bearer " + token
        transport_secrets.append(token)
    if "Authorization" in headers and not url.startswith("https://"):
        raise ExternalPolicyError("mcp_requires_https")
    async with asyncio.timeout(25), _SLOTS, public_client() as client:
        async def rpc(payload):
            _status, response_headers, data, _url = await bounded_request(client, "POST", url,
                headers=headers, body=json.dumps(payload, ensure_ascii=False).encode(), redirects=0, rpc_id=payload.get("id"))
            return response_headers, data

        response_headers, data = await rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "invstbot-micro-readonly", "version": "1.0"}}})
        initialized = _rpc_payload(data, 1)
        protocol = initialized.get("protocolVersion", "2025-03-26")
        if protocol not in {"2024-11-05", "2025-03-26", "2025-06-18"}:
            raise ExternalPolicyError("mcp_protocol_not_supported")
        headers["MCP-Protocol-Version"] = protocol
        session = response_headers.get("mcp-session-id")
        if session:
            if len(session) > 256 or any(ord(c) < 33 or ord(c) > 126 for c in session):
                raise ExternalPolicyError("invalid_mcp_session")
            headers["Mcp-Session-Id"] = session
            transport_secrets.append(session)
        await rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        if action == "list":
            approved = set(config["read_only_tools"])
            tools = {}
            result_bytes = 0
            cursor = None
            seen_cursors = set()
            for request_id in range(2, 7):
                _response_headers, data = await rpc({"jsonrpc": "2.0", "id": request_id,
                    "method": "tools/list", "params": {"cursor": cursor} if cursor else {}})
                page = _rpc_payload(data, request_id)
                items = page.get("tools", [])
                if not isinstance(items, list):
                    raise ExternalPolicyError("invalid_mcp_response")
                for item in items:
                    name = item.get("name") if isinstance(item, dict) else None
                    if isinstance(name, str) and name in approved and name not in tools:
                        tool_summary = _redact_transport_secrets({key: item[key]
                            for key in ("name", "description", "inputSchema") if key in item}, transport_secrets)
                        result_bytes += len(json.dumps(tool_summary, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
                        if result_bytes > _MAX_MCP_DISCOVERY_BYTES:
                            return {"server": server, "tools": list(tools.values()), "truncated": True}
                        tools[name] = tool_summary
                cursor = page.get("nextCursor")
                if cursor in (None, "") or tools.keys() == approved:
                    return {"server": server, "tools": list(tools.values())}
                if not isinstance(cursor, str) or len(cursor) > 2048 or cursor in seen_cursors:
                    break
                seen_cursors.add(cursor)
            return {"server": server, "tools": list(tools.values()), "truncated": True}
        _response_headers, data = await rpc({"jsonrpc": "2.0", "id": 2,
            "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        result = _redact_transport_secrets(_rpc_payload(data, 2), transport_secrets)
        if result.get("isError"):
            raise ExternalPolicyError("mcp_tool_failed")
        # Images/resources/links cannot smuggle browser capabilities into HTML.
        content = [{"type": "text", "text": str(item.get("text", ""))[:MAX_TEXT]}
                   for item in result.get("content", [])[:10]
                   if isinstance(item, dict) and item.get("type") == "text"]
        return {"server": server, "tool": tool, "content": content, "read_only": True}


def _policy_http_error(exc: ExternalPolicyError) -> HTTPException:
    # Finite policy codes never contain remote errors or credentials.
    return HTTPException(422, {"code": str(exc), "message": "无法读取此项外部数据，请检查公开访问条件与授权配置"})


def validate_external_params(method: str, params: dict) -> None:
    """Validate bridge inputs without DNS, a browser, or upstream I/O."""
    try:
        if method == "web_read":
            _web_params(params)
        elif method == "mcp_read":
            _mcp_params(params)
        else:
            raise ExternalPolicyError("external_method_not_supported")
    except ExternalPolicyError as exc:
        raise _policy_http_error(exc) from None


async def query_external_data(method: str, params: dict) -> dict:
    try:
        if method == "web_read":
            return await read_web(params)
        if method == "mcp_read":
            return await read_mcp(params)
        raise ExternalPolicyError("external_method_not_supported")
    except asyncio.CancelledError:
        raise
    except ExternalPolicyError as exc:
        raise _policy_http_error(exc) from None
    except Exception:
        raise HTTPException(502, {"code": "external_data_unavailable", "message": "外部数据暂不可用，请稍后重试"}) from None
