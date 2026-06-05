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
Week 2: 巨潮公告 / 一致预期 EPS。
Week 3: mootdx F10 / 实时盘口 / 逐笔成交（TCP 7709，免封禁）+ iwencai NL 搜索。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse

from aspd_cninfo_client import CninfoError, query_announcements
from aspd_em_client import EmHttpError, em_get, em_get_json
from aspd_health import snapshot as health_snapshot
from aspd_mootdx_client import F10_CATEGORIES, MootdxError, f10 as mootdx_f10
from aspd_mootdx_client import quotes_realtime as mootdx_quotes_realtime
from aspd_mootdx_client import transaction_recent as mootdx_transaction
from aspd_pdf_cache import lru_sweep_if_over, research_pdf_path
from aspd_ths_client import ThsError, eps_forecast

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


# ─── Week 1, Endpoint 2: 研报 PDF 下载 ─────────────────────────────────────────
#
# 拿 endpoint 1 返回的 `infoCode` 拼 PDF URL：
#   https://pdf.dfcfw.com/pdf/H3_{info_code}_1.pdf
#
# 落到本地缓存（ASPD_CACHE_ROOT/research/<info_code>.pdf），下次相同 info_code
# 直接读盘不再抓。LRU 清扫见 aspd_pdf_cache.lru_sweep_if_over。
#
# 返回 application/pdf — caller 可以直接下载，也可以 ?as=json 拿元数据 + 路径。

PDF_TPL = "https://pdf.dfcfw.com/pdf/H3_{info_code}_1.pdf"
PDF_MIN_BYTES = 1024  # 小于 1 KB 视为下载失败（东财错误页常 ~200 字节）


@router.get("/research/pdf")
def aspd_research_pdf(
    info_code: str = Query(..., description="研报 infoCode（从 research/reports 返回的 record.infoCode）"),
    as_: str = Query(
        "file",
        alias="as",
        pattern="^(file|json)$",
        description="file=直接返回 PDF 二进制；json=只返回缓存路径 + 大小",
    ),
):
    """下载研报 PDF。命中本地缓存直接读盘；miss 时调东财下载并落盘。

    error:
      - 400 `bad_info_code`
      - 503 上游东财失败或返回 < 1 KB body
    """
    # info_code 来自前一接口返回，按理是字母数字。research_pdf_path 内部还会
    # 二次清洗防 path traversal。这里再校验一次给个友好错误。
    if not info_code or not info_code.replace("_", "").isalnum():
        return JSONResponse(
            status_code=400,
            content={"error": "bad_info_code", "detail": "info_code 必须是字母数字"},
        )

    try:
        target = research_pdf_path(info_code)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": "bad_info_code", "detail": str(e)})

    # 缓存 hit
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

    # miss → 拉东财
    url = PDF_TPL.format(info_code=info_code)
    try:
        r = em_get(url, headers={"Referer": "https://data.eastmoney.com/"}, timeout=60)
    except Exception as e:  # noqa: BLE001 — 网络层异常都归 503
        log.warning("aspd.research.pdf.network_error info_code=%s err=%s", info_code, e)
        return _service_unavailable(f"network error: {e}", source="eastmoney.pdf", url=url)

    if not (200 <= r.status_code < 300) or len(r.content) < PDF_MIN_BYTES:
        log.warning(
            "aspd.research.pdf.upstream_short info_code=%s status=%s size=%d",
            info_code, r.status_code, len(r.content),
        )
        return _service_unavailable(
            f"upstream returned status={r.status_code} size={len(r.content)}B",
            source="eastmoney.pdf",
            url=url,
        )

    target.write_bytes(r.content)
    # 写完 LRU 一次，best-effort
    try:
        lru_sweep_if_over()
    except Exception as e:  # noqa: BLE001
        log.warning("aspd.pdf.lru.sweep_failed err=%s", e)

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


# ─── Week 1, Endpoint 3: 东财全球资讯（7×24） ───────────────────────────────────
#
# 替代下线的财联社快讯 (cls.cn)。无参数，返回最新 N 条全球财经资讯。

GLOBAL_NEWS_URL = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"


