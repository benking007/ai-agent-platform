"""app.main 职责拆分后的安全与生命周期回归测试。"""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient


def _request(
    path: str,
    *,
    host: str = "203.0.113.10",
    query_string: bytes = b"",
    scheme: str = "http",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": scheme,
            "method": "GET",
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query_string,
            "headers": headers or [],
            "client": (host, 12345),
            "server": ("testserver", 80),
        }
    )


def _stats_app():
    from app import http_security, request_stats

    app = FastAPI()
    request_stats.install_request_stats(app)
    http_security.install_http_security(app)
    return app


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/admin/stats/usage"),
        ("POST", "/api/v1/admin/stats/reset"),
    ],
)
@pytest.mark.parametrize(
    ("admin_password", "expected_status"),
    [(None, 401), ("wrong", 401), ("test-admin", 200)],
)
def test_admin_stats_require_admin_password(
    monkeypatch,
    method,
    path,
    admin_password,
    expected_status,
):
    from app import http_security, request_stats

    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    request_stats._request_stats.clear()
    headers = {"X-Fin-Data-Token": "test-token"}
    if admin_password is not None:
        headers["X-Admin-Password"] = admin_password

    response = TestClient(_stats_app()).request(method, path, headers=headers)
    assert response.status_code == expected_status


def test_admin_stats_keep_token_as_first_auth_layer(monkeypatch):
    from app import http_security

    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    response = TestClient(_stats_app()).get(
        "/api/v1/admin/stats/usage",
        headers={"X-Admin-Password": "test-admin"},
    )
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_admin_stats_fail_closed_without_server_password(monkeypatch):
    from app import http_security

    monkeypatch.delenv("FIN_DATA_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    response = TestClient(_stats_app()).get(
        "/api/v1/admin/stats/usage",
        headers={"X-Fin-Data-Token": "test-token"},
    )
    assert response.status_code == 503


def test_request_stats_ignore_probe_traffic(monkeypatch):
    from app import request_stats

    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin")
    request_stats._request_stats.clear()
    app = FastAPI()
    request_stats.install_request_stats(app)

    @app.get("/api/v1/example")
    def example():
        return {"ok": True}

    client = TestClient(app)
    assert client.get("/api/v1/example").status_code == 200
    assert (
        client.get(
            "/api/v1/example",
            headers={"X-Fin-Data-Probe": "1"},
        ).status_code
        == 200
    )
    usage = client.get(
        "/api/v1/admin/stats/usage",
        headers={"X-Admin-Password": "test-admin"},
    ).json()

    counts = {item["path"]: item["count"] for item in usage["top_50"]}
    assert counts["/api/v1/example"] == 1
    assert counts["/api/v1/admin/stats/usage"] == 1
    assert usage["total_requests"] == 2


@pytest.mark.parametrize(
    ("dev_mode", "override", "scheme", "secure"),
    [
        (None, None, "https", True),
        ("1", None, "http", False),
        ("1", "1", "https", True),
        (None, "0", "http", False),
    ],
)
def test_query_token_cookie_secure_policy(
    monkeypatch,
    dev_mode,
    override,
    scheme,
    secure,
):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.delenv("FIN_DATA_DEV", raising=False)
    monkeypatch.delenv("FIN_DATA_COOKIE_SECURE", raising=False)
    if dev_mode is not None:
        monkeypatch.setenv("FIN_DATA_DEV", dev_mode)
    if override is not None:
        monkeypatch.setenv("FIN_DATA_COOKIE_SECURE", override)

    async def should_not_run(_request):
        raise AssertionError("valid query token should redirect")

    response = asyncio.run(
        http_security._auth_middleware(
            _request(
                "/",
                query_string=b"token=test-token",
                scheme=scheme,
            ),
            should_not_run,
        )
    )
    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 302
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert ("; secure" in cookie) is secure


def test_secure_cookie_login_rejects_plain_http(monkeypatch):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.delenv("FIN_DATA_DEV", raising=False)
    monkeypatch.delenv("FIN_DATA_COOKIE_SECURE", raising=False)

    response = asyncio.run(
        http_security._auth_middleware(
            _request("/", query_string=b"token=test-token"),
            lambda _request: None,
        )
    )

    assert response.status_code == 400
    assert response.body
    assert b"https_required" in response.body
    assert "set-cookie" not in response.headers


def test_https_query_token_cookie_round_trip(monkeypatch):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.delenv("FIN_DATA_DEV", raising=False)
    monkeypatch.delenv("FIN_DATA_COOKIE_SECURE", raising=False)

    app = FastAPI()
    http_security.install_http_security(app)

    @app.get("/")
    def root():
        return {"ok": True}

    response = TestClient(
        app,
        base_url="https://external.example",
    ).get("/?token=test-token", follow_redirects=True)

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert response.history[0].status_code == 302
    assert "secure" in response.history[0].headers["set-cookie"].lower()


def test_existing_token_file_permissions_are_hardened(monkeypatch, tmp_path):
    from app import http_security

    token_dir = tmp_path / "token-dir"
    token_dir.mkdir(mode=0o755)
    token_file = token_dir / "token"
    token_file.write_text("existing-token", encoding="utf-8")
    token_file.chmod(0o644)
    monkeypatch.setattr(http_security, "_TOKEN_FILE", token_file)

    assert http_security._load_or_create_token() == "existing-token"
    assert token_file.stat().st_mode & 0o777 == 0o600
    assert token_dir.stat().st_mode & 0o777 == 0o700


