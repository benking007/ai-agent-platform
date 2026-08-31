# -*- coding: utf-8 -*-
"""模型目录查询与管理员 CRUD。"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, field_validator

from .auth import get_current_user
from .db import get_conn
from .templates import get_admin_user

router = APIRouter(prefix="/api/models", tags=["models"])

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"

# DeepSeek v4 系列最大上下文 384K = 393216 tokens；max_tokens 预设统一用此值，
# 生产以 model 表（后台可配）为准，此处仅作新环境建表兜底。
DEFAULT_MAX_TOKENS = 393216

DEFAULT_MODELS = (
    {
        "id": 1,
        "key": "flash",
        "name": "DeepSeek Flash",
        "backend": "deepseek-v4-flash",
        "provider": "deepseek",
        "base_url": DEFAULT_BASE_URL,
        "api_key_masked": "",
        "timeout_sec": 60,
        "max_tokens": DEFAULT_MAX_TOKENS,
        "temperature": 0.2,
        "top_p": 0.9,
        "seed": 42,
        "extra_config": "{}",
        "price_per_1k_input": 1,
        "price_per_1k_output": 2,
        "thinking_level": "high",
        "step_reflect": True,
        "enabled": True,
        "sort_order": 0,
        "is_default": True,
    },
    {
        "id": 2,
        "key": "pro",
        "name": "DeepSeek Pro",
        "backend": "deepseek-v4-pro",
        "provider": "deepseek",
        "base_url": DEFAULT_BASE_URL,
        "api_key_masked": "",
        "timeout_sec": 60,
        "max_tokens": DEFAULT_MAX_TOKENS,
        "temperature": 0.3,
        "top_p": 0.9,
        "seed": 42,
        "extra_config": "{}",
        "price_per_1k_input": 1,
        "price_per_1k_output": 2,
        "thinking_level": "high",
        "step_reflect": True,
        "enabled": True,
        "sort_order": 1,
        "is_default": False,
    },
    {
        "id": 3,
        "key": "vision",
        "name": "DeepSeek Vision",
        "backend": "deepseek-v4-flash-vision-exp",
        "provider": "deepseek",
        "base_url": DEFAULT_BASE_URL,
        "api_key_masked": "",
        "timeout_sec": 60,
        "max_tokens": DEFAULT_MAX_TOKENS,
        "temperature": 0.2,
        "top_p": 0.9,
        "seed": 42,
        "extra_config": "{}",
        "price_per_1k_input": 1,
        "price_per_1k_output": 2,
        "thinking_level": "high",
        "step_reflect": True,
        "enabled": True,
        "sort_order": 2,
        "is_default": False,
    },
)


class ModelCreate(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=128)
    backend: str = Field(default="", max_length=128)
    provider: str = Field(default="custom", max_length=64)
    base_url: str = Field(default="", max_length=512)
    api_key: str = Field(default="", max_length=512)
    timeout_sec: float = Field(default=60, ge=1, le=600)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    top_p: Optional[float] = Field(default=None, ge=0, le=1)
    seed: Optional[int] = Field(default=None, ge=-1, le=4_294_967_295)
    extra_config: str = Field(default="{}", max_length=4096)
    price_per_1k_input: float = Field(default=1, ge=0)
    price_per_1k_output: float = Field(default=2, ge=0)
    thinking_level: str = Field(default="high", max_length=32)
    step_reflect: StrictBool = True
    enabled: StrictBool = True
    sort_order: int = 0
    is_default: StrictBool = False

    @field_validator(
        "price_per_1k_input", "price_per_1k_output", "timeout_sec", "temperature", "top_p"
    )
    @classmethod
    def _finite_numbers(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("数值必须是有限数字")
        return value

    @field_validator("extra_config")
    @classmethod
    def _valid_extra_config(cls, value: str) -> str:
        try:
            json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("extra_config 必须是合法 JSON") from exc
        return value


class ModelUpdate(BaseModel):
    key: Optional[str] = Field(default=None, min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=128)
    backend: Optional[str] = Field(default=None, max_length=128)
    provider: Optional[str] = Field(default=None, max_length=64)
    base_url: Optional[str] = Field(default=None, max_length=512)
    api_key: Optional[str] = Field(default=None, max_length=512)
    timeout_sec: Optional[float] = Field(default=None, ge=1, le=600)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    top_p: Optional[float] = Field(default=None, ge=0, le=1)
    seed: Optional[int] = Field(default=None, ge=-1, le=4_294_967_295)
    extra_config: Optional[str] = Field(default=None, max_length=4096)
    price_per_1k_input: Optional[float] = Field(default=None, ge=0)
    price_per_1k_output: Optional[float] = Field(default=None, ge=0)
    thinking_level: Optional[str] = Field(default=None, max_length=32)
    step_reflect: Optional[StrictBool] = None
    enabled: Optional[StrictBool] = None
    sort_order: Optional[int] = None
    is_default: Optional[StrictBool] = None

    @field_validator(
        "price_per_1k_input", "price_per_1k_output", "timeout_sec", "temperature", "top_p"
    )
    @classmethod
    def _finite_numbers(cls, value: Optional[float]) -> Optional[float]:
        if value is not None and not math.isfinite(value):
            raise ValueError("数值必须是有限数字")
        return value

    @field_validator("extra_config")
    @classmethod
    def _valid_extra_config(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        try:
            json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("extra_config 必须是合法 JSON") from exc
        return value


def _api_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "key": row["key"],
        "name": row["name"],
        "backend": row["backend"],
        "provider": row["provider"],
        "base_url": row["base_url"],
        "api_key_masked": _mask_api_key(row["api_key"]),
        "timeout_sec": row["timeout_sec"],
        "max_tokens": row["max_tokens"],
        "temperature": row["temperature"],
        "top_p": row["top_p"],
        "seed": row["seed"],
        "extra_config": row["extra_config"],
        "price_per_1k_input": row["price_per_1k_input"],
        "price_per_1k_output": row["price_per_1k_output"],
        "thinking_level": row["thinking_level"],
        "step_reflect": bool(row["step_reflect"]),
        "enabled": bool(row["enabled"]),
        "sort_order": int(row["sort_order"] or 0),
        "is_default": bool(row["is_default"]),
    }


def _mask_api_key(value: Any) -> str:
    """仅返回可展示的 API key 掩码，绝不把原始密钥放入 API 响应。"""
    api_key = str(value or "")
    if not api_key:
        return ""
    if len(api_key) <= 8:
        return "••••"
    return f"{api_key[:4]}***{api_key[-4:]}"


def _is_masked_api_key(value: Any, existing: Any) -> bool:
    candidate = str(value or "")
    if candidate.startswith(("***", "••")) or "***" in candidate:
        return True
    return bool(existing) and candidate == _mask_api_key(existing)


def _select_model(conn: sqlite3.Connection, model_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT id, key, name, backend, provider, price_per_1k_input, "
        "base_url, api_key, timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
        "price_per_1k_output, thinking_level, step_reflect, enabled, "
        "sort_order, is_default FROM model WHERE id = ?",
        (int(model_id),),
    ).fetchone()


def list_model_items() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, key, name, backend, provider, price_per_1k_input, "
            "base_url, api_key, timeout_sec, max_tokens, temperature, top_p, seed, extra_config, "
            "price_per_1k_output, thinking_level, step_reflect, enabled, "
            "sort_order, is_default FROM model ORDER BY sort_order, id"
        ).fetchall()
    if rows:
        return [_api_row(row) for row in rows]
    return [dict(item) for item in DEFAULT_MODELS]


def seed_default_models(conn) -> None:
    """把内置默认模型落库（幂等）：按 key 已存在则跳过，不覆盖用户自定义。

    对已存在但 max_tokens 为空的默认模型行，补上 DEFAULT_MODELS 预设值
    （admin 页展示与 llm 解析都以表字段为准，不允许留空）。
    """
    count = conn.execute("SELECT COUNT(*) AS n FROM model").fetchone()["n"]
    if count:
        for item in DEFAULT_MODELS:
            for col in ("max_tokens", "temperature", "top_p", "seed"):
                default = item.get(col)
                if default is None:
                    continue
                conn.execute(
                    f"UPDATE model SET {col} = ? WHERE key = ? AND {col} IS NULL",
                    (default, item["key"]),
                )
        return
    rows = [
        (
            item["key"],
            item["name"],
            item["backend"],
            item["provider"],
            item["base_url"],
            "",
            item["timeout_sec"],
            item["max_tokens"],
            item["temperature"],
            item["top_p"],
            item["seed"],
            item["extra_config"],
            item["price_per_1k_input"],
            item["price_per_1k_output"],
            item["thinking_level"],
            1 if item["step_reflect"] else 0,
            1 if item["enabled"] else 0,
            item["sort_order"],
            1 if item["is_default"] else 0,
        )
        for item in DEFAULT_MODELS
    ]
    conn.executemany(
        "INSERT INTO model (key, name, backend, provider, base_url, api_key, "
        "timeout_sec, max_tokens, temperature, top_p, seed, extra_config, price_per_1k_input, "
        "price_per_1k_output, thinking_level, step_reflect, enabled, sort_order, is_default) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def _create_values(body: ModelCreate) -> dict[str, Any]:
    values = body.model_dump()
    values["key"] = values["key"].strip()
    if not values["key"]:
        raise HTTPException(status_code=422, detail="模型 key 不能为空")
    values["name"] = (values.get("name") or values["key"]).strip()
    values["backend"] = (values.get("backend") or values["key"]).strip()
    values["provider"] = (values.get("provider") or "custom").strip()
    values["base_url"] = (values.get("base_url") or "").strip()
    values["api_key"] = (values.get("api_key") or "").strip()
    values["thinking_level"] = (values.get("thinking_level") or "high").strip()
    if not values["name"] or not values["backend"] or not values["provider"]:
        raise HTTPException(
            status_code=422, detail="模型名称、backend、provider 不能为空"
        )
    return values


@router.get("")
def list_models(_user: dict = Depends(get_current_user)):
    return {"items": list_model_items()}


@router.post("", status_code=201)
def create_model(body: ModelCreate, _user: dict = Depends(get_admin_user)):
    values = _create_values(body)
    try:
        with get_conn() as conn:
            if values["is_default"]:
                conn.execute("UPDATE model SET is_default = 0")
            cur = conn.execute(
                "INSERT INTO model (key, name, backend, provider, base_url, api_key, "
                "timeout_sec, max_tokens, temperature, top_p, seed, extra_config, price_per_1k_input, "
                "price_per_1k_output, thinking_level, step_reflect, enabled, sort_order, is_default) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    int(values["is_default"]),
                ),
            )
            row = _select_model(conn, int(cur.lastrowid))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="模型 key 已存在")
    return _api_row(row)


@router.put("/{model_id}")
def update_model(
    model_id: int,
    body: ModelUpdate,
    _user: dict = Depends(get_admin_user),
):
    updates = body.model_dump(exclude_unset=True)
    try:
        with get_conn() as conn:
            row = _select_model(conn, model_id)
            if row is None:
                raise HTTPException(status_code=404, detail="模型不存在")
            if "api_key" in updates and _is_masked_api_key(
                updates["api_key"], row["api_key"]
            ):
                updates.pop("api_key")
            if not updates:
                return _api_row(row)

            for name in ("key", "name", "backend", "provider", "thinking_level"):
                if name in updates:
                    if updates[name] is None:
                        raise HTTPException(status_code=422, detail=f"{name} 不能为 null")
                    updates[name] = str(updates[name]).strip()
                    if not updates[name]:
                        raise HTTPException(status_code=422, detail=f"{name} 不能为空")
            if "base_url" in updates and updates["base_url"] is not None:
                updates["base_url"] = str(updates["base_url"]).strip()
            if "api_key" in updates and updates["api_key"] is not None:
                updates["api_key"] = str(updates["api_key"]).strip()

            assignments = []
            args = []
            for name, value in updates.items():
                if value is None and name not in {"max_tokens", "temperature", "top_p", "seed"}:
                    raise HTTPException(status_code=422, detail=f"{name} 不能为 null")
                if name in {"step_reflect", "enabled", "is_default"}:
                    value = int(value)
                assignments.append(f"{name} = ?")
                args.append(value)
            assignments.append("updated_at = datetime('now')")
            args.append(int(model_id))

            if updates.get("is_default"):
                conn.execute("UPDATE model SET is_default = 0")
            conn.execute(
                f"UPDATE model SET {', '.join(assignments)} WHERE id = ?", args
            )
            row = _select_model(conn, model_id)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="模型 key 已存在")
    return _api_row(row)


@router.delete("/{model_id}", status_code=204)
def delete_model(model_id: int, _user: dict = Depends(get_admin_user)):
    with get_conn() as conn:
        if _select_model(conn, model_id) is None:
            raise HTTPException(status_code=404, detail="模型不存在")
        conn.execute("DELETE FROM model WHERE id = ?", (int(model_id),))
    return None
