"""ASPD routes — 巨潮（cninfo）公告。

旧版 a-stock-data #19 修复：硬编码 `gssx0{code}` orgId 致 601xxx 段大量 0 公告。
本接口默认走映射表（aspd_cninfo_client._ensure_orgid_map），硬编码仅作映射失败 fallback。
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from aspd_cninfo_client import CninfoError, query_announcements

from ._common import bad_code_response, log, service_unavailable, validate_code

router = APIRouter()


@router.get("/announcements")
def aspd_announcements(
    code: str = Query(..., description="A 股代码 6 位数字"),
    page_size: int = Query(30, ge=1, le=100, description="每页条数 1-100"),
    page_num: int = Query(1, ge=1, le=50, description="页码"),
    se_date: str = Query("", description="日期区间 YYYY-MM-DD~YYYY-MM-DD，空=不限"),
    search_key: str = Query("", description="标题关键词，空=不过滤"),
):
    """巨潮公告列表（标题 / 类型 / 日期 / 详情 URL）。

    `adjunct_url` 是 cninfo 相对路径（如有 PDF），caller 自行拼绝对 URL 前缀。
    """
    ok = validate_code(code)
    if not ok:
        return bad_code_response()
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
        return service_unavailable(str(e), source="cninfo.hisAnnouncement", url=e.url)

    return {
        "code": code,
        "page_size": page_size,
        "page_num": page_num,
        "count": len(rows),
        "records": rows,
    }
