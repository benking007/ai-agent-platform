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
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from core.db_connection import execute_schema, get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records
from sync.canonical_sink import (
    SHADOW_WRITE_AUDIT_DDL,
    CanonicalWriteResult,
    restore_audit,
    snapshot_audit,
    write_canonical_rows,
)

from ._read_source import (
    canonical_supported,
    finish_shadow_probe,
    get_read_source,
    query_canonical_rows,
    start_shadow_probe,
)
from ._schema import ALL_DDL, TABLE_COLS, TABLE_DATE_COL, TUSHARE_API

log = logging.getLogger("fin-data.data_mirror")
_DEBUG = os.environ.get("FIN_DATA_MIRROR_DEBUG") == "1"
_MARKET_TZ = ZoneInfo("Asia/Shanghai")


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
        execute_schema(conn, SHADOW_WRITE_AUDIT_DDL)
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
    d = datetime.now(_MARKET_TZ) - timedelta(days=1)
    while d.weekday() >= 5:  # 5=Sat, 6=Sun
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def _normalize_window(
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    date_col: str = "trade_date",
) -> tuple[str, str]:
    """把 (start_date, end_date, limit) 规整成确定的窗口 [s, e]。

    date_col：用于判断该 source 是"日线级"（trade_date / nav_date）还是
    "季度级"（end_date）—— 后者每 limit 步约 90 个自然日，反推时拉长窗口。
    """
    today_str = datetime.now(_MARKET_TZ).strftime("%Y%m%d")
    if end_date is None or end_date == "":
        end_date = today_str
    if start_date is None or start_date == "":
        if limit:
            # 季度数据：每条 ≈ 90 天；日线数据：每条 ≈ 1.5 天
            per_step_days = 100 if date_col == "end_date" else 1.5
            span_days = int(limit * per_step_days) + 30
        else:
            span_days = 365
        s = datetime.strptime(end_date, "%Y%m%d").replace(tzinfo=_MARKET_TZ)
        s -= timedelta(days=span_days)
        start_date = s.strftime("%Y%m%d")
    return start_date, end_date


# ─── Mirror 表查询 / upsert ────────────────────────────────────────────────


def _query_mirror(
    table: str,
    cols: list[str],
    date_col: str,
    ts_code: str,
    start_date: str,
    end_date: str,
) -> list[dict]:
    """从 mirror 表查 (ts_code, [start_date, end_date]) 范围数据。

    date_col：表的时间列名（多数 trade_date，fund_nav 用 nav_date）。

    返回按 date_col desc 排序的 list[dict]，列与 Tushare 接口一致（不含 cached_at）。
    """
    col_list = ", ".join(cols)
    sql = (
        f"SELECT {col_list} FROM {table} "
        f"WHERE ts_code = %s AND {date_col} >= %s AND {date_col} <= %s "
        f"ORDER BY {date_col} DESC"
    )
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


@dataclass(frozen=True)
class MirrorWriteResult:
    mirror_written: int
    canonical_written: int
    canonical_status: str
    ingest_run_id: str
    audit_ids: tuple[int, ...]


_SOURCE_BY_TABLE = {table: source for source, (table, _cols) in TABLE_COLS.items()}


# API read-through 默认不把这三份写进主表。21:00 cron 直接调用
# _upsert_mirror_result，不读这个开关。也不要把它理解成 FIN_DATA_READ_SOURCE。
A_SHARE_API_SINK_SOURCES = frozenset({"a_daily", "a_daily_basic", "adj_factor"})


class AShareCanonicalWriteError(RuntimeError):
    """A 股日频三源的主表 upsert 失败。本批 mirror 没有提交。

    调用方不得把这次写入当成成功，也不得推进水位。失败审计单独提交，
    方便以后按 payload 重放，但对外读到的不是「mirror 有、market 空」。
    """

    def __init__(
        self,
        source_key: str,
        canonical_status: str,
        detail: str | None = None,
        *,
        audit_id: int | None = None,
    ):
        self.source_key = source_key
        self.canonical_status = canonical_status
        self.detail = detail
        self.audit_id = audit_id
        message = (
            f"a-share canonical {canonical_status} source={source_key} "
            "mirror_committed=0"
        )
        if detail:
            message = f"{message} detail={detail}"
        super().__init__(message)


