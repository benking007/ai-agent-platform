"""ASPD routes — 东财（eastmoney）系列端点。

覆盖 5 个端点（都走 aspd_em_client 防封节流）：
  - /research/reports  研报列表（reportapi）
  - /research/pdf      研报 PDF 下载（pdf.dfcfw）
  - /news/global       7×24 全球资讯（np-weblist）
  - /moneyflow/minute  盘中分钟级资金流（push2）
  - /moneyflow/daily120 日级 120 日资金流（push2his）

修复记录（2026-07-21）：
  - moneyflow/daily120：加 3 次重试（间隔 2s/4s/8s），降低住宅 IP 偶发 503 导致的降级率
  - moneyflow/minute：同上

旧版 a-stock-data 经验：
  - reportapi 字段重复（p / pageNum / pageNumber）是历史要求，少一个少数据
  - PDF 小于 1 KB 视为下载失败（东财错误页常 ~200 字节）
  - moneyflow 在大陆住宅 IP 偶发 503，是上游问题，按设计降级
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse

from clients.aspd_em_client import EmHttpError, em_get, em_get_json
from clients.aspd_pdf_cache import lru_sweep_if_over, research_pdf_path

from ._common import (
    bad_code_response,
    first_valid_code,
    log,
    parse_fflow_klines,
    secid_for,
    service_unavailable,
)

router = APIRouter()

REPORT_LIST_URL = "https://reportapi.eastmoney.com/report/list"
PDF_TPL = "https://pdf.dfcfw.com/pdf/H3_{info_code}_1.pdf"
PDF_MIN_BYTES = 1024
GLOBAL_NEWS_URL = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
MONEYFLOW_MINUTE_URL = "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
MONEYFLOW_DAILY_URL = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"

# moneyflow 重试配置：大陆住宅 IP 偶发被东财限流（RemoteDisconnected / 503）
# 3 次渐进式重试可大幅提高成功率
_MF_RETRY_COUNT = 3
_MF_RETRY_BASE_DELAY = 2.0  # 秒，按指数退避：2s / 4s / 8s
_MF_QUICK_TIMEOUT = 1.5


def _retry_em_json(url: str, params: dict, headers: dict, timeout: float, source: str) -> Any:
    """带重试的 em_get_json，适用于 moneyflow 等易被限流的端点。"""
    last_err = None
    for attempt in range(_MF_RETRY_COUNT):
        try:
            return em_get_json(url, params=params, headers=headers, timeout=timeout)
        except EmHttpError as e:
            last_err = e
            if attempt < _MF_RETRY_COUNT - 1:
                delay = _MF_RETRY_BASE_DELAY * (2 ** attempt)
                log.info(
                    "moneyflow.retry attempt=%d/%d url=%s delay=%.1fs err=%s",
                    attempt + 1, _MF_RETRY_COUNT, url, delay, e,
                )
                time.sleep(delay)
                continue
            raise
    # 不会到这里，但保持类型安全
    raise last_err  # type: ignore[misc]


def _build_report_params(code: str, page: int) -> dict[str, str]:
    """组装研报列表 query params。字段重复是历史 API 要求。"""
    return {
        "industryCode": "*",
        "pageSize": "100",
        "industry": "*",
        "rating": "*",
        "ratingChange": "*",
        "beginTime": "2000-01-01",
        "endTime": "2030-01-01",
        "pageNo": str(page),
        "fields": "",
        "qType": "0",
        "orgCode": "",
        "code": code,
        "rcode": "",
        "p": str(page),
        "pageNum": str(page),
        "pageNumber": str(page),
    }


@router.get("/research/reports")
def aspd_research_reports(
    code: str | None = Query(None, description="A 股代码（6 位数字，如 688017）"),
    symbol: str | None = Query(None, description="code 的兼容别名，支持 000001 / 000001.SZ / sz000001"),
    max_pages: int = Query(5, ge=1, le=20, description="最多拉几页（100/页）"),
):
    """东财机构研报列表。"""
    ok = first_valid_code(code, symbol)
    if not ok:
        return bad_code_response("code/symbol 必须包含 6 位数字股票代码")
    code = ok

    all_rows: list[dict[str, Any]] = []
    referer = "https://data.eastmoney.com/"
    try:
        for page in range(1, max_pages + 1):
            data = em_get_json(
                REPORT_LIST_URL,
                params=_build_report_params(code, page),
                headers={"Referer": referer},
                timeout=30,
            )
            rows = data.get("data") or []
            if not rows:
                break
            all_rows.extend(rows)
            total_pages = data.get("TotalPage") or 1
            if page >= int(total_pages):
                break
    except EmHttpError as e:
        log.warning(
            "aspd.research.reports.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return service_unavailable(str(e), source="eastmoney.reportapi", url=e.url)

    return {"code": code, "total": len(all_rows), "records": all_rows}


@router.get("/research/pdf")
def aspd_research_pdf(
    info_code: str | None = Query(None, description="研报 infoCode"),
    info_code_alias: str | None = Query(
        None,
        alias="infoCode",
        description="info_code 的兼容别名",
    ),
    as_: str = Query(
        "file",
        alias="as",
        pattern="^(file|json)$",
        description="file=直接返回 PDF 二进制；json=只返回缓存路径 + 大小",
    ),
):
    """下载研报 PDF。"""
    info_code = (
        info_code if isinstance(info_code, str) and info_code.strip()
        else info_code_alias if isinstance(info_code_alias, str) and info_code_alias.strip()
        else ""
    ).strip()
    if not info_code or not info_code.replace("_", "").isalnum():
        return JSONResponse(
            status_code=400,
            content={"error": "bad_info_code", "detail": "info_code 必须是字母数字"},
        )

    try:
        target = research_pdf_path(info_code)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": "bad_info_code", "detail": str(e)})

    if target.exists() and target.stat().st_size >= PDF_MIN_BYTES:
        if as_ == "json":
            return {
                "info_code": info_code,
                "cached": True,
                "path": str(target),
                "bytes": target.stat().st_size,
            }
        return FileResponse(
            target,
            media_type="application/pdf",
            filename=f"{info_code}.pdf",
        )

    url = PDF_TPL.format(info_code=info_code)
    try:
        r = em_get(url, headers={"Referer": "https://data.eastmoney.com/"}, timeout=60)
    except Exception as e:
        log.warning("aspd.research.pdf.network_error info_code=%s err=%s", info_code, e)
        return service_unavailable(f"network error: {e}", source="eastmoney.pdf", url=url)

    if not (200 <= r.status_code < 300) or len(r.content) < PDF_MIN_BYTES:
        log.warning(
            "aspd.research.pdf.upstream_short info_code=%s status=%s size=%d",
            info_code, r.status_code, len(r.content),
        )
        return service_unavailable(
            f"upstream returned status={r.status_code} size={len(r.content)}B",
            source="eastmoney.pdf",
            url=url,
        )

    target.write_bytes(r.content)
    try:
        lru_sweep_if_over()
    except Exception as e:
        log.warning("aspd.research.pdf.lru_sweep_failed err=%s", e)

    if as_ == "json":
        return {
            "info_code": info_code,
            "cached": False,
            "path": str(target),
            "bytes": target.stat().st_size,
        }
    return FileResponse(
        target,
        media_type="application/pdf",
        filename=f"{info_code}.pdf",
    )


@router.get("/news/global")
def aspd_news_global(
    page_size: int = Query(50, ge=1, le=200, description="返回条数 1-200"),
):
    """东财全球财经资讯。"""
    params = {
        "client": "web",
        "biz": "web_724",
        "fastColumn": "102",
        "sortEnd": "",
        "pageSize": str(page_size),
        "req_trace": str(uuid.uuid4()),
    }
    try:
        data = em_get_json(
            GLOBAL_NEWS_URL,
            params=params,
            headers={"Referer": "https://kuaixun.eastmoney.com/"},
            timeout=10,
        )
    except EmHttpError as e:
        log.warning("aspd.news.global.upstream_failed err=%s status=%s", e, e.status_code)
        return service_unavailable(str(e), source="eastmoney.np-weblist", url=e.url)

    items = (data.get("data") or {}).get("fastNewsList") or []
    rows = [
        {
            "title": it.get("title", ""),
            "summary": (it.get("summary") or "")[:200],
            "time": it.get("showTime", ""),
        }
        for it in items
    ]
    return {"count": len(rows), "records": rows}


@router.get("/moneyflow/minute")
def aspd_moneyflow_minute(
    code: str | None = Query(None, description="A 股代码 6 位数字"),
    symbol: str | None = Query(None, description="code 的兼容别名"),
):
    """个股盘中分钟级资金流（3 次重试降低偶发 503）。"""
    ok = first_valid_code(code, symbol)
    if not ok:
        return bad_code_response()
    code = ok

    params = {
        "secid": secid_for(code),
        "klt": 1,
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
    }
    try:
        data = _retry_em_json(
            MONEYFLOW_MINUTE_URL,
            params=params,
            headers={
                "Referer": "https://quote.eastmoney.com/",
                "Origin": "https://quote.eastmoney.com",
            },
            timeout=15,
            source="eastmoney.push2.fflow",
        )
    except EmHttpError as e:
        log.warning(
            "aspd.moneyflow.minute.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return service_unavailable(str(e), source="eastmoney.push2.fflow", url=e.url)

    klines = ((data.get("data") or {}).get("klines")) or []
    rows = parse_fflow_klines(klines)
    return {"code": code, "unit": "元", "records": rows}


@router.get("/moneyflow/daily120")
def aspd_moneyflow_daily120(
    code: str | None = Query(None, description="A 股代码 6 位数字"),
    symbol: str | None = Query(None, description="code 的兼容别名"),
    quick: bool = Query(
        False,
        description="单次短超时且禁用 Tushare 兜底，供有严格延迟预算的内部聚合调用",
    ),
):
    """个股日级资金流；quick 模式为聚合层提供有界延迟。"""
    ok = first_valid_code(code, symbol)
    if not ok:
        return bad_code_response()
    code = ok

    params = {
        "secid": secid_for(code),
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
        "lmt": "120",
    }
    try:
        headers = {
            "Referer": "https://quote.eastmoney.com/",
            "Origin": "https://quote.eastmoney.com",
        }
        if quick is True:
            data = em_get_json(
                MONEYFLOW_DAILY_URL,
                params=params,
                headers=headers,
                timeout=_MF_QUICK_TIMEOUT,
            )
        else:
            data = _retry_em_json(
                MONEYFLOW_DAILY_URL,
                params=params,
                headers=headers,
                timeout=20,
                source="eastmoney.push2his.fflow",
            )
    except EmHttpError as e:
        if quick is True:
            log.warning(
                "aspd.moneyflow.daily120.quick_failed code=%s err=%s status=%s",
                code, e, e.status_code,
            )
            return service_unavailable(
                str(e), source="eastmoney.push2his.fflow", url=e.url
            )
        # 东财 push2his.fflow 对本机 IP 风控（502/断连），退避无效 → 切 Tushare moneyflow 兜底
        log.warning(
            "aspd.moneyflow.daily120.upstream_failed code=%s err=%s status=%s → tushare fallback",
            code, e, e.status_code,
        )
        rows = _tushare_moneyflow_daily(code, limit=120)
        if rows:
            return {"code": code, "unit": "元", "records": rows, "fallback_source": "tushare"}
        return service_unavailable(str(e), source="eastmoney.push2his.fflow", url=e.url)

    klines = ((data.get("data") or {}).get("klines")) or []
    rows = parse_fflow_klines(klines)
    return {"code": code, "unit": "元", "records": rows}


def _tushare_moneyflow_daily(code: str, limit: int = 120) -> list[dict[str, Any]]:
    """Tushare moneyflow 日级资金流兜底（东财不可达时）。

    输出结构与 parse_fflow_klines 对齐：{time, main_net, small_net, mid_net, large_net, super_net}。
    Tushare net_*_amount 单位是万元，转成元（×10000）与东财口径一致。
    """
    from datetime import datetime as _dt, timedelta as _td

    from routes.tushare.routes_util import call as _ts_call
    from routes.tushare.routes_util import df_to_records as _df_to_records

    ts_code = f"{code}.SH" if code.startswith("6") else f"{code}.SZ"
    end = _dt.now().strftime("%Y%m%d")
    start = (_dt.now() - _td(days=210)).strftime("%Y%m%d")
    try:
        df = _ts_call("moneyflow", ts_code=ts_code, start_date=start, end_date=end)
    except Exception as exc:  # noqa: BLE001
        log.warning("moneyflow tushare fallback fail code=%s err=%r", code, exc)
        return []
    rows = _df_to_records(df)
    rows.sort(key=lambda r: str(r.get("trade_date") or ""), reverse=True)

    def _wan_to_yuan(v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.0
        return f * 10000.0

    def _net(buy_key: str, sell_key: str) -> float:
        return _wan_to_yuan(r.get(buy_key)) - _wan_to_yuan(r.get(sell_key))

    out: list[dict[str, Any]] = []
    for r in rows[:limit]:
        out.append({
            "time": str(r.get("trade_date") or ""),
            "main_net": _wan_to_yuan(r.get("net_mf_amount")),
            "small_net": _net("buy_sm_amount", "sell_sm_amount"),
            "mid_net": _net("buy_md_amount", "sell_md_amount"),
            "large_net": _net("buy_lg_amount", "sell_lg_amount"),
            "super_net": _net("buy_elg_amount", "sell_elg_amount"),
        })
    return out
