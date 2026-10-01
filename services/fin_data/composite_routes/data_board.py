"""data-board — fin-data 数据大盘 v2（全部离线数据完整性监控）。

覆盖范围：
  1. 全部离线表（MySQL 104 张，跳过 _bak 备份）：自动探测时间列 → MAX(时间列)；
     按域分组（行情/财务/资金流/情绪/策略/指数宏观/债券/基金/港美股/贵金属/行业/基础设施）
  2. 自动化任务：cron_tasks + cron_logs（最近执行状态）
  3. Tushare 权限缺口（静态清单，随健康检查更新）
  4. 端点健康（health_probe 产物）+ iFund 统计

性能：所有查询走索引（MAX/信息表估算），禁止全表 COUNT；整体 15 分钟缓存。
普通数据缺失降级为部分结果；数据库资源耗尽则由全局处理器快速返回 503。
端点：GET /api/v1/composite/data-board/overview
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime
from typing import Any

import httpx
from fastapi import APIRouter

from core._timeutil import BJ_TZ
from core.db_connection import DatabaseUnavailableError, get_connection

log = logging.getLogger("fin-data.data-board")

router = APIRouter(prefix="/data-board", tags=["data-board"])

TTL_OK = 15 * 60
TTL_FAIL = 5 * 60
IFUND_URL = os.getenv("IFUND_STATS_URL", "http://127.0.0.1:8003/api/stats")
LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")

# ---------- 域配置（表名前缀/精确匹配 → 域） ----------
DOMAINS: list[dict[str, Any]] = [
    {"key": "master", "label": "主数据·字典", "icon": "🗂️",
     "prefix": ("core_", "tushare_", "index_valuation_danjuan"),
     "kind": "master"},
    {"key": "a_stock", "label": "A股行情", "icon": "🇨🇳",
     "prefix": ("market_", "daily_kline", "kline_stats", "realtime_quote_cache",
                "a_share_", "index_valuation_", "mirror_a_"),
     "kind": "daily"},
    {"key": "fina", "label": "财务·公告·研报", "icon": "📄",
     "prefix": ("fundamental_", "text_"), "kind": "mixed"},
    {"key": "flow", "label": "资金流·题材", "icon": "💰",
     "prefix": ("flow_",), "kind": "daily"},
    {"key": "sentiment", "label": "情绪·舆情·池子", "icon": "📊",
     "prefix": ("sentiment_", "emo_", "ths_", "xuangubao_", "yp_topic"), "kind": "daily"},
    {"key": "strategy", "label": "策略·模拟盘", "icon": "🧪",
     "prefix": ("paper_", "cz_", "ai_"), "kind": "mixed"},
    {"key": "macro", "label": "宏观", "icon": "🌏",
     "prefix": ("cn_macro", "us_macro", "bond_macro"), "kind": "monthly"},
    {"key": "bond", "label": "债券", "icon": "📜",
     "prefix": ("bond_",), "kind": "daily"},
    {"key": "fund", "label": "基金", "icon": "🪙",
     "prefix": ("fund_", "mirror_fund_nav", "yahoo_cdn"), "kind": "daily"},
    {"key": "hk_us", "label": "港美股", "icon": "🌐",
     "prefix": ("mirror_hk", "mirror_us", "hk_kline_stats", "us_"), "kind": "daily"},
    {"key": "metal", "label": "贵金属", "icon": "🥇",
     "prefix": ("gold_",), "kind": "daily"},
    {"key": "industry", "label": "行业龙头", "icon": "🏭",
     "prefix": ("industry_",), "kind": "master"},
    {"key": "ops", "label": "基础设施", "icon": "⚙️",
     "prefix": ("cron_", "ops_"), "kind": "master"},
]
DOMAIN_ORDER = [d["key"] for d in DOMAINS]
DOMAIN_LABEL = {d["key"]: d["label"] for d in DOMAINS}

# 时间列例外覆盖（表名 → 时间列）：区间表/主数据用 updated_at，避免误选 run_time 等
TIME_COL_OVERRIDES: dict[str, str] = {
    "industry_leaders": "end_date",
    "industry_stock_leaders": "end_date",
    "industry_leaders_engine_result": "end_date",
    "paper_strategy_runs": "trade_date",
    "paper_trades": "trade_time",
    "core_trade_calendar": "trade_date",
    "ops_jobs": "updated_at",
    "ops_job_logs": "created_at",
    "ops_job_steps": "started_at",
    "ops_quality_alerts": "sent_at",
    "ops_quality_results": "run_at",
    "ops_sync_definitions": "updated_at",
    "ops_sync_runs": "updated_at",
    "ops_sync_integrity_exceptions": "updated_at",
    "fundamental_financial_statement": "ann_date",
    "fundamental_fina_indicator": "ann_date",
    "text_onepage_cache": "generated_at",
    "realtime_quote_cache": "fetched_at",
    "yahoo_cdn": "fetched_at",
    "us_temperature_snapshots": "date",
    "a_share_market_snapshot": "snap_date",
    "a_share_breadth_daily": "trade_date",
    "fund_market_snapshot": "snap_date",
    "index_valuation_daily": "trade_date",
    "index_valuation_danjuan": "fetched_at",
    "kline_stats": "trade_date",
    "market_kline_stats": "trade_date",
    "market_hk_kline_stats": "trade_date",
    "market_calendar": "trade_date",
}

# 时间列优先级（精确匹配候选名，按序取第一个存在列）
TIME_COL_PRIORITY = [
    "trade_date", "cal_date", "snap_date", "date", "end_date",
    "publish_date", "generated_at", "fetched_at", "updated_at",
    "trade_time", "snapshot_time", "run_time", "ts", "created_at",
]

# 主数据域（不判滞后，仅展示存在性）
MASTER_DOMAINS = {"master", "industry"}

QUARTER_HINT = ("fina_indicator", "quarter", "period")
MONTH_HINT = ("macro", "monthly", "cm_month", "cj_month")
SKIP_PREFIX = ("_bak", "_backup", "bak_")

FINANCIAL_FRESHNESS_TABLES = {
    "fundamental_financial_statement",
    "fundamental_fina_indicator",
}
OPS_SEMANTIC_TABLES = {
    "ops_quality_checks",
    "ops_quality_results",
    "ops_quality_alerts",
    "ops_job_steps",
    "ops_job_leases",
}
FAILED_RUN_STATUSES = {"fail", "failed", "error", "timeout"}
SUCCESS_RUN_STATUSES = {
    "done",
    "ok",
    "pass",
    "passed",
    "success",
    "succeeded",
    "completed",
}
RUNNING_RUN_STATUSES = {"active", "pending", "queued", "running"}

# Only assets with a verified stopped writer belong here.  Active mirror tables
# (notably mirror_a_daily / mirror_a_daily_basic) deliberately stay in health.
LIFECYCLE_RULES: dict[str, dict[str, str]] = {
    "mirror_a_fina_indicator": {
        "lifecycle": "frozen",
        "frozen_mirror_since": "2026-09-03",
        "lifecycle_reason": "A 股财务回填已切换 canonical-only，旧镜像仅作兼容读取",
    },
    "daily_kline": {
        "lifecycle": "legacy",
        "retired_at": "2026-09-01",
        "lifecycle_reason": "读路径已迁至 market_daily_kline，且无独立增量任务",
    },
}

# Tushare 权限缺口（静态，随健康检查更新）
PERMISSIONS_GAP = [
    {"api": "stk_auction_o / stk_auction_c", "note": "集合竞价"},
    {"api": "stk_premarket", "note": "盘前"},
    {"api": "rt_idx_k / rt_hk_k / rt_etf_k", "note": "实时K线"},
    {"api": "stk_mins（限频 1次/小时）", "note": "分钟线受限"},
    {"api": "hk_daily_adj / hk_adjfactor", "note": "港股复权"},
    {"api": "hk_fina 三表 / us_fina 三表", "note": "港美股三大财务报表"},
    {"api": "us_daily / us_daily_adj / us_adjfactor", "note": "美股日线（已用 Google 常用池替代）"},
    {"api": "ggt_monthly", "note": "南向月度"},
    {"api": "hm_detail", "note": "沪深港通明细"},
    {"api": "yc_cb", "note": "中债曲线"},
    {"api": "opt_mins", "note": "期权分钟"},
    {"api": "cb_price_chg", "note": "转债涨跌"},
    {"api": "fund/sales-ratio · fund/sales-vol", "note": "基金销售"},
    {"api": "moneyflow 东财（push2his IP 风控）", "note": "日线已切 Tushare 兜底"},
    {"api": "moneyflow/minute", "note": "分钟资金流无免费源"},
]

_CACHE: dict[str, Any] = {}


def _cache_get() -> dict[str, Any] | None:
    hit = _CACHE.get("payload")
    if not hit:
        return None
    if time.time() - hit["at"] > hit["ttl"]:
        return None
    return hit["payload"]


def _cache_put(payload: dict[str, Any], ttl: float) -> None:
    _CACHE["payload"] = {"at": time.time(), "ttl": ttl, "payload": payload}


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y%m%d")
    s = str(v).strip()
    if len(s) >= 10 and s[4:5] == "-":
        return s[:10].replace("-", "")
    if len(s) >= 19 and s[4:5] == "-":
        return s[:19].replace("-", "").replace(":", "").replace(" ", "")
    return s


def _fmt_ts(v: Any) -> str:
    """Format execution timestamps without discarding the time of day."""
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y%m%d%H%M%S")
    if isinstance(v, date):
        return v.strftime("%Y%m%d")
    s = str(v).strip()
    if len(s) >= 19 and s[4:5] == "-":
        return (
            s[:19]
            .replace("-", "")
            .replace(":", "")
            .replace(" ", "")
            .replace("T", "")
        )
    return _fmt(v)


def _run_status(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in FAILED_RUN_STATUSES:
        return "failed"
    if raw in SUCCESS_RUN_STATUSES:
        return "success"
    if raw in RUNNING_RUN_STATUSES:
        return "running"
    return raw


def _lifecycle_for(table: str) -> dict[str, Any]:
    rule = LIFECYCLE_RULES.get(table)
    if not rule:
        return {"lifecycle": "active", "included_in_health": True}
    return {**rule, "included_in_health": False}


def _domain_of(table: str) -> str:
    for d in DOMAINS:
        for p in d["prefix"]:
            if table.startswith(p):
                return d["key"]
    return "other"


def _time_col_hint(table: str, conn) -> str | None:
    """确定时间列：例外覆盖 > 精确名优先级 > 子串兜底（排除 id/ts 后缀干扰）。

    依据 docs/DATA_DICTIONARY.md 字段语义：
      - trade_date/cal_date/snap_date/date 为数据日期（判滞后）
      - updated_at/created_at 为维护时间（主数据域展示用）
      - run_time/snapshot_time/trade_time 为执行/采样时间（回退用）
    """
    if table in TIME_COL_OVERRIDES:
        return TIME_COL_OVERRIDES[table]
    try:
        cur = conn.cursor()
        cur.execute(f"DESCRIBE {table}")
        cols = [str(next(iter(r.values()))) for r in cur.fetchall()]
    except Exception:  # noqa: BLE001
        return None
    low_cols = [c.lower() for c in cols]
    # 1) 精确名优先级
    for cand in TIME_COL_PRIORITY:
        if cand in low_cols:
            return cand
    # 2) 子串兜底：含 date/day/quarter/year/month 的列（排除 *_time/*ts 优先） 
    for c in cols:
        low = c.lower()
        if any(k in low for k in ("date", "day", "quarter", "year", "month")) \
                and low not in ("id", "created_at") and not low.endswith("_ts"):
            return c
    return None


def _status_for(table: str, date_max: str | None, benchmark: str | None,
                rows: int | None, kind: str = "daily") -> dict[str, Any]:
    if not date_max:
        return {"status": "missing" if rows else "empty", "lag_days": None,
                "label": "无数据" if rows else "空表"}
    low = table.lower()
    if kind == "master":
        # 主数据不判滞后，仅按存在性
        return {"status": "ok" if rows else "missing", "lag_days": None, "label": "主数据"}
    if table in FINANCIAL_FRESHNESS_TABLES or any(k in low for k in QUARTER_HINT):
        limit = 150
    elif any(k in low for k in MONTH_HINT) or kind == "monthly":
        limit = 45
    else:
        limit = 7
    try:
        s = str(date_max)[:8]
        d = datetime.strptime(s, "%Y%m%d").replace(tzinfo=BJ_TZ)
        b = datetime.strptime(str(benchmark)[:8], "%Y%m%d").replace(tzinfo=BJ_TZ)
        lag = (b - d).days
    except (ValueError, TypeError):
        # 年份/季度类（如 forecast_year=2028）：年度列不判滞后
        if str(date_max).isdigit() and len(str(date_max)) == 4:
            return {"status": "ok", "lag_days": None, "label": "年度"}
        return {"status": "unknown", "lag_days": None, "label": "日期异常"}
    if lag <= (1 if limit == 7 else limit // 3):
        return {"status": "ok", "lag_days": lag, "label": "正常"}
    if lag <= limit:
        return {"status": "stale", "lag_days": lag, "label": f"滞后{lag}天"}
    return {"status": "missing", "lag_days": lag, "label": f"滞后{lag}天"}


def _financial_backfill_progress() -> dict[str, dict[str, Any]]:
    """Read durable A-share financial backfill progress from watermark rows."""
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            equity_sql = (
                "SELECT COUNT(*) AS n FROM core_instruments "
                "WHERE market IN ('SH','SZ','BJ') AND ("
                "UPPER(COALESCE(asset_type,'')) IN ('EQUITY','STOCK','A_STOCK','ASHARE') "
                "OR LOWER(COALESCE(instrument_type,''))='equity') "
                "AND COALESCE(list_status,'')<>'D' "
                "AND UPPER(COALESCE(instrument_type,''))<>'QUARANTINE' "
                "AND LOWER(COALESCE(governance_flag,'active'))<>'quarantine'"
            )
            legacy_sql = (
                "SELECT COUNT(*) AS n FROM core_instruments "
                "WHERE market IN ('SH','SZ','BJ') AND asset_type='EQUITY' "
                "AND COALESCE(list_status,'')<>'D' "
                "AND UPPER(COALESCE(instrument_type,''))<>'QUARANTINE'"
            )
            try:
                cur.execute(equity_sql)
            except Exception:
                conn.rollback()
                cur.execute(legacy_sql)
            row = cur.fetchone() or {}
            total = int(row.get("n") or 0)
            cur.execute(
                "SELECT w.target, latest.watermark_value, "
                "COUNT(DISTINCT SUBSTRING_INDEX(SUBSTRING_INDEX("
                "w.watermark_key,'::',3),'::',-1)) AS completed, "
                "MAX(w.updated_at) AS last_progress_at, "
                "TIMESTAMPDIFF(SECOND,MAX(w.updated_at),NOW()) AS age_seconds "
                "FROM watermark w JOIN ("
                "SELECT target,MAX(watermark_value) AS watermark_value "
                "FROM watermark WHERE source='tushare' "
                "AND target IN (%s,%s) AND watermark_key LIKE %s GROUP BY target"
                ") latest ON latest.target=w.target "
                "AND latest.watermark_value=w.watermark_value "
                "WHERE w.source='tushare' AND w.watermark_key LIKE %s "
                "GROUP BY w.target,latest.watermark_value",
                (
                    "fundamental_financial_statement",
                    "fundamental_fina_indicator",
                    r"a\_%::A::%::tushare",
                    r"a\_%::A::%::tushare",
                ),
            )
            progress: dict[str, dict[str, Any]] = {}
            for item in cur.fetchall():
                completed = int(item.get("completed") or 0)
                age_seconds = (
                    int(item["age_seconds"])
                    if item.get("age_seconds") is not None
                    else None
                )
                running = bool(
                    total
                    and completed < total
                    and age_seconds is not None
                    and age_seconds <= 30 * 60
                )
                progress[str(item["target"])] = {
                    "state": "running" if running else "idle",
                    "completed_instruments": completed,
                    "total_instruments": total,
                    "watermark_value": _fmt(item.get("watermark_value")),
                    "last_progress_at": _fmt_ts(item.get("last_progress_at")),
                    "progress_ratio": round(completed / total, 4) if total else None,
                }
            return progress
    except DatabaseUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("data-board financial progress fail: %r", exc)
        return {}


def _ops_table_state(table: str, rows: int | None) -> dict[str, Any]:
    """Apply operational-table semantics instead of generic MAX(date) rules."""
    with get_connection() as conn:
        cur = conn.cursor()
        if table == "ops_quality_checks":
            cur.execute("SELECT 1 AS present FROM ops_quality_checks LIMIT 1")
            configured = bool(cur.fetchone())
            return {
                "date_max": "",
                "status": "ok",
                "lag_days": None,
                "semantic_status": "configured" if configured else "unconfigured",
                "label": "质量规则已配置" if configured else "未配置质量规则",
            }
        if table == "ops_quality_results":
            cur.execute(
                "SELECT id,run_at,result FROM ops_quality_results "
                "WHERE run_at=(SELECT MAX(run_at) FROM ops_quality_results) "
                "ORDER BY id DESC"
            )
            latest = [dict(row) for row in cur.fetchall()]
            if not latest:
                return {
                    "date_max": "",
                    "status": "empty",
                    "lag_days": None,
                    "semantic_status": "empty",
                    "label": "暂无巡检结果",
                }
            results = [str(row.get("result") or "").lower() for row in latest]
            failed = sum(
                1
                for result in results
                if result in FAILED_RUN_STATUSES or "error" in result
            )
            warned = sum(1 for result in results if result in {"warn", "warning"})
            if failed:
                status, semantic, label = "missing", "failed", f"最新巡检 {failed} 项失败"
            elif warned:
                status, semantic, label = "stale", "warning", f"最新巡检 {warned} 项告警"
            else:
                status, semantic, label = "ok", "success", "最新巡检通过"
            return {
                "date_max": _fmt_ts(latest[0].get("run_at")),
                "status": status,
                "lag_days": None,
                "semantic_status": semantic,
                "latest_result_count": len(latest),
                "latest_error_count": failed,
                "label": label,
            }
        if table == "ops_quality_alerts":
            cur.execute(
                "SELECT MAX(sent_at) AS d,COUNT(*) AS total,"
                "SUM(CASE WHEN LOWER(status)='pending' THEN 1 ELSE 0 END) AS pending "
                "FROM ops_quality_alerts"
            )
            item = cur.fetchone() or {}
            pending = int(item.get("pending") or 0)
            return {
                "date_max": _fmt_ts(item.get("d")),
                "status": "stale" if pending else "ok",
                "lag_days": None,
                "semantic_status": "alert" if pending else "clear",
                "pending_count": pending,
                "label": f"{pending} 条待处理告警" if pending else "无待处理告警",
            }
        if table == "ops_job_steps":
            cur.execute(
                "SELECT status,started_at,finished_at FROM ops_job_steps "
                "ORDER BY COALESCE(started_at,finished_at) DESC,id DESC LIMIT 1"
            )
            item = cur.fetchone()
            if not item:
                return {
                    "date_max": "",
                    "status": "empty",
                    "lag_days": None,
                    "semantic_status": "idle",
                    "label": "暂无任务步骤",
                }
            run_status = _run_status(item.get("status"))
            if run_status == "failed":
                status, label = "missing", "最近步骤失败"
            elif run_status == "running":
                status, label = "ok", "最近步骤运行中"
            else:
                status, label = "ok", "最近步骤成功"
            return {
                "date_max": _fmt_ts(item.get("finished_at") or item.get("started_at")),
                "status": status,
                "lag_days": None,
                "semantic_status": run_status or "unknown",
                "started_at": _fmt_ts(item.get("started_at")),
                "finished_at": _fmt_ts(item.get("finished_at")),
                "label": label,
            }
        if table == "ops_job_leases":
            cur.execute(
                "SELECT COUNT(*) AS active_count,MAX(heartbeat_at) AS d "
                "FROM ops_job_leases WHERE expires_at>NOW()"
            )
            item = cur.fetchone() or {}
            active = int(item.get("active_count") or 0)
            return {
                "date_max": _fmt_ts(item.get("d")),
                "status": "ok",
                "lag_days": None,
                "semantic_status": "active" if active else "idle",
                "active_lease_count": active,
                "label": f"{active} 个在途租约" if active else "无在途租约",
            }
    return {
        "date_max": "",
        "status": "missing" if rows else "empty",
        "lag_days": None,
        "label": "无数据" if rows else "空表",
    }


def _tables_section(benchmark: str | None) -> dict[str, list[dict[str, Any]]]:
    """枚举全部业务表（跳过备份），按域分组：rows 估算 + MAX(时间列) + 状态。

    性能：MAX(时间列) 用线程池并行（4 workers）；估算行数为 0 的表跳过 MAX 查询。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in DOMAIN_ORDER}
    groups["other"] = []
    work: list[tuple[str, str | None, int | None]] = []  # (table, tcol, rows)
    # 元数据阶段只需一个连接；进入并行查询前先归还，避免与 worker 争抢池容量。
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SHOW TABLES")
        all_tables = [str(next(iter(r.values()))) for r in cur.fetchall()]
        meta: dict[str, dict[str, Any]] = {}
        if all_tables:
            placeholders = ",".join(["%s"] * len(all_tables))
            cur.execute(
                "SELECT table_name AS t, table_rows AS r "
                "FROM information_schema.tables "
                f"WHERE table_schema = DATABASE() AND table_name IN ({placeholders})",
                tuple(all_tables),
            )
            for row in cur.fetchall():
                meta[str(row["t"])] = {"rows": int(row["r"]) if row["r"] is not None else None}

        for table in all_tables:
            if table in ("cron_tasks", "cron_logs"):
                continue
            if any(table.startswith(s) for s in SKIP_PREFIX) or "bak_" in table:
                continue
            rows = (meta.get(table) or {}).get("rows")
            if rows is None or rows <= 0:
                work.append((table, None, rows))  # 空表/未知 → 跳过 MAX
                continue
            tcol = _time_col_hint(table, conn)
            work.append((table, tcol, rows))

    financial_progress = (
        _financial_backfill_progress()
        if any(table in FINANCIAL_FRESHNESS_TABLES for table, _tc, _r in work)
        else {}
    )

    def _inspect_table(
        table: str, tcol: str | None, rows: int | None
    ) -> dict[str, Any]:
        try:
            if table in OPS_SEMANTIC_TABLES:
                return _ops_table_state(table, rows)
            if not tcol:
                return {}
            with get_connection() as c2:
                cur2 = c2.cursor()
                if table in FINANCIAL_FRESHNESS_TABLES:
                    cur2.execute(f"SELECT MAX(ann_date) AS d FROM {table}")
                    announcement_row = cur2.fetchone()
                    cur2.execute(f"SELECT MAX(end_date) AS d FROM {table}")
                    report_row = cur2.fetchone()
                    return {
                        "date_max": _fmt(announcement_row.get("d"))
                        if announcement_row
                        else "",
                        "report_period_max": _fmt(report_row.get("d"))
                        if report_row
                        else "",
                    }
                else:
                    cur2.execute(f"SELECT MAX({tcol}) AS d FROM {table}")
                row = cur2.fetchone()
                return {
                    "date_max": _fmt(row.get("d")) if row else "",
                    "report_period_max": "",
                }
        except DatabaseUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("data-board table %s inspect fail: %r", table, exc)
            return {}

    snapshots: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {
            pool.submit(_inspect_table, table, tcol, rows): table
            for table, tcol, rows in work
            if tcol or table in OPS_SEMANTIC_TABLES
        }
        for fut in as_completed(futs):
            snapshots[futs[fut]] = fut.result()

    for table, tcol, rows in work:
        snapshot = snapshots.get(table, {})
        d_max = str(snapshot.get("date_max") or "")
        domain = _domain_of(table)
        kind = next(
            (d.get("kind", "daily") for d in DOMAINS if d["key"] == domain),
            "daily",
        )
        if "status" in snapshot:
            st = {
                key: value
                for key, value in snapshot.items()
                if key not in {"date_max", "report_period_max"}
            }
        else:
            st = _status_for(table, d_max, benchmark, rows, kind)
        extra: dict[str, Any] = {}
        if table in FINANCIAL_FRESHNESS_TABLES:
            progress = financial_progress.get(table, {})
            extra = {
                "announcement_date_max": d_max,
                "report_period_max": snapshot.get("report_period_max") or "",
                "backfill": progress,
            }
            if progress.get("state") == "running":
                completed = progress.get("completed_instruments")
                total = progress.get("total_instruments")
                st = {
                    "status": "ok",
                    "lag_days": st.get("lag_days"),
                    "semantic_status": "backfilling",
                    "label": f"回填中（watermark {completed}/{total}）",
                }
            elif st.get("label") == "正常":
                st["label"] = "公告正常"
        if rows is None and table not in OPS_SEMANTIC_TABLES:
            st["status"] = "unknown"
            st["label"] = "行数未知"
        groups[domain].append(
            {
                "table": table,
                "time_col": tcol or "",
                "rows": rows,
                "rows_approx": rows is not None,
                "date_max": d_max,
                **_lifecycle_for(table),
                **extra,
                **st,
            }
        )
    for g in groups.values():
        g.sort(key=lambda x: (x["status"] not in ("missing", "stale"), x["table"]))
    return groups


