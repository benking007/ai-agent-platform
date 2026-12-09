"""fin-data 代理：金融 API 由 fin-data 端点直接提供，本服务仅做透传 / 组合。

基址取环境变量 FIN_DATA_BASE_URL（默认 http://127.0.0.1:8000），普通透传 httpx 超时 5s。
上游参数类 4xx（400/404/422）透传原状态码；其余 4xx（鉴权等）与 5xx 仍包装 502，
超时包装 504，不可达包装 502。文案按类给出：缺参 / 取值越界 / 格式非法 / 枚举非法 /
业务规则 / 数据不存在；5xx / 超时 / 不可达为「上游不可用、可重试」。

stock dossier 走三层可用性策略（上游聚合端点内部子查询慢，直连验证为 fin-data 上游问题）：
1) 主路径：composite/stock-dossier 超时从 15s 放宽到 25s，允许部分成功
   （响应 JSON 已有可用字段即透传，不因个别字段缺失整体失败）；
2) 失败回退：主路径超时 / 5xx / 空载荷时，用原子端点拼装最小可用诊断包
   （行情 / 估值 / 财务 / 资金，全部走 fin-data），返回结构与主路径尽量一致；
3) 每个原子请求独立 8s 超时、独立容错，任一失败只缺字段不整体失败；
   回退组装并发执行，总预算 30s，超预算返回已取得的字段。
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query

from . import config
from .auth import get_current_user
from .fin_data_token import fin_data_headers
from .http_pool import LoopBoundPool
from .dossier_identity import apply_master_display, apply_search_display, pick_master_row
from .security_master import search_security_master

logger = logging.getLogger(__name__)
_INTRADAY_PERIODS = {"1", "5", "15", "30", "60"}
_US_TICKER = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]{0,15}$")
_A_MARKETS = {"SH", "SZ", "BJ"}

router = APIRouter(tags=["proxy"], dependencies=[Depends(get_current_user)])

_TIMEOUT = config.HTTP_TIMEOUT
_DOSSIER_TIMEOUT = config.HTTP_DOSSIER_TIMEOUT
_STOCK_DOSSIER_TIMEOUT = config.HTTP_STOCK_DOSSIER_TIMEOUT
_FALLBACK_TIMEOUT = config.HTTP_FALLBACK_TIMEOUT
_FALLBACK_BUDGET = config.HTTP_FALLBACK_BUDGET

# 上游参数类 4xx（参数/路径不合法）透传原状态码；其余 4xx（鉴权等）与 5xx 仍包装 502。
_UPSTREAM_CLIENT_PASSTHROUGH = {400, 404, 422}

_pool = LoopBoundPool(
    lambda: httpx.AsyncClient(
        timeout=httpx.Timeout(_TIMEOUT),
        limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
    )
)


def _client() -> httpx.AsyncClient:
    return _pool.get()


def _reset_clients_for_tests() -> None:
    _pool.reset_for_tests()


async def close_http_client() -> None:
    await _pool.close()


# fin-data conditions 等接口可能同时给 error=realtime_* 与 error_code=语义码。
_UPSTREAM_CODE_ALIASES = {
    "realtime_conditions_busy": "queue_full",
    "realtime_upstream_timeout": "upstream_timeout",
    "realtime_conditions_upstream_error": "upstream_error",
}
_UPSTREAM_USER_MESSAGES = {
    "queue_full": "上游服务繁忙，请稍后重试。",
    "upstream_timeout": "上游请求超时，请稍后重试。",
    "upstream_error": "上游服务暂时故障，请稍后重试。",
    "upstream_http_error": "上游服务返回错误，请稍后重试。",
    "upstream_unreachable": "上游服务不可达，请稍后重试。",
    "upstream_fault": "上游服务暂时故障，请稍后重试。",
    "upstream_unavailable": "上游服务暂时不可用，请稍后重试。",
}

_LOC_POSITION_WORDS = frozenset(
    {"query", "path", "header", "cookie", "body", "form", "file"}
)
_PYDANTIC_TYPE_TO_CODE = {
    "missing": "missing_param",
    "less_than_equal": "value_out_of_range",
    "greater_than_equal": "value_out_of_range",
    "less_than": "value_out_of_range",
    "greater_than": "value_out_of_range",
    "int_parsing": "invalid_format",
    "float_parsing": "invalid_format",
    "date_parsing": "invalid_format",
    "bool_parsing": "invalid_format",
    "literal_error": "bad_enum",
    "enum": "bad_enum",
    "too_long": "value_out_of_range",
    "too_short": "value_out_of_range",
    "string_too_long": "value_out_of_range",
    "string_too_short": "value_out_of_range",
}
_INFRA_ERROR_CODES = frozenset(
    {
        "queue_full",
        "upstream_timeout",
        "upstream_error",
        "upstream_http_error",
        "upstream_unreachable",
        "upstream_fault",
        "upstream_unavailable",
    }
)
_ERROR_CLASS_PREFIX = {
    "missing": "缺参",
    "range": "取值越界",
    "format": "格式非法",
    "enum": "枚举非法",
    "business": "业务规则",
    "not_found": "数据不存在",
    "infra": "上游不可用、可重试",
}


def canonical_upstream_error_code(code: object) -> str:
    """Prefer the semantic error_code (queue_full / upstream_timeout) over aliases."""
    raw = str(code or "").strip()
    return _UPSTREAM_CODE_ALIASES.get(raw, raw)


def public_message_for_upstream_code(code: object) -> str | None:
    """User-facing text for known upstream codes; None if the caller should keep a generic line."""
    mapped = canonical_upstream_error_code(code)
    return _UPSTREAM_USER_MESSAGES.get(mapped)


def _mapping_error_code(payload: Mapping[str, Any]) -> str:
    return canonical_upstream_error_code(
        payload.get("error_code") or payload.get("error") or payload.get("code") or ""
    )


def _normalize_pydantic_type(raw: object) -> str:
    text = str(raw or "").strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text


def _is_pydantic_error_item(item: object) -> bool:
    return isinstance(item, Mapping) and all(
        key in item for key in ("loc", "msg", "type")
    )


def _is_pydantic_error_list(detail: object) -> bool:
    return (
        isinstance(detail, list)
        and bool(detail)
        and all(_is_pydantic_error_item(item) for item in detail)
    )


def _param_name_from_loc(loc: object) -> str:
    if not isinstance(loc, (list, tuple)):
        return ""
    for part in loc:
        if isinstance(part, int):
            continue
        text = str(part).strip()
        if not text or text.casefold() in _LOC_POSITION_WORDS:
            continue
        return text
    return ""


def _pydantic_fields(items: list[Mapping[str, Any]]) -> list[str]:
    fields: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = _param_name_from_loc(item.get("loc"))
        if name and name not in seen:
            seen.add(name)
            fields.append(name)
    return fields


def _pydantic_ctx(item: Mapping[str, Any]) -> Mapping[str, Any]:
    ctx = item.get("ctx")
    return ctx if isinstance(ctx, Mapping) else {}


def _hint_from_pydantic_item(field: str, item: Mapping[str, Any]) -> str:
    ptype = _normalize_pydantic_type(item.get("type"))
    ctx = _pydantic_ctx(item)
    name = field.strip()
    if ptype == "missing":
        return f"{name} 为必填" if name else "该参数为必填"
    if ptype == "less_than_equal" and "le" in ctx:
        return f"{name} 上限 {ctx['le']}" if name else f"上限 {ctx['le']}"
    if ptype == "greater_than_equal" and "ge" in ctx:
        return f"{name} 下限 {ctx['ge']}" if name else f"下限 {ctx['ge']}"
    if ptype == "less_than" and "lt" in ctx:
        return f"{name} 须小于 {ctx['lt']}" if name else f"须小于 {ctx['lt']}"
    if ptype == "greater_than" and "gt" in ctx:
        return f"{name} 须大于 {ctx['gt']}" if name else f"须大于 {ctx['gt']}"
    if ptype == "int_parsing":
        return "值需为整数"
    if ptype == "float_parsing":
        return "值需为数字"
    if ptype == "date_parsing":
        return "值需为合法日期"
    if ptype == "bool_parsing":
        return "值需为布尔值"
    if ptype in {"literal_error", "enum"}:
        expected = ctx.get("expected")
        if expected not in (None, ""):
            return f"{name} 取值须为 {expected}" if name else f"取值须为 {expected}"
        return f"{name} 取值不在允许范围内" if name else "取值不在允许范围内"
    if ptype in {"too_long", "string_too_long"} and "max_length" in ctx:
        limit = ctx["max_length"]
        return f"{name} 长度上限 {limit}" if name else f"长度上限 {limit}"
    if ptype in {"too_short", "string_too_short"} and "min_length" in ctx:
        limit = ctx["min_length"]
        return f"{name} 长度下限 {limit}" if name else f"长度下限 {limit}"
    if name:
        return f"请修正参数 {name} 后重试"
    return "请按接口约束修正参数后重试"


def _message_from_pydantic_item(
    error_code: str, field: str, item: Mapping[str, Any]
) -> str:
    ctx = _pydantic_ctx(item)
    raw_msg = str(item.get("msg") or "").strip()
    name = field or "参数"
    if error_code == "missing_param":
        return f"缺参：{name} 为必填"
    if error_code == "value_out_of_range":
        if "le" in ctx:
            return f"取值越界：{name} 超过上限 {ctx['le']}"
        if "ge" in ctx:
            return f"取值越界：{name} 低于下限 {ctx['ge']}"
        if "lt" in ctx:
            return f"取值越界：{name} 须小于 {ctx['lt']}"
        if "gt" in ctx:
            return f"取值越界：{name} 须大于 {ctx['gt']}"
        if "max_length" in ctx:
            return f"取值越界：{name} 长度超过上限 {ctx['max_length']}"
        if "min_length" in ctx:
            return f"取值越界：{name} 长度低于下限 {ctx['min_length']}"
        extra = f"（{raw_msg}）" if raw_msg else ""
        return f"取值越界：{name} 超出允许范围{extra}"
    if error_code == "invalid_format":
        kind = {
            "int_parsing": "整数",
            "float_parsing": "数字",
            "date_parsing": "日期",
            "bool_parsing": "布尔值",
        }.get(_normalize_pydantic_type(item.get("type")), "合法格式")
        return f"格式非法：{name} 值需为{kind}"
    if error_code == "bad_enum":
        expected = ctx.get("expected")
        if expected not in (None, ""):
            return f"枚举非法：{name} 取值须为 {expected}"
        return f"枚举非法：{name} 取值不在允许范围内"
    if raw_msg:
        return f"业务规则：{name} {raw_msg}"
    return f"业务规则：{name} 不符合接口约束"


def classify_upstream_error_class(error_code: object, status_code: int) -> str:
    """Map a structured code + HTTP status onto a message class."""
    code = canonical_upstream_error_code(error_code)
    if code in _INFRA_ERROR_CODES or status_code >= 500:
        return "infra"
    if code == "missing_param" or code.startswith("missing_"):
        return "missing"
    if code == "value_out_of_range" or "out_of_range" in code:
        return "range"
    if code in {"invalid_format", "invalid_date", "invalid_date_range"}:
        return "format"
    if code.endswith("_parsing"):
        return "format"
    if code == "bad_enum" or code.startswith("bad_"):
        return "enum"
    if code in {"data_not_found", "not_found"} or status_code == 404:
        return "not_found"
    if 400 <= status_code < 500:
        return "business"
    return "infra"


def is_infrastructure_error_code(error_code: object) -> bool:
    return canonical_upstream_error_code(error_code) in _INFRA_ERROR_CODES


def _hint_from_structured_code(error_code: str, error_class: str) -> str:
    if error_code.startswith("missing_") and len(error_code) > 8:
        name = error_code[len("missing_") :]
        if name and name != "param":
            return f"{name} 为必填"
    return {
        "missing": "请补齐必填参数后重试",
        "range": "请将参数调整到允许范围内后重试",
        "format": "请按接口要求的格式修正参数后重试",
        "enum": "请改用接口允许的枚举值后重试",
        "not_found": "请核对路径或标的后重试",
        "business": "请按接口约束修正参数后重试",
        "infra": "上游暂时不可用，请稍后重试",
    }.get(error_class, "请按接口约束修正参数后重试")


def _prefixed_message(error_class: str, body: str) -> str:
    prefix = _ERROR_CLASS_PREFIX.get(error_class, "业务规则")
    text = (body or "").strip()
    if not text:
        return prefix
    if text.startswith((f"{prefix}：", f"{prefix}:")):
        return text
    return f"{prefix}：{text}"


def _as_pydantic_errors(detail: object) -> list[Mapping[str, Any]] | None:
    if _is_pydantic_error_list(detail):
        return detail  # type: ignore[return-value]
    if isinstance(detail, Mapping):
        nested = detail.get("detail")
        if _is_pydantic_error_list(nested) and not _mapping_error_code(detail):
            return nested  # type: ignore[return-value]
    return None


def _payload_from_pydantic(
    status_code: int, items: list[Mapping[str, Any]]
) -> dict[str, Any]:
    fields = _pydantic_fields(items)
    primary = items[0]
    error_code = _PYDANTIC_TYPE_TO_CODE.get(
        _normalize_pydantic_type(primary.get("type")), "invalid_param"
    )
    detail_text = "; ".join(
        str(item.get("msg") or "").strip()
        for item in items
        if str(item.get("msg") or "").strip()
    )
    field = fields[0] if fields else ""
    return {
        "error_code": error_code,
        "upstream_status": status_code,
        "retryable": False,
        "detail": detail_text,
        "message": _message_from_pydantic_item(error_code, field, primary),
        "fields": fields,
        "hint": _hint_from_pydantic_item(field, primary),
    }


def _unpack_upstream_detail(detail: object) -> tuple[str, str]:
    """Return (error_code, detail_text). Unpack Mapping before stringify."""
    pydantic_items = _as_pydantic_errors(detail)
    if pydantic_items is not None:
        return "", "; ".join(
            str(item.get("msg") or "").strip()
            for item in pydantic_items
            if str(item.get("msg") or "").strip()
        )
    if isinstance(detail, Mapping):
        nested = detail.get("detail")
        if isinstance(nested, Mapping):
            code = _mapping_error_code(detail) or _mapping_error_code(nested)
            text = str(
                detail.get("message")
                or nested.get("message")
                or nested.get("detail")
                or ""
            ).strip()
            return code, text
        code = _mapping_error_code(detail)
        if nested not in (None, "") and not _is_pydantic_error_list(nested):
            text = str(nested).strip()
        else:
            text = str(detail.get("message") or "").strip()
        return code, text or code
    return "", "" if detail is None else str(detail)


def _retryable_from_detail(detail: object, status_code: int) -> bool:
    """4xx stay non-retryable; otherwise honor an explicit upstream retryable flag."""
    if 400 <= status_code < 500:
        return False
    if isinstance(detail, Mapping):
        if isinstance(detail.get("retryable"), bool):
            return bool(detail["retryable"])
        nested = detail.get("detail")
        if isinstance(nested, Mapping) and isinstance(nested.get("retryable"), bool):
            return bool(nested["retryable"])
    return True


def _upstream_http_payload(status_code: int, detail: object) -> dict[str, Any]:
    pydantic_items = _as_pydantic_errors(detail)
    if pydantic_items is not None:
        return _payload_from_pydantic(status_code, pydantic_items)

    error_code, detail_text = _unpack_upstream_detail(detail)
    retryable = _retryable_from_detail(detail, status_code)
    if 400 <= status_code < 500:
        if not error_code:
            error_code = "data_not_found" if status_code == 404 else "invalid_param"
        error_class = classify_upstream_error_class(error_code, status_code)
        message = _prefixed_message(error_class, detail_text or error_code)
        payload = {
            "error_code": error_code,
            "upstream_status": status_code,
            "retryable": retryable,
            "detail": detail_text,
            "message": message,
            "hint": _hint_from_structured_code(error_code, error_class),
        }
        return payload

    mapped = public_message_for_upstream_code(error_code) if error_code else None
    if not error_code:
        error_code = "upstream_fault"
    message = mapped or _prefixed_message(
        "infra", f"HTTP {status_code} {detail_text}".strip()
    )
    return {
        "error_code": error_code,
        "upstream_status": status_code,
        "retryable": retryable,
        "detail": detail_text,
        "message": message,
        "hint": _hint_from_structured_code(error_code, "infra"),
    }


def _upstream_http_detail(status_code: int, detail: object) -> str:
    """Format upstream HTTP error text. 参数类 4xx 透传原码；5xx 仍 502。"""
    return _upstream_http_payload(status_code, detail)["message"]


def _upstream_error_body(status_code: int, data: object, text: str) -> dict[str, Any]:
    raw_detail: object
    if isinstance(data, Mapping):
        if "detail" in data:
            raw_detail = data["detail"]
            if not isinstance(raw_detail, Mapping) and (
                data.get("error_code") or data.get("error") or data.get("code")
            ):
                raw_detail = data
        elif (
            data.get("error_code")
            or data.get("error")
            or data.get("code")
            or data.get("message")
        ):
            raw_detail = data
        else:
            raw_detail = (text or "")[:500]
    else:
        raw_detail = (text or "")[:500]
    return _upstream_http_payload(status_code, raw_detail)


async def _proxy_get(path: str, params: dict, timeout: float = _TIMEOUT) -> dict:
    """对得上开放库的读走开放库。没有对应数据集时临时仍读 fin-data（待金融库纳入）。"""
    from .mybot_turn_budget import record_external_io
    from .open_cutover import try_read
    from .open_financedb import OpenFinanceDbError

    try:
        opened = await asyncio.to_thread(try_read, path, params)
    except OpenFinanceDbError as exc:
        raise HTTPException(
            status_code=exc.status or 502,
            detail={
                "error_code": exc.error_code or "open_financedb_error",
                "message": str(exc),
                "path": path,
            },
        ) from exc
    if opened is not None:
        record_external_io(source="open_financedb")
        return opened
    record_external_io(source="fin_data_pending")
    return await _fin_data_get(path, params, timeout)


async def _fin_data_get(path: str, params: dict, timeout: float = _TIMEOUT) -> dict:
    """待金融库纳入：公开库还没有这条数据集，临时读取 fin-data。"""
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    try:
        resp = await _client().get(
            url,
            params=params,
            timeout=timeout,
            headers=fin_data_headers() or None,
        )
    except httpx.TimeoutException as exc:
        reason = str(exc) or f"{type(exc).__name__}（超时 {timeout}s）"
        raise HTTPException(
            status_code=504,
            detail={
                "error_code": "upstream_timeout",
                "upstream_status": None,
                "retryable": True,
                "detail": reason,
                "message": f"fin-data 上游请求超时（可重试）: {reason}",
                "pending_finance_db": True,
            },
        ) from exc
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_unreachable",
                "upstream_status": None,
                "retryable": True,
                "detail": reason,
                "message": f"fin-data 上游不可达（上游故障，可重试）: {reason}",
                "pending_finance_db": True,
            },
        ) from exc
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        body = _upstream_error_body(resp.status_code, data, resp.text or "")
        if isinstance(body, dict):
            body["pending_finance_db"] = True
        if resp.status_code in _UPSTREAM_CLIENT_PASSTHROUGH:
            raise HTTPException(status_code=resp.status_code, detail=body)
        raise HTTPException(status_code=502, detail=body)
    return data


@router.get("/api/quote/batch")
async def quote_batch(
    symbols: str = Query(
        ...,
        min_length=1,
        max_length=2048,
        description="逗号分隔的标的，如 sh600519,hk00700,usAAPL",
    ),
):
    """实时报价。股票走实时表，美股读 rt_us_k（没有快照留 us_daily），港美指数读 rt_global_idx，贵金属读 rt_precious。自选不读外汇。"""
    cleaned = symbols.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="symbols 不能为空")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) > 80:
        raise HTTPException(status_code=400, detail="symbols 最多 80 个")
    from .open_financedb import OpenFinanceDbError
    from .quotes import (
        classify_watchlist_symbols,
        load_global_index_quotes,
        load_precious_quotes,
        load_us_quotes,
        load_watchlist_open_quotes,
    )

    realtime, us, precious, indexes, pending = classify_watchlist_symbols(parts)
    rows: list = []
    items: list = []
    try:
        if realtime:
            opened_rows, mapped = await asyncio.to_thread(load_watchlist_open_quotes, realtime)
            rows.extend(opened_rows)
            items.extend(mapped.values())
        if precious:
            metal_rows, mapped = await asyncio.to_thread(load_precious_quotes, precious)
            rows.extend(metal_rows)
            items.extend(mapped.values())
    except OpenFinanceDbError as exc:
        raise HTTPException(
            status_code=exc.status or 502,
            detail={"message": str(exc), "error_code": exc.error_code},
        ) from exc
    if us:
        us_quotes = await asyncio.to_thread(load_us_quotes, us)
        items.extend(us_quotes.values())
    if indexes:
        index_quotes = await asyncio.to_thread(load_global_index_quotes, indexes)
        items.extend(index_quotes.values())
    pending_payload = None
    if pending:
        # 外汇已跳过。美股和港美指数不再打 fin-data 实时报价。其余对不上的标的暂时仍读 fin-data。
        pending_payload = await _fin_data_get(
            "/api/v1/realtime/quotes",
            {"symbols": ",".join(pending)},
        )
    if isinstance(pending_payload, dict) and isinstance(pending_payload.get("items"), list):
        items.extend(pending_payload["items"])
    open_hit = bool(rows) or any(
        str(item.get("quote_source") or "").startswith("open_financedb") for item in items
    )
    return {
        "rows": rows,
        "items": items,
        "pending_finance_db": pending,
        "source": "open:realtime" if open_hit else "fin-data",
        "fin_data": pending_payload,
    }


@router.get("/api/kline")
async def kline(
    symbol: str = Query(..., min_length=1, max_length=32),
    period: str = Query("5", description="分钟周期：1 / 5 / 15 / 30 / 60"),
    limit: int = Query(80, ge=1, le=500),
):
    """分钟 K 兼容端点；无非 XTick 替代源时显式降级，不伪造走势。"""
    key = str(period).strip()
    if key not in _INTRADAY_PERIODS:
        raise HTTPException(status_code=400, detail="period 仅支持 1/5/15/30/60")
    return {
        "symbol": symbol,
        "period": key,
        "requested_limit": limit,
        "available": False,
        "degraded": True,
        "reason": "intraday_kline_source_unavailable",
        "source": None,
        "items": [],
        "count": 0,
        "data_as_of": "2026-09-04",
        "partial": True,
        "note": "实时分钟 K 线暂无非 XTick 替代源；XTick 采集已于 2026-09-04 停用",
    }


def _map_basic_items(data) -> list[dict]:
    raw = None
    if isinstance(data, dict):
        raw = data.get("rows") if isinstance(data.get("rows"), list) else data.get("items")
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        ts_code = str(row.get("ts_code") or "")
        symbol = str(row.get("symbol") or ts_code.split(".")[0] or "")
        if not symbol:
            continue
        out.append(
            {
                "symbol": symbol,
                "name": row.get("name") or "",
                "ts_code": ts_code,
                "market": row.get("market") or "",
                "type": "stock",
            }
        )
    return out


def _map_etf_items(data) -> list[dict]:
    raw = None
    if isinstance(data, dict):
        raw = data.get("rows") if isinstance(data.get("rows"), list) else data.get("items")
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        ts_code = str(row.get("ts_code") or "")
        symbol = str(row.get("symbol") or ts_code.split(".")[0] or "")
        if not symbol:
            continue
        exchange = str(row.get("exchange") or "")
        if not exchange and "." in ts_code:
            exchange = ts_code.split(".")[-1]
        out.append(
            {
                "symbol": symbol,
                "name": row.get("csname")
                or row.get("extname")
                or row.get("name")
                or "",
                "ts_code": ts_code,
                "market": exchange or "CN",
                "type": "etf",
            }
        )
    return out


async def _search_etf_by_code(body: str) -> list[dict]:
    for suffix in (".SH", ".SZ"):
        data = await _proxy_get(
            "/api/v1/findata/etf/basic",
            {"ts_code": f"{body}{suffix}", "list_status": "L", "limit": 1},
        )
        items = _map_etf_items(data)
        if items:
            return items
    return []


async def _search_etf_by_name(raw: str, limit: int) -> list[dict]:
    needle = raw.lower()
    matched: list[dict] = []
    seen: set[str] = set()
    for exchange in ("SH", "SZ"):
        try:
            data = await _proxy_get(
                "/api/v1/findata/etf/basic",
                {"exchange": exchange, "list_status": "L", "limit": 5000},
            )
        except HTTPException:
            continue
        for item in _map_etf_items(data):
            key = str(item.get("ts_code") or item.get("symbol") or "")
            name = str(item.get("name") or "").lower()
            symbol = str(item.get("symbol") or "").lower()
            if needle not in name and needle not in symbol:
                continue
            if key in seen:
                continue
            seen.add(key)
            matched.append(item)
            if len(matched) >= limit:
                return matched
    return matched


def _local_master_query(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """本地目录行 → 主表精确查询。贵金属等没有主表市场的行不查。"""
    market = str(item.get("market") or "").upper()
    family = str(item.get("type") or "").lower()
    raw = str(item.get("symbol") or item.get("ts_code") or item.get("code") or "")
    code = raw.split(".", 1)[0].strip().upper()
    if not code:
        return None
    if market in {"A", "CN"} or family in {"stock", "fund", "etf"}:
        api_market = "A"
    elif market == "HK" or family == "hk" or raw.upper().endswith(".HK"):
        api_market = "HK"
        if code.isdigit():
            code = code.zfill(5)
    elif market == "US" or family == "us":
        api_market = "US"
        if code.endswith(".US"):
            code = code[:-3]
    else:
        return None
    return {
        "market": api_market,
        "code": code,
        "limit": 5,
        "include_quarantine": True,
    }


async def _master_row(params: Mapping[str, Any] | None, *needles: str) -> dict | None:
    if not params:
        return None
    try:
        payload = await _proxy_get("/api/v1/instruments", dict(params))
    except (HTTPException, httpx.HTTPError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("source") != "core_instruments":
        return None
    raw = payload.get("items")
    rows = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
    return pick_master_row(rows, *needles)


async def _overlay_local_items(items: list[dict]) -> list[dict]:
    overlaid: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            overlaid.append(item)
            continue
        query = _local_master_query(item)
        code = str(query.get("code") if query else "") 
        row = await _master_row(query, code, str(item.get("ts_code") or ""))
        overlaid.append(apply_search_display(item, row))
    return overlaid


async def _overlay_dossier_payload(payload: dict, code: str, market: str | None = None) -> dict:
    bare = re.sub(r"\.(SH|SZ|BJ|HK|US|OF)$", "", code.strip(), flags=re.IGNORECASE).upper()
    params: dict[str, Any] = {"code": bare, "limit": 5, "include_quarantine": True}
    if market:
        params["market"] = market
    row = await _master_row(params, bare, code)
    if row is None and market is None and bare.isdigit() and len(bare) == 5:
        row = await _master_row(
            {"market": "HK", "code": bare.zfill(5), "limit": 5, "include_quarantine": True},
            bare.zfill(5),
        )
    overlaid = apply_master_display(payload, row)
    basic = overlaid.get("basic")
    if isinstance(basic, dict) and isinstance(basic.get("items"), list) and row is not None:
        basic = dict(basic)
        basic["items"] = [
            apply_master_display(item, row) if isinstance(item, dict) else item
            for item in basic["items"]
        ]
        overlaid["basic"] = basic
    return overlaid


@router.get("/api/search")
async def search_symbols(
    q: str = Query(..., min_length=1, max_length=64),
    limit: int = Query(10, ge=1, le=50),
):
    """本地代码/名称模糊搜索；主数据未就绪时保留上游精确查询。"""
    raw = q.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="q 不能为空")
    local = await asyncio.to_thread(search_security_master, raw, limit)
    if local is not None:
        items = await _overlay_local_items(local)
        return {"q": raw, "source": "local", "items": items, "count": len(items)}
    try:
        return await _search_symbols_upstream(raw, limit)
    except (HTTPException, httpx.HTTPError, ValueError):
        return {"q": raw, "source": "tushare/stock/basic", "items": [], "count": 0}


def _map_instrument_search_item(row: dict) -> dict | None:
    """搜索命中。A 股 ETF 的 type 仍是 etf（搜索契约），粗类另记 instrument_type。"""
    market = str(row.get("market") or "").upper()
    code = str(row.get("code") or "").strip()
    if not code:
        symbol = str(row.get("symbol") or "").strip()
        code = symbol.split(".")[0] if symbol else ""
    if not code:
        return None
    coarse = str(row.get("instrument_type") or "").strip().lower()
    if market in _A_MARKETS:
        symbol = code.split(".")[0]
        item_type = "etf" if coarse == "etf" else "stock"
        ts_code = str(row.get("symbol") or f"{symbol}.{market}")
        item_market = market
    elif market == "HK":
        symbol = code.split(".")[0]
        if symbol.isdigit():
            symbol = symbol.zfill(5)
        item_type = "hk"
        ts_code = str(row.get("symbol") or f"{symbol}.HK")
        item_market = "HK"
    elif market == "US":
        symbol = code[:-3] if code.upper().endswith(".US") else code
        item_type = "us"
        ts_code = symbol
        item_market = "US"
    else:
        return None
    item = {
        "symbol": symbol,
        "name": row.get("name") or "",
        "ts_code": ts_code,
        "market": item_market,
        "type": item_type,
    }
    if coarse:
        item["instrument_type"] = coarse
    flag = str(row.get("governance_flag") or "").strip().lower()
    if flag:
        item["governance_flag"] = flag
    return item


async def _instrument_hits(params: dict) -> list[dict] | None:
    """主表搜索。非 ``source=core_instruments`` 或请求失败返回 None，调用方再问 Tushare。

    空列表也是未命中：搜索不写库，可以继续问旧 basic。同步路径则相反，200 空列表不降级。
    """
    try:
        data = await _proxy_get("/api/v1/instruments", params)
    except (HTTPException, httpx.HTTPError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("source") != "core_instruments":
        return None
    hits: list[dict] = []
    raw = data.get("items")
    if not isinstance(raw, list):
        return hits
    for row in raw:
        if not isinstance(row, dict):
            continue
        item = _map_instrument_search_item(row)
        if item:
            hits.append(item)
    return hits


async def _search_via_instruments(raw: str, body: str, limit: int) -> dict | None:
    queries: list[dict] = []
    if re.fullmatch(r"\d{6}", body):
        queries.append({"code": body, "market": "A", "limit": limit})
    elif re.fullmatch(r"\d{5}", body) or raw.lower().startswith("hk"):
        hk = body.zfill(5) if body.isdigit() else body
        queries.append({"code": hk, "market": "HK", "limit": limit})
    else:
        if _US_TICKER.fullmatch(body):
            queries.append({"code": body.upper(), "market": "US", "limit": limit})
        queries.append({"name": raw, "limit": limit})
    for params in queries:
        hits = await _instrument_hits(params)
        if not hits:
            continue
        return {
            "q": raw,
            "source": "core_instruments",
            "items": hits[:limit],
            "count": min(len(hits), limit),
        }
    return None


async def _search_symbols_upstream(raw: str, limit: int):
    body = re.sub(r"^(sh|sz|bj|hk|us)", "", raw, flags=re.IGNORECASE)
    body = re.sub(r"\.(SH|SZ|BJ|HK|US)$", "", body, flags=re.IGNORECASE).strip()
    master = await _search_via_instruments(raw, body, limit)
    if master is not None:
        return master
    items: list[dict] = []
    source = "tushare/stock/basic"

    if re.fullmatch(r"\d{6}", body):
        from .a_share_open import a_share_equity_open_code
        from .open_financedb import OpenFinanceDbError
        from .open_masterdata import fetch_point

        open_code = a_share_equity_open_code(body)
        if open_code:
            try:
                data = await asyncio.to_thread(
                    fetch_point, "stock_basic", code=open_code, limit=1
                )
            except OpenFinanceDbError as exc:
                logger.warning("open stock_basic search failed: %s", exc)
                data = {"items": []}
            items.extend(_map_basic_items(data))
            if items:
                source = "open_financedb/stock_basic"
        else:
            suffixes = [".SH", ".SZ"]
            if body.startswith(("4", "8")):
                suffixes.append(".BJ")
            for suffix in suffixes:
                data = await _proxy_get(
                    "/api/v1/findata/stock/basic",
                    {"ts_code": f"{body}{suffix}", "limit": 1},
                )
                items.extend(_map_basic_items(data))
                if items:
                    break
        if not items:
            items.extend(await _search_etf_by_code(body))
            if items:
                source = "tushare/etf/basic"
    elif re.fullmatch(r"\d{5}", body) or raw.lower().startswith("hk"):
        hk = body.zfill(5) if body.isdigit() else body
        data = await _proxy_get(
            "/api/v1/findata/hk/basic",
            {"ts_code": f"{hk}.HK", "limit": 1},
        )
        items.extend(_map_basic_items(data))
        for item in items:
            item.update(type="hk", market="HK")
        source = "tushare/hk/basic"
    else:
        stock_limit = max(1, (limit + 1) // 2)
        etf_limit = max(1, limit - stock_limit)
        data = await _proxy_get(
            "/api/v1/findata/stock/basic",
            {"name": raw, "limit": stock_limit},
        )
        items.extend(_map_basic_items(data))
        remain = max(etf_limit, limit - len(items))
        etf_items = await _search_etf_by_name(raw, remain)
        if etf_items:
            items.extend(etf_items)
            source = "tushare/stock/basic+etf/basic"

    return {
        "q": raw,
        "source": source,
        "items": items[:limit],
        "count": min(len(items), limit),
    }


@router.get("/api/dossier/stock/{code}")
async def dossier_stock(code: str = Path(..., min_length=1, max_length=32)):
    """stock dossier 三层策略：主路径 composite → 失败回退原子组装 → 兜底降级。

    任何情况下都不对客户端 5xx：主路径失败时尽力用原子端点拼装最小可用诊断包，
    仍失败则返回空字段 + warnings 的降级包。
    """
    # 1) 主路径：composite/stock-dossier，25s，允许部分成功
    data, reason = await _try_composite(code)
    if data is not None:
        return await _overlay_dossier_payload(data, code, "A")
    # 2) 回退：原子端点拼装最小可用诊断包
    try:
        payload = await _fallback_dossier(code)
    except Exception as exc:  # noqa: BLE001 - 兜底：任何意外都不 5xx
        payload = {
            "code": code,
            "name": None,
            "quote": {},
            "valuation": {},
            "fundamentals": {},
            "moneyflow": {},
            "source": "fallback",
            "warnings": [f"回退组装异常: {exc!r}"],
        }
    # 回退原因写入 warnings，便于调用方识别降级来源
    payload["warnings"].insert(
        0, f"{reason or 'composite 主路径不可用'}，已回退原子端点组装"
    )
    return await _overlay_dossier_payload(payload, code, "A")


async def _try_composite(code: str) -> tuple[dict | None, str | None]:
    """主路径：请求 composite/stock-dossier，25s 超时。

    成功时返回 (透传 dict, None)，dict 已标记 source='composite'；
    失败时返回 (None, 可读原因)，由调用方写入回退 warnings。
    响应 JSON 已有可用字段（非空 dict、非纯错误载荷）即透传，不因个别字段缺失失败。
    """
    url = f"{config.FIN_DATA_BASE_URL}/api/v1/composite/stock-dossier"
    try:
        from .mybot_turn_budget import record_external_io
        record_external_io(source="fin_data_composite")
        resp = await _client().get(
            url,
            params={"code": code, "preset": "basic"},
            timeout=_STOCK_DOSSIER_TIMEOUT,
            headers=fin_data_headers() or None,
        )
    except httpx.ReadTimeout:
        return None, f"composite 主路径请求超时（>{_STOCK_DOSSIER_TIMEOUT:.0f}s）"
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        return None, f"composite 主路径请求失败: {reason}"
    if resp.status_code >= 400:
        return None, f"composite 主路径上游错误 (HTTP {resp.status_code})"
    try:
        data = resp.json()
    except ValueError:
        return None, "composite 主路径响应非 JSON"
    if not isinstance(data, dict) or not data:
        return None, "composite 主路径返回空载荷"
    if set(data) <= {"detail", "message"}:
        return None, "composite 主路径返回错误载荷"
    # 部分成功：注入来源标记后透传，个别字段缺失由调用方容忍
    data["source"] = "composite"
    data.setdefault("warnings", [])
    return data, None


def _has_data(data) -> bool:
    """判断原子响应是否含有效数据：count>0 或 items/data 列表非空。"""
    if not isinstance(data, dict):
        return False
    if data.get("count", 0):
        return True
    for key in ("rows", "items", "data", "list"):
        value = data.get(key)
        if isinstance(value, list) and value:
            return True
    return False


async def _fetch_atomic(
    client: httpx.AsyncClient,
    path: str,
    params: dict,
    label: str,
    warnings: list[str],
) -> dict | None:
    """单个原子请求。对得上开放库就读开放库，否则临时仍读 fin-data（待金融库纳入）。"""
    try:
        from .open_cutover import try_read
        from .open_financedb import OpenFinanceDbError

        opened = await asyncio.to_thread(try_read, path, params)
    except OpenFinanceDbError as exc:
        warnings.append(f"{label}开放库读取失败: {exc}")
        return None
    if opened is not None:
        return opened
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    try:
        from .mybot_turn_budget import record_external_io
        record_external_io(source="fin_data_atomic")
        resp = await client.get(
            url,
            params=params,
            timeout=_FALLBACK_TIMEOUT,
            headers=fin_data_headers() or None,
        )
    except httpx.HTTPError as exc:
        reason = str(exc) or f"{type(exc).__name__}（超时 {_FALLBACK_TIMEOUT}s）"
        warnings.append(f"{label}请求失败: {reason}")
        return None
    try:
        data = resp.json()
    except ValueError:
        warnings.append(f"{label}响应非 JSON")
        return None
    if resp.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        if not detail:
            detail = (resp.text or "")[:200]
        warnings.append(f"{label}上游错误 (HTTP {resp.status_code}): {detail}")
        return None
    return data


def _extract_name(payload) -> str | None:
    """从行情响应里尽力提取股票名称（可选字段，提取不到返回 None）。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if isinstance(data, dict):
        return data.get("name") or None
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0].get("name") or None
    return None


