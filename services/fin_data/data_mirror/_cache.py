"""data_mirror — read-through 核心逻辑。

接口：
  get_or_fetch_daily(source, ts_code, start_date, end_date, limit) → list[dict]

source 取值见 _schema.TABLE_COLS：a_daily / a_daily_basic / hk_daily。

策略（简化版，Phase A）：
  仅处理 "ts_code 单只 + (start_date+end_date 或 limit) 组合"。
  - 多 ts_code（逗号）/ 仅 trade_date / 都不传 → 跳过 mirror、直透上游。

  正常路径：
  1. 规整化窗口：limit-only → 用最近 ceil(limit*2 + 30) 自然日反推 start_date
  2. 查 mirror 表 (ts_code, trade_date 在 [start_date, end_date])
  3. 判断是否需要补：
     - 无任何 cache → 拉整个窗口
     - cached_min > start_date → 拉 [start_date, cached_min] 补头部
     - cached_max < expected_max → 拉 [cached_max, end_date] 补尾部
       expected_max = min(end_date, yesterday_weekday)
  4. 调上游 daily/hk_daily（一次性整段）→ upsert
  5. 重查 mirror 返回

  返回行的 schema 与 Tushare 接口一致（去掉 cached_at 字段）。
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta
from typing import Any

from core.db_connection import execute_schema, get_connection
from routes.tushare.routes_util import call as _tushare_call, df_to_records as _df_to_records

from ._schema import ALL_DDL, TABLE_COLS, TABLE_DATE_COL, TUSHARE_API

log = logging.getLogger("fin-data.data_mirror")
_DEBUG = os.environ.get("FIN_DATA_MIRROR_DEBUG") == "1"


def _dbg(msg: str, *args: Any) -> None:
    if _DEBUG:
        print(f"[data_mirror] {msg % args if args else msg}", file=sys.stderr)


# ─── 表初始化 ───────────────────────────────────────────────────────────────

_TABLES_READY = False


def ensure_mirror_tables_inner() -> None:
    """启动 / 首次访问时建表（幂等）。"""
    global _TABLES_READY
    if _TABLES_READY:
        return
    conn = get_connection()
    try:
        for ddl in ALL_DDL:
            execute_schema(conn, ddl)
        conn.commit()
        _TABLES_READY = True
        _dbg("mirror tables ensured")
    finally:
        conn.close()


# ─── 日期辅助 ───────────────────────────────────────────────────────────────

def _yesterday_weekday_yyyymmdd() -> str:
    """昨天的"上一个工作日"（周日/周一返回上周五）。

    日线数据 T+1 才齐全（Tushare 通常 20:00 后），所以"最远能保证有"的
    交易日 = 最近一个 < 今天 的工作日。
    """
    d = datetime.now() - timedelta(days=1)
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def _normalize_window(start_date: str | None, end_date: str | None,
                      limit: int | None,
                      date_col: str = "trade_date") -> tuple[str, str]:
    """把 (start_date, end_date, limit) 规整成确定的窗口 [s, e]。

    date_col：用于判断该 source 是"日线级"（trade_date / nav_date）还是
    "季度级"（end_date）—— 后者每 limit 步约 90 个自然日，反推时拉长窗口。
    """
    today_str = datetime.now().strftime("%Y%m%d")
    if end_date is None or end_date == "":
        end_date = today_str
    if start_date is None or start_date == "":
        if limit:
            # 季度数据：每条 ≈ 90 天；日线数据：每条 ≈ 1.5 天
            per_step_days = 100 if date_col == "end_date" else 1.5
            span_days = int(limit * per_step_days) + 30
        else:
            span_days = 365 if date_col == "end_date" else 365
        s = datetime.strptime(end_date, "%Y%m%d") - timedelta(days=span_days)
        start_date = s.strftime("%Y%m%d")
    return start_date, end_date


# ─── Mirror 表查询 / upsert ────────────────────────────────────────────────

def _query_mirror(table: str, cols: list[str], date_col: str, ts_code: str,
                  start_date: str, end_date: str) -> list[dict]:
    """从 mirror 表查 (ts_code, [start_date, end_date]) 范围数据。

    date_col：表的时间列名（多数 trade_date，fund_nav 用 nav_date）。

    返回按 date_col desc 排序的 list[dict]，列与 Tushare 接口一致（不含 cached_at）。
    """
    col_list = ", ".join(cols)
    sql = (f"SELECT {col_list} FROM {table} "
           f"WHERE ts_code = %s AND {date_col} >= %s AND {date_col} <= %s "
           f"ORDER BY {date_col} DESC")
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, (ts_code, start_date, end_date))
        rows = cur.fetchall()
        # rows 是 dict-like（_Row 或 sqlite3.Row）
        result = []
        for r in rows:
            if isinstance(r, dict):
                result.append({k: r.get(k) for k in cols})
            else:
                # sqlite3.Row
                result.append({k: r[k] for k in cols})
        return result
    finally:
        conn.close()


_UPSERT_CHUNK = 500  # 每批写 500 行；全市场 ~5500 → 11 批，避开 RDS write_timeout=30s


def _upsert_mirror(table: str, cols: list[str], rows: list[dict]) -> int:
    """批量 upsert，分 chunk 避免大单步 statement 超时。返回写入行数。"""
    if not rows:
        return 0
    placeholders = ", ".join(["%s"] * len(cols))
    col_list = ", ".join(cols)
    sql = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"
    written = 0
    conn = get_connection()
    try:
        cur = conn.cursor()
        for i in range(0, len(rows), _UPSERT_CHUNK):
            chunk = rows[i:i + _UPSERT_CHUNK]
            values = [tuple(r.get(c) for c in cols) for r in chunk]
            cur.executemany(sql, values)
            conn.commit()  # 每 chunk 提交一次，故障时已写入的不丢
            written += len(values)
        return written
    finally:
        conn.close()


# ─── 上游调用 ──────────────────────────────────────────────────────────────

def _call_upstream(source: str, ts_code: str, start_date: str, end_date: str,
                   cols: list[str]) -> list[dict]:
    """调 Tushare 接口拉数据。返回的 df 转 list[dict]，按 cols 投影。"""
    api_name = TUSHARE_API[source]
    df = _tushare_call(api_name, ts_code=ts_code,
                       start_date=start_date, end_date=end_date)
    rows = _df_to_records(df)
    # 投影到 cols；缺失字段填 None
    return [{c: r.get(c) for c in cols} for r in rows]


# ─── 主入口：get_or_fetch ─────────────────────────────────────────────────

def get_or_fetch_daily(source: str, ts_code: str,
                      start_date: str | None,
                      end_date: str | None,
                      limit: int | None) -> list[dict]:
    """read-through 核心：先查 mirror，缺则补 + upsert。

    返回值与 Tushare 接口的 `items` 完全等价（按 trade_date desc 排序，已 truncate 到 limit）。
    """
    if source not in TABLE_COLS:
        raise ValueError(f"unknown source: {source}")
    table, cols = TABLE_COLS[source]
    date_col = TABLE_DATE_COL[source]
    ensure_mirror_tables_inner()

    s, e = _normalize_window(start_date, end_date, limit, date_col=date_col)
    _dbg("get_or_fetch source=%s ts_code=%s window=[%s, %s] limit=%s",
         source, ts_code, s, e, limit)

    # 1. 查 mirror
    rows = _query_mirror(table, cols, date_col, ts_code, s, e)
    if rows:
        cached_min = min(r[date_col] for r in rows)
        cached_max = max(r[date_col] for r in rows)
    else:
        cached_min, cached_max = None, None

    # 2. 判断需补什么
    yesterday = _yesterday_weekday_yyyymmdd()
    expected_max = min(e, yesterday)

    need_fetch_ranges: list[tuple[str, str]] = []
    if cached_min is None:
        need_fetch_ranges.append((s, e))
    else:
        if cached_min > s:
            # 头部空缺
            need_fetch_ranges.append((s, cached_min))
        if cached_max < expected_max:
            # 尾部空缺
            need_fetch_ranges.append((cached_max, e))

    # 3. 拉缺失
    fetched_rows: list[dict] = []
    for fs, fe in need_fetch_ranges:
        _dbg("upstream fetch source=%s ts_code=%s range=[%s, %s]",
             source, ts_code, fs, fe)
        try:
            fresh = _call_upstream(source, ts_code, fs, fe, cols)
            fetched_rows.extend(fresh)
        except Exception as ex:  # noqa: BLE001
            # 上游故障（限频/网络）→ 不 raise，让 caller 决定降级
            log.warning("mirror upstream fail source=%s ts_code=%s range=[%s,%s] err=%r",
                        source, ts_code, fs, fe, ex)
            _dbg("upstream FAIL %r — fall back to mirror snapshot", ex)
            # 不重抛，使用现有 cache snapshot

    # 4. upsert + 重查
    if fetched_rows:
        wrote = _upsert_mirror(table, cols, fetched_rows)
        _dbg("upsert %d rows into %s", wrote, table)
        rows = _query_mirror(table, cols, date_col, ts_code, s, e)

    # 5. 按 date_col desc 排序、truncate
    rows.sort(key=lambda r: r.get(date_col) or "", reverse=True)
    if limit:
        rows = rows[:limit]
    return rows
