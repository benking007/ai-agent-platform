import asyncio
import ipaddress
import socket
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx

from app import connector_market, connector_mcp, net_guard, notify
from app.connector_mcp import McpCallError, McpHttpSession


def _fake_dns(mapping):
    real = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        if host in mapping:
            return [
                (socket.AF_INET6 if ":" in addr else socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))
                for addr in mapping[host]
            ]
        return real(host, port, *args, **kwargs)

    return resolve


class _LocalServer:
    def __enter__(self):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):  # noqa: N802
                seen.append(self.headers.get("Host"))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                    self.end_headers()
                    return
                body = b"ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def _allow_all(_ip):
    return False


class IpRulesTests(unittest.TestCase):
    def test_private_and_transition_addresses_are_blocked(self):
        for raw in (
            "127.0.0.1",
            "10.1.2.3",
            "100.100.100.200",
            "169.254.169.254",
            "::1",
            "::ffff:10.0.0.1",
            "64:ff9b::a00:1",
            "2002:a00:1::",
            "2001:0:4136:e378::1",
            "0.0.0.0",
        ):
            with self.subTest(raw=raw):
                self.assertTrue(net_guard.ip_blocked(ipaddress.ip_address(raw)))

    def test_public_addresses_pass(self):
        for raw in ("8.8.8.8", "2606:4700:4700::1111"):
            with self.subTest(raw=raw):
                self.assertFalse(net_guard.ip_blocked(ipaddress.ip_address(raw)))

    def test_mixed_dns_answer_is_rejected(self):
        with patch.object(socket, "getaddrinfo", _fake_dns({"mixed.example": ["8.8.8.8", "10.0.0.5"]})):
            with self.assertRaises(net_guard.BlockedDestination):
                net_guard.resolve_public("mixed.example", 443)

    def test_local_names_rejected_without_dns(self):
        for host in ("localhost", "db.internal", "printer.local", "x.localhost."):
            with self.subTest(host=host):
                with self.assertRaises(net_guard.BlockedDestination):
                    net_guard.resolve_public(host, 443)

    def test_public_url_error(self):
        self.assertEqual(net_guard.public_url_error("http://8.8.8.8/"), "地址无效")
        self.assertEqual(net_guard.public_url_error("https://user:pw@8.8.8.8/"), "地址无效")
        self.assertIsNotNone(net_guard.public_url_error("https://127.0.0.1/"))
        self.assertIsNone(net_guard.public_url_error("https://8.8.8.8/"))


class PinnedTransportTests(unittest.TestCase):
    def test_sync_transport_rejects_rebound_name(self):
        with patch.object(socket, "getaddrinfo", _fake_dns({"rebind.example": ["127.0.0.1"]})):
            with httpx.Client(transport=net_guard.pinned_sync_transport()) as client:
                with self.assertRaises(net_guard.BlockedDestination):
                    client.get("http://rebind.example/")

    def test_sync_transport_connects_to_vetted_ip_with_original_host(self):
        with _LocalServer() as srv, patch.object(
            socket, "getaddrinfo", _fake_dns({"pub.example": ["127.0.0.1"]})
        ):
            with httpx.Client(transport=net_guard.pinned_sync_transport(blocked=_allow_all)) as client:
                resp = client.get(f"http://pub.example:{srv.port}/")
        self.assertEqual(resp.text, "ok")
        self.assertEqual(srv.seen, [f"pub.example:{srv.port}"])

    def test_async_transport_rejects_rebound_name(self):
        async def run():
            async with httpx.AsyncClient(transport=net_guard.pinned_async_transport()) as client:
                await client.get("http://rebind.example/")

        async def fake_getaddrinfo(host, port, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.9.9.9", port))]

        async def main():
            loop = asyncio.get_running_loop()
            with patch.object(loop, "getaddrinfo", fake_getaddrinfo):
                await run()

        with self.assertRaises(net_guard.BlockedDestination):
            asyncio.run(main())

    def test_opener_refuses_plain_http_by_default(self):
        opener = net_guard.pinned_opener(blocked=_allow_all)
        with self.assertRaises(urllib.error.URLError) as ctx:
            opener.open("http://8.8.8.8/", timeout=2)
        self.assertIsInstance(ctx.exception.reason, net_guard.BlockedDestination)

    def test_opener_does_not_follow_redirects(self):
        with _LocalServer() as srv:
            opener = net_guard.pinned_opener(blocked=_allow_all, allow_http=True)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(f"http://127.0.0.1:{srv.port}/redirect", timeout=2)
        self.assertEqual(ctx.exception.code, 302)
        self.assertEqual(len(srv.seen), 1)

    def test_opener_blocks_private_target(self):
        opener = net_guard.pinned_opener(allow_http=True)
        with self.assertRaises(urllib.error.URLError) as ctx:
            opener.open(urllib.request.Request("http://127.0.0.1:9/"), timeout=2)
        self.assertIsInstance(ctx.exception.reason, net_guard.BlockedDestination)


class McpHardeningTests(unittest.TestCase):
    def test_default_transport_blocks_private_endpoint(self):
        with self.assertRaises(McpCallError) as ctx:
            connector_mcp.default_transport("POST", "https://127.0.0.1/mcp", {}, b"{}", 2)
        self.assertEqual(ctx.exception.code, "blocked")

    def test_plain_http_endpoints_rejected(self):
        with self.assertRaises(McpCallError):
            connector_mcp.bearer_mcp_url("http://mcp.example/")
        with self.assertRaises(McpCallError):
            connector_mcp.official_mcp_url("http://mcp.example/", "tok")

    def test_tool_result_not_truncated_to_error_length(self):
        long_text = "数据" * 1000

        def transport(method, url, headers, body, timeout):
            return 200, {"Content-Type": "application/json"}, (
                b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"'
                + long_text.encode() + b' tok-secret"}]}}'
            )

        session = McpHttpSession("https://mcp.example/", "tok-secret", transport=transport, auth="bearer")
        text = session.call_tool("q", {})
        self.assertTrue(text.startswith(long_text))
        self.assertNotIn("tok-secret", text)

    def test_oversized_response_rejected(self):
        class Resp:
            def read(self, n):
                return b"x" * n

        with patch.object(connector_mcp, "MCP_MAX_RESPONSE_BYTES", 16):
            with self.assertRaises(McpCallError):
                connector_mcp._read_capped(Resp())

    def test_tool_defs_are_capped(self):
        tools = [{"name": f"t{i}", "inputSchema": {"type": "object"}} for i in range(500)]
        tools[0]["inputSchema"] = {"type": "object", "description": "x" * 100_000}
        out = connector_market.sanitize_tool_defs(tools, [])
        self.assertEqual(len(out), connector_market._MAX_REMOTE_TOOLS)
        self.assertEqual(out[0]["inputSchema"], {"type": "object", "properties": {}})


class NotifyWebhookPinningTests(unittest.TestCase):
    def test_webhook_client_uses_pinned_transport(self):
        with patch.object(notify, "_notify_private_targets_allowed", return_value=False), patch.object(
            socket, "getaddrinfo", _fake_dns({"hook.example": ["10.0.0.7"]})
        ):
            with notify._webhook_client(2.0) as client:
                with self.assertRaises(net_guard.BlockedDestination):
                    client.post("https://hook.example/x", json={})


if __name__ == "__main__":
    unittest.main()
