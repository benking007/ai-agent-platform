"""Read-only owner-scoped projection of channel watches; no channel side effects."""

from __future__ import annotations

import hashlib
import logging
import os
from collections import Counter
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request

from . import channel_identity
from .auth import get_current_user
from .db import get_conn

logger = logging.getLogger("myfund.channel_task_visibility")
TZ = ZoneInfo("Asia/Shanghai")


def reject_channel_task_write(
    request: Request, _user: Annotated[dict, Depends(get_current_user)]
) -> None:
    """Run before int path validation without changing existing task handlers."""
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and str(
        request.path_params.get("task_id", "")
    ).startswith("ext:"):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CHANNEL_TASK_READONLY",
                "message": "渠道任务仅可查看，请回原对话操作",
            },
        )


def _enabled() -> bool:
    return os.environ.get("MYFUND_CHANNEL_TASK_VISIBILITY", "off").strip().lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


def _masked(install_id: str) -> str:
    return "ins#" + hashlib.sha256(install_id.encode("utf-8")).hexdigest()[:6] + "…"


def _time(value: str | None) -> str | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        # Do not emit malformed historical values or log raw database contents.
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TZ)
    return stamp.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _project_watch(row, install, used: int, today: str) -> dict:
    """盯盘资源。描述「由盯盘宝创建」只出现在真实盯盘行上。"""
    notify_type = row["notify_type"]
    if notify_type not in {"dingtalk", "feishu", "qq"}:
        notify_type = None
    return {
        "id": f"ext:{row['watch_id']}",
        "source": "channel",
        "readonly": True,
        "name": f"{row['symbol']} {row['condition_text']}",
        "description": row["note"] or "由盯盘宝创建",
        "symbols": [row["symbol"]],
        "schedule_type": "interval",
        "schedule_value": f"{row['interval_sec']}s",
        "timezone": "Asia/Shanghai",
        "enabled": row["status"] == "enabled",
        "status": "active" if row["status"] == "enabled" else "paused",
        "notify_channel": notify_type,
        "notify_configured": notify_type is not None,
        "prompt": "",
        "executing": False,
        "channel": {
            "watch_id": row["watch_id"],
            "market": row["market"],
            "condition_kind": row["condition_kind"],
            "condition_text": row["condition_text"],
            "interval_sec": row["interval_sec"],
            "notify_type": notify_type,
            "last_checked_at": _time(row["last_checked_at"]),
            "last_hit_at": _time(row["last_hit_at"]),
            "hit_count": row["hit_count"],
            "notify_count_today": (
                row["notify_count_today"] if row["notify_date"] == today else 0
            ),
            "install": {
                "install_masked": _masked(install["install_id"]),
                "display_name": install["display_name"],
                "status": install["status"],
            },
            "quota": {"used": used, "limit": row["quota_watch"]},
            "created_at": _time(row["created_at"]),
        },
    }


def _watch_resources(conn, installs: dict, install_ids: list[str]) -> list[dict]:
    if not install_ids:
        return []
    placeholders = ", ".join("?" for _ in install_ids)
    rows = conn.execute(
        "SELECT w.watch_id, i.install_id, w.symbol, w.market, w.condition_text, "
        "JSON_UNQUOTE(JSON_EXTRACT(w.condition_json, '$.type')) AS condition_kind, "
        "JSON_UNQUOTE(JSON_EXTRACT(w.notify_json, '$.type')) AS notify_type, "
        "w.status, w.interval_sec, w.note, w.last_checked_at, w.last_hit_at, w.hit_count, "
        "w.notify_count_today, w.notify_date, w.created_at, p.quota_watch "
        "FROM ext_watch w "
        # Both columns are VARCHAR: preserve the channel store's legacy collation,
        # but group usage and enforce exact claim ownership by the canonical install.
        "JOIN ext_install i ON i.install_id = w.install_id "
        "LEFT JOIN ext_watch_install p ON p.install_id = w.install_id "
        f"WHERE w.install_id IN ({placeholders}) AND w.status <> 'deleted'",
        install_ids,
    ).fetchall()
    used = Counter(r["install_id"] for r in rows)
    today = datetime.now(TZ).date().isoformat()
    return [
        _project_watch(r, installs[r["install_id"]], used[r["install_id"]], today)
        for r in rows
        if r["install_id"] in installs
    ]


# 按资源类型投影。盯盘是第一种资源。股票分析没有站内任务，不要塞进这里。
RESOURCE_PROJECTORS = (("watch", _watch_resources),)


