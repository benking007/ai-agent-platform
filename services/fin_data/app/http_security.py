"""HTTP 鉴权、CORS 与全局异常处理。"""

from __future__ import annotations

import logging
import os
import secrets
import traceback
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

_api_logger = logging.getLogger("fin-data.api")

_TOKEN_FILE = Path(
    os.getenv(
        "FIN_DATA_TOKEN_FILE",
        os.path.expanduser("~/.fin-data/token"),
    )
)
_COOKIE_NAME = "fin_data_token"
_HEADER_NAME = "X-Fin-Data-Token"
_TRUSTED_IPS = {"127.0.0.1", "::1", "localhost"}


def _harden_token_permissions() -> None:
    try:
        _TOKEN_FILE.chmod(0o600)
        _TOKEN_FILE.parent.chmod(0o700)
    except OSError:
        pass


def _load_or_create_token() -> str:
    if _TOKEN_FILE.exists():
        try:
            token = _TOKEN_FILE.read_text().strip()
            if token:
                _harden_token_permissions()
                return token
        except OSError:
            pass
    _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    _TOKEN_FILE.write_text(token)
    _harden_token_permissions()
    return token


FIN_DATA_TOKEN = _load_or_create_token()


def _is_localhost(request: Request) -> bool:
    if not request.client:
        return False
    return request.client.host in _TRUSTED_IPS


def _auth_ok(request: Request) -> bool:
    """Token 在 header / cookie / ?token= 之一即可。"""
    header = request.headers.get(_HEADER_NAME)
    if header and secrets.compare_digest(header, FIN_DATA_TOKEN):
        return True
    cookie = request.cookies.get(_COOKIE_NAME)
    if cookie and secrets.compare_digest(cookie, FIN_DATA_TOKEN):
        return True
    query_token = request.query_params.get("token")
    if query_token and secrets.compare_digest(query_token, FIN_DATA_TOKEN):
        return True
    return False


def _cookie_secure() -> bool:
    """生产默认 Secure；开发模式默认放宽，并允许 0/1 显式覆盖。"""
    override = os.getenv("FIN_DATA_COOKIE_SECURE")
    if override is not None:
        normalized = override.strip()
        if normalized == "0":
            return False
        if normalized == "1":
            return True
    return os.getenv("FIN_DATA_DEV") != "1"


def _request_is_https(request: Request) -> bool:
    if request.url.scheme.lower() == "https":
        return True
    forwarded = request.headers.get("X-Forwarded-Proto", "")
    return forwarded.split(",", 1)[0].strip().lower() == "https"


# Keep this page intentionally minimal: unauthenticated visitors should not
# learn deployment details or the localhost-bypass policy.
_LOGIN_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Authentication required</title>
<style>body{font-family:system-ui,sans-serif;background:#0e0e10;color:#eee;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{background:#1a1a1d;border:1px solid #2a2a2e;padding:24px 32px;border-radius:8px;max-width:420px}
h1{margin-top:0;font-size:18px}p{color:#aaa;line-height:1.5;font-size:14px}
input{background:#0e0e10;color:#eee;border:1px solid #2a2a2e;padding:8px 12px;border-radius:4px;width:100%;font-family:monospace;font-size:13px;box-sizing:border-box;margin:8px 0}
button{background:#0066cc;color:#fff;border:none;padding:8px 16px;border-radius:4px;cursor:pointer}</style></head>
<body><div class="box"><h1>🔐 Authentication required</h1>
<p>Enter access token to continue.</p>
<form method="get" action="/"><input name="token" placeholder="token" autofocus required><button type="submit">Sign in</button></form>
</div></body></html>"""


async def _auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static/") or path == "/favicon.ico":
        return await call_next(request)
    if _is_localhost(request):
        return await call_next(request)
    if path.startswith("/api/") or path.startswith("/flash") or path == "/health":
        if not _auth_ok(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)
    if _auth_ok(request):
        query_token = request.query_params.get("token")
        if query_token and secrets.compare_digest(query_token, FIN_DATA_TOKEN):
            secure_cookie = _cookie_secure()
            if secure_cookie and not _request_is_https(request):
                return JSONResponse(
                    {
                        "error": "https_required",
                        "detail": (
                            "Token cookie login requires HTTPS. "
                            "Use the dashboard proxy or set "
                            "FIN_DATA_COOKIE_SECURE=0 only for isolated development."
                        ),
                    },
                    status_code=400,
                )
            response = RedirectResponse(url=path, status_code=302)
            response.set_cookie(
                key=_COOKIE_NAME,
                value=FIN_DATA_TOKEN,
                httponly=True,
                secure=secure_cookie,
                samesite="lax",
                max_age=60 * 60 * 24 * 30,
            )
            return response
        return await call_next(request)
    return HTMLResponse(_LOGIN_HTML, status_code=401)


async def _global_exception_handler(request: Request, exc: Exception):
    trace_id = uuid.uuid4().hex[:12]
    _api_logger.error(
        "[trace=%s] Unhandled exception on %s %s: %s\n%s",
        trace_id,
        request.method,
        request.url.path,
        exc,
        traceback.format_exc(),
    )
    from core.db_connection import DatabaseUnavailableError

    database_unavailable = isinstance(exc, DatabaseUnavailableError)
    body = {
        "error": (
            "database_unavailable"
            if database_unavailable
            else "internal_server_error"
        ),
        "trace_id": trace_id,
    }
    if os.getenv("FIN_DATA_DEV") == "1":
        body["detail"] = str(exc)
        body["path"] = str(request.url.path)
    return JSONResponse(
        status_code=503 if database_unavailable else 500,
        content=body,
    )


def install_http_security(app: FastAPI) -> None:
    """按原中间件顺序安装 CORS、token 鉴权与异常处理。"""
    cors_raw = os.getenv("FIN_DATA_CORS_ORIGINS", "").strip()
    cors_origins = (
        [origin.strip() for origin in cors_raw.split(",") if origin.strip()]
        if cors_raw
        else []
    )
    if cors_origins:
        if "*" in cors_origins:
            raise RuntimeError(
                "FIN_DATA_CORS_ORIGINS=* is rejected; list explicit origins"
            )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
            allow_headers=[
                "X-Fin-Data-Token",
                "Content-Type",
                "Authorization",
            ],
        )

    app.middleware("http")(_auth_middleware)
    app.add_exception_handler(Exception, _global_exception_handler)