@router.get("/news/global")
def aspd_news_global(
    page_size: int = Query(50, ge=1, le=200, description="返回条数 1-200"),
):
    """东财全球财经资讯（7×24 滚动）。

    返回 `{ count, records: [{title, summary, time}] }`。
    summary 已截断到 200 字符（caller 想看全文要 fetch 原网页，不在本接口范围）。

    error:
      - 503 上游失败
    """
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
        return _service_unavailable(str(e), source="eastmoney.np-weblist", url=e.url)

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


# ─── Week 1, Endpoint 4a/4b: 个股资金流（分钟级 + 日级 120 日）─────────────────
#
# push2 / push2his 系列。两个端点共享解析逻辑。
#
# **大陆住宅 IP 警告**：这两个 endpoint 在部分大陆住宅宽带偶发 HTTP 000 / 空
# klines（同样代码换网络就好），上游问题、不是 fin-data bug。fin-data 这里
# 返回 503 + 明确 detail 让 caller 知道，不要 retry 无限循环。

MONEYFLOW_MINUTE_URL = "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
MONEYFLOW_DAILY_URL = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"


def _secid_for(code: str) -> str:
    """code → secid。6 开头是沪市(1.)，其它（0/3）是深市(0.)。"""
    return f"1.{code}" if code.startswith("6") else f"0.{code}"


def _parse_fflow_klines(klines: list[str]) -> list[dict[str, Any]]:
    """push2/push2his fflow 共享格式：CSV 行，前 6 列固定。"""
    out: list[dict[str, Any]] = []
    for line in klines or []:
        parts = line.split(",")
        if len(parts) < 6:
            continue

        def _f(s: str) -> float:
            return 0.0 if s in ("-", "") else float(s)

        out.append({
            "time": parts[0],
            "main_net": _f(parts[1]),
            "small_net": _f(parts[2]),
            "mid_net": _f(parts[3]),
            "large_net": _f(parts[4]),
            "super_net": _f(parts[5]),
        })
    return out


def _validate_code(code: str) -> str | None:
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return None
    return code


