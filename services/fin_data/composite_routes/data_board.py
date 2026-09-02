"""data-board — fin-data 数据大盘 v2（全部离线数据完整性监控）。

覆盖范围：
  1. 全部离线表（MySQL 104 张，跳过 _bak 备份）：自动探测时间列 → MAX(时间列)；
     按域分组（行情/财务/资金流/情绪/策略/指数宏观/债券/基金/港美股/贵金属/行业/基础设施）
  2. 自动化任务：cron_tasks + cron_logs（最近执行状态）
  3. Tushare 权限缺口（静态清单，随健康检查更新）
  4. 端点健康（health_probe 产物）+ iFund 统计

性能：所有查询走索引（MAX/信息表估算），禁止全表 COUNT；整体 15 分钟缓存，永远 200。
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
from core.db_connection import get_connection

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
    "ops_jobs": "created_at",
    "ops_job_logs": "created_at",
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
        cols = [str(list(r.values())[0]) for r in cur.fetchall()]
    except Exception:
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
    if any(k in low for k in QUARTER_HINT):
        limit = 150
    elif any(k in low for k in MONTH_HINT) or kind == "monthly":
        limit = 45
    else:
        limit = 7
    try:
        s = str(date_max)[:8]
        d = datetime.strptime(s, "%Y%m%d")
        b = datetime.strptime(str(benchmark)[:8], "%Y%m%d")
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


def _tables_section(benchmark: str | None) -> dict[str, list[dict[str, Any]]]:
    """枚举全部业务表（跳过备份），按域分组：rows 估算 + MAX(时间列) + 状态。

    性能：MAX(时间列) 用线程池并行（8 workers）；估算行数为 0 的表跳过 MAX 查询。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    conn = get_connection()
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in DOMAIN_ORDER}
    groups["other"] = []
    try:
        cur = conn.cursor()
        cur.execute("SHOW TABLES")
        all_tables = [str(list(r.values())[0]) for r in cur.fetchall()]
        meta: dict[str, dict[str, Any]] = {}
        if all_tables:
            cur.execute(
                "SELECT table_name AS t, table_rows AS r FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name IN (%s)"
                % ",".join(["%s"] * len(all_tables)),
                tuple(all_tables),
            )
            for row in cur.fetchall():
                meta[str(row["t"])] = {"rows": int(row["r"]) if row["r"] is not None else None}

        # —— 并行查 MAX(时间列) ——
        work: list[tuple[str, str | None, int | None]] = []  # (table, tcol, rows)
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

        def _max_date(table: str, tcol: str | None) -> str:
            if not tcol:
                return ""
            try:
                c2 = get_connection()
                cur2 = c2.cursor()
                cur2.execute(f"SELECT MAX({tcol}) AS d FROM {table}")
                row = cur2.fetchone()
                out = _fmt(row["d"]) if row and row["d"] is not None else ""
                c2.close()
                return out
            except Exception as exc:  # noqa: BLE001
                log.warning("data-board table %s MAX(%s) fail: %r", table, tcol, exc)
                return ""

        max_dates: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {pool.submit(_max_date, t, tc): t for t, tc, _r in work if tc}
            for fut in as_completed(futs):
                max_dates[futs[fut]] = fut.result()

        for table, tcol, rows in work:
            d_max = max_dates.get(table, "")
            domain = _domain_of(table)
            kind = next((d.get("kind", "daily") for d in DOMAINS if d["key"] == domain), "daily")
            st = _status_for(table, d_max, benchmark, rows, kind)
            if rows is None:
                st["status"] = "unknown"
                st["label"] = "行数未知"
            groups[domain].append({
                "table": table, "time_col": tcol or "", "rows": rows,
                "date_max": d_max, **st,
            })
        for g in groups.values():
            g.sort(key=lambda x: (x["status"] not in ("missing", "stale"), x["table"]))
    finally:
        conn.close()
    return groups


def _tasks_section() -> list[dict[str, Any]]:
    """cron 任务定义 + 最近一次执行。"""
    conn = get_connection()
    out: list[dict[str, Any]] = []
    try:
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
                t["last_run"] = _fmt(row["started_at"] if row else None)
                t["last_status"] = str(row["status"]) if row else ""
            except Exception:  # noqa: BLE001
                t["last_run"] = ""
                t["last_status"] = ""
            t["status"] = "enabled" if t.get("enabled") else "paused"
            out.append(t)
    except Exception as exc:  # noqa: BLE001
        log.warning("data-board tasks fail: %r", exc)
    finally:
        conn.close()
    return out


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
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("SELECT MAX(trade_date) AS d FROM mirror_a_daily")
        row = cur.fetchone()
        benchmark = _fmt(row["d"]) if row else None
        conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("data-board benchmark fail: %r", exc)

    groups = _tables_section(benchmark)
    domains = [{
        "key": d["key"], "label": d["label"], "icon": d["icon"],
        "sources": groups.get(d["key"], []),
        "total": len(groups.get(d["key"], [])),
        "ok": sum(1 for s in groups.get(d["key"], []) if s["status"] == "ok"),
        "stale": sum(1 for s in groups.get(d["key"], []) if s["status"] == "stale"),
        "missing": sum(1 for s in groups.get(d["key"], []) if s["status"] == "missing"),
    } for d in DOMAINS]
    other = groups.get("other", [])
    domains.append({
        "key": "other", "label": "其他", "icon": "📦",
        "sources": other, "total": len(other),
        "ok": sum(1 for s in other if s["status"] == "ok"),
        "stale": sum(1 for s in other if s["status"] == "stale"),
        "missing": sum(1 for s in other if s["status"] == "missing"),
    })

    payload: dict[str, Any] = {
        "generated_at": datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00"),
        "benchmark_date": benchmark,
        "domains": domains,
        "tasks": _tasks_section(),
        "permissions": PERMISSIONS_GAP,
        "health": _health_section(),
        "ifund": _ifund_section(),
        "table_total": sum(len(x["sources"]) for x in domains),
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
