"""First-party authorization-code bridge for the financial data portal."""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import config
from .auth import get_current_user
from .db import _is_mysql_conn, transaction_scope

router = APIRouter(prefix="/api/auth/data-platform", tags=["data-platform-sso"])
CODE_TTL = 120


class AuthorizationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1, max_length=80)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=32, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")
    code_challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    code_challenge_method: str = "S256"


class ExchangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1, max_length=80)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    code: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")


def _client(client_id, redirect_uri):
    secret = config.DATA_PLATFORM_CLIENT_SECRET
    expected_uri = config.DATA_PLATFORM_REDIRECT_URI
    if len(secret) < 32 or not expected_uri:
        raise HTTPException(501, "数据平台登录暂未配置")
    parsed = urlsplit(expected_uri)
    secure = parsed.scheme == "https" or (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    )
    if not secure or parsed.username or parsed.password or parsed.fragment or parsed.query:
        raise HTTPException(501, "数据平台登录配置无效")
    if client_id != config.DATA_PLATFORM_CLIENT_ID or redirect_uri != expected_uri:
        raise HTTPException(400, "登录请求无效")


@router.get("/readiness", include_in_schema=False)
def readiness(request: Request, client_id: str, redirect_uri: str):
    """Server credential/configuration/schema probe; never creates grants or users."""
    credential = request.headers.get("X-Data-Platform-Secret", "")
    if not config.DATA_PLATFORM_CLIENT_SECRET or not secrets.compare_digest(credential, config.DATA_PLATFORM_CLIENT_SECRET):
        raise HTTPException(401, "客户端验证失败")
    _client(client_id, redirect_uri)
    with transaction_scope() as conn:
        conn.execute("SELECT code_hash FROM data_platform_authorization_code LIMIT 1").fetchone()
    return JSONResponse({"service": "data-platform-sso", "issuer": config.MYBOT_WEB_PUBLIC_ORIGIN,
                         "client_id": config.DATA_PLATFORM_CLIENT_ID, "status": "ready"},
                        headers={"Cache-Control": "no-store"})


@router.post("/authorize")
def authorize(body: AuthorizationInput, user=Depends(get_current_user)):
    _client(body.client_id, body.redirect_uri)
    if body.code_challenge_method != "S256":
        raise HTTPException(400, "登录请求无效")
    raw_code = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw_code.encode()).hexdigest()
    with transaction_scope() as conn:
        # Lock the account so multiple workers share the same admission cap.
        suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
        current = conn.execute(
            "SELECT id, enabled, token_version FROM user WHERE id=?" + suffix, (user["id"],)
        ).fetchone()
        if not current or not current["enabled"]:
            raise HTTPException(403, "账号不可用")
        if int(current["token_version"] or 0) != int(user.get("token_version") or 0):
            raise HTTPException(401, "请重新登录")
        now = int(time.time())
        conn.execute("DELETE FROM data_platform_authorization_code WHERE expires_at<?", (now - CODE_TTL,))
        count = conn.execute(
            "SELECT COUNT(*) FROM data_platform_authorization_code WHERE user_id=? "
            "AND expires_at>? AND consumed_at IS NULL", (user["id"], now)
        ).fetchone()[0]
        if count >= 20:
            raise HTTPException(429, "登录请求较多，请稍后重试")
        conn.execute(
            "INSERT INTO data_platform_authorization_code "
            "(code_hash,user_id,token_version,code_challenge,expires_at) VALUES(?,?,?,?,?)",
            (digest, user["id"], int(current["token_version"] or 0), body.code_challenge, now + CODE_TTL),
        )
    target = body.redirect_uri + "?" + urlencode({"code": raw_code, "state": body.state})
    return JSONResponse({"redirect_url": target}, headers={"Cache-Control": "no-store"})


@router.post("/exchange")
def exchange(body: ExchangeInput, request: Request):
    _client(body.client_id, body.redirect_uri)
    credential = request.headers.get("X-Data-Platform-Secret", "")
    if not secrets.compare_digest(credential, config.DATA_PLATFORM_CLIENT_SECRET):
        raise HTTPException(401, "客户端验证失败")
    digest = hashlib.sha256(body.code.encode()).hexdigest()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(body.code_verifier.encode()).digest()).decode().rstrip("=")
    with transaction_scope() as conn:
        suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
        # Find the account without taking a code lock. Authorization takes the
        # account lock first too, so concurrent issuance/exchange share one
        # lock order. Re-read the code under its lock after locking the account.
        row = conn.execute(
            "SELECT * FROM data_platform_authorization_code WHERE code_hash=?", (digest,)
        ).fetchone()
        if (not row or row["consumed_at"] is not None or row["expires_at"] <= int(time.time())
                or not secrets.compare_digest(row["code_challenge"], challenge)):
            raise HTTPException(400, "登录凭证无效或已过期")
        user = conn.execute(
            "SELECT id,username,display_name,email,enabled,token_version FROM user WHERE id=?" + suffix,
            (row["user_id"],),
        ).fetchone()
        if (not user or not user["enabled"]
                or int(user["token_version"] or 0) != row["token_version"]):
            raise HTTPException(400, "登录凭证无效或已过期")
        row = conn.execute(
            "SELECT * FROM data_platform_authorization_code WHERE code_hash=?" + suffix, (digest,)
        ).fetchone()
        now = int(time.time())
        if not row or row["consumed_at"] is not None or row["expires_at"] <= now:
            raise HTTPException(400, "登录凭证无效或已过期")
        consumed = conn.execute(
            "UPDATE data_platform_authorization_code SET consumed_at=? "
            "WHERE code_hash=? AND consumed_at IS NULL", (now, digest)
        )
        if consumed.rowcount != 1:
            raise HTTPException(400, "登录凭证无效或已过期")
        identity = {"issuer": config.MYBOT_WEB_PUBLIC_ORIGIN, "sub": str(user["id"]),
                    "username": user["username"], "display_name": user["display_name"] or user["username"],
                    "email": user["email"] or ""}
    return JSONResponse(identity, headers={"Cache-Control": "no-store"})