@router.get("/moneyflow/minute")
def aspd_moneyflow_minute(
    code: str = Query(..., description="A 股代码 6 位数字"),
):
    """个股盘中分钟级资金流（主力 / 小单 / 中单 / 大单 / 超大单净流入）。

    返回 `{ code, unit, records: [{time, main_net, small_net, mid_net, large_net, super_net}] }`。
    单位 = 元（不是万元）。盘后调返回的是最后一个交易日的全天数据。
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok

    params = {
        "secid": _secid_for(code),
        "klt": 1,
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
    }
    try:
        data = em_get_json(
            MONEYFLOW_MINUTE_URL,
            params=params,
            headers={
                "Referer": "https://quote.eastmoney.com/",
                "Origin": "https://quote.eastmoney.com",
            },
            timeout=10,
        )
    except EmHttpError as e:
        log.warning(
            "aspd.moneyflow.minute.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return _service_unavailable(str(e), source="eastmoney.push2.fflow", url=e.url)

    klines = ((data.get("data") or {}).get("klines")) or []
    rows = _parse_fflow_klines(klines)
    return {"code": code, "unit": "元", "records": rows}


# ─── Week 2, Endpoint 5: 巨潮公告 ──────────────────────────────────────────────
#
# cninfo.com.cn 公告全文检索。需先按 code → 真实 orgId 映射（首次拉一次官方
# 映射表，模块级缓存），再 POST 查询。详情见 aspd_cninfo_client。
#
# 旧版 a-stock-data #19 修复：硬编码 `gssx0{code}` orgId 致 601xxx 段大量
# 0 公告，本接口默认走映射表，硬编码仅作映射失败 fallback。


@router.get("/announcements")
def aspd_announcements(
    code: str = Query(..., description="A 股代码 6 位数字"),
    page_size: int = Query(30, ge=1, le=100, description="每页条数 1-100"),
    page_num: int = Query(1, ge=1, le=50, description="页码"),
    se_date: str = Query("", description="日期区间 YYYY-MM-DD~YYYY-MM-DD，空=不限"),
    search_key: str = Query("", description="标题关键词，空=不过滤"),
):
    """巨潮公告列表（标题 / 类型 / 日期 / 详情 URL）。

    `adjunct_url` 是 PDF/相关文件的 cninfo 相对路径（如有），caller 自行拼绝对路径。
    标题字段已 strip。空数组 = 该股该筛选条件下没公告。
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok
    try:
        rows = query_announcements(
            code,
            page_size=page_size,
            page_num=page_num,
            se_date=se_date,
            search_key=search_key,
        )
    except CninfoError as e:
        log.warning(
            "aspd.announcements.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return _service_unavailable(str(e), source="cninfo.hisAnnouncement", url=e.url)

    return {
        "code": code,
        "page_size": page_size,
        "page_num": page_num,
        "count": len(rows),
        "records": rows,
    }


# ─── Week 2, Endpoint 6: 同花顺机构一致预期 EPS ────────────────────────────────
#
# basic.10jqka.com.cn/new/{code}/worth.html，GBK HTML，pandas.read_html 解析。
# 返回未来 1-3 年的预期 EPS（年度 / 机构数 / 最小 / 均值 / 最大 / 行业平均）。
# 空数组合法（新股 / 偏门股没机构覆盖）。


@router.get("/eps-forecast")
def aspd_eps_forecast(
    code: str = Query(..., description="A 股代码 6 位数字"),
):
    """同花顺机构一致预期 EPS（按年度）。

    `eps_avg` 即一致预期 EPS。`n_institutions < 3` 时建议谨慎（覆盖太少）。
    空数组不算错——很多新股 / 偏门股没机构覆盖。
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok
    try:
        rows = eps_forecast(code)
    except ThsError as e:
        log.warning(
            "aspd.eps_forecast.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return _service_unavailable(str(e), source="ths.10jqka.worth", url=e.url)

    return {"code": code, "count": len(rows), "records": rows}


@router.get("/moneyflow/daily120")
def aspd_moneyflow_daily120(
    code: str = Query(..., description="A 股代码 6 位数字"),
):
    """个股日级资金流，最近 120 个交易日。

    返回结构同 minute 接口，但 `time` 是日期（YYYY-MM-DD）。
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok

    params = {
        "secid": _secid_for(code),
        "fields1": "f1,f2,f3,f7",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
        "lmt": "120",
    }
    try:
        data = em_get_json(
            MONEYFLOW_DAILY_URL,
            params=params,
            headers={
                "Referer": "https://quote.eastmoney.com/",
                "Origin": "https://quote.eastmoney.com",
            },
            timeout=15,
        )
    except EmHttpError as e:
        log.warning(
            "aspd.moneyflow.daily120.upstream_failed code=%s err=%s status=%s",
            code, e, e.status_code,
        )
        return _service_unavailable(str(e), source="eastmoney.push2his.fflow", url=e.url)

    klines = ((data.get("data") or {}).get("klines")) or []
    rows = _parse_fflow_klines(klines)
    return {"code": code, "unit": "元", "records": rows}


# ─── Week 3, Endpoint 7: mootdx F10 九大类公司资料 ─────────────────────────────
#
# 通达信 TCP 7709 二进制协议，免风控。9 大类文本：最新提示/公司概况/财务分析/
# 股东研究/股本结构/资本运作/业内点评/行业分析/公司大事。
#
# 大数据警告："股东研究" 单类约 16-20 KB，9 类合计可达 100 KB+。默认不全量
# 返回，必须传 categories 指定要拉哪些，或加 truncate 截断。


@router.get("/f10")
def aspd_f10(
    code: str = Query(..., description="A 股代码 6 位数字"),
    categories: str = Query(
        "",
        description="逗号分隔的分类名（空 = 所有 9 类）。合法值：" + "/".join(F10_CATEGORIES),
    ),
    truncate: int = Query(
        4000,
        ge=0,
        le=50000,
        description="每类文本字符上限。0 = 不截断，默认 4000，避免一次 100KB+",
    ),
):
    """通达信 F10 公司资料（按分类返回文本）。

    分类参数空 = 全部 9 类，但默认每类截断到 4000 字符以避免单次 100 KB+ 响应。
    要某类全文请显式传 `truncate=0` + 单分类，例如：
        /f10?code=688017&categories=股东研究&truncate=0
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok

    cats: list[str] | None = None
    if categories:
        cats = [c.strip() for c in categories.split(",") if c.strip()]
        bad = [c for c in cats if c not in F10_CATEGORIES]
        if bad:
            return JSONResponse(
                status_code=400,
                content={
                    "error": "bad_category",
                    "detail": f"未知分类: {bad}",
                    "valid": list(F10_CATEGORIES),
                },
            )

    try:
        sections = mootdx_f10(code, cats)
    except MootdxError as e:
        log.warning("aspd.f10.upstream_failed code=%s err=%s", code, e)
        return _service_unavailable(str(e), source="mootdx.tcp7709.f10")

    # truncate 每类
    truncated: dict[str, str] = {}
    truncated_keys: list[str] = []
    for k, v in sections.items():
        if truncate and len(v) > truncate:
            truncated[k] = v[:truncate]
            truncated_keys.append(k)
        else:
            truncated[k] = v

    return {
        "code": code,
        "categories": list(sections.keys()),
        "truncate": truncate,
        "truncated_keys": truncated_keys,
        "sections": truncated,
    }


# ─── Week 3, Endpoint 8: mootdx 实时盘口（五档买卖） ────────────────────────────
#
# 通达信 quotes() 接口，一次最多 50 只。返回价格 + 五档 + 成交量 + servertime。
# 盘后返回的是收盘快照（servertime = 收盘时刻）。


@router.get("/quote/realtime")
def aspd_quote_realtime(
    codes: str = Query(..., description="逗号分隔的 6 位代码，1-50 只"),
):
    """通达信实时盘口（五档买卖 + 成交量 + servertime）。

    免风控，免 IP 限频，盘中可高频调用。盘后返回最后一个交易日的收盘快照。
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return JSONResponse(status_code=400, content={"error": "bad_codes", "detail": "codes 为空"})
    bad = [c for c in code_list if not (c.isdigit() and len(c) == 6)]
    if bad:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": f"非法 code: {bad}"},
        )
    if len(code_list) > 50:
        return JSONResponse(
            status_code=400,
            content={"error": "too_many_codes", "detail": "codes 上限 50"},
        )

    try:
        rows = mootdx_quotes_realtime(code_list)
    except MootdxError as e:
        log.warning("aspd.quote_realtime.upstream_failed codes=%s err=%s", code_list, e)
        return _service_unavailable(str(e), source="mootdx.tcp7709.quotes")

    return {"count": len(rows), "records": rows}


