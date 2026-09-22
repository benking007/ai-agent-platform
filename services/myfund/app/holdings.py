"""用户持仓 CRUD，以及股票/基金/黄金行情与汇率快照。"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel

from . import config
from .auth import get_current_user
from .background_tasks import spawn_background_task
from .db import get_conn
from .fund_estimate import (
    bare_code,
    estimate,
    is_est_stale,
    read_estimate_cache_many,
    refresh_fund_row,
)
from .fund_nav import _fund_code, fetch_live_nav_snapshots
from .llm import chat_completion
from .model_routing import resolve_model_route
from .quotes import fetch_realtime_map, to_quote_symbol
from .uploads import classify_upload, resolve_upload_path, save_bytes

router = APIRouter(prefix="/holdings", tags=["holdings"])

_ASSET_TYPES = {"stock", "hk", "us", "fund", "gold"}
_GOLD_SUB_TYPES = {"accumulated", "physical"}
_QUOTE_ASSET_TYPES = ("stock", "hk", "us")
_QUOTE_BATCH_SIZE = 100
_FX_TTL_SECONDS = 60
_FX_SYMBOLS = ("whUSDCNY", "whHKDCNY")
_FX_CACHE: dict[str, Any] = {"expires_at": 0.0, "value": None}
_GOLD_QUOTE_TTL_SECONDS = 60
_GOLD_QUOTE_FAIL_TTL_SECONDS = 5
_SGE_QUOTE_CACHE: dict[str, Any] = {"expires_at": 0.0, "value": None}
_AUTD_QUOTE_CACHE: dict[str, Any] = {"expires_at": 0.0, "value": None}
_ESTIMATE_REFRESH_INFLIGHT: set[str] = set()
_ESTIMATE_REFRESH_LOCK = threading.Lock()
_OCR_FAIL_DETAIL = "识别失败，请手工录入"
_OCR_CURRENCIES = {"CNY", "USD", "HKD"}
_IFUND_DEFAULT_BASE = "http://127.0.0.1:8003"
# 去掉份额后缀：末尾 A/C/E，或带括号的份额如 (QDII)C / （QDII）A
_FUND_SHARE_SUFFIX_RE = re.compile(r"(?:[\(（][^\)）]*[\)）])?[ACE]$", re.IGNORECASE)
_OCR_SYSTEM_PROMPT = (
    "你是持仓截图识别器。只输出 JSON 数组，不要 Markdown、解释或额外字段。"
    "每个元素字段只能是："
    "asset_type（stock/hk/us/fund/gold）、"
    "gold_sub_type（accumulated/physical，仅 gold）、"
    "symbol（代码，看不清就留空，禁止编造）、"
    "name、quantity（数字字符串，可空）、"
    "cost_price（可空）、market_value（可空）、profit（可空）、"
    "currency（CNY/USD/HKD，默认 CNY）、"
    "bank_code（积存金银行代码，可空）。"
    "无法识别时输出 []。"
)
_OCR_USER_PROMPT = "请识别这张持仓截图中的持仓行，只输出 JSON 数组。"

_GOLD_BANKS = (
    {"code": "ICBC", "name": "工商银行"},
    {"code": "CCB", "name": "建设银行"},
    {"code": "ABC", "name": "农业银行"},
    {"code": "BOC", "name": "中国银行"},
    {"code": "CMB", "name": "招商银行"},
    {"code": "BOCOM", "name": "交通银行"},
    {"code": "CGB", "name": "广发银行"},
    {"code": "CZB", "name": "浙商银行"},
    {"code": "CNCB", "name": "中信银行"},
    {"code": "CIB", "name": "兴业银行"},
)

logger = logging.getLogger(__name__)


class HoldingCreate(BaseModel):
    asset_type: Any = None
    gold_sub_type: Any = None
    symbol: Any = None
    name: Any = ""
    market: Any = "CN"
    currency: Any = "CNY"
    quantity: Any = None
    cost_price: Any = None
    cost_amount: Any = None
    bank_code: Any = None
    buy_date: Any = None
    account: Any = None
    note: Any = None


class HoldingUpdate(BaseModel):
    quantity: Any = None
    cost_price: Any = None
    cost_amount: Any = None
    buy_date: Any = None
    account: Any = None
    note: Any = None


def _text(value: Any, *, default: str | None = None) -> str | None:
    if value is None:
        return default
    return str(value).strip()


def _decimal(value: Any, *, field_name: str) -> Decimal:
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail=f"{field_name} 不是有效数值"
        ) from exc
    if not number.is_finite():
        raise HTTPException(status_code=400, detail=f"{field_name} 必须是有限数值")
    return number


def _decimal_string(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _number_string(value: Any) -> str | None:
    """把上游数值安全转成 JSON 字符串；无效或缺失字段按 null 返回。"""
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite():
        return None
    return _decimal_string(number)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _fetch_fx_payload() -> dict:
    """调用 fin-data 外汇短报价端点；独立函数便于测试注入。"""
    url = f"{config.FIN_DATA_BASE_URL}/api/v1/realtime/quotes"
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.get(url, params={"symbols": ",".join(_FX_SYMBOLS)})
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("fin-data 外汇响应不是对象")
    return payload


def _parse_fx_payload(payload: dict) -> dict:
    rows = payload.get("items")
    if not isinstance(rows, list):
        rows = []
    indexed = {
        str(row.get("symbol") or row.get("code") or "").strip().lower(): row
        for row in rows
        if isinstance(row, dict)
    }
    usd_row = indexed.get("whusdcny") or indexed.get("usdcny") or {}
    hkd_row = indexed.get("whhkdcny") or indexed.get("hkdcny") or {}
    usd = _number_string(usd_row.get("last", usd_row.get("price")))
    hkd = _number_string(hkd_row.get("last", hkd_row.get("price")))
    if usd is None and hkd is None:
        return {
            "USDCNY": None,
            "HKDCNY": None,
            "ts": _utc_now_iso(),
            "source": "unavailable",
        }
    quote_times = [
        str(row.get("time") or row.get("quote_time") or "").strip()
        for row in (usd_row, hkd_row)
    ]
    quote_times = [value for value in quote_times if value]
    return {
        "USDCNY": usd,
        "HKDCNY": hkd,
        "ts": max(quote_times)
        if quote_times
        else str(payload.get("fetched_at") or _utc_now_iso()),
        "source": str(payload.get("source") or "qt.gtimg.cn"),
    }


def _pick_gold_row(payload: dict, *keys: str) -> dict | None:
    wanted = {str(key).strip().lower() for key in keys if str(key).strip()}
    rows = payload.get("items")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            ident = (
                str(
                    row.get("ts_code")
                    or row.get("product_key")
                    or row.get("symbol")
                    or row.get("code")
                    or ""
                )
                .strip()
                .lower()
            )
            if ident in wanted:
                return row
    blob = payload.get("data")
    if isinstance(blob, dict):
        for key in keys:
            row = blob.get(key)
            if isinstance(row, dict):
                return row
            row = blob.get(str(key).lower())
            if isinstance(row, dict):
                return row
    return None


def _gold_quote_time(row: dict, payload: dict) -> str | None:
    date = str(row.get("date") or "").strip()
    time_part = str(row.get("update_time") or row.get("time") or "").strip()
    if date and time_part:
        return f"{date} {time_part}"
    if time_part:
        return time_part
    if date:
        return date
    stamp = (
        payload.get("timestamp")
        or payload.get("fetched_at")
        or payload.get("quote_time")
    )
    return str(stamp).strip() if stamp else None


def _sge_source(payload: dict, row: dict) -> str:
    level = str(row.get("_data_level") or "").lower()
    src = str(payload.get("source") or "").lower()
    if "jin.js" in level or ("fallback" in level and "eastmoney" not in level):
        return "fallback"
    if "eastmoney" in src or level == "ulist":
        return "eastmoney"
    if "fallback" in src or "jin.js" in src or "黄金价格网" in src:
        return "fallback"
    return "sge"


_TRUSTED_LAST_CLOSE = frozenset({"source_value", "jin.js_overlay"})


def _gold_prev_close(row: dict) -> Any:
    """结算价优先；last_close 仅在 field_flags 可信时采用，拒绝 implied_from_pct。"""
    if row.get("settlement") is not None:
        return row["settlement"]
    last_close = row.get("last_close")
    if last_close is not None:
        flags = row.get("field_flags")
        last_flag = flags.get("last_close") if isinstance(flags, dict) else None
        if not isinstance(last_flag, dict):
            return last_close
        status = str(last_flag.get("status") or "")
        if last_flag.get("trusted") is True and status in _TRUSTED_LAST_CLOSE:
            return last_close
    return row.get("prev_close")


def _gold_quote_item(
    row: dict,
    payload: dict,
    *,
    source: str,
) -> dict | None:
    price = _number_string(row.get("current_price", row.get("price", row.get("last"))))
    if price is None:
        return None
    quote_time = _gold_quote_time(row, payload)
    return {
        "price": price,
        "prev_close": _number_string(_gold_prev_close(row)),
        "change_pct": _number_string(row.get("change_percent", row.get("change_pct"))),
        "quote_time": quote_time,
        "source": source,
    }


_CACHE_MISS = object()


def _cache_get(cache: dict[str, Any]) -> dict | None | object:
    now = time.monotonic()
    if now < float(cache.get("expires_at") or 0):
        return cache.get("value")
    return _CACHE_MISS


def _cache_set(
    cache: dict[str, Any],
    value: dict | None,
    ttl: float | None = None,
) -> dict | None:
    cache["value"] = value
    cache["expires_at"] = time.monotonic() + (
        _GOLD_QUOTE_TTL_SECONDS if ttl is None else float(ttl)
    )
    return value


async def _fetch_sge_quote() -> dict | None:
    """取 AU9999 实时价；模块级 60s TTL，供测试 monkeypatch。"""
    cached = _cache_get(_SGE_QUOTE_CACHE)
    if cached is not _CACHE_MISS:
        return cached  # type: ignore[return-value]
    url = f"{config.FIN_DATA_BASE_URL}/api/v1/realtime/sge"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(url, params={"products": "AU9999"})
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("fin-data sge 响应不是对象")
        row = _pick_gold_row(payload, "AU9999")
        if not isinstance(row, dict):
            raise ValueError("sge 响应缺少 AU9999")
        item = _gold_quote_item(row, payload, source=_sge_source(payload, row))
        if item is None:
            raise ValueError("sge AU9999 无最新价")
        return _cache_set(_SGE_QUOTE_CACHE, item)
    except Exception as exc:  # noqa: BLE001 - 短负缓存避免 1s 轮询打爆上游
        logger.info("holding sge quote fetch failed: %s", exc)
        return _cache_set(_SGE_QUOTE_CACHE, None, _GOLD_QUOTE_FAIL_TTL_SECONDS)


async def _fetch_autd_quote() -> dict | None:
    """取上金所黄金 T+D（gds_AUTD）；模块级 60s TTL，供测试 monkeypatch。"""
    cached = _cache_get(_AUTD_QUOTE_CACHE)
    if cached is not _CACHE_MISS:
        return cached  # type: ignore[return-value]
    url = f"{config.FIN_DATA_BASE_URL}/api/v1/realtime/precious-metals"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(url, params={"products": "gds_AUTD"})
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("fin-data precious-metals 响应不是对象")
        row = _pick_gold_row(payload, "gds_AUTD")
        if not isinstance(row, dict):
            raise ValueError("precious-metals 响应缺少 gds_AUTD")
        item = _gold_quote_item(row, payload, source="autd")
        if item is None:
            raise ValueError("gds_AUTD 无最新价")
        return _cache_set(_AUTD_QUOTE_CACHE, item)
    except Exception as exc:  # noqa: BLE001 - 短负缓存避免 1s 轮询打爆上游
        logger.info("holding autd quote fetch failed: %s", exc)
        return _cache_set(_AUTD_QUOTE_CACHE, None, _GOLD_QUOTE_FAIL_TTL_SECONDS)


def _quantity(value: Any) -> Decimal:
    quantity = _decimal(value, field_name="quantity")
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="quantity 必须大于 0")
    return quantity


def _optional_quantity(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _quantity(value)


def _optional_decimal(value: Any, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _decimal(value, field_name=field_name)


def _quantity_db(value: Decimal | None) -> str | None:
    return _decimal_string(value) if value is not None else None


def _costs(
    quantity: Decimal | None,
    cost_price_raw: Any,
    cost_amount_raw: Any,
) -> tuple[str | None, str]:
    cost_price = _optional_decimal(cost_price_raw, field_name="cost_price")
    cost_amount = _optional_decimal(cost_amount_raw, field_name="cost_amount")
    if quantity is None:
        # 数量未填：只落手工「市值−收益」的 cost_amount，不反推成本价。
        if cost_amount is None:
            raise HTTPException(
                status_code=400, detail="quantity 为空时必须填写 cost_amount"
            )
        return None, _decimal_string(cost_amount)
    if cost_price is None and cost_amount is None:
        raise HTTPException(
            status_code=400, detail="cost_price 与 cost_amount 至少填写一个"
        )
    if cost_amount is None:
        cost_amount = quantity * cost_price
    elif cost_price is None:
        cost_price = cost_amount / quantity
    return _decimal_string(cost_price), _decimal_string(cost_amount)


def _fund_quote_item(snapshot: dict) -> dict | None:
    price = _number_string(snapshot.get("unit_nav"))
    if price is None:
        price = _number_string(snapshot.get("nav"))
    if price is None:
        return None
    nav_date = snapshot.get("nav_date")
    nav_date_str = str(nav_date).strip() if nav_date else None
    if nav_date_str == "":
        nav_date_str = None
    return {
        "price": price,
        "prev_close": _number_string(snapshot.get("previous_nav")),
        "accum_nav": _number_string(snapshot.get("accum_nav")),
        "previous_accum": _number_string(snapshot.get("previous_accum")),
        "nav_date": nav_date_str,
        "change_pct": _number_string(snapshot.get("change_pct")),
        "quote_time": nav_date_str or _utc_now_iso(),
        "source": str(snapshot.get("nav_source") or "ifund"),
    }


def _pack_fund_estimate(row: dict | None) -> dict:
    if not isinstance(row, dict):
        return {
            "est_nav": None,
            "est_change_pct": None,
            "est_time": None,
            "disclaimer": None,
        }
    est_time = row.get("est_time")
    est_time_str = str(est_time).strip() if est_time not in (None, "") else None
    raw_disclaimer = row.get("disclaimer")
    disclaimer = (
        str(raw_disclaimer).strip() if raw_disclaimer not in (None, "") else None
    )
    return {
        "est_nav": _number_string(row.get("est_nav")),
        "est_change_pct": _number_string(row.get("est_change_pct")),
        "est_time": est_time_str or None,
        "disclaimer": disclaimer,
    }


def _spawn_holding_estimate_refresh(code: str, name: str = "") -> None:
    """过期缓存的后台刷新；同一 code 进程内防重入。"""
    key = bare_code(code) or str(code or "").strip()
    if not key:
        return
    with _ESTIMATE_REFRESH_LOCK:
        if key in _ESTIMATE_REFRESH_INFLIGHT:
            return
        _ESTIMATE_REFRESH_INFLIGHT.add(key)

    async def _refresh() -> None:
        try:
            await refresh_fund_row(code, name=name)
        except Exception as exc:  # noqa: BLE001 - 后台失败不影响持仓响应
            logger.info("holding fund estimate refresh %s unavailable: %s", code, exc)
        finally:
            with _ESTIMATE_REFRESH_LOCK:
                _ESTIMATE_REFRESH_INFLIGHT.discard(key)

    try:
        spawn_background_task(_refresh(), name=f"holding-estimate-refresh-{key}")
    except Exception as exc:  # noqa: BLE001 - spawn 失败释放 in-flight
        with _ESTIMATE_REFRESH_LOCK:
            _ESTIMATE_REFRESH_INFLIGHT.discard(key)
        logger.info("holding fund estimate refresh spawn %s skipped: %s", code, exc)


async def _fetch_fund_estimates(
    codes: list[str], generate: bool = True
) -> dict[str, dict]:
    """SWR：新鲜缓存直接用；过期返回旧值并后台刷新；miss 同步估算并写缓存。"""
    out: dict[str, dict] = {}
    cleaned = [str(code or "").strip() for code in codes if str(code or "").strip()]
    if not cleaned:
        return out
    try:
        cached = read_estimate_cache_many(cleaned)
    except Exception as exc:  # noqa: BLE001 - 缓存失败：generate 时退回逐只估算
        logger.info("holding fund estimate cache unavailable: %s", exc)
        cached = {}
    if not isinstance(cached, dict):
        cached = {}

    def _cached_row(code: str) -> dict | None:
        for key in (code, bare_code(code), _fund_code(code)):
            if not key:
                continue
            row = cached.get(key)
            if isinstance(row, dict):
                return row
        return None

    for code in cleaned:
        row = _cached_row(code)
        if row is None:
            if generate:
                try:
                    row = await estimate(code, write_cache=True)
                except Exception as exc:  # noqa: BLE001 - 单基金失败不挂整批
                    logger.info("holding fund estimate %s unavailable: %s", code, exc)
                    row = None
        elif generate and is_est_stale(row.get("updated_at")):
            _spawn_holding_estimate_refresh(code, name=str(row.get("name") or ""))
        out[code] = _pack_fund_estimate(row if isinstance(row, dict) else None)
    return out


def _holding_dict(row) -> dict:
    return dict(row)


def _get_owned_holding(conn, user_id: int, holding_id: int):
    row = conn.execute(
        "SELECT * FROM holdings WHERE id = ? AND user_id = ?",
        (holding_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="持仓不存在")
    return row


@router.get("")
def list_holdings(user: dict = Depends(get_current_user)):  # noqa: B008
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM holdings WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user["id"],),
        ).fetchall()
    return {"items": [_holding_dict(row) for row in rows]}


@router.get("/quotes")
async def list_holding_quotes(
    include_funds: bool = Query(default=True),
    generate_estimates: bool = Query(default=True),
    only_funds: bool = Query(default=False),
    user: dict = Depends(get_current_user),  # noqa: B008
):
    """返回当前用户 active 股票/基金/黄金行情。单只失败不挂整体。

    only_funds=true 时只查/返回 fund，跳过股票行情与黄金；优先于 include_funds。
    generate_estimates=0 时只读 fund_estimate_cache，不调用 estimate()。
    """
    if only_funds:
        wanted = ["fund"]
    else:
        wanted = list(_QUOTE_ASSET_TYPES)
        if include_funds:
            wanted.append("fund")
        wanted.append("gold")
    placeholders = ", ".join("?" for _ in wanted)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT symbol, asset_type, market, gold_sub_type FROM holdings "
            f"WHERE user_id = ? AND status = 'active' "
            f"AND asset_type IN ({placeholders}) ORDER BY id",
            (user["id"], *wanted),
        ).fetchall()
        holdings = [dict(row) for row in rows]

    equity_holdings = [
        row
        for row in holdings
        if (not only_funds) and row.get("asset_type") in _QUOTE_ASSET_TYPES
    ]
    fund_holdings = [
        row
        for row in holdings
        if (only_funds or include_funds) and row.get("asset_type") == "fund"
    ]

    quote_key_by_holding: list[tuple[dict, str]] = []
    quote_keys: list[str] = []
    seen_keys: set[str] = set()
    for holding in equity_holdings:
        key = to_quote_symbol(
            holding["symbol"],
            holding["asset_type"],
            holding.get("market"),
        )
        normalized_key = key.strip().lower()
        if not normalized_key:
            continue
        quote_key_by_holding.append((holding, normalized_key))
        if normalized_key not in seen_keys:
            quote_keys.append(key)
            seen_keys.add(normalized_key)

    quote_map: dict[str, dict] = {}
    for start in range(0, len(quote_keys), _QUOTE_BATCH_SIZE):
        batch = quote_keys[start : start + _QUOTE_BATCH_SIZE]
        try:
            fetched = await fetch_realtime_map(batch)
        except Exception as exc:  # noqa: BLE001 - 单批失败不阻断其余行情
            logger.info("holding quotes batch unavailable: %s", exc)
            continue
        if isinstance(fetched, dict):
            quote_map.update(
                {
                    str(key).strip().lower(): value
                    for key, value in fetched.items()
                    if isinstance(value, dict)
                }
            )

    items: dict[str, dict] = {}
    for holding, quote_key in quote_key_by_holding:
        quote = quote_map.get(quote_key)
        if quote is None:
            continue
        quote_time = quote.get("time") or quote.get("quote_time") or None
        items[holding["symbol"]] = {
            "price": _number_string(
                quote.get("last")
                if quote.get("last") is not None
                else quote.get("price")
            ),
            "prev_close": _number_string(quote.get("prev_close")),
            "change_pct": _number_string(
                quote.get("change_percent")
                if quote.get("change_percent") is not None
                else quote.get("change_pct")
            ),
            "quote_time": str(quote_time) if quote_time else None,
            "source": str(quote.get("source") or "qt.gtimg.cn"),
        }

    if fund_holdings:
        snap_map: dict[str, dict] = {}
        try:
            snap_map = await fetch_live_nav_snapshots(
                [str(row.get("symbol") or "") for row in fund_holdings]
            )
        except Exception as exc:  # noqa: BLE001 - 整批净值失败不影响股票
            logger.info("holding fund quotes unavailable: %s", exc)
            snap_map = {}
        if not isinstance(snap_map, dict):
            snap_map = {}
        estimate_map: dict[str, dict] = {}
        fund_codes = [
            str(row.get("symbol") or "").strip()
            for row in fund_holdings
            if str(row.get("symbol") or "").strip()
        ]
        try:
            fetched_est = await _fetch_fund_estimates(
                fund_codes, generate=generate_estimates
            )
            if isinstance(fetched_est, dict):
                estimate_map = fetched_est
        except Exception as exc:  # noqa: BLE001 - 估算失败不挂 quotes
            logger.info("holding fund estimates unavailable: %s", exc)
        for holding in fund_holdings:
            symbol = str(holding.get("symbol") or "").strip()
            if not symbol:
                continue
            try:
                snap = snap_map.get(symbol)
                if snap is None:
                    snap = snap_map.get(_fund_code(symbol))
                if not isinstance(snap, dict):
                    continue
                item = _fund_quote_item(snap)
                if item is None:
                    continue
                est = estimate_map.get(symbol)
                if not isinstance(est, dict):
                    est = estimate_map.get(_fund_code(symbol))
                if not isinstance(est, dict):
                    est = {}
                item["estimate_nav"] = est.get("est_nav")
                item["estimate_change_pct"] = est.get("est_change_pct")
                item["estimate_time"] = est.get("est_time")
                item["estimate_disclaimer"] = est.get("disclaimer")
                items[symbol] = item
            except Exception as exc:  # noqa: BLE001 - 单基金失败缺省
                logger.info("holding fund quote %s unavailable: %s", symbol, exc)

    gold_holdings = (
        []
        if only_funds
        else [row for row in holdings if row.get("asset_type") == "gold"]
    )
    need_sge = any(
        str(row.get("gold_sub_type") or "").lower() == "physical"
        for row in gold_holdings
    )
    need_autd = any(
        str(row.get("gold_sub_type") or "").lower() == "accumulated"
        for row in gold_holdings
    )
    sge_quote: dict | None = None
    autd_quote: dict | None = None
    if need_sge:
        try:
            fetched = await _fetch_sge_quote()
            if isinstance(fetched, dict) and fetched.get("price") is not None:
                sge_quote = fetched
        except Exception as exc:  # noqa: BLE001 - 实物金失败不挂整体
            logger.info("holding sge quote unavailable: %s", exc)
    if need_autd:
        try:
            fetched = await _fetch_autd_quote()
            if isinstance(fetched, dict) and fetched.get("price") is not None:
                autd_quote = fetched
        except Exception as exc:  # noqa: BLE001 - 积存金失败不挂整体
            logger.info("holding autd quote unavailable: %s", exc)
    for holding in gold_holdings:
        symbol = str(holding.get("symbol") or "").strip()
        if not symbol:
            continue
        sub = str(holding.get("gold_sub_type") or "").lower()
        try:
            quote = None
            if sub == "physical":
                quote = sge_quote
            elif sub == "accumulated":
                quote = autd_quote
            if not isinstance(quote, dict) or quote.get("price") is None:
                continue
            items[symbol] = {
                "price": quote.get("price"),
                "prev_close": quote.get("prev_close"),
                "change_pct": quote.get("change_pct"),
                "quote_time": quote.get("quote_time"),
                "source": str(quote.get("source") or ""),
            }
        except Exception as exc:  # noqa: BLE001 - 单只黄金失败缺省
            logger.info("holding gold quote %s unavailable: %s", symbol, exc)
    return {"items": items}


@router.get("/fx")
async def get_holding_fx(
    user: dict = Depends(get_current_user),  # noqa: ARG001, B008
):
    """返回美元/港币兑人民币；上游不可用时保持 200 并显式降级。"""
    now = time.monotonic()
    cached = _FX_CACHE.get("value")
    if cached is not None and now < float(_FX_CACHE.get("expires_at") or 0):
        return cached
    try:
        value = _parse_fx_payload(await _fetch_fx_payload())
    except Exception as exc:  # noqa: BLE001 - 汇率不可用不能拖垮持仓页
        logger.info("holding fx unavailable: %s", exc)
        value = {
            "USDCNY": None,
            "HKDCNY": None,
            "ts": _utc_now_iso(),
            "source": "unavailable",
        }
    _FX_CACHE["value"] = value
    _FX_CACHE["expires_at"] = now + _FX_TTL_SECONDS
    return value


@router.get("/gold-banks")
def list_gold_banks(
    user: dict = Depends(get_current_user),  # noqa: ARG001, B008
):
    """积存金银行常量清单（MVP 6 家）。"""
    return {"banks": [dict(row) for row in _GOLD_BANKS]}


@router.get("/gold-price")
async def get_gold_price(
    sub: str | None = Query(default=None),
    user: dict = Depends(get_current_user),  # noqa: ARG001, B008
):
    """录入弹窗取实时金价：physical=AU9999，accumulated=AU(T+D)。失败保持 200。"""
    kind = (_text(sub) or "").lower()
    if kind not in _GOLD_SUB_TYPES:
        raise HTTPException(status_code=400, detail="sub 仅支持 accumulated|physical")
    try:
        fetched = await (
            _fetch_sge_quote() if kind == "physical" else _fetch_autd_quote()
        )
    except Exception as exc:  # noqa: BLE001 - 取价失败给前端降级，不 500
        logger.info("holding gold-price %s unavailable: %s", kind, exc)
        fetched = None
    if not isinstance(fetched, dict):
        return {"price": None, "ts": None, "source": None}
    ts = str(fetched.get("quote_time") or fetched.get("ts") or "").strip()
    source = str(fetched.get("source") or "").strip()
    return {
        "price": _number_string(fetched.get("price")),
        "ts": ts or None,
        "source": source or None,
    }


def _extract_ocr_json_array(content: str) -> str:
    """去掉 ```json fence，再截取第一个 JSON 数组（与 knowledge_relations 同策略）。"""
    cleaned = str(content or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned[3:].lstrip()
        if cleaned[:4].lower() == "json":
            cleaned = cleaned[4:].lstrip()
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3].rstrip()

    array_start = cleaned.find("[")
    array_end = cleaned.rfind("]")
    if array_start >= 0 and array_end >= array_start:
        return cleaned[array_start : array_end + 1]
    return cleaned


def _normalize_ocr_item(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    asset_type = (_text(raw.get("asset_type"), default="") or "").lower()
    if asset_type not in _ASSET_TYPES:
        return None
    gold_sub_type = _text(raw.get("gold_sub_type"))
    if gold_sub_type is not None:
        gold_sub_type = gold_sub_type.lower()
        if gold_sub_type not in _GOLD_SUB_TYPES:
            gold_sub_type = None
    if asset_type != "gold":
        gold_sub_type = None
    currency = (_text(raw.get("currency"), default="CNY") or "CNY").upper()
    if currency not in _OCR_CURRENCIES:
        currency = "CNY"
    return {
        "asset_type": asset_type,
        "gold_sub_type": gold_sub_type,
        "symbol": _text(raw.get("symbol"), default="") or "",
        "name": _text(raw.get("name"), default="") or "",
        "quantity": _number_string(raw.get("quantity")),
        "cost_price": _number_string(raw.get("cost_price")),
        "market_value": _number_string(raw.get("market_value")),
        "profit": _number_string(raw.get("profit")),
        "currency": currency,
        "bank_code": _text(raw.get("bank_code")),
    }


def _ifund_base_url() -> str:
    """与 agent_tools_ifund_mcp._ifund_mcp_env 一致：IFUND_BASE_URL 缺省本机 8003。"""
    return (os.environ.get("IFUND_BASE_URL") or _IFUND_DEFAULT_BASE).rstrip("/")


def _fund_search_keywords(name: str) -> list[str]:
    query = name.strip()
    if not query:
        return []
    keywords = [query]
    stripped = _FUND_SHARE_SUFFIX_RE.sub("", query).strip()
    if stripped and stripped != query:
        keywords.append(stripped)
    return keywords


def _fund_rows_from_search_payload(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("items") or payload.get("data") or payload.get("funds") or []
    else:
        rows = []
    return [row for row in rows if isinstance(row, dict)]


def _pick_fund_code(rows: list[dict], name: str) -> str | None:
    for row in rows:
        row_name = str(row.get("name") or row.get("fund_name") or "").strip()
        if row_name == name:
            code = str(row.get("code") or "").strip()
            if code:
                return code
    if not rows:
        return None
    code = str(rows[0].get("code") or "").strip()
    return code or None


def _search_ifund_funds(keyword: str) -> list[dict]:
    url = f"{_ifund_base_url()}/api/fund/search"
    with httpx.Client(timeout=5.0) as client:
        response = client.get(url, params={"keyword": keyword})
        response.raise_for_status()
        return _fund_rows_from_search_payload(response.json())


def _resolve_symbol_from_catalog(name: str) -> str | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT code FROM security_catalog WHERE name = ? LIMIT 1",
            (name,),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT code FROM security_catalog WHERE name LIKE ? LIMIT 1",
                (f"%{name}%",),
            ).fetchone()
    if row is None:
        return None
    code = str(row["code"] if "code" in row.keys() else row[0] or "").strip()
    return code or None


def _resolve_symbol_by_name(asset_type: str, name: str) -> str | None:
    """名称反查代码；模块级可注入。失败/未命中一律 None，不抛。"""
    kind = (asset_type or "").strip().lower()
    query = (name or "").strip()
    if not query:
        return None
    try:
        if kind == "fund":
            for keyword in _fund_search_keywords(query):
                rows = _search_ifund_funds(keyword)
                if not rows:
                    continue
                return _pick_fund_code(rows, query)
            return None
        if kind in {"stock", "hk", "us"}:
            return _resolve_symbol_from_catalog(query)
        return None
    except Exception as exc:  # noqa: BLE001 - OCR 预填失败保持空码，不阻断识别
        logger.info("ocr symbol resolve failed: %s", exc)
        return None


def _parse_ocr_items(raw: Any) -> list[dict]:
    """解析 vision 原文为 items；非 JSON / 非数组 → 422。"""
    if isinstance(raw, list):
        payload = raw
    else:
        try:
            payload = json.loads(_extract_ocr_json_array(raw))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=_OCR_FAIL_DETAIL) from exc
    if not isinstance(payload, list):
        raise HTTPException(status_code=422, detail=_OCR_FAIL_DETAIL)
    items: list[dict] = []
    for row in payload:
        item = _normalize_ocr_item(row)
        if item is None:
            continue
        if not item["symbol"] and item["name"]:
            try:
                resolved = _resolve_symbol_by_name(item["asset_type"], item["name"])
            except Exception as exc:  # noqa: BLE001 - 反查失败保持空，前端可手选
                logger.info("ocr symbol resolve skipped: %s", exc)
                resolved = None
            if resolved:
                item["symbol"] = resolved
        items.append(item)
    return items


async def _vision_parse_holding_image(image_path: str) -> str:
    """把本地截图交给 vision 模型，返回原文。测试可 monkeypatch。

    传图方式与 chat.py 一致：本地路径 → agent_runtime._user_message_content
    编成 openai image_url（data:...;base64,...），模型 key 走
    resolve_model_route(has_vision=True) 的 vision_model_key。
    """
    from .agent_runtime import _user_message_content

    route = resolve_model_route("auto", has_vision=True)
    user_content = _user_message_content(_OCR_USER_PROMPT, [str(image_path)])
    result = await chat_completion(
        route.key,
        [
            {"role": "system", "content": _OCR_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        stream=False,
        temperature=0,
    )
    if not isinstance(result, dict):
        raise ValueError("vision 响应不是对象")
    return str(result.get("content") or "")


@router.post("/ocr")
async def ocr_holdings(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),  # noqa: B008
):
    """截图识图预填：uploads 落盘 → vision → {items}；不落库。"""
    chunks: list[bytes] = []
    total = 0
    limit = int(config.UPLOAD_MAX_BYTES)
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > limit:
            raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
        chunks.append(piece)
    data = b"".join(chunks)
    kind, _ext = classify_upload(file.filename, file.content_type, data)
    if kind != "image":
        raise HTTPException(status_code=400, detail="不支持的文件类型")
    saved = save_bytes(data, file.filename, file.content_type, user["id"])
    path = resolve_upload_path(saved["id"], user["id"])
    # OCR 只预填、不落库；识别完成后删除临时图，避免 uploads 堆积敏感截图。
    try:
        if path is None:
            raise HTTPException(status_code=422, detail=_OCR_FAIL_DETAIL)
        raw = _vision_parse_holding_image(str(path))
        if inspect.isawaitable(raw):
            raw = await raw
        return {"items": _parse_ocr_items(raw)}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - vision/解析失败统一降级手工录入
        logger.info("holding ocr failed: %s", exc)
        raise HTTPException(status_code=422, detail=_OCR_FAIL_DETAIL) from exc
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.info("ocr temp image cleanup skipped: %s", exc)


@router.post("", status_code=201)
def create_holding(
    body: HoldingCreate,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    asset_type = (_text(body.asset_type, default="") or "").lower()
    if asset_type not in _ASSET_TYPES:
        raise HTTPException(
            status_code=400,
            detail="asset_type 仅支持 stock|hk|us|fund|gold",
        )

    gold_sub_type = _text(body.gold_sub_type)
    if gold_sub_type is not None:
        gold_sub_type = gold_sub_type.lower()
        if gold_sub_type not in _GOLD_SUB_TYPES:
            raise HTTPException(
                status_code=400,
                detail="gold_sub_type 仅支持 accumulated|physical",
            )
    if asset_type == "gold" and gold_sub_type is None:
        raise HTTPException(status_code=400, detail="gold 持仓必须填写 gold_sub_type")
    if asset_type != "gold":
        gold_sub_type = None

    symbol = _text(body.symbol, default="") or ""
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    quantity = _optional_quantity(body.quantity)
    cost_price, cost_amount = _costs(quantity, body.cost_price, body.cost_amount)

    values = (
        user["id"],
        asset_type,
        gold_sub_type,
        symbol,
        _text(body.name, default="") or "",
        _text(body.market, default="CN") or "CN",
        _text(body.currency, default="CNY") or "CNY",
        _quantity_db(quantity),
        cost_price,
        cost_amount,
        _text(body.bank_code),
        _text(body.buy_date),
        _text(body.account),
        _text(body.note),
    )
    with get_conn() as conn:
        duplicate = conn.execute(
            "SELECT id FROM holdings "
            "WHERE user_id = ? AND asset_type = ? AND symbol = ? "
            "AND (gold_sub_type = ? OR (gold_sub_type IS NULL AND ? IS NULL))",
            (user["id"], asset_type, symbol, gold_sub_type, gold_sub_type),
        ).fetchone()
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="该持仓已存在")
        cur = conn.execute(
            "INSERT INTO holdings "
            "(user_id, asset_type, gold_sub_type, symbol, name, market, currency, "
            "quantity, cost_price, cost_amount, bank_code, buy_date, account, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        row = conn.execute(
            "SELECT * FROM holdings WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"]),
        ).fetchone()
    return _holding_dict(row)


@router.put("/{holding_id}")
def update_holding(
    holding_id: int,
    body: HoldingUpdate,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    fields_set = body.model_fields_set
    with get_conn() as conn:
        row = _get_owned_holding(conn, user["id"], holding_id)
        assignments: list[str] = []
        params: list[Any] = []

        quantity_changed = "quantity" in fields_set
        quantity = (
            _optional_quantity(body.quantity)
            if quantity_changed
            else _optional_quantity(row["quantity"])
        )
        if quantity_changed:
            assignments.append("quantity = ?")
            params.append(_quantity_db(quantity))

        price_changed = "cost_price" in fields_set
        amount_changed = "cost_amount" in fields_set
        if price_changed or amount_changed or quantity_changed:
            if price_changed and not amount_changed:
                if body.cost_price is None:
                    price_raw, amount_raw = None, row["cost_amount"]
                else:
                    price_raw, amount_raw = body.cost_price, None
            elif amount_changed and not price_changed:
                if body.cost_amount is None:
                    price_raw, amount_raw = row["cost_price"], None
                else:
                    price_raw, amount_raw = None, body.cost_amount
            elif price_changed and amount_changed:
                price_raw, amount_raw = body.cost_price, body.cost_amount
            elif row["cost_price"] is not None:
                price_raw, amount_raw = row["cost_price"], None
            else:
                price_raw, amount_raw = None, row["cost_amount"]
            cost_price, cost_amount = _costs(quantity, price_raw, amount_raw)
            assignments.extend(("cost_price = ?", "cost_amount = ?"))
            params.extend((cost_price, cost_amount))

        for field_name in ("buy_date", "account", "note"):
            if field_name in fields_set:
                assignments.append(f"{field_name} = ?")
                params.append(_text(getattr(body, field_name)))

        if assignments:
            assignments.append("updated_at = datetime('now')")
            params.extend((holding_id, user["id"]))
            conn.execute(
                f"UPDATE holdings SET {', '.join(assignments)} "
                "WHERE id = ? AND user_id = ?",
                params,
            )
            row = _get_owned_holding(conn, user["id"], holding_id)
    return _holding_dict(row)


@router.delete("/{holding_id}")
def delete_holding(
    holding_id: int,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    with get_conn() as conn:
        _get_owned_holding(conn, user["id"], holding_id)
        conn.execute(
            "DELETE FROM holdings WHERE id = ? AND user_id = ?",
            (holding_id, user["id"]),
        )
    return {"deleted": holding_id}
