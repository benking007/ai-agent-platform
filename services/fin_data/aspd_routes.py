"""ASPD routes — A 股直连数据源（非 Tushare）的 FastAPI 子路由。

ASPD = a-stock-direct。本模块封装 fin-data 现有 Tushare/爬虫库**没有**的数据：
研报 + PDF / F10 / 分钟级资金流 / 巨潮公告 / 同花顺一致预期 / 全球资讯 /
mootdx 实时盘口 / iwencai NL 搜索。

设计原则：
1. 所有东财接口走 `aspd_em_client.em_get()` —— 进程级节流，防封
2. 路由 prefix `/api/v1/aspd/*` —— 和 `/api/v1/sources/*` (Tushare 入口) 区分
3. 失败模式：东财接口失效（V3.0→V3.2.2 平均一月一次）→ 503 + log，不要 500
4. 大文件（研报 PDF / 公告 PDF）→ 落 fin-data data dir（LRU 30 天），DB 不存
5. 不和 agim 耦合：本模块只暴露 HTTP，调用方决定怎么用

Week 1 范围：研报列表 + PDF / 全球资讯 / 分钟资金流。
Week 2: F10 / 巨潮公告 / 一致预期。Week 3: mootdx / iwencai。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from aspd_em_client import EmHttpError, em_get_json

router = APIRouter(prefix="/api/v1/aspd", tags=["aspd"])

log = logging.getLogger("fin-data.aspd")


def _service_unavailable(detail: str, *, source: str, url: str | None = None) -> JSONResponse:
    """503 with structured error. Use for upstream-source failures (东财 / 同花顺 /
    cninfo 等) so callers can distinguish "我们坏了" vs "上游坏了"."""
    body: dict[str, Any] = {
        "error": "upstream_unavailable",
        "source": source,
        "detail": detail,
    }
    if url is not None:
        body["upstream_url"] = url
    return JSONResponse(status_code=503, content=body)


# ─── Week 1, Endpoint 1: 东财研报列表 ──────────────────────────────────────────
#
# A 级接口，免 key。返回每家机构对某只股票的研报列表 + 关键字段
# (publishDate / orgSName / title / infoCode / predictThisYearEps /
#  predictNextYearEps / emRatingName / indvInduName)。
#
# infoCode 用于拼 PDF URL：https://pdf.dfcfw.com/pdf/H3_{info_code}_1.pdf
# (PDF 下载是 endpoint 2，单独路由)

REPORT_LIST_URL = "https://reportapi.eastmoney.com/report/list"


def _build_report_params(code: str, page: int) -> dict[str, str]:
    """组装研报列表 query params。字段重复（p / pageNum / pageNumber）是历史 API
    要求，少一个就拿不全数据，照搬 a-stock-data SKILL §2.1。"""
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
    code: str = Query(..., description="A 股代码（6 位数字，如 688017）"),
    max_pages: int = Query(5, ge=1, le=20, description="最多拉几页（100/页）"),
):
    """东财机构研报列表。

    返回 `{ code, total, records: [...] }`。records 是 dict 数组，关键字段：
    title / publishDate / orgSName / infoCode / emRatingName / indvInduName /
    predictThisYearEps / predictNextYearEps / predictNextTwoYearEps.

    error:
      - 400 `code 必填且需为 6 位数字`
      - 503 上游东财失败（带 detail / upstream_url）

    PDF 下载请用单独接口 `/api/v1/aspd/research/pdf?info_code=...`。
    """
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字股票代码"},
        )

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
        return _service_unavailable(str(e), source="eastmoney.reportapi", url=e.url)

    return {"code": code, "total": len(all_rows), "records": all_rows}