async def _fallback_dossier(code: str) -> dict:
    """主路径失败时，用原子端点拼装最小可用诊断包（全部走 fin-data）。

    - 行情：GET /api/v1/realtime/quotes?symbols=sh<code>（A股）
    - 估值：GET /api/v1/findata/stock/daily-basic?ts_code=<code>.SH，失败试 .SZ
    - 财务：GET /api/v1/findata/fina/indicator?ts_code=...&period=latest，失败再试省略 period
    - 资金：GET /api/v1/aspd/moneyflow/daily120?code=<code>（失败不致命）
    每个原子请求独立 8s 超时、独立容错；并发执行，总组装时间受 30s 预算约束。
    """
    warnings: list[str] = []
    symbol = code.upper().split(".")[0]  # 去掉可能携带的 .SH/.SZ 后缀
    ts_codes = [f"{symbol}.SH", f"{symbol}.SZ"]

    async def _quotes():
        return await _fetch_atomic(
            client,
            "/api/v1/realtime/quotes",
            {"symbols": f"sh{symbol}"},
            "行情",
            warnings,
        )

    async def _valuation():
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client,
                "/api/v1/findata/stock/daily-basic",
                {"ts_code": ts_code},
                f"估值({ts_code})",
                warnings,
            )
            if _has_data(data):
                return data
        warnings.append("估值: .SH/.SZ 均无有效数据")
        return None

    async def _fina():
        # 先带 period=latest 试两个交易所
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client,
                "/api/v1/findata/fina/indicator",
                {"ts_code": ts_code, "period": "latest"},
                f"财务({ts_code})",
                warnings,
            )
            if _has_data(data):
                return data
        # 带 period 未取到，再试省略 period（服务端取最近一期）
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client,
                "/api/v1/findata/fina/indicator",
                {"ts_code": ts_code},
                f"财务({ts_code})",
                warnings,
            )
            if _has_data(data):
                return data
        warnings.append("财务: 最近一期无有效数据")
        return None

    async def _moneyflow():
        return await _fetch_atomic(
            client,
            "/api/v1/aspd/moneyflow/daily120",
            {"code": symbol},
            "资金",
            warnings,
        )

    quote = valuation = fina = moneyflow = None
    client = _client()
    try:
        quote, valuation, fina, moneyflow = await asyncio.wait_for(
            asyncio.gather(_quotes(), _valuation(), _fina(), _moneyflow()),
            timeout=_FALLBACK_BUDGET,
        )
    except asyncio.TimeoutError:
        warnings.append(f"回退组装超过总预算 {_FALLBACK_BUDGET}s，返回已取得的字段")

    return {
        "code": code,
        "name": _extract_name(quote),
        "quote": quote if isinstance(quote, dict) else {},
        "valuation": valuation if isinstance(valuation, dict) else {},
        "fundamentals": fina if isinstance(fina, dict) else {},
        "moneyflow": moneyflow if isinstance(moneyflow, dict) else {},
        "source": "fallback",
        "warnings": warnings,
    }