def a_share_api_canonical_sink_enabled(source: str) -> bool:
    """A 股日频三条在 get_or_fetch 里默认只写 mirror。

    ``FIN_DATA_A_SHARE_API_CANONICAL_SINK=1`` 才恢复请求路径上的 canonical sink。
    港股、美股、申万、财务不受影响。未设置或 0 都是关闭。
    """
    if source not in A_SHARE_API_SINK_SOURCES:
        return True
    raw = (os.environ.get("FIN_DATA_A_SHARE_API_CANONICAL_SINK") or "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _upsert_mirror_result(
    table: str,
    cols: list[str],
    rows: list[dict],
    *,
    lineage_source: str = "tushare",
    canonical: bool = True,
) -> MirrorWriteResult:
    """Write mirror, then canonical.

    A 股 ``a_daily`` / ``a_daily_basic`` / ``adj_factor`` 且 ``canonical=True``
    时，canonical ``failed`` 会把本批 mirror 回滚到 ``a_share_mirror``
    savepoint，只留下失败审计，并抛 ``AShareCanonicalWriteError``。
    ``partial``（未映射）仍提交已映射的主表行；任务层不能把这记成干净成功。

    其他源保持 mirror-first：canonical 失败只回滚自己的 savepoint，mirror 照提交。
    ``canonical=False`` 是 API 遗留补洞，只写 mirror，不走这条失败语义。
    """
    run_id = str(uuid.uuid4())
    if not rows:
        return MirrorWriteResult(0, 0, "ok", run_id, ())
    source_key = _SOURCE_BY_TABLE.get(table)
    if source_key is None:
        raise ValueError(f"unknown mirror table: {table}")
    placeholders = ", ".join(["%s"] * len(cols))
    col_list = ", ".join(cols)
    # Mirror semantics remain unchanged during shadow: MySQL adapts this to REPLACE.
    mirror_sql = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    mirror_written = 0
    canonical_written = 0
    statuses: list[str] = []
    audit_ids: list[int] = []
    conn = get_connection()
    try:
        cur = conn.cursor()
        for i in range(0, len(rows), _UPSERT_CHUNK):
            chunk = rows[i : i + _UPSERT_CHUNK]
            values = [tuple(r.get(c) for c in cols) for r in chunk]
            strict = canonical and source_key in A_SHARE_API_SINK_SOURCES
            try:
                if strict:
                    cur.execute("SAVEPOINT a_share_mirror")
                cur.executemany(mirror_sql, values)
                if canonical:
                    sink_result: CanonicalWriteResult = write_canonical_rows(
                        source_key,
                        chunk,
                        conn=conn,
                        mirror_table=table,
                        lineage_source=lineage_source,
                        fetched_at=fetched_at,
                        ingest_run_id=run_id,
                    )
                    if strict and sink_result.status == "failed":
                        audit_row = snapshot_audit(conn, sink_result.audit_id)
                        try:
                            cur.execute("ROLLBACK TO SAVEPOINT a_share_mirror")
                            cur.execute("RELEASE SAVEPOINT a_share_mirror")
                        except Exception:
                            conn.rollback()
                        restored = restore_audit(conn, audit_row)
                        conn.commit()
                        raise AShareCanonicalWriteError(
                            source_key,
                            sink_result.status,
                            sink_result.error,
                            audit_id=restored,
                        )
                    canonical_written += sink_result.written
                    statuses.append(sink_result.status)
                    if sink_result.audit_id is not None:
                        audit_ids.append(sink_result.audit_id)
                else:
                    statuses.append("mirror_only")
                if strict:
                    cur.execute("RELEASE SAVEPOINT a_share_mirror")
                conn.commit()
            except AShareCanonicalWriteError:
                raise
            except Exception:
                conn.rollback()
                raise
            mirror_written += len(values)
        if any(status == "failed" for status in statuses):
            canonical_status = "failed"
        elif any(status == "partial" for status in statuses):
            canonical_status = "partial"
        elif statuses and all(status == "skipped" for status in statuses):
            canonical_status = "skipped"
        elif statuses and all(status == "mirror_only" for status in statuses):
            canonical_status = "mirror_only"
        else:
            canonical_status = "ok"
        return MirrorWriteResult(
            mirror_written,
            canonical_written,
            canonical_status,
            run_id,
            tuple(audit_ids),
        )
    finally:
        conn.close()


def _upsert_mirror(
    table: str,
    cols: list[str],
    rows: list[dict],
    *,
    lineage_source: str = "tushare",
) -> int:
    """兼容旧调用：返回 mirror 行数；canonical 状态由日志/审计承载。"""
    result = _upsert_mirror_result(
        table,
        cols,
        rows,
        lineage_source=lineage_source,
    )
    if result.canonical_status != "ok":
        log.warning(
            "mirror committed while canonical status=%s table=%s mirror=%d canonical=%d "
            "run=%s audits=%s",
            result.canonical_status,
            table,
            result.mirror_written,
            result.canonical_written,
            result.ingest_run_id,
            result.audit_ids,
        )
    return result.mirror_written