# ─── Week 3, Endpoint 9: mootdx 逐笔成交 ───────────────────────────────────────
#
# 通达信 transaction() 接口，最近 N 笔成交。盘后返回空（mootdx 限制）。


@router.get("/transaction/recent")
def aspd_transaction_recent(
    code: str = Query(..., description="A 股代码 6 位"),
    offset: int = Query(30, ge=1, le=2000, description="最近 N 笔，默认 30"),
):
    """通达信最近 N 笔逐笔成交（盘中实时）。

    盘后 records 数组为空——mootdx/通达信本身只在盘中提供逐笔。
    """
    ok = _validate_code(code)
    if not ok:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
        )
    code = ok

    try:
        rows = mootdx_transaction(code, offset)
    except MootdxError as e:
        log.warning("aspd.transaction.upstream_failed code=%s err=%s", code, e)
        return _service_unavailable(str(e), source="mootdx.tcp7709.transaction")

    return {"code": code, "offset": offset, "count": len(rows), "records": rows}


# ─── ASPD 上游健康面板 ──────────────────────────────────────────────────────
# 进程内轻量观察。各 client 在每次调用后通过 aspd_health.record_ok/fail
# 上报状态，本端点聚合返回。**不主动探活**（避免给上游加负载）。


@router.get("/health")
def aspd_health():
    """ASPD 各上游数据源最近一次调用的状态快照。

    返回 `{ sources: { <source>: { status, last_check_at, last_ok_at?,
    last_fail_at?, last_error?, last_status_code?, age_seconds, ... } } }`。
    `age_seconds` 是距离最近一次调用的秒数；该字段越大说明越久没用到该上游
    （不代表挂了）。所有 status=fail 都是历史快照、不是当前实时。
    """
    snap = health_snapshot()
    return {
        "service": "fin-data.aspd",
        "note": "passive snapshot — 各 source 由实际请求触发更新，不主动探活",
        "source_count": len(snap),
        "sources": snap,
    }