@router.get("/api/dossier/fund/{code}")
async def dossier_fund(code: str = Path(..., min_length=1, max_length=32)):
    """组合 /api/v1/findata/fund/nav 与 /api/v1/findata/fund/basic。

    注意：fin-data 的 fund-dossier 端点已知 500，禁止使用，这里改为组合两个可用端点。
    """
    nav, basic = await asyncio.gather(
        _proxy_get(
            "/api/v1/findata/fund/nav", {"ts_code": code}, timeout=_DOSSIER_TIMEOUT
        ),
        _proxy_get(
            "/api/v1/findata/fund/basic", {"ts_code": code}, timeout=_DOSSIER_TIMEOUT
        ),
    )
    if isinstance(basic, dict) and basic.get("count", 0) == 0:
        # 场内 E 查不到时回退场外 O
        basic = await _proxy_get(
            "/api/v1/findata/fund/basic",
            {"ts_code": code, "market": "O"},
            timeout=_DOSSIER_TIMEOUT,
        )
    return await _overlay_dossier_payload({"code": code, "nav": nav, "basic": basic}, code)


def _digits6(code: str) -> str:
    m = re.search(r"(\d{6})", code or "")
    return m.group(1) if m else ""


@router.get("/api/moneyflow")
async def moneyflow(
    code: str = Query(..., min_length=1, max_length=16),
    granularity: str = Query("daily", description="daily | minute"),
):
    """透传 fin-data ASPD 资金流：daily120（默认）或盘中 minute。"""
    symbol = _digits6(code)
    if not symbol:
        raise HTTPException(status_code=400, detail="code 必须含 6 位 A 股代码")
    gran = (granularity or "daily").strip().lower()
    path = (
        "/api/v1/aspd/moneyflow/minute"
        if gran == "minute"
        else "/api/v1/aspd/moneyflow/daily120"
    )
    try:
        data = await _proxy_get(path, {"code": symbol}, timeout=20)
    except HTTPException:
        if gran == "minute":
            data = await _proxy_get(
                "/api/v1/aspd/moneyflow/daily120", {"code": symbol}, timeout=20
            )
            if isinstance(data, dict):
                data = {**data, "fallback_from": "minute_unavailable"}
        else:
            raise
    return {
        "code": symbol,
        "granularity": gran,
        "source": f"fin-data{path}",
        "data": data,
    }


