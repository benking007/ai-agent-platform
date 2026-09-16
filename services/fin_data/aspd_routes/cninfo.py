"""ASPD routes — 巨潮（cninfo）公告。

旧版 a-stock-data #19 修复：硬编码 `gssx0{code}` orgId 致 601xxx 段大量 0 公告。
本接口默认走映射表（aspd_cninfo_client._ensure_orgid_map），硬编码仅作映射失败 fallback。
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from clients.aspd_cninfo_client import CninfoError, query_announcements
from clients.aspd_local_announcements import query_local_announcements

from ._common import bad_code_response, first_valid_code, log, service_unavailable

router = APIRouter()


@router.get("/announcements")
def aspd_announcements(
    code: str | None = Query(None, description="A 股代码 6 位数字"),
    symbol: str | None = Query(None, description="code 的兼容别名"),
    org_id: str | None = Query(
        None, alias="orgId", description="旧版 orgId 参数兼容，如 gssz000001"
    ),
    page_size: int = Query(30, ge=1, le=100, description="每页条数 1-100"),
    page_num: int = Query(1, ge=1, le=50, description="页码"),
    se_date: str = Query("", description="日期区间 YYYY-MM-DD~YYYY-MM-DD，空=不限"),
    search_key: str = Query("", description="标题关键词，空=不过滤"),
):
    """巨潮公告列表（标题 / 类型 / 日期 / 详情 URL）。

    `adjunct_url` 是 cninfo 相对路径（如有 PDF），caller 自行拼绝对 URL 前缀。
    """
    ok = first_valid_code(code, symbol, org_id)
    if not ok:
        return bad_code_response(
            "code/symbol/orgId 必须包含 6 位数字股票代码",
            params=("code", "symbol", "orgId"),
        )
    code = ok
    source = "cninfo"
    fallback_reason = ""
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
            code,
            e,
            e.status_code,
        )
        try:
            rows = query_local_announcements(
                code,
                page_size=page_size,
                page_num=page_num,
                se_date=se_date,
                search_key=search_key,
            )
        except Exception:  # noqa: BLE001 — 本地读库失败仍保持原有 503 契约
            log.exception("aspd.announcements.local_failed code=%s", code)
            rows = []
        if not rows:
            return service_unavailable(
                str(e), source="cninfo.hisAnnouncement", url=e.url
            )
        source = "local"
        fallback_reason = str(e)[:200]

    return {
        "code": code,
        "page_size": page_size,
        "page_num": page_num,
        "count": len(rows),
        "records": rows,
        "source": source,
        "fallback_reason": fallback_reason,
    }
