"""渠道安装内核：只保管 install_id、密钥摘要、状态和昵称。

不写盯盘配额，也不写 QQ/飞书绑定。那些列在 ext_watch_install。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .db import get_conn
from .schema_mysql import EXT_WATCH_INSTALL_MYSQL_DDL

TZ = ZoneInfo("Asia/Shanghai")
LEGACY_INSTALL_COLUMNS = (
    "quota_watch",
    "qq_app_id",
    "qq_secret_enc",
    "qq_user_openid",
    "qq_bind_task_id",
    "qq_bind_key",
    "fs_app_id",
    "fs_secret_enc",
    "fs_user_openid",
    "fs_bind_device_code",
)


def _error(code: str, detail: str, status: int = 422):
    from .ext_watch_store import WatchError

    raise WatchError(code, detail, status)


def now_text(now: datetime | None = None) -> str:
    return (now or datetime.now(TZ)).astimezone(TZ).isoformat(timespec="seconds")


def signature(key: str, ts: str, method: str, path: str, body: bytes) -> str:
    canonical = (
        f"{ts}\n{method.upper()}\n{path.split('?', 1)[0]}\n"
        f"{hashlib.sha256(body).hexdigest()}"
    )
    return base64.b64encode(
        hmac.new(key.encode(), canonical.encode(), hashlib.sha256).digest()
    ).decode()


def register_install(
    conn, install_id: str, secret_hash: str, display_name: str | None
) -> dict:
    """插入或复核一条安装。不创建盯盘配额行。"""
    conn.execute(
        "INSERT INTO ext_install (install_id, secret_hash, display_name, created_at) "
        "VALUES (?, ?, ?, ?) ON DUPLICATE KEY UPDATE install_id = install_id",
        (install_id, secret_hash, display_name, now_text()),
    )
    row = conn.execute(
        "SELECT install_id, secret_hash, display_name, status FROM ext_install "
        "WHERE install_id = ? FOR UPDATE",
        (install_id,),
    ).fetchone()
    if not hmac.compare_digest(row["secret_hash"], secret_hash):
        _error("INSTALL_CONFLICT", "安装标识已使用其他凭证注册", 409)
    return {
        "install_id": row["install_id"],
        "display_name": row["display_name"],
        "status": row["status"],
    }


def require_install(headers: Any, method: str, path: str, body: bytes) -> str:
    """路由依赖：校验安装签名并返回 install_id。失败抛 WatchError。"""
    return authenticate(headers, method, path, body)


def authenticate(headers: Any, method: str, path: str, body: bytes) -> str:
    install_id = headers.get("x-install-id", "")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT secret_hash, status FROM ext_install WHERE install_id = ?",
            (install_id,),
        ).fetchone()
        if row is None or row["status"] != "active":
            _error("UNKNOWN_INSTALL", "安装凭证不存在或已停用", 401)
        ts = headers.get("x-install-ts", "")
        try:
            expired = abs(time.time() - int(ts)) > 300
        except (ValueError, TypeError):
            from .ext_watch_store import WatchError

            raise WatchError("INVALID_SIGN", "签名格式错误", 401) from None
        if expired:
            _error("SIGN_EXPIRED", "签名已过期，请检查系统时间", 401)
        expected = signature(row["secret_hash"], ts, method, path, body)
        supplied = headers.get("x-install-sign", "")
        if not hmac.compare_digest(expected.encode(), supplied.encode()):
            _error("INVALID_SIGN", "签名验证失败", 401)
        conn.execute(
            "UPDATE ext_install SET last_seen_at = ? WHERE install_id = ?",
            (now_text(), install_id),
        )
    return install_id


def migrate_legacy_install_columns(conn) -> None:
    """旧测试库若仍把配额和绑定放在 ext_install 上，搬到盯盘表后删列。"""
    conn.executescript_native(EXT_WATCH_INSTALL_MYSQL_DDL)
    columns = {row[0] for row in conn.execute("SHOW COLUMNS FROM ext_install")}
    present = [name for name in LEGACY_INSTALL_COLUMNS if name in columns]
    if not present:
        return
    quota_sql = "quota_watch" if "quota_watch" in columns else "10"
    connect_sql = ", ".join(
        name if name in columns else "NULL"
        for name in LEGACY_INSTALL_COLUMNS
        if name != "quota_watch"
    )
    conn.execute(
        "INSERT INTO ext_watch_install (install_id, quota_watch, "
        + ", ".join(name for name in LEGACY_INSTALL_COLUMNS if name != "quota_watch")
        + f") SELECT install_id, {quota_sql}, {connect_sql} FROM ext_install "
        "ON DUPLICATE KEY UPDATE install_id = VALUES(install_id)"
    )
    conn.execute(
        "ALTER TABLE ext_install "
        + ", ".join(f"DROP COLUMN {name}" for name in present)
    )