@router.get("/api/research")
async def research(
    code: str = Query(..., min_length=1, max_length=16),
    max_pages: int = Query(1, ge=1, le=5),
):
    """透传 fin-data ASPD 研报列表。"""
    symbol = _digits6(code)
    if not symbol:
        raise HTTPException(status_code=400, detail="code 必须含 6 位 A 股代码")
    data = await _proxy_get(
        "/api/v1/aspd/research/reports",
        {"code": symbol, "max_pages": max_pages},
        timeout=20,
    )
    return {
        "code": symbol,
        "source": "fin-data/api/v1/aspd/research/reports",
        "data": data,
    }


@router.get("/api/news")
async def news(
    source: str = Query("flash", description="flash | global"),
    limit: int = Query(8, ge=1, le=50),
    q: str = Query("", max_length=64),
):
    """透传同花快讯或东财 7×24 全球资讯。"""
    src = (source or "flash").strip().lower()
    if src == "global":
        data = await _proxy_get(
            "/api/v1/aspd/news/global", {"limit": limit}, timeout=15
        )
        return {"source": "fin-data/api/v1/aspd/news/global", "data": data}
    if q.strip():
        data = await _proxy_get(
            "/api/v1/sources/ths_flash/search", {"q": q.strip(), "limit": limit}
        )
        return {"source": "fin-data/api/v1/sources/ths_flash/search", "data": data}
    data = await _proxy_get("/api/v1/sources/ths_flash/latest", {"limit": limit})
    return {"source": "fin-data/api/v1/sources/ths_flash/latest", "data": data}


@router.get("/api/fund/nav")
async def fund_nav(
    ts_code: str = Query(..., min_length=1, max_length=32),
    limit: int = Query(5, ge=1, le=50),
):
    """公募基金净值。日期列是 nav_date，小数保持上游字符串。"""
    from .open_financedb import OpenFinanceDbError
    from .open_masterdata import fetch_point

    try:
        data = await asyncio.to_thread(
            fetch_point, "fund_nav", code=ts_code, limit=limit
        )
    except OpenFinanceDbError as exc:
        raise HTTPException(status_code=exc.status or 502, detail=str(exc)) from exc
    return {
        "ts_code": ts_code,
        "source": "open_financedb/fund_nav",
        "data": data,
    }


@router.get("/api/etf/daily")
async def etf_daily(
    ts_code: str = Query(..., min_length=1, max_length=32),
    limit: int = Query(5, ge=1, le=50),
):
    """透传 ETF 日线。"""
    data = await _proxy_get(
        "/api/v1/findata/etf/daily", {"ts_code": ts_code, "limit": limit}
    )
    return {
        "ts_code": ts_code,
        "source": "fin-data/api/v1/findata/etf/daily",
        "data": data,
    }