def test_localhost_bypasses_token_auth(monkeypatch):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    calls = []

    async def call_next(request):
        calls.append(request.client.host)
        return JSONResponse({"ok": True})

    local_response = asyncio.run(
        http_security._auth_middleware(
            _request("/api/v1/private", host="127.0.0.1"),
            call_next,
        )
    )
    remote_response = asyncio.run(
        http_security._auth_middleware(
            _request("/api/v1/private"),
            call_next,
        )
    )

    assert local_response.status_code == 200
    assert remote_response.status_code == 401
    assert calls == ["127.0.0.1"]


def test_localhost_bypass_can_be_disabled(monkeypatch):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.setenv("FIN_DATA_ALLOW_LOCALHOST_BYPASS", "0")

    async def call_next(_request):
        return JSONResponse({"ok": True})

    denied = asyncio.run(
        http_security._auth_middleware(
            _request("/api/v1/private", host="127.0.0.1"),
            call_next,
        )
    )
    allowed = asyncio.run(
        http_security._auth_middleware(
            _request(
                "/api/v1/private",
                host="127.0.0.1",
                headers=[(b"x-fin-data-token", b"test-token")],
            ),
            call_next,
        )
    )

    assert denied.status_code == 401
    assert allowed.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        [(b"x-forwarded-for", b"203.0.113.10")],
        [(b"x-forwarded-for", b"203.0.113.10, 127.0.0.1")],
        [(b"x-real-ip", b"203.0.113.10")],
        [(b"forwarded", b"for=203.0.113.10;proto=https")],
        [(b"x-forwarded-for", b"")],
    ],
)
def test_reverse_proxy_client_cannot_skip_token(monkeypatch, headers):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.setenv("FIN_DATA_ALLOW_LOCALHOST_BYPASS", "1")

    async def call_next(_request):
        return JSONResponse({"ok": True})

    proxied = asyncio.run(
        http_security._auth_middleware(
            _request("/api/v1/private", host="127.0.0.1", headers=headers),
            call_next,
        )
    )
    with_token = asyncio.run(
        http_security._auth_middleware(
            _request(
                "/api/v1/private",
                host="127.0.0.1",
                headers=[*headers, (b"x-fin-data-token", b"test-token")],
            ),
            call_next,
        )
    )

    assert proxied.status_code == 401
    assert with_token.status_code == 200


def test_forwarded_loopback_header_cannot_grant_bypass(monkeypatch):
    from app import http_security

    monkeypatch.setattr(http_security, "FIN_DATA_TOKEN", "test-token")
    monkeypatch.setenv("FIN_DATA_ALLOW_LOCALHOST_BYPASS", "1")

    async def call_next(_request):
        return JSONResponse({"ok": True})

    spoofed = asyncio.run(
        http_security._auth_middleware(
            _request(
                "/api/v1/private",
                host="203.0.113.10",
                headers=[(b"x-forwarded-for", b"127.0.0.1")],
            ),
            call_next,
        )
    )

    assert spoofed.status_code == 401


def test_cors_wildcard_is_rejected(monkeypatch):
    from app.http_security import install_http_security

    monkeypatch.setenv("FIN_DATA_CORS_ORIGINS", "*")
    with pytest.raises(RuntimeError, match="explicit origins"):
        install_http_security(FastAPI())


def test_mysql_startup_skips_sqlite_pragmas(monkeypatch):
    from app import lifecycle

    connections = []
    monkeypatch.setattr(lifecycle, "get_db_type", lambda: "mysql")
    monkeypatch.setattr(
        lifecycle,
        "get_connection",
        lambda: connections.append(object()),
    )

    configured = lifecycle._configure_sqlite_wal(
        logging.getLogger("test.lifecycle")
    )
    assert configured is False
    assert connections == []


def test_sqlite_startup_applies_wal_pragmas(monkeypatch):
    from app import lifecycle

    statements = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, statement):
            statements.append(statement)

    monkeypatch.setattr(lifecycle, "get_db_type", lambda: "sqlite")
    monkeypatch.setattr(lifecycle, "get_connection", Connection)

    configured = lifecycle._configure_sqlite_wal(
        logging.getLogger("test.lifecycle")
    )
    assert configured is True
    assert statements == [
        "PRAGMA journal_mode=WAL",
        "PRAGMA busy_timeout=10000",
    ]


def test_optional_router_failure_is_logged(monkeypatch, caplog):
    from app import router_registry

    def fail_import(_module_name):
        raise ImportError("optional dependency missing")

    monkeypatch.setattr(router_registry, "import_module", fail_import)
    with caplog.at_level(logging.WARNING, logger="fin-data.api"):
        mounted = router_registry._include_optional_router(
            FastAPI(),
            "example_router",
            "routes.example",
        )

    assert mounted is False
    assert "example_router not mounted" in caplog.text
    assert "optional dependency missing" in caplog.text


def test_main_reexports_security_symbols():
    from app import http_security, main

    assert main.FIN_DATA_TOKEN == http_security.FIN_DATA_TOKEN
    assert main._TOKEN_FILE is http_security._TOKEN_FILE
    assert main._auth_ok is http_security._auth_ok
