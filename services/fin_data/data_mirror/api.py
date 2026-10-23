"""data_mirror — 公共 API。

提供给 routes 调用的两个函数：
  - ensure_mirror_tables(): 服务启动时建表（幂等）
  - get_or_fetch(): read-through 主入口

适配层：route 侧不感知"先查 mirror 再补"细节，只需要传 (source, ts_code,
start_date, end_date, limit) 拿回 list[dict]。

适用条件（由 caller 判断后再调用本函数）：
  - source 在 {a_daily, a_daily_basic, hk_daily, adj_factor}
  - ts_code 单只（无逗号）
  - 没有 trade_date 单日查询模式（trade_date 会让 caller 退回 passthrough）

caller 不满足上述条件时跳过本层，直接走原有 tushare 调用。

HTTP 端点：
  GET  /api/v1/mirror/stats         各 mirror 表行数 + 覆盖范围摘要
  POST /api/v1/mirror/refresh       手动触发增量（params: sources / backfill_days）
"""

from __future__ import annotations

import os
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from core._error_utils import safe_error
from core.db_connection import get_connection
from routes.cron_routes import require_admin_password

from ._cache import ensure_mirror_tables_inner, get_or_fetch_daily
from ._read_source import (
    UNSUPPORTED_CANONICAL,
    canonical_table,
    get_read_source,
)
from ._schema import TABLE_COLS, TABLE_DATE_COL

SourceKey = Literal["a_daily", "a_daily_basic", "hk_daily", "adj_factor",
                    "us_daily", "fund_nav",
                    "a_fina_indicator", "sw_sector_daily",
                    "hk_fina_indicator", "us_fina_indicator"]

# 默认启用；置为 "0" 完全旁路（直透上游）— 用于回归/debug
MIRROR_ENABLED = os.environ.get("FIN_DATA_MIRROR_ENABLED", "1") == "1"


def ensure_mirror_tables() -> None:
    """供服务 startup hook 调用。失败不抛（mirror 本就是优化层，不该阻塞启动）。"""
    if not MIRROR_ENABLED:
        return
    try:
        ensure_mirror_tables_inner()
    except Exception as ex:  # noqa: BLE001
        import sys
        print(f"[data_mirror] ensure_tables WARN: {ex!r}", file=sys.stderr)


def get_or_fetch(source: SourceKey, ts_code: str,
                 start_date: str | None = None,
                 end_date: str | None = None,
                 limit: int | None = None,
                 *, path: str | None = None) -> list[dict]:
    """read-through 主入口。详见 _cache.get_or_fetch_daily。"""
    return get_or_fetch_daily(
        source, ts_code, start_date, end_date, limit, path=path,
    )


# ─── HTTP 管理端点 ─────────────────────────────────────────────────────────

router = APIRouter(prefix="/api/v1/mirror", tags=["data-mirror"])


@router.get("/stats")
def mirror_stats():
    """各 mirror 表的行数、覆盖日期范围、最新落库时间。"""
    if not MIRROR_ENABLED:
        return JSONResponse(status_code=503, content={"error": "mirror_disabled"})
    try:
        ensure_mirror_tables_inner()
    except Exception as ex:  # noqa: BLE001
        return safe_error("mirror_stats_unavailable", ex, status=503)
    out = {}
    conn = get_connection()
    try:
        cur = conn.cursor()
        for source, (table, _cols) in TABLE_COLS.items():
            date_col = TABLE_DATE_COL[source]
            try:
                cur.execute(
                    f"SELECT COUNT(*) AS n, MIN({date_col}) AS min_d, "
                    f"MAX({date_col}) AS max_d, COUNT(DISTINCT ts_code) AS uniq_ts, "
                    f"MAX(cached_at) AS last_cached FROM {table}"
                )
                row = cur.fetchone()
                if isinstance(row, dict):
                    rd = row
                else:
                    rd = {"n": row[0], "min_d": row[1], "max_d": row[2],
                          "uniq_ts": row[3], "last_cached": row[4]}
                out[source] = {
                    "table": table,
                    "date_col": date_col,
                    "rows": rd.get("n"),
                    "date_min": rd.get("min_d"),
                    "date_max": rd.get("max_d"),
                    "uniq_ts_codes": rd.get("uniq_ts"),
                    "last_cached_at": str(rd.get("last_cached")) if rd.get("last_cached") else None,
                }
            except Exception as ex:  # noqa: BLE001
                out[source] = {"table": table, "error": str(ex)[:200]}
    finally:
        conn.close()
    for source, item in out.items():
        item["canonical_table"] = canonical_table(source)
        item["canonical_shadow"] = (
            "supported" if item["canonical_table"] else
            f"skipped: {UNSUPPORTED_CANONICAL.get(source, 'mapping unavailable')}"
        )
    from ._route_read import describe_route_reads

    return {
        "enabled": MIRROR_ENABLED,
        "read_source": get_read_source(),
        "read_source_default": "shadow",
        "a_share_route_reads": describe_route_reads(),
        "tables": out,
    }


@router.post("/refresh", dependencies=[Depends(require_admin_password)])
def mirror_refresh(
    sources: str = Query("", description="逗号分隔；空 = 全部默认 4 个 source"),
    backfill_days: int = Query(1, ge=1, le=30,
                                description="回溯多少个工作日（含今天）"),
):
    """手动触发 cron 增量。同 cron 21:00 调用的函数。"""
    if not MIRROR_ENABLED:
        return JSONResponse(status_code=503, content={"error": "mirror_disabled"})
    from ._cron import run_daily_refresh
    src_list = [s.strip() for s in sources.split(",") if s.strip()] or None
    if src_list:
        bad = [s for s in src_list if s not in TABLE_COLS]
        if bad:
            return JSONResponse(
                status_code=400,
                content={"error": "bad_sources", "invalid": bad, "valid": sorted(TABLE_COLS)},
            )
    from ._cron import a_share_refresh_status_code

    try:
        summary = run_daily_refresh(sources=src_list, backfill_days=backfill_days)
    except Exception as ex:  # noqa: BLE001
        return safe_error("mirror_refresh_failed", ex, status=500)
    a_share = summary.get("a_share")
    by_source = {key: value for key, value in summary.items() if key != "a_share"}
    # 混跑时港股、申万已经写入，HTTP 仍是 200，但 a_share.ok=false 不是 A 股成功。
    # 只刷 A 股三源且 canonical 非 ok 时返回 503，避免把 mirror-only 读成成功。
    body = {
        "sources": src_list or "default",
        "backfill_days": backfill_days,
        "summary": by_source,
        "a_share": a_share,
    }
    status = a_share_refresh_status_code(summary, src_list)
    if status != 200:
        body["error"] = "a_share_canonical_failed"
        return JSONResponse(status_code=status, content=body)
    return body