def _tasks_section() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return split schedule/run state plus cron and ops-job failure history."""
    out: list[dict[str, Any]] = []
    failed_tasks: list[dict[str, Any]] = []
    try:
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT id, source_id, label, cron_expr, enabled FROM cron_tasks "
            "ORDER BY id DESC LIMIT 60"
        )
        tasks = [dict(r) for r in cur.fetchall()]
        for t in tasks:
            try:
                cur.execute(
                    "SELECT started_at, finished_at, status FROM cron_logs "
                    "WHERE task_id = %s ORDER BY id DESC LIMIT 1",
                    (t["id"],),
                )
                row = cur.fetchone()
                t["last_run"] = _fmt_ts(row["started_at"] if row else None)
                t["last_run_status"] = _run_status(row["status"] if row else None)
                cur.execute(
                    "SELECT started_at,finished_at,status FROM cron_logs "
                    "WHERE task_id=%s AND LOWER(status) IN "
                    "('fail','failed','error','timeout') "
                    "ORDER BY id DESC LIMIT 1",
                    (t["id"],),
                )
                failed = cur.fetchone()
                t["last_failed_at"] = _fmt_ts(
                    (failed or {}).get("finished_at")
                    or (failed or {}).get("started_at")
                )
            except Exception:  # noqa: BLE001
                t["last_run"] = ""
                t["last_run_status"] = ""
                t["last_failed_at"] = ""
            t["schedule_state"] = "enabled" if t.get("enabled") else "paused"
            out.append(t)
            if t["last_failed_at"]:
                failed_tasks.append(
                    {
                        "id": f"cron-{t['id']}",
                        "task_source": "cron",
                        "task_label": t.get("label") or t.get("source_id"),
                        "source_id": t.get("source_id"),
                        "schedule_state": t["schedule_state"],
                        "last_run_status": t["last_run_status"],
                        "last_run": t["last_run"],
                        "failed_at": t["last_failed_at"],
                        "active_failure": t["last_run_status"] == "failed",
                    }
                )

        cur.execute(
            "SELECT id,type,scope,status,created_at,started_at,finished_at,updated_at "
            "FROM ops_jobs WHERE LOWER(status) IN "
            "('fail','failed','error','timeout') "
            "ORDER BY COALESCE(finished_at,updated_at,created_at) DESC,id DESC LIMIT 60"
        )
        for job in cur.fetchall():
            failed_tasks.append(
                {
                    "id": f"ops-job-{job['id']}",
                    "task_source": "ops_job",
                    "task_label": f"{job.get('type') or 'job'} · {job.get('scope') or '—'}",
                    "source_id": job.get("scope") or job.get("type"),
                    "schedule_state": "registered",
                    "last_run_status": _run_status(job.get("status")),
                    "last_run": _fmt_ts(job.get("started_at") or job.get("created_at")),
                    "failed_at": _fmt_ts(
                        job.get("finished_at")
                        or job.get("updated_at")
                        or job.get("created_at")
                    ),
                    "active_failure": True,
                }
            )
        failed_tasks.sort(key=lambda item: item.get("failed_at") or "", reverse=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("data-board tasks fail: %r", exc)
    finally:
        if "conn" in locals():
            conn.close()
    return out, failed_tasks


def _health_section() -> dict[str, Any]:
    try:
        path = os.path.join(LOG_DIR, "probe_stats_latest.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        summary = data.get("summary") or {}
        ok = int(summary.get("ok_200") or 0)
        total = int(summary.get("total") or 0)
        return {
            "probed_at": summary.get("started_at", ""),
            "duration_sec": summary.get("duration_sec"),
            "total": total, "ok_200": ok,
            "http_4xx": summary.get("http_4xx"),
            "http_5xx": summary.get("http_5xx"),
            "timeout": summary.get("timeout"),
            "ok_ratio": round(ok / total, 4) if total else None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": f"probe_stats_unavailable: {exc}"}


def _ifund_section() -> dict[str, Any]:
    try:
        with httpx.Client(timeout=2.5) as client:
            r = client.get(IFUND_URL)
        if r.status_code != 200:
            return {"error": f"http_{r.status_code}"}
        return r.json()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"unreachable: {str(exc)[:80]}"}


@router.get("/overview")
def data_board_overview() -> dict[str, Any]:
    hit = _cache_get()
    if hit:
        return hit

    benchmark: str | None = None
    try:
        from data_mirror import source_relation

        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT MAX(trade_date) AS d FROM {source_relation('a_daily')}"
            )
            row = cur.fetchone()
            benchmark = _fmt(row["d"]) if row else None
    except DatabaseUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("data-board benchmark fail: %r", exc)

    groups = _tables_section(benchmark)

    def _domain_payload(config: dict[str, Any]) -> dict[str, Any]:
        all_sources = groups.get(config["key"], [])
        active = [item for item in all_sources if item.get("included_in_health", True)]
        compatibility = [
            item for item in all_sources if not item.get("included_in_health", True)
        ]
        return {
            "key": config["key"],
            "label": config["label"],
            "icon": config["icon"],
            "sources": active,
            "compatibility_sources": compatibility,
            "total": len(active),
            "compatibility_total": len(compatibility),
            "ok": sum(1 for item in active if item["status"] == "ok"),
            "stale": sum(1 for item in active if item["status"] == "stale"),
            "missing": sum(1 for item in active if item["status"] == "missing"),
        }

    domains = [_domain_payload(d) for d in DOMAINS]
    domains.append(_domain_payload({"key": "other", "label": "其他", "icon": "📦"}))
    tasks, failed_tasks = _tasks_section()

    payload: dict[str, Any] = {
        "generated_at": datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00"),
        "benchmark_date": benchmark,
        "domains": domains,
        "tasks": tasks,
        "failed_tasks": failed_tasks,
        "permissions": PERMISSIONS_GAP,
        "health": _health_section(),
        "ifund": _ifund_section(),
        "table_total": sum(x["total"] for x in domains),
        "compatibility_total": sum(x["compatibility_total"] for x in domains),
    }
    # Both sections are dictionaries, including their error payloads. Check
    # the explicit error marker so an unavailable upstream never receives the
    # normal 15-minute cache lifetime.
    source_failed = any(
        isinstance(payload.get(section), dict) and payload[section].get("error")
        for section in ("ifund", "health")
    )
    _cache_put(payload, TTL_FAIL if source_failed else TTL_OK)
    return payload
