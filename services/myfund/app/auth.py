# -*- coding: utf-8 -*-
"""用户与认证：注册 / 登录（JWT）/ Google OAuth（authorization code，未配置时 501）/ 当前用户。

- 密码哈希：hashlib.pbkdf2_hmac（sha256，加盐 260k 轮），不引重依赖
- JWT：pyjwt，HS256，过期 7 天
- Google OAuth：authorization code 模式，client_id/secret 从环境变量读取；
  未配置 GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET 时返回 501（第一期以用户名密码为主）。
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from . import config
from .db import get_conn

router = APIRouter(prefix="/auth", tags=["auth"])
user_router = APIRouter(prefix="/user", tags=["user"])

_PBKDF2_ITERATIONS = 260_000  # 验收轮 A 修正：对齐 PRD 10.3「pbkdf2(sha256) ≥260000 迭代」


# ---------------------------------------------------------------------------
# 密码哈希（hashlib.pbkdf2_hmac）
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters_s, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iters_s)
        )
        return secrets.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------

def create_token(user_id: int, username: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "username": username,
        "iat": now,
        "exp": now + timedelta(days=config.JWT_EXPIRE_DAYS),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def get_current_user(request: Request) -> dict:
    """JWT 依赖：从 Authorization: Bearer <token> 解析并加载用户。"""
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <token>")
    token = auth.split(" ", 1)[1].strip()
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token 已过期")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token 无效")
    try:
        user_id = int(payload.get("sub", "0"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Token 无效")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, email, created_at FROM user WHERE id = ?", (user_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    return dict(row)


# ---------------------------------------------------------------------------
# 注册 / 登录
# ---------------------------------------------------------------------------

class RegisterIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


@router.post("/register", status_code=201)
def register(body: RegisterIn):
    username = body.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    password_hash = hash_password(body.password)
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (username, password_hash),
            )
            user_id = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="用户名已存在")
    token = create_token(user_id, username)
    return {"id": user_id, "username": username, "token": token}


@router.post("/login")
def login(body: LoginIn):
    username = body.username.strip()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash FROM user WHERE username = ?", (username,)
        ).fetchone()
    if row is None or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = create_token(row["id"], row["username"])
    return {"id": row["id"], "username": row["username"], "token": token}


# ---------------------------------------------------------------------------
# Google OAuth（authorization code 模式，未配置时 501）
# ---------------------------------------------------------------------------

def _oauth_configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


@router.get("/oauth/google")
def oauth_google_start():
    """跳转到 Google 授权页。未配置 GOOGLE_CLIENT_ID/SECRET 时返回 501。"""
    if not _oauth_configured():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google OAuth 未启用：请设置 GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET "
                "环境变量。第一期请使用用户名密码注册登录（POST /api/auth/register）。"
            ),
        )
    state = secrets.token_urlsafe(32)
    params = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": config.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "online",
        "state": state,
    }
    return RedirectResponse(url=f"{config.GOOGLE_AUTH_URL}?{urlencode(params)}")


@router.get("/oauth/google/callback")
async def oauth_google_callback(code: str, state: Optional[str] = None):
    """Google 授权回调：换 token -> 取用户信息 -> 建号/登录 -> 返回 JWT。"""
    if not _oauth_configured():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google OAuth 未配置（GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET 为空）。"
                "第一期请使用用户名密码登录。"
            ),
        )
    token_data = {
        "code": code,
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": config.GOOGLE_REDIRECT_URI,
        "grant_type": "authorization_code",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_resp = await client.post(config.GOOGLE_TOKEN_URL, data=token_data)
            token_resp.raise_for_status()
            access_token = token_resp.json()["access_token"]
            user_resp = await client.get(
                config.GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            user_resp.raise_for_status()
            info = user_resp.json()
    except Exception as exc:  # 网络 / 上游错误统一归为 502
        raise HTTPException(status_code=502, detail=f"Google OAuth 换取用户信息失败: {exc}")

    google_sub = str(info.get("id") or info.get("sub") or "")
    email = info.get("email") or ""
    if not google_sub:
        raise HTTPException(status_code=502, detail="Google 未返回用户标识")
    username = email.split("@")[0] or f"google_{google_sub[:8]}"

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username FROM user WHERE google_sub = ?", (google_sub,)
        ).fetchone()
        if row is None:
            base, suffix = username, 1
            while conn.execute(
                "SELECT 1 FROM user WHERE username = ?", (base,)
            ).fetchone():
                base = f"{username}_{suffix}"
                suffix += 1
            cur = conn.execute(
                "INSERT INTO user (username, password_hash, email, google_sub) "
                "VALUES (?, ?, ?, ?)",
                (base, hash_password(secrets.token_urlsafe(24)), email, google_sub),
            )
            user_id, username = cur.lastrowid, base
        else:
            user_id, username = row["id"], row["username"]

    token = create_token(user_id, username)
    return {"id": user_id, "username": username, "token": token}


# ---------------------------------------------------------------------------
# 当前用户
# ---------------------------------------------------------------------------

@user_router.get("/me")
def user_me(user: dict = Depends(get_current_user)):
    return user
