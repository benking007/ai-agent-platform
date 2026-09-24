"""盯盘宝独立存储；事务隔离配额、幂等键和通知额度。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import time
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from . import channel_identity
from .asset_identity import resolve_asset_identity
from .db import get_conn
from .secret_store import decrypt_secret, encrypt_secret

TZ = ZoneInfo("Asia/Shanghai")

CONNECT_COLUMNS = {
    "qq": (
        "qq_app_id",
        "qq_secret_enc",
        "qq_user_openid",
        "qq_bind_task_id",
        "qq_bind_key",
    ),
    "feishu": ("fs_app_id", "fs_secret_enc", "fs_user_openid", "fs_bind_device_code"),
}


def connect_platform(platform: Any) -> str:
    if not isinstance(platform, str) or platform not in CONNECT_COLUMNS:
        raise WatchError("INVALID_REQUEST", "platform 须为 qq 或 feishu")
    return platform


def read_connection(install_id: str, platform: str) -> dict:
    columns = CONNECT_COLUMNS[connect_platform(platform)]
    with get_conn() as conn:
        row = conn.execute(
            f"SELECT {', '.join(columns)} FROM ext_install WHERE install_id = ?",
            (install_id,),
        ).fetchone()
    if row is None:
        raise WatchError("UNKNOWN_INSTALL", "安装凭证不存在", 401)
    return dict(row)


def write_connection(
    install_id: str, platform: str, values: dict, *, expected: dict | None = None
) -> bool:
    """Replace one channel atomically; stale polls cannot resurrect removed bindings.

    values contains plaintext secrets; expected is the encrypted read snapshot.
    """
    columns = CONNECT_COLUMNS[connect_platform(platform)]
    if values.keys() - set(columns):
        raise ValueError("Unexpected connection fields")
    encoded = {
        col: encrypt_secret(values[col])
        if values.get(col) is not None
        and col.endswith(("_enc", "_key", "_device_code"))
        else values.get(col)
        for col in columns
    }
    where, params = "install_id = ?", [install_id]
    if expected is not None:
        for col in columns:
            where += f" AND {col} <=> ?"
            params.append(expected.get(col))
    with get_conn() as conn:
        return (
            conn.execute(
                "UPDATE ext_install SET "
                + ", ".join(f"{col} = ?" for col in columns)
                + " WHERE "
                + where,
                (*encoded.values(), *params),
            ).rowcount
            > 0
        )


def clear_connection(install_id: str, platform: str) -> None:
    write_connection(install_id, platform, {})


def connection_bound(row: Any, platform: str) -> bool:
    return all(row[col] for col in CONNECT_COLUMNS[connect_platform(platform)][:3])


def connection_credentials(install_id: str, platform: str) -> tuple[str, str, str]:
    row = read_connection(install_id, platform)
    require_connection(row, {"type": platform})
    app, secret, openid = CONNECT_COLUMNS[platform][:3]
    return row[app], decrypt_secret(row[secret]), row[openid]


def require_connection(install: Any, notify: dict) -> None:
    if set(notify) == {"type"} and notify["type"] in CONNECT_COLUMNS:
        platform = notify["type"]
        if not connection_bound(install, platform):
            raise WatchError(
                "CHANNEL_NOT_CONNECTED",
                f"渠道尚未绑定，请先运行 myfund-watch connect {platform}",
            )


class WatchError(Exception):
    def __init__(self, code: str, detail: str, status: int = 422):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def now_text(now: datetime | None = None) -> str:
    return (now or datetime.now(TZ)).astimezone(TZ).isoformat(timespec="seconds")


def parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def text_field(value: Any, name: str, maximum: int, nullable: bool = False) -> Any:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise WatchError("INVALID_REQUEST", f"{name} 格式或长度不合法")
    return value


def register(data: dict) -> dict:
    install_id = text_field(data.get("install_id"), "install_id", 40)
    if not re.fullmatch(r"ins_[A-Za-z0-9_-]+", install_id):
        raise WatchError("INVALID_REQUEST", "install_id 格式不合法")
    secret = text_field(data.get("secret"), "secret", 1024)
    display_name = text_field(data.get("display_name"), "display_name", 64, True)
    hashed = hashlib.sha256(secret.encode()).hexdigest()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO ext_install (install_id, secret_hash, display_name, created_at) "
            "VALUES (?, ?, ?, ?) ON DUPLICATE KEY UPDATE install_id = install_id",
            (install_id, hashed, display_name, now_text()),
        )
        row = conn.execute(
            "SELECT secret_hash, quota_watch FROM ext_install WHERE install_id = ? FOR UPDATE",
            (install_id,),
        ).fetchone()
        if not hmac.compare_digest(row["secret_hash"], hashed):
            raise WatchError("INSTALL_CONFLICT", "安装标识已使用其他凭证注册", 409)
        if channel_identity.enabled():
            # Registration has no client_ref. Read the persisted nickname so a
            # retry cannot replace the original installation's display name.
            nickname = conn.execute(
                "SELECT display_name FROM ext_install WHERE install_id = ?",
                (install_id,),
            ).fetchone()[0]
            channel_identity.ensure_channel_identity(
                conn, install_id, display_name=nickname
            )
        return {"install_id": install_id, "quota_watch": row["quota_watch"]}


def signature(key: str, ts: str, method: str, path: str, body: bytes) -> str:
    canonical = f"{ts}\n{method.upper()}\n{path.split('?', 1)[0]}\n{hashlib.sha256(body).hexdigest()}"
    return base64.b64encode(
        hmac.new(key.encode(), canonical.encode(), hashlib.sha256).digest()
    ).decode()


def authenticate(headers: Any, method: str, path: str, body: bytes) -> str:
    install_id = headers.get("x-install-id", "")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT secret_hash, status FROM ext_install WHERE install_id = ?",
            (install_id,),
        ).fetchone()
        if row is None or row["status"] != "active":
            raise WatchError("UNKNOWN_INSTALL", "安装凭证不存在或已停用", 401)
        ts = headers.get("x-install-ts", "")
        try:
            expired = abs(time.time() - int(ts)) > 300
        except (ValueError, TypeError):
            raise WatchError("INVALID_SIGN", "签名格式错误", 401) from None
        if expired:
            raise WatchError("SIGN_EXPIRED", "签名已过期，请检查系统时间", 401)
        expected = signature(row["secret_hash"], ts, method, path, body)
        supplied = headers.get("x-install-sign", "")
        if not hmac.compare_digest(expected.encode(), supplied.encode()):
            raise WatchError("INVALID_SIGN", "签名验证失败", 401)
        conn.execute(
            "UPDATE ext_install SET last_seen_at = ? WHERE install_id = ?",
            (now_text(), install_id),
        )
    return install_id


def finite_number(value: Any) -> bool:
    try:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    except OverflowError:
        return False


def validate_condition(value: Any) -> dict:
    valid = isinstance(value, dict)
    if valid:
        kind = value.get("type")
        if kind in ("price_below", "price_above"):
            valid = finite_number(value.get("value")) and value["value"] > 0
        elif kind == "price_between":
            valid = (
                finite_number(value.get("low"))
                and finite_number(value.get("high"))
                and 0 < value["low"] <= value["high"]
            )
        elif kind == "change_pct":
            valid = (
                value.get("op") in ("<", "<=", ">", ">=", "==", "!=")
                and finite_number(value.get("value"))
                and value.get("window", "1d") == "1d"
            )
        else:
            valid = False
    if not valid:
        raise WatchError(
            "INVALID_CONDITION", "条件不合法；支持价格阈值、区间及 1d 涨跌幅"
        )
    return dict(value, window="1d") if value["type"] == "change_pct" else value


def validate_notify(value: Any) -> dict:
    if not isinstance(value, dict) or value.get("type") not in (
        "dingtalk",
        "feishu",
        "qq",
    ):
        raise WatchError("INVALID_NOTIFY", "通知渠道不合法")
    if value["type"] in CONNECT_COLUMNS and set(value) == {"type"}:
        return dict(value)
    if value["type"] == "qq":
        if any(
            type(value.get(key)) is not int or value[key] <= 0
            for key in ("user_id", "channel_id")
        ):
            raise WatchError(
                "INVALID_NOTIFY", "QQ 通知的 user_id 和 channel_id 须为正整数"
            )
        return {key: value[key] for key in ("type", "user_id", "channel_id")}
    try:
        url = value.get("webhook", "")
        parsed = urlsplit(url)
        valid = (
            isinstance(url, str)
            and len(url) <= 4096
            and parsed.scheme == "https"
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
        )
        if value["type"] == "dingtalk":
            valid = valid and (
                parsed.hostname == "oapi.dingtalk.com"
                and parsed.path == "/robot/send"
                and bool(parse_qs(parsed.query).get("access_token"))
            )
        else:
            valid = valid and (
                parsed.hostname == "open.feishu.cn"
                and parsed.path.startswith("/open-apis/bot/v2/hook/")
                and bool(parsed.path.removeprefix("/open-apis/bot/v2/hook/"))
            )
        secret = value.get("secret", "")
        valid = valid and isinstance(secret, str) and len(secret) <= 1024
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise WatchError("INVALID_NOTIFY", "请使用对应渠道的官方 HTTPS 机器人地址")
    return {k: value[k] for k in ("type", "webhook", "secret") if k in value}


def validate_interval(value: Any) -> int:
    if type(value) is not int or not 60 <= value <= 86400:
        raise WatchError("INVALID_INTERVAL", "检查间隔须为 60～86400 秒的整数")
    return value


def watch_object(row: Any) -> dict:
    result = dict(row)
    for source, target in (("condition_json", "condition"), ("notify_json", "notify")):
        value = result.pop(source)
        result[target] = json.loads(value) if isinstance(value, str) else value
    return result


def _watch(conn: Any, install_id: str, watch_id: str, lock: bool = False) -> dict:
    row = conn.execute(
        "SELECT * FROM ext_watch WHERE install_id = ? AND watch_id = ?"
        + (" FOR UPDATE" if lock else ""),
        (install_id, watch_id),
    ).fetchone()
    if row is None:
        raise WatchError("WATCH_NOT_FOUND", "未找到盯盘记录", 404)
    return watch_object(row)


def create_watch(install_id: str, data: dict) -> dict:
    client_ref = text_field(data.get("client_ref"), "client_ref", 64, True)
    with get_conn() as conn:
        # The install row serializes concurrent creates, including quota checks.
        install = conn.execute(
            "SELECT * FROM ext_install WHERE install_id = ? FOR UPDATE",
            (install_id,),
        ).fetchone()
        if client_ref is not None:
            existing = conn.execute(
                "SELECT * FROM ext_watch WHERE install_id = ? AND client_ref = ?",
                (install_id, client_ref),
            ).fetchone()
            if existing is not None:
                if channel_identity.enabled():
                    # Use the persisted ref: the legacy watch key's collation
                    # may match a differently cased request. Also backfill old watches.
                    channel_identity.ensure_channel_identity(
                        conn,
                        install_id,
                        existing["client_ref"],
                        install["display_name"],
                    )
                return dict(watch_object(existing), idempotent=True)
        count = conn.execute(
            "SELECT COUNT(*) FROM ext_watch WHERE install_id = ? AND status != 'deleted'",
            (install_id,),
        ).fetchone()[0]
        if count >= install["quota_watch"]:
            raise WatchError("WATCH_QUOTA_EXCEEDED", "盯盘数量已达上限", 403)
        symbol = text_field(data.get("symbol"), "symbol", 32)
        market = data.get("market", "A")
        if market not in ("A", "HK", "US"):
            raise WatchError("INVALID_REQUEST", "market 须为 A、HK 或 US")
        try:
            identity = resolve_asset_identity(
                symbol, asset_kind="equity", market="CN" if market == "A" else market
            )
            if not identity.output("realtime"):
                raise ValueError
        except ValueError:
            raise WatchError("INVALID_REQUEST", "证券代码不合法") from None
        condition = validate_condition(data.get("condition"))
        default = install["notify_default"]
        if isinstance(default, str):
            default = json.loads(default)
        notify = validate_notify(data.get("notify", default))
        require_connection(install, notify)
        label = text_field(data.get("condition_text"), "condition_text", 255)
        interval = validate_interval(data.get("interval_sec", 300))
        note = text_field(data.get("note"), "note", 255, True)
        watch_id, stamp = "w_" + secrets.token_hex(12), now_text()
        conn.execute(
            "INSERT INTO ext_watch (watch_id, install_id, client_ref, symbol, market, "
            "condition_json, condition_text, notify_json, interval_sec, note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                watch_id,
                install_id,
                client_ref,
                symbol,
                market,
                dumps(condition),
                label,
                dumps(notify),
                interval,
                note,
                stamp,
                stamp,
            ),
        )
        if channel_identity.enabled():
            channel_identity.ensure_channel_identity(
                conn, install_id, client_ref, install["display_name"]
            )
        return _watch(conn, install_id, watch_id)


def list_watches(install_id: str, include_deleted: bool = False) -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM ext_watch WHERE install_id = ?"
            + ("" if include_deleted else " AND status != 'deleted'")
            + " ORDER BY created_at, watch_id",
            (install_id,),
        ).fetchall()
    return {"items": [watch_object(row) for row in rows]}


def get_watch(install_id: str, watch_id: str) -> dict:
    with get_conn() as conn:
        return _watch(conn, install_id, watch_id)


def update_watch(
    install_id: str, watch_id: str, data: dict, delete: bool = False
) -> dict:
    allowed = {
        "status",
        "condition",
        "condition_text",
        "notify",
        "interval_sec",
        "note",
    }
    if data.keys() - allowed:
        raise WatchError("INVALID_REQUEST", "包含不支持修改的字段")
    updates = {}
    for name, value in data.items():
        if name == "status":
            if value not in ("enabled", "paused"):
                raise WatchError("INVALID_REQUEST", "状态仅支持 enabled 或 paused")
        elif name == "condition":
            value, name = dumps(validate_condition(value)), "condition_json"
        elif name == "notify":
            value, name = dumps(validate_notify(value)), "notify_json"
        elif name == "interval_sec":
            value = validate_interval(value)
        else:
            value = text_field(value, name, 255, name == "note")
        updates[name] = value
    if delete:
        updates["status"] = "deleted"
    with get_conn() as conn:
        install = conn.execute(
            "SELECT * FROM ext_install WHERE install_id = ? FOR UPDATE", (install_id,)
        ).fetchone()
        watch = _watch(conn, install_id, watch_id, lock=True)
        if watch["status"] == "deleted":
            if delete:
                return watch
            raise WatchError("WATCH_DELETED", "已删除的盯盘不能修改或恢复", 409)
        if not delete:
            require_connection(
                install,
                json.loads(updates["notify_json"])
                if "notify_json" in updates
                else watch["notify"],
            )
        updates["updated_at"] = now_text()
        conn.execute(
            "UPDATE ext_watch SET "
            + ", ".join(f"{key} = ?" for key in updates)
            + " WHERE install_id = ? AND watch_id = ?",
            (*updates.values(), install_id, watch_id),
        )
        return _watch(conn, install_id, watch_id)


def list_events(
    install_id: str,
    since: str | None = None,
    limit: int = 50,
    watch_id: str | None = None,
) -> dict:
    try:
        start = (
            now_text(parse_time(since))
            if since
            else now_text(datetime.now(TZ) - timedelta(days=1))
        )
    except (TypeError, ValueError):
        raise WatchError("INVALID_REQUEST", "since 须为 ISO8601 时间") from None
    if type(limit) is not int or not 1 <= limit <= 500:
        raise WatchError("INVALID_REQUEST", "limit 须为 1～500")
    args: list[Any] = [install_id, start]
    query = "SELECT * FROM ext_watch_event WHERE install_id = ? AND checked_at >= ?"
    if watch_id is not None:
        query += " AND watch_id = ?"
        args.append(watch_id)
    with get_conn() as conn:
        rows = conn.execute(
            query + " ORDER BY checked_at DESC, id DESC LIMIT ?", (*args, limit)
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        payload = item.pop("payload_json")
        item["payload"] = json.loads(payload) if isinstance(payload, str) else payload
        items.append(item)
    return {"items": items}


def due_watches(now: datetime, limit: int = 50) -> list[dict]:
    # All stored times have the same +08:00 format; SQL performs interval arithmetic.
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT w.* FROM ext_watch w JOIN ext_install i ON i.install_id = w.install_id "
            "WHERE w.status = 'enabled' AND i.status = 'active' AND "
            "(w.last_checked_at IS NULL OR "
            "DATE_ADD(STR_TO_DATE(LEFT(w.last_checked_at, 19), '%Y-%m-%dT%H:%i:%s'), "
            "INTERVAL w.interval_sec SECOND) <= ?) "
            "ORDER BY w.last_checked_at, w.watch_id LIMIT ?",
            (now.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"), limit),
        ).fetchall()
    return [watch_object(row) for row in rows]


def record_check(
    watch: dict, now: datetime, result: str, payload: dict
) -> tuple[int | None, bool]:
    """Commit event and reserve one notification attempt before network I/O.

    last_hit_at records every hit, including fatigue-suppressed hits (§6).
    Failed sends consume one attempt too, so provider failures cannot bypass limits.
    """
    stamp, today = now_text(now), now.astimezone(TZ).date().isoformat()
    with get_conn() as conn:
        current = _watch(conn, watch["install_id"], watch["watch_id"], lock=True)
        if (
            current["status"] != "enabled"
            or current["updated_at"] != watch["updated_at"]
        ):
            return None, False
        # Reject a stale quote result when a concurrent edit happened within the same second.
        if any(
            current[k] != watch[k]
            for k in ("condition", "condition_text", "notify", "interval_sec")
        ):
            return None, False
        count = current["notify_count_today"] if current["notify_date"] == today else 0
        send = (
            result == "hit"
            and count < 5
            and (
                not current["last_hit_at"]
                or (now - parse_time(current["last_hit_at"])).total_seconds() >= 1800
            )
        )
        conn.execute(
            "UPDATE ext_watch SET last_checked_at = ?, notify_date = ?, notify_count_today = ?, "
            "last_hit_at = ?, hit_count = ? WHERE install_id = ? AND watch_id = ?",
            (
                stamp,
                today,
                count + int(send),
                stamp if result == "hit" else current["last_hit_at"],
                current["hit_count"] + int(result == "hit"),
                watch["install_id"],
                watch["watch_id"],
            ),
        )
        if result == "miss":
            return None, False
        event_id = conn.execute(
            "INSERT INTO ext_watch_event (watch_id, install_id, checked_at, result, payload_json, "
            "notify_result, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                watch["watch_id"],
                watch["install_id"],
                stamp,
                result,
                dumps(payload),
                "pending" if send else "skipped",
                stamp,
            ),
        ).lastrowid
    return int(event_id), send


def finish_notification(install_id: str, event_id: int, result: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE ext_watch_event SET notified = ?, notify_result = ? WHERE id = ? AND install_id = ?",
            (int(result == "ok"), result, event_id, install_id),
        )