# ─── 上游调用 ──────────────────────────────────────────────────────────────


def _call_upstream(
    source: str, ts_code: str, start_date: str, end_date: str, cols: list[str]
) -> list[dict]:
    """调 Tushare 接口拉数据。返回的 df 转 list[dict]，按 cols 投影。"""
    api_name = TUSHARE_API[source]
    df = _tushare_call(
        api_name, ts_code=ts_code, start_date=start_date, end_date=end_date
    )
    rows = _df_to_records(df)
    # 投影到 cols；缺失字段填 None
    return [{c: r.get(c) for c in cols} for r in rows]


# ─── 主入口：get_or_fetch ─────────────────────────────────────────────────


def get_or_fetch_daily(
    source: str,
    ts_code: str,
    start_date: str | None,
    end_date: str | None,
    limit: int | None,
    *,
    path: str | None = None,
) -> list[dict]:
    """read-through 核心：先查 mirror，缺则补 + upsert。

    返回值与 Tushare 接口的 `items` 完全等价（按 trade_date desc 排序，已 truncate 到 limit）。
    """
    if source not in TABLE_COLS:
        raise ValueError(f"unknown source: {source}")
    table, cols = TABLE_COLS[source]
    date_col = TABLE_DATE_COL[source]
    s, e = _normalize_window(start_date, end_date, limit, date_col=date_col)
    # 单接口切主表不走这个进程级开关。quote/daily 的
    # FIN_DATA_A_SHARE_QUOTE_DAILY_READ 不设置仍是 mirror。daily-basic 与
    # A 股 adj-factor 不设置即 market，见 _route_read。
    read_mode = get_read_source()
    if read_mode == "canonical" and canonical_supported(source):
        return query_canonical_rows(
            source,
            ts_code=ts_code,
            start_date=s,
            end_date=e,
            limit=limit,
            descending=True,
        )

    ensure_mirror_tables_inner()
    probe = start_shadow_probe(
        source,
        path=path or f"data_mirror.get_or_fetch:{source}",
        ts_code=ts_code,
        start_date=s,
        end_date=e,
        limit=limit,
        descending=True,
    )
    _dbg(
        "get_or_fetch source=%s ts_code=%s window=[%s, %s] limit=%s",
        source,
        ts_code,
        s,
        e,
        limit,
    )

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
        _dbg(
            "upstream fetch source=%s ts_code=%s range=[%s, %s]",
            source,
            ts_code,
            fs,
            fe,
        )
        try:
            fresh = _call_upstream(source, ts_code, fs, fe, cols)
            fetched_rows.extend(fresh)
        except Exception as ex:  # noqa: BLE001
            # 上游故障（限频/网络）→ 不 raise，让 caller 决定降级
            log.warning(
                "mirror upstream fail source=%s ts_code=%s range=[%s,%s] err=%r",
                source,
                ts_code,
                fs,
                fe,
                ex,
            )
            _dbg("upstream FAIL %r — fall back to mirror snapshot", ex)
            # 不重抛，使用现有 cache snapshot

    # 4. upsert + 重查。A 股三条默认只补 mirror，不在 API 进程写主表。
    # 整段改为只入队 repair、连 mirror 也不写，仍是 Phase 3，这里不做。
    if fetched_rows:
        sink_canonical = a_share_api_canonical_sink_enabled(source)
        result = _upsert_mirror_result(
            table,
            cols,
            fetched_rows,
            canonical=sink_canonical,
        )
        if sink_canonical and result.canonical_status != "ok":
            log.warning(
                "mirror committed while canonical status=%s table=%s mirror=%d canonical=%d "
                "run=%s audits=%s",
                result.canonical_status,
                table,
                result.mirror_written,
                result.canonical_written,
                result.ingest_run_id,
                result.audit_ids,
            )
        elif not sink_canonical:
            log.info(
                "a-share api read-through kept mirror only source=%s rows=%d",
                source,
                result.mirror_written,
            )
        _dbg("upsert %d rows into %s", result.mirror_written, table)
        rows = _query_mirror(table, cols, date_col, ts_code, s, e)

    # 5. 按 date_col desc 排序、truncate。canonical shadow 查询用的是同一个 limit
    # （onepage 展示 250、K 线 750）。比较时再按两侧最旧日期对齐，见
    # compare_rows / align_capped_sides。
    rows.sort(key=lambda r: r.get(date_col) or "", reverse=True)
    if limit:
        rows = rows[:limit]
    finish_shadow_probe(probe, rows)
    return rows
