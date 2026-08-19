"""ASPD 巨潮 cninfo client — 公告查询专用。

巨潮要求按股票真实 orgId 查公告（不是统一 `gssx0{code}` 格式）。
首次调用会拉一次官方映射表（~600 KB / 6200 只），模块级缓存，
后续按 code 直接 O(1) 查。映射拉失败时降级到老格式 hardcoded，
覆盖率约 60%（主要是 60xxxx 老股），其它返回兜底也比 hard fail 强。

不走 aspd_em_client（cninfo 不是东财，没有同样的封禁策略），
但仍用 Keep-Alive session 复用连接。
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

import requests

from clients.aspd_health import record_fail, record_ok

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

ORGID_URL = "http://www.cninfo.com.cn/new/data/szse_stock.json"
QUERY_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
DETAIL_URL_TPL = "https://www.cninfo.com.cn/new/disclosure/detail?annoId={anno_id}"

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA})

_orgid_lock = threading.Lock()
_orgid_map: dict[str, str] | None = None


class CninfoError(RuntimeError):
    """巨潮请求失败 — HTTP 非 2xx / JSON 异常。路由层 catch 后返回 503。"""

    def __init__(self, msg: str, *, status_code: int | None = None, url: str | None = None):
        super().__init__(msg)
        self.status_code = status_code
        self.url = url


def _ensure_orgid_map() -> dict[str, str]:
    """首次调用拉一次官方映射表，模块级缓存。失败抛 CninfoError 让 caller 决定降级。"""
    global _orgid_map
    if _orgid_map is not None:
        return _orgid_map
    with _orgid_lock:
        if _orgid_map is not None:  # double-check
            return _orgid_map
        try:
            r = _SESSION.get(ORGID_URL, timeout=15)
        except requests.exceptions.RequestException as e:
            raise CninfoError(
                f"orgId map fetch failed: {type(e).__name__}: {e}",
                status_code=None,
                url=ORGID_URL,
            ) from e
        if not (200 <= r.status_code < 300):
            raise CninfoError(
                f"orgId map HTTP {r.status_code}",
                status_code=r.status_code,
                url=ORGID_URL,
            )
        try:
            data = r.json()
        except ValueError as e:
            raise CninfoError(
                f"orgId map non-JSON: {e}; head={r.text[:200]}",
                status_code=r.status_code,
                url=ORGID_URL,
            ) from e
        _orgid_map = {s["code"]: s["orgId"]
                      for s in (data.get("stockList") or [])
                      if s.get("code") and s.get("orgId")}
        return _orgid_map


def _fallback_orgid(code: str) -> str:
    """映射表拉不到时的兜底 orgId。覆盖率有限——巨潮 orgId 真实并非
    统一格式（如 601318→9900002221、688017→9900041602），硬编码会
    导致大量股票 totalAnnouncement=0。仅作映射拉失败时的最后一招。"""
    if code.startswith("6"):
        return f"gssh0{code}"
    if code.startswith("8") or code.startswith("4"):
        return f"gsbj0{code}"
    return f"gssz0{code}"


def resolve_orgid(code: str) -> str:
    """返回 code 的真实 orgId。映射拉失败时降级 fallback，不抛异常。"""
    try:
        m = _ensure_orgid_map()
    except CninfoError:
        return _fallback_orgid(code)
    return m.get(code) or _fallback_orgid(code)


def _ts_to_date(ts: Any) -> str:
    """巨潮 announcementTime 是 Unix 毫秒整数，转日期字符串。"""
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
    s = str(ts) if ts else ""
    return s[:10]


def query_announcements(
    code: str,
    *,
    page_size: int = 30,
    page_num: int = 1,
    se_date: str = "",
    category: str = "",
    search_key: str = "",
) -> list[dict[str, Any]]:
    """查股票公告列表。

    参数：
        code: 6 位股票代码
        page_size: 每页条数，建议 10-50
        page_num: 页码（1-indexed）
        se_date: 日期区间，格式 "YYYY-MM-DD~YYYY-MM-DD"，空 = 不限
        category: 公告分类，空 = 全部（巨潮内部分类码，常用留空）
        search_key: 标题关键词，空 = 不过滤

    返回：[{title, type, date, anno_id, url, adjunct_url, page_size_bytes}]
    """
    org_id = resolve_orgid(code)
    payload = {
        "stock": f"{code},{org_id}",
        "tabName": "fulltext",
        "pageSize": str(page_size),
        "pageNum": str(page_num),
        "column": "",
        "category": category,
        "plate": "",
        "seDate": se_date,
        "searchkey": search_key,
        "secid": "",
        "sortName": "",
        "sortType": "",
        "isHLtitle": "true",
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://www.cninfo.com.cn/new/disclosure",
        "Origin": "https://www.cninfo.com.cn",
    }
    try:
        r = _SESSION.post(QUERY_URL, data=payload, headers=headers, timeout=15)
    except requests.exceptions.RequestException as e:
        msg = f"announcements POST failed: {type(e).__name__}: {e}"
        record_fail("cninfo.hisAnnouncement", error=msg, upstream_url=QUERY_URL)
        raise CninfoError(msg, status_code=None, url=QUERY_URL) from e
    if not (200 <= r.status_code < 300):
        msg = f"announcements HTTP {r.status_code}: {r.text[:200]}"
        record_fail("cninfo.hisAnnouncement", error=msg,
                    status_code=r.status_code, upstream_url=QUERY_URL)
        raise CninfoError(msg, status_code=r.status_code, url=QUERY_URL)
    try:
        d = r.json()
    except ValueError as e:
        msg = f"announcements non-JSON: {e}; head={r.text[:200]}"
        record_fail("cninfo.hisAnnouncement", error=msg,
                    status_code=r.status_code, upstream_url=QUERY_URL)
        raise CninfoError(msg, status_code=r.status_code, url=QUERY_URL) from e

    rows: list[dict[str, Any]] = []
    for item in (d.get("announcements") or []):
        anno_id = item.get("announcementId", "")
        rows.append({
            "title": item.get("announcementTitle", "").strip(),
            # 上游有时 announcementTypeName 缺失或返回 None，统一空字符串
            "type": item.get("announcementTypeName") or "",
            "date": _ts_to_date(item.get("announcementTime")),
            "anno_id": anno_id,
            "url": DETAIL_URL_TPL.format(anno_id=anno_id) if anno_id else "",
            "adjunct_url": item.get("adjunctUrl", ""),
        })
    record_ok("cninfo.hisAnnouncement", extra={"count": len(rows)})
    return rows