def _items(conn, owner_user_id: int) -> tuple[list[dict], int]:
    # Resolve binary claim keys first, then bind text IDs to VARCHAR queries.
    claims = conn.execute(
        "SELECT install_id FROM ext_install_claim WHERE owner_user_id = ?",
        (owner_user_id,),
    ).fetchall()
    install_ids = [
        r[0].decode("utf-8") if isinstance(r[0], bytes) else r[0] for r in claims
    ]
    if not install_ids:
        return [], 0
    placeholders = ", ".join("?" for _ in install_ids)
    installs = {
        r["install_id"]: r
        for r in conn.execute(
            "SELECT install_id, display_name, status FROM ext_install "
            f"WHERE install_id IN ({placeholders}) AND status = 'active'",
            install_ids,
        ).fetchall()
        if r["install_id"] in install_ids
    }
    items = []
    for _resource_type, project in RESOURCE_PROJECTORS:
        items.extend(project(conn, installs, install_ids))
    return (
        sorted(
            items,
            key=lambda item: (item["channel"]["created_at"] or "", item["id"]),
            reverse=True,
        ),
        len(claims),
    )


def read_channel_tasks(
    owner_user_id: int, *, watch_id: str | None = None, install: str | None = None
) -> dict:
    """Return a list envelope or detail, with identical missing/foreign semantics."""
    enabled = _enabled()
    action = "detail" if watch_id is not None else "list"
    audit = {
        "route": "/api/automations/channel/{watch_id}"
        if watch_id is not None
        else "/api/automations/channel",
        "action": action,
        "owner_user_id": owner_user_id,
        "channel_enabled": enabled,
        "timestamp": datetime.now(TZ).isoformat(timespec="seconds"),
    }
    try:
        result = _read(owner_user_id, enabled, watch_id, install)
    except HTTPException as exc:
        logger.info(
            "channel_task_visibility", extra={**audit, "result": str(exc.status_code)}
        )
        raise
    # Only log identifiers taken from the safe projection, never raw request IDs.
    items = result["items"] if watch_id is None else [result]
    logger.info("channel_task_visibility", extra={**audit, "result": "ok"})
    for item in items:
        logger.info(
            "channel_task_visibility_item",
            extra={
                **audit,
                "result": "ok",
                "watch_id": item["channel"]["watch_id"],
                "install_masked": item["channel"]["install"]["install_masked"],
            },
        )
    return result


def _not_found() -> None:
    raise HTTPException(
        status_code=404,
        detail={
            "code": "CHANNEL_WATCH_NOT_FOUND",
            "message": "渠道任务不存在",
        },
    )


def _read(owner_user_id: int, enabled: bool, watch_id: str | None, install: str | None):
    empty = {"items": [], "meta": {"unclaimed_installs": 0, "claimed_installs": 0}}
    if not enabled:
        if watch_id is not None:
            _not_found()
        return empty
    if not channel_identity.enabled():
        raise HTTPException(
            status_code=503,
            detail={
                "code": "CHANNEL_IDENTITY_DISABLED",
                "message": "渠道身份认领尚未启用",
            },
        )
    with get_conn() as conn:
        owner = conn.execute(
            "SELECT enabled, account_kind FROM `user` WHERE id = ?",
            (owner_user_id,),
        ).fetchone()
        if owner is None or not owner["enabled"] or owner["account_kind"] != "local":
            if watch_id is None:
                return empty
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "OWNER_UNAVAILABLE",
                    "message": "请使用有效的站内真人账号查看",
                },
            )
        items, claimed = _items(conn, owner_user_id)
        if watch_id is not None:
            for item in items:
                if item["channel"]["watch_id"] == watch_id:
                    return item
            _not_found()
        # Global unclaimed count, not an inferred relationship to this owner.
        # Explicit binary comparison keeps claim semantics without a mixed-type JOIN.
        unclaimed = conn.execute(
            "SELECT COUNT(*) FROM ext_install i WHERE NOT EXISTS "
            "(SELECT 1 FROM ext_install_claim c "
            "WHERE c.install_id = CAST(i.install_id AS BINARY))"
        ).fetchone()[0]
    if install is not None:
        items = [
            i for i in items if i["channel"]["install"]["install_masked"] == install
        ]
    return {
        "items": items,
        "meta": {"unclaimed_installs": int(unclaimed), "claimed_installs": claimed},
    }
