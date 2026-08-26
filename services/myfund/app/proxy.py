# -*- coding: utf-8 -*-
"""fin-data 代理：金融 API 由 fin-data 端点直接提供，本服务仅做透传 / 组合。

基址取环境变量 FIN_DATA_BASE_URL（默认 http://127.0.0.1:8000），普通透传 httpx 超时 5s，
上游不可达或返回错误时统一 502 + 上游错误信息。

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

import httpx
from fastapi import APIRouter, HTTPException, Path, Query

from . import config

router = APIRouter(tags=["proxy"])

_TIMEOUT = config.HTTP_TIMEOUT
_DOSSIER_TIMEOUT = config.HTTP_DOSSIER_TIMEOUT
_STOCK_DOSSIER_TIMEOUT = config.HTTP_STOCK_DOSSIER_TIMEOUT
_FALLBACK_TIMEOUT = config.HTTP_FALLBACK_TIMEOUT
_FALLBACK_BUDGET = config.HTTP_FALLBACK_BUDGET

_http: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    """进程内复用的 AsyncClient（keepalive）；按请求覆盖 timeout。"""
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(
            timeout=httpx.Timeout(_TIMEOUT),
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
        )
    return _http


async def close_http_client() -> None:
    global _http
    if _http is not None and not _http.is_closed:
        await _http.aclose()
    _http = None


async def _proxy_get(path: str, params: dict, timeout: float = _TIMEOUT) -> dict:
    """请求 fin-data 上游；网络失败或上游非 2xx 一律 502 + 错误信息。"""
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    try:
        resp = await _client().get(url, params=params, timeout=timeout)
    except httpx.HTTPError as exc:
        # 部分 httpx 异常 str 为空（如 ReadTimeout），补可读原因
        reason = str(exc) or f"{type(exc).__name__}（超时 {timeout}s）"
        raise HTTPException(status_code=502, detail=f"fin-data 上游不可达: {reason}")
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        if not detail:
            detail = (resp.text or "")[:500]
        raise HTTPException(
            status_code=502,
            detail=f"fin-data 上游错误 (HTTP {resp.status_code}): {detail}",
        )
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
    """代理 fin-data /api/v1/realtime/quotes?symbols=...（单次上游调用）。"""
    cleaned = symbols.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="symbols 不能为空")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) > 80:
        raise HTTPException(status_code=400, detail="symbols 最多 80 个")
    return await _proxy_get("/api/v1/realtime/quotes", {"symbols": ",".join(parts)})


@router.get("/api/dossier/stock/{code}")
async def dossier_stock(code: str = Path(..., min_length=1, max_length=32)):
    """stock dossier 三层策略：主路径 composite → 失败回退原子组装 → 兜底降级。

    任何情况下都不对客户端 5xx：主路径失败时尽力用原子端点拼装最小可用诊断包，
    仍失败则返回空字段 + warnings 的降级包。
    """
    # 1) 主路径：composite/stock-dossier，25s，允许部分成功
    data, reason = await _try_composite(code)
    if data is not None:
        return data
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
    payload["warnings"].insert(0, f"{reason or 'composite 主路径不可用'}，已回退原子端点组装")
    return payload


async def _try_composite(code: str) -> tuple[dict | None, str | None]:
    """主路径：请求 composite/stock-dossier，25s 超时。

    成功时返回 (透传 dict, None)，dict 已标记 source='composite'；
    失败时返回 (None, 可读原因)，由调用方写入回退 warnings。
    响应 JSON 已有可用字段（非空 dict、非纯错误载荷）即透传，不因个别字段缺失失败。
    """
    url = f"{config.FIN_DATA_BASE_URL}/api/v1/composite/stock-dossier"
    try:
        resp = await _client().get(
            url, params={"code": code, "preset": "basic"}, timeout=_STOCK_DOSSIER_TIMEOUT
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
    for key in ("items", "data", "list"):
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
    """单个原子请求：独立 8s 超时 + 独立容错。失败只记 warning、返回 None。"""
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    try:
        resp = await client.get(url, params=params, timeout=_FALLBACK_TIMEOUT)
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
    - 估值：GET /api/v1/tushare/stock/daily-basic?ts_code=<code>.SH，失败试 .SZ
    - 财务：GET /api/v1/tushare/fina/indicator?ts_code=...&period=latest，失败再试省略 period
    - 资金：GET /api/v1/aspd/moneyflow/daily120?code=<code>（失败不致命）
    每个原子请求独立 8s 超时、独立容错；并发执行，总组装时间受 30s 预算约束。
    """
    warnings: list[str] = []
    symbol = code.upper().split(".")[0]  # 去掉可能携带的 .SH/.SZ 后缀
    ts_codes = [f"{symbol}.SH", f"{symbol}.SZ"]

    async def _quotes():
        return await _fetch_atomic(
            client, "/api/v1/realtime/quotes", {"symbols": f"sh{symbol}"}, "行情", warnings
        )

    async def _valuation():
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client, "/api/v1/tushare/stock/daily-basic",
                {"ts_code": ts_code}, f"估值({ts_code})", warnings,
            )
            if _has_data(data):
                return data
        warnings.append("估值: .SH/.SZ 均无有效数据")
        return None

    async def _fina():
        # 先带 period=latest 试两个交易所
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client, "/api/v1/tushare/fina/indicator",
                {"ts_code": ts_code, "period": "latest"}, f"财务({ts_code})", warnings,
            )
            if _has_data(data):
                return data
        # 带 period 未取到，再试省略 period（服务端取最近一期）
        for ts_code in ts_codes:
            data = await _fetch_atomic(
                client, "/api/v1/tushare/fina/indicator",
                {"ts_code": ts_code}, f"财务({ts_code})", warnings,
            )
            if _has_data(data):
                return data
        warnings.append("财务: 最近一期无有效数据")
        return None

    async def _moneyflow():
        return await _fetch_atomic(
            client, "/api/v1/aspd/moneyflow/daily120", {"code": symbol}, "资金", warnings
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
    """组合 /api/v1/tushare/fund/nav 与 /api/v1/tushare/fund/basic。

    注意：fin-data 的 fund-dossier 端点已知 500，禁止使用，这里改为组合两个可用端点。
    """
    nav, basic = await asyncio.gather(
        _proxy_get("/api/v1/tushare/fund/nav", {"ts_code": code}, timeout=_DOSSIER_TIMEOUT),
        _proxy_get("/api/v1/tushare/fund/basic", {"ts_code": code}, timeout=_DOSSIER_TIMEOUT),
    )
    if isinstance(basic, dict) and basic.get("count", 0) == 0:
        # 场内 E 查不到时回退场外 O
        basic = await _proxy_get(
            "/api/v1/tushare/fund/basic",
            {"ts_code": code, "market": "O"},
            timeout=_DOSSIER_TIMEOUT,
        )
    return {"code": code, "nav": nav, "basic": basic}
