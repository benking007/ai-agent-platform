# -*- coding: utf-8 -*-
"""MyBot 自己的模型目录。

行落在同一张 ``model`` 表，但 ``catalog='mybot'``，别名是 ``mybot_flash`` /
``mybot_pro``。当前选用哪一个写在 ``mybot_model_pref``，不读 MyFund 的
``is_default``，也不走 ``resolve_default_backend``。

管理入口挂在 myfund 管理后台 ``/api/admin/mybot-models``，不另开站点。
同一上游 base_url / api_key 可以在首次种入时从对应 MyFund 行复制一次；
之后各改各的，改 MyFund 默认模型不会改 MyBot。
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from .db import _is_mysql_conn, get_conn, table_columns
from .model_routing import (
    ModelRoute,
    ModelRoutingConfigurationError,
    model_configuration,
)
from .mybot_model_policy import DEFAULT_OUTPUT_TOKENS, output_tokens_for_effort
from .templates import get_admin_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/mybot-models", tags=["mybot-models"])

CATALOG_MYBOT = "mybot"
CATALOG_MYFUND = "myfund"
MODEL_POLICY_MIGRATION = "20261030_mybot_model_policy.sql"

_INSERT_COLUMNS = (
    "key",
    "name",
    "backend",
    "provider",
    "base_url",
    "api_key",
    "timeout_sec",
    "max_tokens",
    "temperature",
    "top_p",
    "seed",
    "extra_config",
    "price_per_1k_input",
    "price_per_1k_output",
    "thinking_level",
    "step_reflect",
    "enabled",
    "sort_order",
    "is_default",
    "catalog",
)

_PREF_SQLITE = """
CREATE TABLE IF NOT EXISTS mybot_model_pref (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    selected_key TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_PREF_MYSQL = """
CREATE TABLE IF NOT EXISTS mybot_model_pref (
    id BIGINT NOT NULL,
    selected_key VARCHAR(64) NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


class MybotModelWrite(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=128)
    backend: str = Field(default="", max_length=128)
    provider: str = Field(default="deepseek", max_length=64)
    base_url: str = Field(default="", max_length=512)
    api_key: str = Field(default="", max_length=512)
    timeout_sec: float = Field(default=60, ge=1, le=600)
    enabled: bool = True
    thinking_level: str = Field(default="high", max_length=32)
    step_reflect: bool = True
    max_tokens: int | None = Field(default=DEFAULT_OUTPUT_TOKENS, ge=1, le=1_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    seed: int | None = Field(default=None, ge=-1, le=4_294_967_295)
    price_per_1k_input: float = Field(default=0.57, ge=0)
    price_per_1k_output: float = Field(default=2.30, ge=0)
    extra_config: str = Field(default="{}", max_length=4096)
    sort_order: int = 0

    @model_validator(mode="after")
    def effort_default_output(self):
        # An explicit cap (including null = resolve at runtime) is never changed.
        if "max_tokens" not in self.model_fields_set:
            self.max_tokens = output_tokens_for_effort(self.thinking_level)
        return self


class MybotModelPatch(BaseModel):
    key: str | None = Field(default=None, min_length=1, max_length=64)
    name: str | None = Field(default=None, max_length=128)
    backend: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=64)
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    timeout_sec: float | None = Field(default=None, ge=1, le=600)
    enabled: bool | None = None
    thinking_level: str | None = Field(default=None, max_length=32)
    step_reflect: bool | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    seed: int | None = Field(default=None, ge=-1, le=4_294_967_295)
    price_per_1k_input: float | None = Field(default=None, ge=0)
    price_per_1k_output: float | None = Field(default=None, ge=0)
    extra_config: str | None = Field(default=None, max_length=4096)
    sort_order: int | None = None


class MybotSelection(BaseModel):
    key: str = Field(min_length=1, max_length=64)


def mybot_spec() -> dict[str, Any]:
    payload = model_configuration()
    mybot = payload.get("mybot")
    if not isinstance(mybot, dict) or not isinstance(mybot.get("models"), list):
        raise ModelRoutingConfigurationError("模型配置缺少 mybot.models")
    routing = mybot.get("routing")
    if not isinstance(routing, dict) or not str(routing.get("fallback_default_key") or "").strip():
        raise ModelRoutingConfigurationError("模型配置缺少 mybot.routing.fallback_default_key")
    return mybot


def mybot_model_catalog() -> tuple[dict[str, Any], ...]:
    return tuple(dict(item) for item in mybot_spec()["models"] if isinstance(item, dict))


def fallback_mybot_key() -> str:
    return str(mybot_spec()["routing"]["fallback_default_key"]).strip()


def ensure_mybot_model_schema(conn) -> None:
    """旧库补 catalog / 偏好表。已有 MyFund 行默认 catalog=myfund。"""

    cols = table_columns(conn, "model") or set()
    if cols and "catalog" not in cols:
        if _is_mysql_conn(conn):
            from .db import _mysql_add_column_if_missing

            _mysql_add_column_if_missing(
                conn, "model", "catalog", "VARCHAR(16) NOT NULL DEFAULT 'myfund'"
            )
        else:
            conn.execute(
                "ALTER TABLE model ADD COLUMN catalog TEXT NOT NULL DEFAULT 'myfund'"
            )
    if _is_mysql_conn(conn):
        conn.execute(_PREF_MYSQL)
        from .db import _mysql_add_index_if_missing

        _mysql_add_index_if_missing(
            conn,
            "model",
            "idx_model_catalog",
            ("catalog", "enabled", "is_default"),
        )
        return
    conn.execute(_PREF_SQLITE)
    if table_columns(conn, "model"):
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_model_catalog "
                "ON model(catalog, enabled, is_default)"
            )
        except sqlite3.OperationalError:
            logger.debug("mybot catalog index skipped", exc_info=True)


def seed_mybot_models(conn) -> None:
    """幂等种入 MyBot 行。已存在的 key 不覆盖，避免改掉运维事后填的密钥。"""

    try:
        spec = mybot_spec()
    except ModelRoutingConfigurationError:
        logger.warning("mybot model seed skipped: config missing")
        return
    try:
        ensure_mybot_model_schema(conn)
    except Exception:  # noqa: BLE001 - 最小测试表没有 model 列时不挡 MyFund seed
        logger.debug("mybot model schema skipped", exc_info=True)
        return
    cols = table_columns(conn, "model") or set()
    if not set(_INSERT_COLUMNS).issubset(cols):
        logger.info("mybot model seed skipped: model table missing columns")
        return
    for item in spec["models"]:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not key:
            continue
        existing = conn.execute(
            "SELECT id, api_key FROM model WHERE `key` = ?",
            (key,),
        ).fetchone()
        if existing is not None:
            continue
        copied = _copy_source_connection(conn, str(item.get("source_key") or ""))
        api_key = str(copied.get("api_key") or "")
        backend = str(copied.get("backend") or item.get("backend") or key)
        provider = str(copied.get("provider") or item.get("provider") or "deepseek")
        if (
            key == "mybot_flash" and provider.strip().lower() == "deepseek"
            and backend == "deepseek-v4-flash" and _official_deepseek_url(copied.get("base_url") or item.get("base_url"))
        ):
            backend = "deepseek-flash"
        base_url = str(copied.get("base_url") or item.get("base_url") or "")
        timeout = copied.get("timeout_sec")
        if timeout is None:
            timeout = item.get("timeout_sec") or 60
        conn.execute(
            "INSERT INTO model (key, name, backend, provider, base_url, api_key, "
            "timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
            "price_per_1k_input, price_per_1k_output, thinking_level, step_reflect, "
            "enabled, sort_order, is_default, catalog) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                key,
                str(item.get("name") or key),
                backend,
                provider,
                base_url,
                api_key,
                timeout,
                item.get("max_tokens"),
                item.get("temperature"),
                item.get("top_p"),
                item.get("seed"),
                str(item.get("extra_config") or "{}"),
                item.get("price_per_1k_input") or 0.57,
                item.get("price_per_1k_output") or 2.30,
                str(item.get("thinking_level") or "high"),
                1 if item.get("step_reflect", True) else 0,
                1 if item.get("enabled", True) else 0,
                int(item.get("sort_order") or 0),
                CATALOG_MYBOT,
            ),
        )
    _ensure_pref_row(conn, str(spec["routing"]["fallback_default_key"]))


def _official_deepseek_url(base_url: str | None) -> bool:
    return str(base_url or "").strip().lower() in {
        "https://api.deepseek.com", "https://api.deepseek.com/",
        "https://api.deepseek.com/v1", "https://api.deepseek.com/v1/",
    }


def upgrade_mybot_model_policy(conn) -> bool:
    """Explicit operator-invoked legacy upgrade, never run during seed/startup.

    Claiming the migration marker before DML serializes concurrent operators. The
    marker and updates commit/roll back together. Only official endpoint rows
    with the complete old built-in parameter signature qualify;
    custom models/settings and all connection
    details are untouched. After success even an admin's later choice of the old
    numbers is preserved on every subsequent seed/list/startup.
    """
    from .schema_migrations import record_migration

    if not record_migration(
        conn, MODEL_POLICY_MIGRATION, applied_by="mybot-model-policy",
        note="Conservative MyBot built-in parameter defaults v1",
    ):
        return False
    for key, backend, temperature in (
        ("mybot_flash", "deepseek-v4-flash", 0.2),
        ("mybot_pro", "deepseek-v4-pro", 0.3),
    ):
        target = "deepseek-flash" if key == "mybot_flash" else backend
        conn.execute(
            "UPDATE model SET backend = ?, max_tokens = ?, temperature = NULL, top_p = NULL, seed = NULL "
            "WHERE catalog = 'mybot' AND `key` = ? AND provider = 'deepseek' AND backend = ? "
            "AND thinking_level = 'high' AND max_tokens = 393216 AND temperature = ? "
            "AND top_p = 0.9 AND seed = 42 AND COALESCE(TRIM(extra_config), '{}') IN ('', '{}') "
            "AND LOWER(TRIM(base_url)) IN ('https://api.deepseek.com', 'https://api.deepseek.com/', "
            "'https://api.deepseek.com/v1', 'https://api.deepseek.com/v1/')",
            (target, DEFAULT_OUTPUT_TOKENS, key, backend, temperature),
        )
    return True


def _copy_source_connection(conn, source_key: str) -> dict[str, Any]:
    """只在种入新行时复制一次连接信息，不跟踪 MyFund 行的后续修改。"""

    source = str(source_key or "").strip()
    if not source:
        return {}
    cols = table_columns(conn, "model") or set()
    wanted = [
        name
        for name in ("backend", "provider", "base_url", "api_key", "timeout_sec")
        if name in cols
    ]
    if not wanted:
        return {}
    catalog_clause = ""
    if "catalog" in cols:
        catalog_clause = (
            " AND (catalog IS NULL OR catalog = '' OR catalog = 'myfund')"
        )
    row = conn.execute(
        f"SELECT {', '.join(wanted)} FROM model WHERE `key` = ?{catalog_clause}",
        (source,),
    ).fetchone()
    if row is None:
        return {}
    return {name: row[name] for name in wanted}


def _ensure_pref_row(conn, fallback: str) -> None:
    key = str(fallback or "").strip()
    if not key or not table_columns(conn, "mybot_model_pref"):
        return
    row = conn.execute(
        "SELECT selected_key FROM mybot_model_pref WHERE id = 1"
    ).fetchone()
    if row is not None and str(row["selected_key"] or "").strip():
        return
    if _is_mysql_conn(conn):
        conn.execute(
            "INSERT INTO mybot_model_pref (id, selected_key) VALUES (1, ?) "
            "ON DUPLICATE KEY UPDATE selected_key = IF(selected_key = '', VALUES(selected_key), selected_key)",
            (key,),
        )
        return
    conn.execute(
        "INSERT OR IGNORE INTO mybot_model_pref (id, selected_key) VALUES (1, ?)",
        (key,),
    )


def read_selected_mybot_key() -> str:
    try:
        fallback = fallback_mybot_key()
    except ModelRoutingConfigurationError:
        fallback = ""
    try:
        with get_conn() as conn:
            ensure_mybot_model_schema(conn)
            if fallback:
                _ensure_pref_row(conn, fallback)
            if not table_columns(conn, "mybot_model_pref"):
                return fallback
            row = conn.execute(
                "SELECT selected_key FROM mybot_model_pref WHERE id = 1"
            ).fetchone()
    except Exception:  # noqa: BLE001 - 偏好表未就绪时用 seed 兜底，仍不读 is_default
        logger.debug("mybot model pref unreadable", exc_info=True)
        return fallback
    selected = str(row["selected_key"] or "").strip() if row is not None else ""
    return selected or fallback


def _enabled_mybot_row(key: str) -> dict[str, Any] | None:
    wanted = str(key or "").strip()
    if not wanted:
        return None
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "model") or set()
            if "catalog" not in cols:
                return None
            row = conn.execute(
                "SELECT `key`, backend, thinking_level, step_reflect FROM model "
                "WHERE enabled = 1 AND catalog = ? AND `key` = ? LIMIT 1",
                (CATALOG_MYBOT, wanted),
            ).fetchone()
    except Exception:  # noqa: BLE001
        logger.debug("mybot model lookup failed key=%s", wanted, exc_info=True)
        return None
    if row is None:
        return None
    return {
        "key": str(row["key"]),
        "backend": str(row["backend"]),
        "thinking_level": row["thinking_level"],
        "step_reflect": bool(row["step_reflect"]),
    }


def _byok_route(info: dict[str, Any], requested: str, *, explicit: bool) -> ModelRoute:
    return ModelRoute(
        requested=requested or "auto",
        key=str(info["key"]),
        backend=str(info["model_name"]),
        explicit=explicit,
        has_vision=False,
        upgraded_for_vision=False,
        input_tokens=int(info["context_tokens"]),
    )


def vision_fallback_notice(label: str) -> str:
    return (
        f"本轮包含图片，自带模型「{label}」未开启识图，"
        "已改用平台模型回答，按平台积分计费。可在「模型设置」里为支持识图的模型打开「识图」。"
    )


def resolve_mybot_model(
    requested: str | None = None,
    *,
    user_id: int | None = None,
    bot_id: int | None = None,
    needs_vision: bool = False,
) -> ModelRoute:
    """MyBot 权威解析。禁止调用 MyFund ``resolve_default_backend``。

    With ``user_id``, the bot's BYOK override and then the user's BYOK default
    win over the platform model; an explicit ``byok:`` key is honored only for
    its owner. ``needs_vision`` keeps image turns off BYOK models that are not
    marked vision-capable: the platform model answers and ``notice`` says why.
    """

    spec = mybot_spec()
    routing = spec["routing"]
    fallback = str(routing["fallback_default_key"]).strip()
    aliases = routing.get("aliases") if isinstance(routing.get("aliases"), dict) else {}
    raw = str(requested or "").strip()
    notice = None
    if user_id:
        from .user_llm import resolve_user_model, route_for_key
        from .user_llm_keys import is_byok_model_key

        info = (
            route_for_key(raw, user_id)
            if is_byok_model_key(raw)
            else (resolve_user_model(user_id, bot_id) if not raw or raw.lower() == "auto" else None)
        )
        if info and needs_vision and not info.get("supports_vision"):
            notice = vision_fallback_notice(str(info.get("label") or info.get("model_name") or ""))
        elif info:
            return _byok_route(info, raw, explicit=is_byok_model_key(raw))
    if raw.lower().startswith("byok:"):
        raw = ""
    if not raw or raw.lower() == "auto":
        key = read_selected_mybot_key() or str(aliases.get("auto") or fallback)
        explicit = False
    else:
        key = str(aliases.get(raw) or raw).strip() or fallback
        explicit = True
    configured = _enabled_mybot_row(key)
    if configured is None and key != fallback:
        configured = _enabled_mybot_row(fallback)
        if configured is not None:
            key = fallback
    configured = configured or {}
    resolved = str(configured.get("key") or key)
    return ModelRoute(
        requested=raw or "auto",
        key=resolved,
        backend=str(configured.get("backend") or resolved),
        explicit=explicit,
        has_vision=False,
        upgraded_for_vision=False,
        thinking_level=(
            str(configured["thinking_level"])
            if configured.get("thinking_level") is not None
            else None
        ),
        step_reflect=bool(configured.get("step_reflect", False)),
        notice=notice,
    )


def _select_mybot(conn, model_id: int):
    row = conn.execute(
        "SELECT id, key, name, backend, provider, price_per_1k_input, "
        "base_url, api_key, timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
        "price_per_1k_output, thinking_level, step_reflect, enabled, "
        "sort_order, is_default, catalog FROM model WHERE id = ? AND catalog = ?",
        (int(model_id), CATALOG_MYBOT),
    ).fetchone()
    return row


def _api(row) -> dict[str, Any]:
    from .models import _api_row

    payload = _api_row(row)
    payload["catalog"] = CATALOG_MYBOT
    payload["is_default"] = False
    return payload


def list_mybot_model_items() -> list[dict[str, Any]]:
    with get_conn() as conn:
        ensure_mybot_model_schema(conn)
        seed_mybot_models(conn)
        rows = conn.execute(
            "SELECT id, key, name, backend, provider, price_per_1k_input, "
            "base_url, api_key, timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
            "price_per_1k_output, thinking_level, step_reflect, enabled, "
            "sort_order, is_default, catalog FROM model WHERE catalog = ? "
            "ORDER BY sort_order, id",
            (CATALOG_MYBOT,),
        ).fetchall()
    return [_api(row) for row in rows]


def set_selected_mybot_key(key: str) -> str:
    wanted = str(key or "").strip()
    row = _enabled_mybot_row(wanted)
    if row is None:
        raise HTTPException(status_code=422, detail="MyBot 模型不存在或未启用")
    resolved = str(row["key"])
    with get_conn() as conn:
        ensure_mybot_model_schema(conn)
        if _is_mysql_conn(conn):
            conn.execute(
                "INSERT INTO mybot_model_pref (id, selected_key) VALUES (1, ?) "
                "ON DUPLICATE KEY UPDATE selected_key = VALUES(selected_key), "
                "updated_at = CURRENT_TIMESTAMP",
                (resolved,),
            )
        else:
            conn.execute(
                "INSERT OR REPLACE INTO mybot_model_pref (id, selected_key, updated_at) "
                "VALUES (1, ?, datetime('now'))",
                (resolved,),
            )
    return resolved


def _write_values(body: MybotModelWrite) -> dict[str, Any]:
    from .models import ModelCreate, _create_values

    created = ModelCreate(
        key=body.key,
        name=body.name,
        backend=body.backend,
        provider=body.provider,
        base_url=body.base_url,
        api_key=body.api_key,
        timeout_sec=body.timeout_sec,
        max_tokens=body.max_tokens,
        temperature=body.temperature,
        top_p=body.top_p,
        seed=body.seed,
        extra_config=body.extra_config,
        price_per_1k_input=body.price_per_1k_input,
        price_per_1k_output=body.price_per_1k_output,
        thinking_level=body.thinking_level,
        step_reflect=body.step_reflect,
        enabled=body.enabled,
        sort_order=body.sort_order,
        is_default=False,
    )
    values = _create_values(created)
    values["is_default"] = 0
    values["catalog"] = CATALOG_MYBOT
    return values


def _validate_output_cap(values: dict[str, Any]) -> None:
    """Validate the merged MyBot row; other providers retain their own limits."""
    provider = str(values.get("provider") or "").strip().lower()
    backend = str(values.get("backend") or "").strip().lower()
    cap = values.get("max_tokens")
    if provider == "deepseek" and backend.startswith("deepseek") and cap is not None and int(cap) > 393216:
        raise HTTPException(status_code=422, detail="DeepSeek max_tokens 不能超过 393216")


@router.get("")
def list_mybot_models(_user: dict = Depends(get_admin_user)):
    return {
        "catalog": CATALOG_MYBOT,
        "selected_key": read_selected_mybot_key(),
        "items": list_mybot_model_items(),
    }


@router.put("/selection")
def update_mybot_selection(body: MybotSelection, _user: dict = Depends(get_admin_user)):
    selected = set_selected_mybot_key(body.key)
    return {"catalog": CATALOG_MYBOT, "selected_key": selected}


@router.post("", status_code=201)
def create_mybot_model(body: MybotModelWrite, _user: dict = Depends(get_admin_user)):
    values = _write_values(body)
    _validate_output_cap(values)
    try:
        with get_conn() as conn:
            ensure_mybot_model_schema(conn)
            cur = conn.execute(
                "INSERT INTO model (key, name, backend, provider, base_url, api_key, "
                "timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
                "price_per_1k_input, price_per_1k_output, thinking_level, step_reflect, "
                "enabled, sort_order, is_default, catalog) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    values["key"],
                    values["name"],
                    values["backend"],
                    values["provider"],
                    values["base_url"],
                    values["api_key"],
                    values["timeout_sec"],
                    values["max_tokens"],
                    values["temperature"],
                    values["top_p"],
                    values["seed"],
                    values["extra_config"],
                    values["price_per_1k_input"],
                    values["price_per_1k_output"],
                    values["thinking_level"],
                    int(values["step_reflect"]),
                    int(values["enabled"]),
                    values["sort_order"],
                    0,
                    CATALOG_MYBOT,
                ),
            )
            row = _select_mybot(conn, int(cur.lastrowid))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="模型 key 已存在")
    return _api(row)


@router.put("/{model_id}")
def update_mybot_model(
    model_id: int,
    body: MybotModelPatch,
    _user: dict = Depends(get_admin_user),
):
    from .models import _is_masked_api_key

    updates = body.model_dump(exclude_unset=True)
    with get_conn() as conn:
        ensure_mybot_model_schema(conn)
        row = _select_mybot(conn, model_id)
        if row is None:
            raise HTTPException(status_code=404, detail="模型不存在")
        previous_key = str(row["key"])
        if "thinking_level" in updates and "max_tokens" not in updates:
            previous_cap = row["max_tokens"]
            if previous_cap is None or int(previous_cap) == output_tokens_for_effort(row["thinking_level"]):
                updates["max_tokens"] = output_tokens_for_effort(updates["thinking_level"])
        if "api_key" in updates and _is_masked_api_key(updates["api_key"], row["api_key"]):
            updates.pop("api_key")
        if not updates:
            return _api(row)
        from .secret_store import encrypt_secret

        if "key" in updates:
            updates["key"] = str(updates["key"] or "").strip()
            if not updates["key"]:
                raise HTTPException(status_code=422, detail="key 不能为空")
        for name in ("name", "backend", "provider", "thinking_level"):
            if name in updates and updates[name] is not None:
                updates[name] = str(updates[name]).strip()
                if not updates[name]:
                    raise HTTPException(status_code=422, detail=f"{name} 不能为空")
        if "base_url" in updates and updates["base_url"] is not None:
            updates["base_url"] = str(updates["base_url"]).strip()
        _validate_output_cap({**dict(row), **updates})
        if "api_key" in updates and updates["api_key"] is not None:
            updates["api_key"] = encrypt_secret(str(updates["api_key"]).strip())
        assignments = []
        args: list[Any] = []
        for name, value in updates.items():
            if name in {"step_reflect", "enabled"} and value is not None:
                value = int(value)
            assignments.append(f"{name} = ?")
            args.append(value)
        assignments.append("updated_at = datetime('now')")
        args.extend([int(model_id), CATALOG_MYBOT])
        try:
            conn.execute(
                f"UPDATE model SET {', '.join(assignments)} "
                "WHERE id = ? AND catalog = ?",
                args,
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="模型 key 已存在")
        if "key" in updates and updates["key"] != previous_key:
            conn.execute(
                "UPDATE mybot_model_pref SET selected_key = ? WHERE id = 1 AND selected_key = ?",
                (updates["key"], previous_key),
            )
        row = _select_mybot(conn, model_id)
    return _api(row)


@router.delete("/{model_id}", status_code=204)
def delete_mybot_model(model_id: int, _user: dict = Depends(get_admin_user)):
    with get_conn() as conn:
        row = _select_mybot(conn, model_id)
        if row is None:
            raise HTTPException(status_code=404, detail="模型不存在")
        key = str(row["key"])
        conn.execute(
            "DELETE FROM model WHERE id = ? AND catalog = ?",
            (int(model_id), CATALOG_MYBOT),
        )
        pref = conn.execute(
            "SELECT selected_key FROM mybot_model_pref WHERE id = 1"
        ).fetchone()
        if pref is not None and str(pref["selected_key"] or "") == key:
            fallback = ""
            try:
                fallback = fallback_mybot_key()
            except ModelRoutingConfigurationError:
                fallback = ""
            replacement = conn.execute(
                "SELECT `key` FROM model WHERE catalog = ? AND enabled = 1 "
                "AND `key` = ? LIMIT 1",
                (CATALOG_MYBOT, fallback),
            ).fetchone()
            if replacement is None:
                replacement = conn.execute(
                    "SELECT `key` FROM model WHERE catalog = ? AND enabled = 1 "
                    "ORDER BY sort_order, id LIMIT 1",
                    (CATALOG_MYBOT,),
                ).fetchone()
            if replacement is not None:
                conn.execute(
                    "UPDATE mybot_model_pref SET selected_key = ? WHERE id = 1",
                    (str(replacement["key"]),),
                )
    return None
