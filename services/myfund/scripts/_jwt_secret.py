# -*- coding: utf-8 -*-
"""Smoke 脚本读取 JWT 密钥：只从环境变量 / .env，禁止硬编码。"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def require_jwt_secret() -> str:
    secret = (
        os.environ.get("MYFUND_JWT_SECRET") or os.environ.get("JWT_SECRET") or ""
    ).strip()
    if secret:
        return secret
    env_path = Path(__file__).resolve().parent.parent / ".env"
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in {"MYFUND_JWT_SECRET", "JWT_SECRET"}:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if value:
            return value
    print("缺少 MYFUND_JWT_SECRET / JWT_SECRET 环境变量", file=sys.stderr)
    sys.exit(2)
