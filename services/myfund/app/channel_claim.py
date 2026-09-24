"""Step B: installation ownership only; no grants, billing or user merging.

ext_install_claim is the single source of ownership for every client_ref, including
future children. Resolve it by joining ext_channel_identity on install_id. All
claim transactions lock the installation before the code; code generation locks
the owner. Failed claim attempts consume a separate, committed DB rate budget.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from . import channel_identity
from .db import get_conn
from .ext_watch_store import WatchError

CODE_TTL = 600
RATE_WINDOW = 600
REUSE_DELAY = timedelta(days=1)


def require_enabled() -> None:
    if not channel_identity.enabled():
        raise WatchError("CHANNEL_IDENTITY_DISABLED", "渠道身份认领尚未启用", 503)


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def timestamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def rate_limit(budgets: list[tuple[str, str, int]]) -> None:
    """DB budgets survive worker restarts; deterministic lock order avoids cycles.

    Keys contain only a digest, never a raw IP or code. The window starts at the
    first accepted attempt; rejected attempts do not extend it. No XFF parsing.
    """
    require_enabled()
    now = int(time.time())
    keys = sorted(
        (hashlib.sha256(f"{scope}:{key}".encode()).hexdigest(), limit)
        for scope, key, limit in budgets
    )
    with get_conn() as conn:
        updates = []
        for key, limit in keys:
            conn.execute(
                "INSERT INTO ext_claim_rate (bucket_key, window_start, attempts) "
                "VALUES (?, ?, 0) ON DUPLICATE KEY UPDATE bucket_key = bucket_key",
                (key, now),
            )
            row = conn.execute(
                "SELECT window_start, attempts FROM ext_claim_rate "
                "WHERE bucket_key = ? FOR UPDATE",
                (key,),
            ).fetchone()
            start, count = int(row[0]), int(row[1])
            if now >= start + RATE_WINDOW:
                start, count = now, 0
            if count >= limit:
                raise WatchError("RATE_LIMITED", "操作过于频繁，请十分钟后再试", 429)
            updates.append((start, count + 1, key))
        for values in updates:
            conn.execute(
                "UPDATE ext_claim_rate SET window_start = ?, attempts = ? "
                "WHERE bucket_key = ?",
                values,
            )


def _owner(conn, user_id: int, *, lock: bool = False) -> None:
    row = conn.execute(
        "SELECT enabled, account_kind FROM `user` WHERE id = ?"
        + (" FOR UPDATE" if lock else ""),
        (user_id,),
    ).fetchone()
    if row is None or not row["enabled"] or row["account_kind"] != "local":
        raise WatchError("OWNER_UNAVAILABLE", "请使用有效的站内真人账号认领", 403)


def generate_code(owner_user_id: int, ip: str) -> dict:
    require_enabled()
    rate_limit([("issue-user", str(owner_user_id), 3), ("issue-ip", ip, 20)])
    with get_conn() as conn:
        _owner(conn, owner_user_id, lock=True)
        now = utc_now()
        created, expires = timestamp(now), timestamp(now + timedelta(seconds=CODE_TTL))
        for _ in range(20):
            code = f"{secrets.randbelow(1_000_000):06d}"
            digest = code_hash(code)
            inserted = conn.execute(
                "INSERT IGNORE INTO ext_claim_code "
                "(code_hash, owner_user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (digest, owner_user_id, created, expires),
            ).rowcount
            if not inserted:
                # Reserve each number until at least a day after expiry. Reuse
                # only this candidate, avoiding scans/locks across other owners.
                inserted = conn.execute(
                    "UPDATE ext_claim_code SET owner_user_id = ?, created_at = ?, "
                    "expires_at = ?, used_at = NULL, used_install_id = NULL, "
                    "revoked_at = NULL WHERE code_hash = ? AND expires_at < ?",
                    (
                        owner_user_id,
                        created,
                        expires,
                        digest,
                        timestamp(now - REUSE_DELAY),
                    ),
                ).rowcount
            if inserted:
                break
        else:
            raise WatchError("CODE_UNAVAILABLE", "配对码暂时无法生成，请稍后重试", 503)
        conn.execute(
            "UPDATE ext_claim_code SET revoked_at = ? WHERE owner_user_id = ? "
            "AND code_hash <> ? AND used_at IS NULL AND revoked_at IS NULL",
            (created, owner_user_id, digest),
        )
    # The plaintext is returned once, never persisted or logged.
    return {
        "code": code,
        "expires_at": expires.replace(" ", "T") + "Z",
        "expires_in": CODE_TTL,
    }


def claim(install_id: str, data: dict, ip: str) -> dict:
    require_enabled()
    rate_limit(
        [
            # ext_install has legacy case-insensitive lookup. Fold only the
            # rate key so casing cannot multiply budgets; identity is unchanged.
            ("claim-install", install_id.lower(), 10),
            ("claim-ip", ip, 30),
            ("claim-global", "all", 300),
        ]
    )
    code = data.get("code")
    if (
        set(data) != {"code"}
        or not isinstance(code, str)
        or not re.fullmatch(r"[0-9]{6}", code)
    ):
        raise WatchError("INVALID_CODE", "请输入六位数字配对码", 400)
    with get_conn() as conn:
        install = conn.execute(
            "SELECT install_id, display_name, status FROM ext_install "
            "WHERE install_id = ? FOR UPDATE",
            (install_id,),
        ).fetchone()
        if install is None or install["status"] != "active":
            raise WatchError("UNKNOWN_INSTALL", "安装凭证不存在或已停用", 401)
        # Use the persisted identifier, even if legacy install collation matched
        # differently cased credentials. Never anchor a claim on client_ref.
        install_id = install["install_id"]
        row = conn.execute(
            "SELECT * FROM ext_claim_code WHERE code_hash = ? FOR UPDATE",
            (code_hash(code),),
        ).fetchone()
        if row is None or row["revoked_at"] is not None:
            raise WatchError("INVALID_CODE", "配对码无效，请重新生成", 400)
        now = timestamp(utc_now())
        if row["expires_at"] <= now:
            raise WatchError("CODE_EXPIRED", "配对码已过期，请重新生成", 400)
        if row["used_at"] is not None and row["used_install_id"] != install_id:
            raise WatchError("CODE_USED", "配对码已使用，请重新生成", 409)
        owner_user_id = int(row["owner_user_id"])
        _owner(conn, owner_user_id)
        existing = conn.execute(
            "SELECT owner_user_id, claimed_at FROM ext_install_claim "
            "WHERE install_id = ? FOR UPDATE",
            (install_id,),
        ).fetchone()
        if existing is not None and int(existing["owner_user_id"]) != owner_user_id:
            raise WatchError("ALREADY_CLAIMED", "该安装已被其他站内账号认领", 409)
        if row["used_at"] is not None and existing is None:
            raise WatchError("CODE_USED", "配对码已使用，请重新生成", 409)
        claimed_at = existing["claimed_at"] if existing else now
        if existing is None:
            # An install registered while Step A was off may not have a root yet.
            channel_identity.ensure_channel_identity(
                conn, install_id, display_name=install["display_name"]
            )
            conn.execute(
                "INSERT INTO ext_install_claim (install_id, owner_user_id, claimed_at) "
                "VALUES (?, ?, ?)",
                (install_id, owner_user_id, claimed_at),
            )
        if row["used_at"] is None:
            conn.execute(
                "UPDATE ext_claim_code SET used_at = ?, used_install_id = ? WHERE code_hash = ?",
                (now, install_id, row["code_hash"]),
            )
    return {
        "install_id": install_id,
        "owner_user_id": owner_user_id,
        "claimed_at": claimed_at.replace(" ", "T") + "Z",
        "idempotent": existing is not None,
    }
