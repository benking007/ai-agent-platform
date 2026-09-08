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


def _request(path: str, *, method: str = "GET") -> Request:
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
            "headers": [],
            "client": ("203.0.113.10", 12345),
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
