#!/usr/bin/env python3
"""Dashboard → fin-data admin stats proxy authentication."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from starlette.requests import Request

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))
os.environ.setdefault(
    "DASHBOARD_TOKEN_FILE",
    "/tmp/dashboard-findata-proxy-test-token",
)

import server  # noqa: E402


def _request(
    path: str,
    *,
    method: str = "GET",
    headers: list[tuple[bytes, bytes]] | None = None,
    client: tuple[str, int] = ("203.0.113.10", 12345),
) -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "http",
            "method": method,
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers or [],
            "client": client,
            "server": ("testserver", 80),
        }
    )


def test_findata_usage_proxy_injects_server_side_admin_password(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_TOKEN", "service-token")
    monkeypatch.setattr(server, "FIN_DATA_ADMIN_PASSWORD", "admin-secret")

    headers = server._forward_headers(
        _request("/api/findata/api/v1/admin/stats/usage"),
        fin_data=True,
    )

    assert headers["X-Fin-Data-Token"] == "service-token"
    assert headers["X-Admin-Password"] == "admin-secret"
    assert headers["X-Forwarded-For"] == "203.0.113.10"


def test_admin_password_is_not_injected_into_other_proxy_requests(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_ADMIN_PASSWORD", "admin-secret")

    regular = server._forward_headers(
        _request("/api/findata/api/v1/sources"),
        fin_data=True,
    )
    stats_post = server._forward_headers(
        _request(
            "/api/findata/api/v1/admin/stats/usage",
            method="POST",
        ),
        fin_data=True,
    )

    assert "X-Admin-Password" not in regular
    assert "X-Admin-Password" not in stats_post


def test_collection_monitor_reads_get_server_side_admin_password(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_ADMIN_PASSWORD", "admin-secret")

    for path in (
        "/api/findata/api/v1/cron/monitor",
        "/api/findata/api/v1/cron/monitor/",
        "/api/findata/api/v1/cron/monitor/42/logs",
    ):
        headers = server._forward_headers(_request(path), fin_data=True)
        assert headers["X-Admin-Password"] == "admin-secret", path


def test_cron_writes_and_other_cron_reads_do_not_get_admin_password(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_ADMIN_PASSWORD", "admin-secret")

    cases = [
        ("GET", "/api/findata/api/v1/cron/tasks"),
        ("GET", "/api/findata/api/v1/cron/logs"),
        ("GET", "/api/findata/api/v1/cron/tasks/42/logs"),
        ("GET", "/api/findata/api/v1/cron/monitor/42/logs/extra"),
        ("GET", "/api/findata/api/v1/cron/monitor/abc/logs"),
        ("POST", "/api/findata/api/v1/cron/monitor"),
        ("POST", "/api/findata/api/v1/cron/monitor/42/logs"),
        ("POST", "/api/findata/api/v1/cron/tasks/42/run"),
        ("PATCH", "/api/findata/api/v1/cron/tasks/42"),
        ("DELETE", "/api/findata/api/v1/cron/tasks/42"),
    ]
    for method, path in cases:
        headers = server._forward_headers(_request(path, method=method), fin_data=True)
        assert "X-Admin-Password" not in headers, (method, path)


def test_admin_password_can_be_read_from_fin_data_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# ignored\nDB_PASSWORD=db-secret\n"
        "FIN_DATA_ADMIN_PASSWORD='stats-secret'\n",
        encoding="utf-8",
    )

    assert server._read_env_value(
        env_file,
        "FIN_DATA_ADMIN_PASSWORD",
    ) == "stats-secret"
    assert server._read_env_value(env_file, "MISSING") == ""


def test_findata_proxy_replaces_spoofed_forwarding_headers(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_TOKEN", "service-token")

    headers = server._forward_headers(
        _request(
            "/api/findata/api/v1/sources",
            headers=[
                (b"x-forwarded-for", b"127.0.0.1"),
                (b"x-real-ip", b"127.0.0.1"),
                (b"forwarded", b"for=127.0.0.1"),
            ],
        ),
        fin_data=True,
    )
    lowered = {key.lower(): value for key, value in headers.items()}

    assert lowered["x-forwarded-for"] == "203.0.113.10"
    assert "x-real-ip" not in lowered
    assert "forwarded" not in lowered
    assert lowered["x-fin-data-token"] == "service-token"


def test_findata_proxy_marks_missing_client_as_forwarded(monkeypatch):
    monkeypatch.setattr(server, "FIN_DATA_TOKEN", "")

    headers = server._forward_headers(
        _request("/api/findata/api/v1/sources", client=None),
        fin_data=True,
    )

    assert headers["X-Forwarded-For"] == "unknown"
    assert "X-Fin-Data-Token" not in headers
