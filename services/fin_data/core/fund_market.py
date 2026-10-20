# -*- coding: utf-8 -*-
"""基金市场看板：ifund 聚合（公共函数）+ fund_market_snapshot 读写。

供 composite 路由与 crawl/crawl_fund_market.py 复用。
写快照失败仅日志，不抛、不阻塞调用方。

ifund 默认只读 MySQL 库 ``ifund``（见 ``core.ifund_db``）。
``IFUND_DB_BACKEND=sqlite`` 才回退遗留 SQLite。payload 带 ``data_as_of`` /
``stale``，避免 snap_date 是当天、底层数据已过期却看不出来。
"""

from __future__ import annotations

import bisect
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

import httpx

from core.ifund_db import (
    apply_ifund_freshness,
    connect_ifund,
    ifund_read_failure,
    is_ifund_db_error,
    resolve_ifund_config,
)

log = logging.getLogger("fin-data.fund-market")

BJ_TZ = timezone(timedelta(hours=8))

ENDPOINTS = (
    "overview",
    "types",
    "performance",
    "etf",
    "flows",
    "companies",
    "holdings",
    "style",
    "managers",
    "report",
    "ai_themes",
    "ai_herding",
    "daily_brief",
)
DEFAULT_PERF = {"type": None, "period": "1y", "sort": "return", "limit": 20}
HOLDINGS_MIN_STOCK_ROWS = 10000
CIRC_MV_YI_WAN = 10000.0  # tushare daily_basic circ_mv/total_mv 单位：万元；1 亿 = 10000 万元
THEME_BET_MIN_PCT = 40.0
THEME_BET_MIN_SCALE = 5.0
THEME_CONCENTRATED_PCT = 30.0
HERDING_FUND_WARN = 200
TOP3_L2_CONCENTRATE_PCT = 60.0
EQUITY_RISK_PCT = 30.0
CR10_RISK_PCT = 40.0
CROWDED_THEME_MIN_FUNDS = 10
CROWDED_THEME_COUNT_WARN = 5

CATEGORIES = ("股票", "混合", "债券", "货币", "QDII", "FOF", "REITs", "商品", "指数")
EQUITY_CATS = ("股票", "混合")

TYPE_CASE_SQL = """
CASE
  WHEN fund_type IS NULL OR TRIM(fund_type) = '' THEN '其他'
  WHEN UPPER(fund_type) LIKE '%REIT%' OR fund_type LIKE '%房地产信托%' THEN 'REITs'
  WHEN UPPER(fund_type) LIKE '%QDII%' AND fund_type NOT LIKE '%非QDII%' THEN 'QDII'
  WHEN UPPER(fund_type) LIKE '%FOF%' THEN 'FOF'
  WHEN fund_type LIKE '%商品%' THEN '商品'
  WHEN fund_type LIKE '%货币%' THEN '货币'
  WHEN fund_type LIKE '%指数%' OR UPPER(fund_type) LIKE '%ETF%' THEN '指数'
  WHEN fund_type LIKE '%股票%' THEN '股票'
  WHEN fund_type LIKE '%债券%' THEN '债券'
  WHEN fund_type LIKE '%混合%' THEN '混合'
  ELSE '其他'
END
"""

PERIOD_MAP = {
    "1m": ("return_1m", None, None),
    "3m": ("return_3m", "drawdown_3m", None),
    "6m": ("return_6m", "drawdown_6m", None),
    "1y": ("return_1y", "drawdown_1y", "sharpe_1y"),
    "3y": ("return_3y", "drawdown_3y", "sharpe_3y"),
    "ytd": ("return_ytd", "drawdown_ytd", None),
}


def today_bj() -> date:
    return datetime.now(BJ_TZ).date()


def now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def now_iso() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")


def _connect():
    """只读 ifund。默认 MySQL；显式 sqlite 配置才打开遗留文件。"""
    return connect_ifund()


def _with_ifund_freshness(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    @wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            data = fn(*args, **kwargs)
        except Exception as exc:
            if not is_ifund_db_error(exc):
                raise
            # 连接/查询失败直接标不可用。这里不再打开 SQLite，也不再探测其他库。
            return ifund_read_failure(exc)
        if not isinstance(data, dict):
            return data
        stamped = apply_ifund_freshness(data)
        # 拼装端点可能读到未标注/已过期的旧快照。实时探针即使是新的，也不能把这份结果标成新鲜。
        carried = data.get("freshness_status")
        if data.get("stale") is True or carried in {"stale", "unmarked"}:
            stamped = dict(stamped)
            stamped["stale"] = True
            stamped["freshness_status"] = carried or "stale"
            stamped["data_as_of"] = data.get("data_as_of")
            if data.get("data_as_of_field"):
                stamped["data_as_of_field"] = data["data_as_of_field"]
            if data.get("data_source"):
                stamped["data_source"] = data["data_source"]
            alert = str(data.get("freshness_alert") or stamped.get("freshness_alert") or "")
            if alert:
                stamped["freshness_alert"] = alert
                note = str(stamped.get("note") or "")
                if alert not in note:
                    stamped["note"] = f"{alert}；{note}" if note else alert
                markdown = stamped.get("markdown")
                if isinstance(markdown, str) and alert not in markdown:
                    stamped["markdown"] = f"> **数据时效**：{alert}\n\n{markdown}"
        return stamped

    return wrapped


_UNMARKED_SNAPSHOT_ALERT = (
    "快照未标注数据截至日期（snap_date 只是生成日，不代表底层数据新）。"
    "请重跑 fund_market_snapshot"
)


def _inherit_freshness(payloads: list[dict[str, Any] | None]) -> dict[str, Any]:
    """拼装端点继承输入里更差的时效。未标注的快照优先于实时探针。"""
    stale_hit: dict[str, Any] | None = None
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        unmarked = payload.get("_from") == "snapshot" and not payload.get("data_as_of")
        if unmarked or payload.get("freshness_status") == "unmarked":
            return {
                "stale": True,
                "freshness_status": "unmarked",
                "freshness_alert": payload.get("freshness_alert") or _UNMARKED_SNAPSHOT_ALERT,
                "data_as_of": payload.get("data_as_of"),
                "data_source": payload.get("data_source"),
            }
        if payload.get("stale") is True and stale_hit is None:
            stale_hit = payload
    if stale_hit is None:
        return {}
    return {
        "stale": True,
        "freshness_status": "stale",
        "freshness_alert": stale_hit.get("freshness_alert"),
        "data_as_of": stale_hit.get("data_as_of"),
        "data_as_of_field": stale_hit.get("data_as_of_field"),
        "data_source": stale_hit.get("data_source"),
    }


def _ifund_inputs_failed(kind: str, named: dict[str, Any]) -> dict[str, Any]:
    """任一输入读取失败时，拼装端点也失败，避免周报/日报看起来成功。"""
    failed = [
        name
        for name, payload in named.items()
        if isinstance(payload, dict) and payload.get("success") is False
    ]
    sample: dict[str, Any] = next(
        (
            named[name]
            for name in failed
            if isinstance(named[name], dict) and named[name].get("data_source")
        ),
        {},
    )
    child = str(sample.get("freshness_alert") or sample.get("note") or "").strip()
    alert = f"ifund 读取失败，{kind}未生成，未回退 SQLite。失败端点：{', '.join(failed)}。"
    if child and child not in alert:
        alert = f"{alert}{child}"
    return {
        "success": False,
        "fetch_time": now_iso(),
        "source": "snapshot_or_aggregate",
        "stale": True,
        "freshness_status": "unavailable",
        "freshness_alert": alert,
        "data_source": sample.get("data_source") or "ifund_mysql",
        "data_backend": sample.get("data_backend"),
        "data_locator": sample.get("data_locator"),
        "data_as_of": None,
        "note": alert,
        "failed_inputs": failed,
        "inputs": {
            name: (payload.get("_from") if isinstance(payload, dict) else None)
            for name, payload in named.items()
        },
    }


def _stale_risk_lines(*payloads: dict[str, Any] | None) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        alert = str(payload.get("freshness_alert") or "").strip()
        if not alert or alert in seen:
            continue
        if payload.get("stale") or payload.get("freshness_status") == "unknown":
            seen.add(alert)
            lines.append(alert)
    return lines


def _f(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _round(v: Any, nd: int = 2) -> float | None:
    n = _f(v)
    if n is None:
        return None
    return round(n, nd)


def _safe_tushare(data: Any) -> tuple[list[dict[str, Any]], str | None]:
    if data is None:
        return [], "tushare 无响应"
    if isinstance(data, dict) and data.get("error"):
        return [], str(data.get("error"))[:240]
    if not isinstance(data, dict):
        return [], "tushare 返回非 JSON 对象"
    items = data.get("items")
    if items is None:
        items = data.get("data") or data.get("rows") or []
    if not isinstance(items, list):
        return [], "tushare items 非列表"
    return items, None


def fetch_tushare(path: str, params: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], str | None]:
    """同步打本机 tushare 路由。须在线程池内调用，避免单 worker 回环占死事件循环。"""
    try:
        base = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
        with httpx.Client(
            base_url=base,
            timeout=httpx.Timeout(20.0, connect=3.0),
            follow_redirects=True,
        ) as client:
            r = client.get(path, params=params or {})
            r.raise_for_status()
            return _safe_tushare(r.json())
    except Exception as exc:  # noqa: BLE001
        return [], f"tushare {path} 不可用：{str(exc)[:180]}"


def guess_ts_code(code: str) -> str:
    c = (code or "").strip().upper()
    if "." in c:
        return c
    if c.startswith(("5", "588")):
        return f"{c}.SH"
    if c.startswith(("15", "16")):
        return f"{c}.SZ"
    return f"{c}.OF"


def guess_stock_ts_code(code: str) -> str:
    c = (code or "").strip().upper()
    if not c:
        return ""
    if "." in c:
        return c
    if len(c) == 5:
        return f"{c}.HK"
    if c.startswith(("6", "5", "9")):
        return f"{c}.SH"
    if c.startswith(("8", "4")):
        return f"{c}.BJ"
    return f"{c}.SZ"


def split_names(raw: Any) -> list[str]:
    s = str(raw or "").replace(",", " ").replace("、", " ").replace("/", " ")
    out: list[str] = []
    seen: set[str] = set()
    for part in s.split():
        name = part.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def size_bucket(circ_mv: Any, total_mv: Any = None) -> str:
    """流通市值（万元）→ 大盘/中盘/小盘。>500 亿大盘，50–500 中盘，<50 小盘。"""
    mv = _f(circ_mv)
    if mv is None:
        mv = _f(total_mv)
    if mv is None:
        return "未知"
    yi = mv / CIRC_MV_YI_WAN
    if yi > 500:
        return "大盘"
    if yi >= 50:
        return "中盘"
    return "小盘"


def value_bucket(pe_ttm: Any) -> str:
    pe = _f(pe_ttm)
    if pe is None:
        return "未知"
    if pe < 15:
        return "价值"
    if pe <= 30:
        return "均衡"
    return "成长"


def share_delta_rows(items: list[dict[str, Any]], share_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    by: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        code = it.get("ts_code") or it.get("fund_code") or it.get("code")
        if not code:
            continue
        by.setdefault(str(code), []).append(it)

    def _share(row: dict[str, Any]) -> float | None:
        for k in share_keys:
            if row.get(k) is not None:
                return _f(row.get(k))
        return None

    def _dt(row: dict[str, Any]) -> str:
        return str(row.get("trade_date") or row.get("end_date") or row.get("ann_date") or "")

    out = []
    for code, rows in by.items():
        rows_sorted = sorted(rows, key=_dt)
        if len(rows_sorted) < 2:
            continue
        a, b = rows_sorted[0], rows_sorted[-1]
        sa, sb = _share(a), _share(b)
        if sa is None or sb is None:
            continue
        name = b.get("name") or b.get("etf_name") or b.get("fund_name") or a.get("name")
        out.append(
            {
                "ts_code": code,
                "name": name,
                "share_from": _round(sa, 4),
                "share_to": _round(sb, 4),
                "share_chg": _round(sb - sa, 4),
                "date_from": _dt(a),
                "date_to": _dt(b),
            }
        )
    out.sort(key=lambda x: abs(float(x["share_chg"] or 0)), reverse=True)
    return out


def new_by_category(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    acc: dict[str, dict[str, Any]] = {}
    for it in items:
        cat = it.get("category") or "其他"
        slot = acc.setdefault(cat, {"category": cat, "count": 0, "scale": 0.0})
        slot["count"] += 1
        slot["scale"] += float(it.get("scale") or 0)
    out = list(acc.values())
    for x in out:
        x["scale"] = _round(x["scale"], 2)
    out.sort(key=lambda x: x["count"], reverse=True)
    return out


def parse_found_date(v: Any) -> str | None:
    s = str(v or "").strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    return None


def payload_row_hint(endpoint: str, data: dict[str, Any]) -> int:
    if endpoint == "overview":
        return int(data.get("fund_total") or 0)
    if endpoint == "types":
        return len(data.get("categories") or [])
    if endpoint == "performance":
        return int(data.get("count") or len(data.get("items") or []))
    if endpoint == "etf":
        return int(data.get("etf_count") or 0)
    if endpoint == "flows":
        return int(data.get("new_count") or 0)
    if endpoint == "companies":
        return len(data.get("top20") or [])
    if endpoint == "holdings":
        return len(data.get("top50") or [])
    if endpoint == "style":
        return int(data.get("annotated_count") or len(data.get("top50") or []))
    if endpoint == "managers":
        return len(data.get("top30") or [])
    if endpoint == "report":
        return len(data.get("sections") or [])
    if endpoint == "ai_themes":
        return len(data.get("theme_funds") or [])
    if endpoint == "ai_herding":
        return len(data.get("signals") or [])
    if endpoint == "daily_brief":
        return len(data.get("sections") or [])
    return 0


# ---------------------------------------------------------------------------
# 快照读写
# ---------------------------------------------------------------------------

def _get_conn():
    from core.db import get_connection

    return get_connection()


def _parse_payload(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) else None
    return None


def _fmt_fetched(v: Any) -> str:
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S+08:00")
    s = str(v or "").strip()
    if not s:
        return ""
    if s.endswith("+08:00") or s.endswith("Z") or s.endswith("+00:00"):
        return s
    if len(s) >= 19 and s[4] == "-" and s[10] in {" ", "T"}:
        return f"{s[:10]} {s[11:19]}+08:00"
    return s


def read_snapshot(endpoint: str, snap_date: date | None = None) -> dict[str, Any] | None:
    """读当日某端点快照。返回 {payload, fetched_at}；无行/失败返回 None。"""
    ep = (endpoint or "").strip()
    if ep not in ENDPOINTS:
        return None
    d = snap_date or today_bj()
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("fund_market_snapshot read connect fail: %s", exc)
        return None
    try:
        row = conn.execute(
            "SELECT payload, fetched_at FROM fund_market_snapshot "
            "WHERE snap_date = ? AND endpoint = ?",
            (d.isoformat(), ep),
        ).fetchone()
        if not row:
            return None
        item = dict(row) if not isinstance(row, dict) else row
        payload = _parse_payload(item.get("payload"))
        if not payload:
            return None
        return {
            "payload": payload,
            "fetched_at": _fmt_fetched(item.get("fetched_at")),
            "snap_date": d.isoformat(),
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("fund_market_snapshot read fail endpoint=%s: %s", ep, exc)
        return None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def annotate_from_snapshot(
    payload: dict[str, Any],
    fetched_at: str,
    snap_date: str | None = None,
) -> dict[str, Any]:
    out = dict(payload)
    out["source"] = "db_snapshot"
    out["fetched_at"] = fetched_at
    if snap_date:
        out["snap_date"] = snap_date
    elif not out.get("snap_date"):
        out["snap_date"] = today_bj().isoformat()
    if out.get("fetch_time"):
        out["fetch_time"] = _fmt_fetched(out["fetch_time"])
    # 旧快照没有 data_as_of：snap_date 看起来是当天，底层可能仍是冻结库。
    if not out.get("data_as_of"):
        alert = _UNMARKED_SNAPSHOT_ALERT
        out["stale"] = True
        out["freshness_status"] = out.get("freshness_status") or "unmarked"
        out["freshness_alert"] = out.get("freshness_alert") or alert
        note = str(out.get("note") or "")
        if alert not in note and str(out.get("freshness_alert") or "") not in note:
            out["note"] = f"{out['freshness_alert']}；{note}" if note else out["freshness_alert"]
    return out


def upsert_snapshot(
    endpoint: str,
    payload: dict[str, Any],
    snap_date: date | None = None,
) -> bool:
    """幂等 upsert。失败仅日志，返回 False。"""
    ep = (endpoint or "").strip()
    if ep not in ENDPOINTS or not isinstance(payload, dict):
        return False
    d = snap_date or today_bj()
    try:
        body = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        log.warning("fund_market_snapshot json fail endpoint=%s: %s", ep, exc)
        return False
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("fund_market_snapshot write connect fail: %s", exc)
        return False
    try:
        conn.execute(
            "INSERT INTO fund_market_snapshot (snap_date, endpoint, payload, fetched_at) "
            "VALUES (?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE payload=VALUES(payload), fetched_at=VALUES(fetched_at)",
            (d.isoformat(), ep, body, now_naive()),
        )
        conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("fund_market_snapshot upsert fail endpoint=%s: %s", ep, exc)
        return False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def snapshot_exists(endpoint: str, snap_date: date | None = None) -> bool:
    return read_snapshot(endpoint, snap_date) is not None


# ---------------------------------------------------------------------------
# 总览
# ---------------------------------------------------------------------------

def build_overview_sync() -> dict[str, Any]:
    conn = _connect()
    try:
        fund_total = int(conn.execute("SELECT COUNT(*) FROM funds").fetchone()[0])
        row = conn.execute(
            """
            SELECT
              COUNT(*) AS detail_n,
              SUM(CASE WHEN scale IS NOT NULL AND scale > 0 THEN 1 ELSE 0 END) AS with_scale,
              SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS total_scale,
              MAX(fetch_time) AS max_fetch,
              MAX(trade_date) AS max_trade
            FROM fund_details
            """
        ).fetchone()
        with_scale = int(row["with_scale"] or 0)
        total_scale = float(row["total_scale"] or 0)
        max_fetch = row["max_fetch"]
        max_trade = row["max_trade"]

        type_rows = conn.execute(
            f"""
            SELECT
              COALESCE(fund_type, '（空）') AS fund_type,
              {TYPE_CASE_SQL} AS category,
              COUNT(*) AS n,
              SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale
            FROM fund_details
            GROUP BY 1, 2
            ORDER BY SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) DESC
            LIMIT 20
            """
        ).fetchall()
        type_dist = [
            {
                "fund_type": r["fund_type"],
                "category": r["category"],
                "count": int(r["n"]),
                "scale": _round(r["scale"], 2),
            }
            for r in type_rows
        ]

        cat_rows = conn.execute(
            f"""
            SELECT {TYPE_CASE_SQL} AS category,
                   SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale
            FROM fund_details
            GROUP BY 1
            """
        ).fetchall()
        cat_scale = {r["category"]: float(r["scale"] or 0) for r in cat_rows}
        equity_scale = sum(cat_scale.get(c, 0.0) for c in EQUITY_CATS)
        equity_pct = round(equity_scale / total_scale * 100, 2) if total_scale else None

        co_rows = conn.execute(
            """
            SELECT fund_company,
                   COUNT(*) AS n,
                   SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale
            FROM fund_details
            WHERE fund_company IS NOT NULL AND TRIM(fund_company) != ''
            GROUP BY fund_company
            ORDER BY SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) DESC
            LIMIT 10
            """
        ).fetchall()
        top_companies = [
            {
                "fund_company": r["fund_company"],
                "count": int(r["n"]),
                "scale": _round(r["scale"], 2),
            }
            for r in co_rows
        ]
        head_scale = sum(float(r["scale"] or 0) for r in co_rows)
        head_pct = round(head_scale / total_scale * 100, 2) if total_scale else None

        money_scale = cat_scale.get("货币", 0.0)
        money_pct = round(money_scale / total_scale * 100, 2) if total_scale else None
        top1 = top_companies[0] if top_companies else None
        summary = (
            f"公募基金名单 {fund_total} 只，有规模披露 {with_scale} 只，"
            f"合计规模 {round(total_scale, 2)} 亿元（最新披露，非实时）。"
            f"主动权益（股票+混合）占比 {equity_pct if equity_pct is not None else '—'}%，"
            f"货币基金占比 {money_pct if money_pct is not None else '—'}%。"
            f"规模前 10 基金公司合计占比 {head_pct if head_pct is not None else '—'}%"
            + (f"，第一名为{top1['fund_company']}（{top1['scale']} 亿）。" if top1 else "。")
        )
        note = (
            f"数据截至 fetch_time={max_fetch or '未知'} / trade_date={max_trade or '未知'}；"
            "规模为 ifund fund_details.scale 最新披露（亿元），非实时；"
            "总数取 funds 表，规模/类型取 fund_details；"
            "权益占比=股票+混合规模/有规模合计。"
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "fund_total": fund_total,
            "detail_total": int(row["detail_n"] or 0),
            "funds_with_scale": with_scale,
            "total_scale": _round(total_scale, 2),
            "scale_unit": "亿",
            "equity_scale": _round(equity_scale, 2),
            "equity_pct": equity_pct,
            "money_pct": money_pct,
            "head_concentration_pct": head_pct,
            "type_distribution": type_dist,
            "top_companies": top_companies,
            "summary": summary,
            "note": note,
        }
    finally:
        conn.close()


@_with_ifund_freshness
def build_overview() -> dict[str, Any]:
    return build_overview_sync()


# ---------------------------------------------------------------------------
# 类型结构
# ---------------------------------------------------------------------------

def build_types_sync() -> dict[str, Any]:
    conn = _connect()
    try:
        rows = conn.execute(
            f"""
            SELECT
              {TYPE_CASE_SQL} AS category,
              COUNT(*) AS n,
              SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale,
              AVG(return_1y) AS avg_ret_1y,
              AVG(return_3y) AS avg_ret_3y,
              AVG(sharpe_1y) AS avg_sharpe_1y
            FROM fund_details
            GROUP BY 1
            """
        ).fetchall()
        by_cat = {r["category"]: r for r in rows}
        items = []
        for cat in list(CATEGORIES) + ["其他"]:
            r = by_cat.get(cat)
            items.append(
                {
                    "category": cat,
                    "count": int(r["n"]) if r else 0,
                    "scale": _round(r["scale"], 2) if r else 0.0,
                    "avg_return_1y": _round(r["avg_ret_1y"], 2) if r else None,
                    "avg_return_3y": _round(r["avg_ret_3y"], 2) if r else None,
                    "avg_sharpe_1y": _round(r["avg_sharpe_1y"], 2) if r else None,
                }
            )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "categories": items,
            "mapping": (
                "REITs←REIT/房地产信托；QDII←QDII（排除非QDII）；FOF←FOF；商品←商品；"
                "货币←货币；指数←指数/ETF；股票←股票；债券←债券；混合←混合；其余→其他"
            ),
            "note": "按 fund_details.fund_type 关键词归 9 大类；收益/夏普为该类简单平均（忽略空值）。规模亿元。",
        }
    finally:
        conn.close()


@_with_ifund_freshness
def build_types() -> dict[str, Any]:
    return build_types_sync()


# ---------------------------------------------------------------------------
# 业绩风险榜
# ---------------------------------------------------------------------------

def build_performance_sync(type_key: str | None, period: str, sort: str, limit: int) -> dict[str, Any]:
    ret_col, dd_col, sh_col = PERIOD_MAP[period]
    sort_col = {"return": ret_col, "drawdown": dd_col or ret_col, "sharpe": sh_col or ret_col}[sort]
    direction = "ASC" if sort == "drawdown" else "DESC"

    where = [f"{ret_col} IS NOT NULL"]
    params: list[Any] = []
    if type_key:
        if type_key in CATEGORIES or type_key == "其他":
            where.append(f"{TYPE_CASE_SQL} = ?")
            params.append(type_key)
        else:
            where.append("fund_type LIKE ?")
            params.append(f"%{type_key}%")
    if sort == "sharpe" and sh_col:
        where.append(f"{sh_col} IS NOT NULL")
    if sort == "drawdown" and dd_col:
        where.append(f"{dd_col} IS NOT NULL")

    sql = f"""
        SELECT fund_code, fund_name, fund_type, fund_company, scale,
               {ret_col} AS period_return,
               {dd_col + ' AS period_drawdown' if dd_col else 'NULL AS period_drawdown'},
               {sh_col + ' AS period_sharpe' if sh_col else 'NULL AS period_sharpe'},
               {TYPE_CASE_SQL} AS category
        FROM fund_details
        WHERE {' AND '.join(where)}
        ORDER BY {sort_col} {direction}
        LIMIT ?
    """
    params.append(int(limit))
    conn = _connect()
    try:
        rows = conn.execute(sql, params).fetchall()
        items = [
            {
                "fund_code": r["fund_code"],
                "name": r["fund_name"],
                "type": r["fund_type"],
                "category": r["category"],
                "company": r["fund_company"],
                "scale": _round(r["scale"], 2),
                "return": _round(r["period_return"], 2),
                "drawdown": _round(r["period_drawdown"], 2),
                "sharpe": _round(r["period_sharpe"], 2),
            }
            for r in rows
        ]
        note_bits = [
            f"区间={period} 排序={sort}({direction})",
            "收益/回撤单位为百分比（ifund 披露口径）",
        ]
        if period == "1m":
            note_bits.append("1m 无回撤/夏普字段，对应列为空")
        elif period in ("3m", "6m", "ytd"):
            note_bits.append(f"{period} 无夏普字段")
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "period": period,
            "sort": sort,
            "type": type_key,
            "count": len(items),
            "items": items,
            "note": "；".join(note_bits),
        }
    finally:
        conn.close()


@_with_ifund_freshness
def build_performance(type_key: str | None, period: str, sort: str, limit: int) -> dict[str, Any]:
    return build_performance_sync(type_key, period, sort, limit)


# ---------------------------------------------------------------------------
# 指数 / ETF
# ---------------------------------------------------------------------------

def build_etf_ifund_sync() -> dict[str, Any]:
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n,
                   SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale
            FROM fund_details
            WHERE fund_type LIKE '%ETF%'
               OR fund_type LIKE '%指数%'
               OR fund_name LIKE '%ETF%'
            """
        ).fetchone()
        tops = conn.execute(
            """
            SELECT fund_code, fund_name, fund_type, fund_company, scale
            FROM fund_details
            WHERE (fund_type LIKE '%ETF%' OR fund_type LIKE '%指数%' OR fund_name LIKE '%ETF%')
              AND scale IS NOT NULL
            ORDER BY scale DESC
            LIMIT 20
            """
        ).fetchall()
        return {
            "etf_count": int(row["n"] or 0),
            "etf_scale": _round(row["scale"], 2),
            "top20": [
                {
                    "fund_code": r["fund_code"],
                    "name": r["fund_name"],
                    "type": r["fund_type"],
                    "company": r["fund_company"],
                    "scale": _round(r["scale"], 2),
                    "ts_code": guess_ts_code(r["fund_code"]),
                }
                for r in tops
            ],
        }
    finally:
        conn.close()


@_with_ifund_freshness
def build_etf() -> dict[str, Any]:
    base = build_etf_ifund_sync()
    notes: list[str] = [
        "ETF/指数口径：fund_details.fund_type 含 ETF/指数 或名称含 ETF（含联接基金）",
        "规模为最新披露亿元，非实时",
    ]
    inflow: list[dict[str, Any]] = []
    outflow: list[dict[str, Any]] = []
    tushare_etf_n = None

    etf_items, etf_err = fetch_tushare("/api/v1/tushare/etf/basic", {"limit": 5000})
    if etf_err:
        notes.append(f"tushare etf/basic：{etf_err}")
    elif etf_items:
        tushare_etf_n = len(etf_items)
        notes.append(f"tushare etf/basic 返回 {tushare_etf_n} 只（作对照，不覆盖 ifund 规模）")
    else:
        notes.append("tushare etf/basic 返回空，未伪造")

    end = today_bj()
    start = end - timedelta(days=10)
    start_s, end_s = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    share_items, share_err = fetch_tushare(
        "/api/v1/tushare/etf/share-size",
        {"start_date": start_s, "end_date": end_s, "limit": 2000},
    )
    src = "etf/share-size"
    if share_err or not share_items:
        if share_err:
            notes.append(f"tushare etf/share-size：{share_err}")
        codes = ",".join(x["ts_code"] for x in base["top20"][:8])
        share_items, share_err2 = fetch_tushare(
            "/api/v1/tushare/fund/share",
            {"ts_code": codes, "start_date": start_s, "end_date": end_s, "limit": 2000},
        )
        src = "fund/share"
        if share_err2:
            notes.append(f"tushare fund/share：{share_err2}")
        elif not share_items:
            notes.append("tushare fund/share 近 10 日无份额序列，未伪造流入/流出")

    deltas = share_delta_rows(
        share_items,
        ("fd_share", "share", "total_share", "fund_share"),
    )
    if deltas:
        inflow = [d for d in deltas if (d.get("share_chg") or 0) > 0][:10]
        outflow = [d for d in deltas if (d.get("share_chg") or 0) < 0][:10]
        notes.append(f"份额变动来源 tushare {src}，近 10 日首末对比，单位以 tushare 原始字段为准")
    elif share_items:
        notes.append(f"tushare {src} 有行但无法配对同一代码的两日份额，未伪造")

    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro + tushare_optional",
        "etf_count": base["etf_count"],
        "etf_scale": base["etf_scale"],
        "tushare_etf_count": tushare_etf_n,
        "top20": base["top20"],
        "share_inflow": inflow,
        "share_outflow": outflow,
        "note": "；".join(notes),
    }


# ---------------------------------------------------------------------------
# 资金流 / 新发
# ---------------------------------------------------------------------------

def build_new_issues_sync(since: str) -> list[dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute(
            f"""
            SELECT fund_code, fund_name, fund_type, fund_company, establish_date, scale,
                   {TYPE_CASE_SQL} AS category
            FROM fund_details
            WHERE establish_date IS NOT NULL AND establish_date != ''
              AND establish_date >= ?
            ORDER BY establish_date DESC
            LIMIT 200
            """,
            (since,),
        ).fetchall()
        return [
            {
                "fund_code": r["fund_code"],
                "name": r["fund_name"],
                "type": r["fund_type"],
                "category": r["category"],
                "company": r["fund_company"],
                "establish_date": r["establish_date"],
                "scale": _round(r["scale"], 2),
            }
            for r in rows
        ]
    finally:
        conn.close()


@_with_ifund_freshness
def build_flows() -> dict[str, Any]:
    since_d = today_bj() - timedelta(days=90)
    since = since_d.isoformat()
    notes: list[str] = []

    ifund_new = build_new_issues_sync(since)
    notes.append(f"新发主源 ifund fund_details.establish_date ≥ {since}，共 {len(ifund_new)} 只")

    ts_new: list[dict[str, Any]] = []
    for market in ("E", "O"):
        items, err = fetch_tushare(
            "/api/v1/tushare/fund/basic",
            {
                "market": market,
                "status": "L",
                "limit": 8000,
                "fields": "ts_code,name,fund_type,found_date,list_date,management,status,market",
            },
        )
        if err:
            notes.append(f"tushare fund/basic market={market}：{err}")
            continue
        for it in items:
            fd = parse_found_date(it.get("found_date") or it.get("list_date"))
            if not fd or fd < since:
                continue
            ts_new.append(
                {
                    "ts_code": it.get("ts_code"),
                    "name": it.get("name"),
                    "type": it.get("fund_type"),
                    "company": it.get("management"),
                    "establish_date": fd,
                    "market": market,
                }
            )
    if ts_new:
        notes.append(f"tushare fund_basic 近 90 天成立 {len(ts_new)} 只（E+O，对照，不覆盖 ifund）")
    elif "tushare fund/basic" not in "；".join(notes):
        notes.append("tushare fund/basic 近 90 天无匹配成立日，未伪造")

    end = today_bj()
    start = end - timedelta(days=10)
    share_items, share_err = fetch_tushare(
        "/api/v1/tushare/fund/share",
        {
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
            "limit": 2000,
        },
    )
    share_deltas: list[dict[str, Any]] = []
    if share_err:
        notes.append(f"tushare fund/share：{share_err}")
    elif not share_items:
        notes.append("tushare fund/share 近 10 日无数据，申赎推算留空")
    else:
        share_deltas = share_delta_rows(
            share_items,
            ("fd_share", "share", "total_share", "fund_share"),
        )
        if share_deltas:
            notes.append("申赎由 fund_share 近 10 日首末份额差推算，非官方申购赎回公布")
        else:
            notes.append("fund/share 有行但无法配对两日份额，申赎留空")

    inflow = [d for d in share_deltas if (d.get("share_chg") or 0) > 0][:15]
    outflow = [d for d in share_deltas if (d.get("share_chg") or 0) < 0][:15]

    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro + tushare_optional",
        "window_days": 90,
        "since": since,
        "new_count": len(ifund_new),
        "new_by_category": new_by_category(ifund_new),
        "new_issues": ifund_new[:80],
        "tushare_new_count": len(ts_new),
        "tushare_new_issues": ts_new[:40],
        "share_inflow": inflow,
        "share_outflow": outflow,
        "note": "；".join(notes),
    }


# ---------------------------------------------------------------------------
# 公司分析
# ---------------------------------------------------------------------------

@_with_ifund_freshness
def build_companies() -> dict[str, Any]:
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT
              fund_company,
              COUNT(*) AS n,
              SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale,
              AVG(return_1y) AS avg_ret_1y,
              AVG(return_3y) AS avg_ret_3y,
              AVG(sharpe_1y) AS avg_sharpe_1y
            FROM fund_details
            WHERE fund_company IS NOT NULL AND TRIM(fund_company) != ''
            GROUP BY fund_company
            ORDER BY SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) DESC
            """
        ).fetchall()
        total_scale = sum(float(r["scale"] or 0) for r in rows)
        items = [
            {
                "fund_company": r["fund_company"],
                "count": int(r["n"] or 0),
                "scale": _round(r["scale"], 2),
                "avg_return_1y": _round(r["avg_ret_1y"], 2),
                "avg_return_3y": _round(r["avg_ret_3y"], 2),
                "avg_sharpe_1y": _round(r["avg_sharpe_1y"], 2),
            }
            for r in rows
        ]
        cr5_scale = sum(float(x["scale"] or 0) for x in items[:5])
        cr10_scale = sum(float(x["scale"] or 0) for x in items[:10])
        cr5 = round(cr5_scale / total_scale * 100, 2) if total_scale else None
        cr10 = round(cr10_scale / total_scale * 100, 2) if total_scale else None

        top20_names = [x["fund_company"] for x in items[:20]]
        line_map: dict[str, list[dict[str, Any]]] = {n: [] for n in top20_names}
        if top20_names:
            ph = ",".join("?" * len(top20_names))
            line_rows = conn.execute(
                f"""
                SELECT fund_company, {TYPE_CASE_SQL} AS category, COUNT(*) AS n,
                       SUM(CASE WHEN scale IS NOT NULL THEN scale ELSE 0 END) AS scale
                FROM fund_details
                WHERE fund_company IN ({ph})
                GROUP BY 1, 2
                ORDER BY fund_company, n DESC
                """,
                top20_names,
            ).fetchall()
            for r in line_rows:
                slot = line_map.get(r["fund_company"])
                if slot is None or len(slot) >= 5:
                    continue
                slot.append(
                    {
                        "category": r["category"],
                        "count": int(r["n"] or 0),
                        "scale": _round(r["scale"], 2),
                    }
                )
        for x in items[:20]:
            x["product_line"] = line_map.get(x["fund_company"]) or []

        note = (
            "公司名为 ifund fund_details.fund_company 原文；"
            "规模为最新披露亿元，非实时；"
            "收益/夏普为该公司简单平均（忽略空值）；"
            "产品线按 9 大类映射取该公司 top5；"
            f"CR5/CR10 = 规模前 5/10 公司合计 / 有公司名合计规模 {round(total_scale, 2)} 亿。"
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "company_count": len(items),
            "total_scale": _round(total_scale, 2),
            "cr5_pct": cr5,
            "cr10_pct": cr10,
            "top20": items[:20],
            "note": note,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 持仓赛道
# ---------------------------------------------------------------------------

def _pick_holdings_quarter(conn: Any) -> tuple[str | None, bool, list[str]]:
    notes: list[str] = []
    types = [
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT holding_type FROM fund_holdings WHERE holding_type IS NOT NULL"
        ).fetchall()
    ]
    notes.append("holding_type 取值：" + ("、".join(types) if types else "无"))
    use_stock = "stock" in types
    if use_stock:
        notes.append("股票持仓按 holding_type='stock' 过滤（已确认字段为 stock/bond，非中文）")
    else:
        notes.append("未找到 holding_type=stock，不过滤类型，仅要求 asset_code 非空")

    row = conn.execute("SELECT MAX(quarter) AS q FROM fund_holdings").fetchone()
    max_q = row["q"] if row else None
    if not max_q:
        return None, use_stock, notes + ["fund_holdings 无 quarter"]

    if use_stock:
        n_max = int(
            conn.execute(
                "SELECT COUNT(*) FROM fund_holdings WHERE quarter=? AND holding_type='stock'",
                (max_q,),
            ).fetchone()[0]
        )
    else:
        n_max = int(
            conn.execute(
                "SELECT COUNT(*) FROM fund_holdings WHERE quarter=?",
                (max_q,),
            ).fetchone()[0]
        )

    if n_max >= HOLDINGS_MIN_STOCK_ROWS:
        notes.append(f"持仓季={max_q}（MAX(quarter)），{n_max} 行")
        return str(max_q), use_stock, notes

    alt = None
    if use_stock:
        alt = conn.execute(
            """
            SELECT quarter, COUNT(*) AS n
            FROM fund_holdings
            WHERE holding_type='stock'
            GROUP BY quarter
            HAVING n >= ?
            ORDER BY quarter DESC
            LIMIT 1
            """,
            (HOLDINGS_MIN_STOCK_ROWS,),
        ).fetchone()
    if alt:
        notes.append(
            f"MAX(quarter)={max_q} 仅 {n_max} 行（披露未完成），改用最近完整季 {alt['quarter']}（{int(alt['n'])} 行）"
        )
        return str(alt["quarter"]), use_stock, notes
    notes.append(f"持仓季={max_q}，仅 {n_max} 行，无更完整季度可回退")
    return str(max_q), use_stock, notes


def _holdings_stock_where(quarter: str, stock_type: bool) -> tuple[str, list[Any]]:
    where = [
        "h.quarter = ?",
        "h.asset_code IS NOT NULL",
        "TRIM(h.asset_code) != ''",
    ]
    params: list[Any] = [quarter]
    if stock_type:
        where.append("h.holding_type = 'stock'")
    return " AND ".join(where), params


@_with_ifund_freshness
def build_holdings() -> dict[str, Any]:
    conn = _connect()
    try:
        quarter, stock_type, notes = _pick_holdings_quarter(conn)
        if not quarter:
            return {
                "success": True,
                "fetch_time": now_iso(),
                "source": "ifund_sqlite_ro",
                "quarter": None,
                "industry_l1": [],
                "industry_l2": [],
                "hot_l2": [],
                "top50": [],
                "herding_top20": [],
                "unmapped_count": 0,
                "note": "；".join(notes),
            }
        where_sql, params = _holdings_stock_where(quarter, stock_type)

        tot = conn.execute(
            f"SELECT COUNT(*) AS n, SUM(h.hold_market_value) AS mv, "
            f"COUNT(DISTINCT h.fund_code) AS funds, COUNT(DISTINCT h.asset_code) AS assets "
            f"FROM fund_holdings h WHERE {where_sql}",
            params,
        ).fetchone()
        total_mv = float(tot["mv"] or 0)
        total_rows = int(tot["n"] or 0)

        l1_rows = conn.execute(
            f"""
            SELECT
              CASE
                WHEN s.sw_l1 IS NULL OR TRIM(s.sw_l1) = '' THEN '未分类'
                ELSE s.sw_l1
              END AS sw_l1,
              SUM(h.hold_market_value) AS mv,
              COUNT(DISTINCT h.fund_code) AS funds,
              COUNT(DISTINCT h.asset_code) AS assets
            FROM fund_holdings h
            LEFT JOIN stock_industry s ON s.stock_code = h.asset_code
            WHERE {where_sql}
            GROUP BY 1
            ORDER BY mv DESC
            """,
            params,
        ).fetchall()
        industry_l1 = [
            {
                "sw_l1": r["sw_l1"],
                "market_value": _round(r["mv"], 2),
                "funds": int(r["funds"] or 0),
                "assets": int(r["assets"] or 0),
                "pct": round(float(r["mv"] or 0) / total_mv * 100, 2) if total_mv else None,
            }
            for r in l1_rows
        ]

        l2_rows = conn.execute(
            f"""
            SELECT
              CASE
                WHEN s.sw_l2 IS NULL OR TRIM(s.sw_l2) = '' THEN '未分类'
                ELSE s.sw_l2
              END AS sw_l2,
              CASE
                WHEN s.sw_l1 IS NULL OR TRIM(s.sw_l1) = '' THEN '未分类'
                ELSE s.sw_l1
              END AS sw_l1,
              SUM(h.hold_market_value) AS mv,
              COUNT(DISTINCT h.fund_code) AS funds,
              COUNT(DISTINCT h.asset_code) AS assets
            FROM fund_holdings h
            LEFT JOIN stock_industry s ON s.stock_code = h.asset_code
            WHERE {where_sql}
            GROUP BY 1, 2
            ORDER BY mv DESC
            """,
            params,
        ).fetchall()
        industry_l2 = [
            {
                "sw_l2": r["sw_l2"],
                "sw_l1": r["sw_l1"],
                "market_value": _round(r["mv"], 2),
                "funds": int(r["funds"] or 0),
                "assets": int(r["assets"] or 0),
                "pct": round(float(r["mv"] or 0) / total_mv * 100, 2) if total_mv else None,
            }
            for r in l2_rows
        ]
        hot_l2 = [x for x in industry_l2 if x["sw_l2"] != "未分类"][:20]

        stock_rows = conn.execute(
            f"""
            SELECT h.asset_code,
                   MAX(h.asset_name) AS asset_name,
                   SUM(h.hold_market_value) AS mv,
                   COUNT(DISTINCT h.fund_code) AS funds
            FROM fund_holdings h
            WHERE {where_sql}
            GROUP BY h.asset_code
            ORDER BY mv DESC
            """,
            params,
        ).fetchall()
        top50 = [
            {
                "asset_code": r["asset_code"],
                "asset_name": r["asset_name"],
                "market_value": _round(r["mv"], 2),
                "funds": int(r["funds"] or 0),
                "pct": round(float(r["mv"] or 0) / total_mv * 100, 2) if total_mv else None,
            }
            for r in stock_rows[:50]
        ]
        herding = sorted(stock_rows, key=lambda r: int(r["funds"] or 0), reverse=True)[:20]
        herding_top20 = [
            {
                "asset_code": r["asset_code"],
                "asset_name": r["asset_name"],
                "funds": int(r["funds"] or 0),
                "market_value": _round(r["mv"], 2),
            }
            for r in herding
        ]

        unmapped = next((x for x in industry_l1 if x["sw_l1"] == "未分类"), None)
        unmapped_count = int(unmapped["assets"]) if unmapped else 0
        notes.append(
            f"quarter={quarter} 股票持仓 {total_rows} 行 / {int(tot['funds'] or 0)} 只基金 / "
            f"{int(tot['assets'] or 0)} 只股票；持有市值为 hold_market_value 原文未换算"
        )
        notes.append(
            f"行业映射 JOIN stock_industry.stock_code=asset_code；未分类 {unmapped_count} 只，未伪造"
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "quarter": quarter,
            "row_count": total_rows,
            "fund_count": int(tot["funds"] or 0),
            "asset_count": int(tot["assets"] or 0),
            "total_market_value": _round(total_mv, 2),
            "unmapped_count": unmapped_count,
            "industry_l1": industry_l1,
            "industry_l2": industry_l2[:40],
            "hot_l2": hot_l2,
            "top50": top50,
            "herding_top20": herding_top20,
            "note": "；".join(notes),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 风格
# ---------------------------------------------------------------------------

def _latest_trade_ymd(conn: Any) -> str | None:
    today = today_bj().isoformat()
    queries = (
        "SELECT MAX(trade_date) AS d FROM trade_dates WHERE trade_date <= ?",
        "SELECT MAX(trade_date) AS d FROM fund_details WHERE trade_date <= ?",
    )
    for sql in queries:
        try:
            row = conn.execute(sql, (today,)).fetchone()
        except Exception as exc:  # noqa: BLE001 - 缺表时换下一条探针
            if not is_ifund_db_error(exc):
                raise
            continue
        d = str((row["d"] if row else "") or "").replace("-", "")[:8]
        if len(d) == 8 and d.isdigit():
            return d
    return None


def _daily_basic_map(trade_ymd: str | None, ts_codes: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    notes: list[str] = []
    by_code: dict[str, dict[str, Any]] = {}
    params: dict[str, Any] = {
        "fields": "ts_code,trade_date,circ_mv,total_mv,pe_ttm,pb",
        "limit": 6000,
    }
    if trade_ymd:
        params["trade_date"] = trade_ymd
        items, err = fetch_tushare("/api/v1/tushare/stock/daily-basic", params)
        if err:
            notes.append(f"tushare daily-basic trade_date={trade_ymd}：{err}")
            items = []
        elif not items:
            notes.append(f"tushare daily-basic trade_date={trade_ymd} 返回空，未伪造")
        else:
            notes.append(f"tushare daily-basic trade_date={trade_ymd} 返回 {len(items)} 行")
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("ts_code") or "")
            if code:
                by_code[code] = it
    if not by_code and ts_codes:
        # 回退：按代码分批（避免单次超长）
        chunk = ts_codes[:30]
        items, err = fetch_tushare(
            "/api/v1/tushare/stock/daily-basic",
            {
                "ts_code": ",".join(chunk),
                "fields": "ts_code,trade_date,circ_mv,total_mv,pe_ttm,pb",
                "limit": 2000,
            },
        )
        if err:
            notes.append(f"tushare daily-basic ts_code 回退：{err}")
        elif not items:
            notes.append("tushare daily-basic ts_code 回退返回空，未伪造")
        else:
            notes.append(f"tushare daily-basic ts_code 回退 {len(items)} 行")
            for it in items:
                if isinstance(it, dict) and it.get("ts_code"):
                    by_code[str(it["ts_code"])] = it
    return by_code, notes


@_with_ifund_freshness
def build_style() -> dict[str, Any]:
    snap = read_snapshot("holdings")
    if snap and isinstance(snap.get("payload"), dict) and snap["payload"].get("success") is not False:
        hold = snap["payload"]
        notes = ["持仓取当日 holdings 快照"]
    else:
        hold = build_holdings()
        notes = [hold.get("note") or "持仓现场聚合"]
    if isinstance(hold, dict) and hold.get("success") is False:
        note = "持仓读取失败，风格分布未生成，未回退 SQLite。" + str(hold.get("note") or "")
        out = dict(hold)
        out["success"] = False
        out["stale"] = True
        out["freshness_status"] = hold.get("freshness_status") or "unavailable"
        out["freshness_alert"] = hold.get("freshness_alert") or note
        out["note"] = note
        if not out.get("data_source"):
            out["data_source"] = "ifund_mysql"
        return out
    top50 = list(hold.get("top50") or [])
    quarter = hold.get("quarter")
    if not top50:
        notes.append("无重仓股，风格分布留空")
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro + tushare_optional",
            "quarter": quarter,
            "annotated_count": 0,
            "distribution": [],
            "size_distribution": [],
            "value_distribution": [],
            "top50": [],
            "top_style_funds": [],
            "note": "；".join(str(x) for x in notes if x),
        }

    conn = _connect()
    try:
        trade_ymd = _latest_trade_ymd(conn)
        ts_codes = [guess_stock_ts_code(x.get("asset_code") or "") for x in top50]
        ts_codes = [c for c in ts_codes if c]
        basic_map, ts_notes = _daily_basic_map(trade_ymd, ts_codes)
        notes.extend(ts_notes)

        annotated = 0
        for row in top50:
            ts = guess_stock_ts_code(row.get("asset_code") or "")
            info = basic_map.get(ts) or {}
            circ = info.get("circ_mv")
            total = info.get("total_mv")
            pe = info.get("pe_ttm")
            size = size_bucket(circ, total) if info else "未知"
            value = value_bucket(pe) if info else "未知"
            if info:
                annotated += 1
            row["ts_code"] = ts
            row["circ_mv"] = _round(circ, 2)
            row["total_mv"] = _round(total, 2)
            row["pe_ttm"] = _round(pe, 2)
            row["pb"] = _round(info.get("pb"), 2)
            row["size"] = size
            row["value"] = value
            row["style"] = f"{size}{value}" if size != "未知" or value != "未知" else "未知"

        def _agg(key: str) -> list[dict[str, Any]]:
            acc: dict[str, dict[str, Any]] = {}
            for r in top50:
                k = r.get(key) or "未知"
                slot = acc.setdefault(k, {"key": k, "count": 0, "market_value": 0.0})
                slot["count"] += 1
                slot["market_value"] += float(r.get("market_value") or 0)
            total = sum(x["market_value"] for x in acc.values())
            out = list(acc.values())
            for x in out:
                x["market_value"] = _round(x["market_value"], 2)
                x["pct"] = round(float(x["market_value"] or 0) / total * 100, 2) if total else None
            out.sort(key=lambda x: float(x["market_value"] or 0), reverse=True)
            return out

        size_dist = _agg("size")
        value_dist = _agg("value")
        combo_dist = _agg("style")

        top_style_funds: list[dict[str, Any]] = []
        style_of = {r["asset_code"]: r.get("style") or "未知" for r in top50}
        codes = [r["asset_code"] for r in top50 if r.get("asset_code")]
        if codes and quarter and annotated:
            stock_type = True
            where_sql, params = _holdings_stock_where(str(quarter), stock_type)
            ph = ",".join("?" * len(codes))
            fund_rows = conn.execute(
                f"""
                SELECT h.fund_code, h.asset_code, h.hold_market_value, h.hold_ratio,
                       d.fund_name, d.fund_company, d.scale
                FROM fund_holdings h
                LEFT JOIN fund_details d ON d.fund_code = h.fund_code
                WHERE {where_sql} AND h.asset_code IN ({ph})
                """,
                [*params, *codes],
            ).fetchall()
            by_fund: dict[str, dict[str, Any]] = {}
            for r in fund_rows:
                fc = r["fund_code"]
                slot = by_fund.setdefault(
                    fc,
                    {
                        "fund_code": fc,
                        "name": r["fund_name"],
                        "company": r["fund_company"],
                        "scale": _round(r["scale"], 2),
                        "weights": {},
                        "total": 0.0,
                    },
                )
                w = float(r["hold_market_value"] if r["hold_market_value"] is not None else r["hold_ratio"] or 0)
                st = style_of.get(r["asset_code"]) or "未知"
                slot["weights"][st] = slot["weights"].get(st, 0.0) + w
                slot["total"] += w
            ranked: list[dict[str, Any]] = []
            for slot in by_fund.values():
                if slot["total"] <= 0:
                    continue
                best_k, best_v = max(slot["weights"].items(), key=lambda kv: kv[1])
                ranked.append(
                    {
                        "fund_code": slot["fund_code"],
                        "name": slot["name"],
                        "company": slot["company"],
                        "scale": slot["scale"],
                        "style": best_k,
                        "style_pct": round(best_v / slot["total"] * 100, 2),
                    }
                )
            ranked.sort(key=lambda x: float(x["style_pct"] or 0), reverse=True)
            # 每个风格最多 10 只
            used: dict[str, int] = {}
            for item in ranked:
                st = item["style"]
                if used.get(st, 0) >= 10:
                    continue
                used[st] = used.get(st, 0) + 1
                top_style_funds.append(item)
            notes.append(
                f"风格基金按重仓股（top50）市值权重归类，每风格最多 10 只；覆盖 {len(by_fund)} 只基金"
            )
        elif not annotated:
            notes.append("tushare 不可用或无标注，风格分布/风格基金留空，未伪造")

        notes.append(
            "市值风格：流通市值>500亿大盘、50–500中盘、<50小盘（tushare circ_mv 万元）；"
            "估值风格：PE_TTM<15价值、15–30均衡、>30成长，缺失归未知"
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro + tushare_optional",
            "quarter": quarter,
            "trade_date": trade_ymd,
            "annotated_count": annotated,
            "distribution": combo_dist,
            "size_distribution": size_dist,
            "value_distribution": value_dist,
            "top50": top50,
            "top_style_funds": top_style_funds[:60],
            "note": "；".join(str(x) for x in notes if x),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 基金经理
# ---------------------------------------------------------------------------

def _tenure_bucket(days: Any) -> str:
    n = _f(days)
    if n is None:
        return "未知"
    if n < 365:
        return "<1年"
    if n < 365 * 3:
        return "1-3年"
    if n < 365 * 5:
        return "3-5年"
    return "≥5年"


@_with_ifund_freshness
def build_managers() -> dict[str, Any]:
    conn = _connect()
    try:
        tenures = conn.execute(
            """
            SELECT fund_code, managers, tenure_days, tenure_return, start_date, end_date
            FROM fund_manager_tenure
            WHERE is_current = 1
            """
        ).fetchall()
        details = conn.execute(
            """
            SELECT fund_code, fund_manager, scale
            FROM fund_details
            """
        ).fetchall()

        # fund_details.fund_manager 按分词累加规模（精确 token）
        scale_token: dict[str, float] = {}
        funds_token: dict[str, set[str]] = {}
        for r in details:
            for name in split_names(r["fund_manager"]):
                scale_token[name] = scale_token.get(name, 0.0) + float(r["scale"] or 0)
                funds_token.setdefault(name, set()).add(r["fund_code"])

        # 经理维度：拆 managers（共管空格分隔）
        agg: dict[str, dict[str, Any]] = {}
        for r in tenures:
            names = split_names(r["managers"])
            for name in names:
                slot = agg.setdefault(
                    name,
                    {
                        "manager": name,
                        "funds": set(),
                        "tenure_days": [],
                        "returns": [],
                        "latest": None,
                    },
                )
                slot["funds"].add(r["fund_code"])
                if r["tenure_days"] is not None:
                    slot["tenure_days"].append(int(r["tenure_days"]))
                if r["tenure_return"] is not None:
                    slot["returns"].append(float(r["tenure_return"]))
                start = str(r["start_date"] or "")
                prev = slot["latest"]
                if prev is None or start >= str(prev.get("start") or ""):
                    slot["latest"] = {
                        "start": start,
                        "return": _round(r["tenure_return"], 2),
                        "fund_code": r["fund_code"],
                    }

        # LIKE 回退：tenure 名未出现在分词里时，按子串匹配 fund_manager
        like_hits = 0
        like_over = 0
        detail_pairs = [(r["fund_code"], str(r["fund_manager"] or ""), float(r["scale"] or 0)) for r in details]
        for name, slot in agg.items():
            if name in scale_token:
                slot["scale"] = scale_token[name]
                slot["like_funds"] = len(funds_token.get(name) or [])
                continue
            sc = 0.0
            hit_codes: set[str] = set()
            for code, text, scale in detail_pairs:
                if name and name in text:
                    sc += scale
                    hit_codes.add(code)
                    if text.count(name) and any(
                        other != name and name in other for other in split_names(text)
                    ):
                        like_over += 1
            if hit_codes:
                like_hits += 1
            slot["scale"] = sc
            slot["like_funds"] = len(hit_codes)

        top_rows = []
        for name, slot in agg.items():
            days = slot["tenure_days"]
            rets = slot["returns"]
            top_rows.append(
                {
                    "manager": name,
                    "scale": _round(slot.get("scale"), 2),
                    "fund_count": len(slot["funds"]),
                    "avg_tenure_days": round(sum(days) / len(days)) if days else None,
                    "best_tenure_return": _round(max(rets), 2) if rets else None,
                    "latest_tenure_return": (slot["latest"] or {}).get("return"),
                    "like_fund_count": slot.get("like_funds"),
                }
            )
        top_rows.sort(key=lambda x: float(x["scale"] or 0), reverse=True)

        ge5 = sum(1 for x in top_rows if int(x["fund_count"] or 0) >= 5)
        buckets = {"<1年": 0, "1-3年": 0, "3-5年": 0, "≥5年": 0, "未知": 0}
        for x in top_rows:
            buckets[_tenure_bucket(x["avg_tenure_days"])] += 1
        tenure_dist = [{"bucket": k, "count": v} for k, v in buckets.items()]

        note = (
            f"fund_manager_tenure is_current=1 共 {len(tenures)} 段、拆出 {len(agg)} 个经理名（共管空格分隔）；"
            "管理规模按 fund_details.fund_manager 分词匹配，未命中再 LIKE 子串；"
            f"LIKE 回退命中 {like_hits} 人"
            + (f"，短名可能误伤更长名（约 {like_over} 次）" if like_over else "")
            + "；字符串匹配有误差，未伪造。"
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "current_tenure_rows": len(tenures),
            "manager_count": len(agg),
            "managers_ge5": ge5,
            "tenure_distribution": tenure_dist,
            "top30": top_rows[:30],
            "note": note,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 周报（读快照 / 已有聚合，不新采集）
# ---------------------------------------------------------------------------

def _snap_or_build(endpoint: str, builder) -> dict[str, Any]:
    snap = read_snapshot(endpoint)
    if snap and isinstance(snap.get("payload"), dict) and snap["payload"].get("success") is not False:
        payload = dict(snap["payload"])
        payload["_from"] = "snapshot"
        return payload
    data = builder()
    if isinstance(data, dict):
        data["_from"] = "live"
    return data if isinstance(data, dict) else {"success": False, "note": f"{endpoint} 无数据"}


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "（无）"
    line1 = "| " + " | ".join(headers) + " |"
    line2 = "| " + " | ".join("---" for _ in headers) + " |"
    body = "\n".join("| " + " | ".join(r) + " |" for r in rows)
    return f"{line1}\n{line2}\n{body}"


@_with_ifund_freshness
def build_report() -> dict[str, Any]:
    ov = _snap_or_build("overview", build_overview)
    types = _snap_or_build("types", build_types)
    perf = _snap_or_build(
        "performance",
        lambda: build_performance(
            DEFAULT_PERF["type"],
            DEFAULT_PERF["period"],
            DEFAULT_PERF["sort"],
            int(DEFAULT_PERF["limit"]),
        ),
    )
    etf = _snap_or_build("etf", build_etf)
    flows = _snap_or_build("flows", build_flows)
    companies = _snap_or_build("companies", build_companies)

    sources = {
        "overview": ov,
        "types": types,
        "performance": perf,
        "etf": etf,
        "flows": flows,
        "companies": companies,
    }
    if any(isinstance(p, dict) and p.get("success") is False for p in sources.values()):
        return _ifund_inputs_failed("周报", sources)

    def _s(v: Any, nd: int | None = 2) -> str:
        if v is None or v == "":
            return "—"
        if nd is None:
            return str(v)
        try:
            return f"{float(v):.{nd}f}"
        except (TypeError, ValueError):
            return str(v)

    overview_txt = (
        f"公募名单 { _s(ov.get('fund_total'), 0) } 只，有规模 { _s(ov.get('funds_with_scale'), 0) } 只，"
        f"合计规模 { _s(ov.get('total_scale')) } 亿元。"
        f"主动权益（股票+混合）占比 { _s(ov.get('equity_pct')) }%，"
        f"货币占比 { _s(ov.get('money_pct')) }%，"
        f"规模前 10 公司集中度 { _s(ov.get('head_concentration_pct')) }%。"
        f"公司 CR5 { _s(companies.get('cr5_pct')) }% / CR10 { _s(companies.get('cr10_pct')) }%。"
    )

    cat_rows = []
    for r in types.get("categories") or []:
        if not r.get("count"):
            continue
        cat_rows.append(
            [
                str(r.get("category") or ""),
                _s(r.get("count"), 0),
                _s(r.get("scale")),
                _s(r.get("avg_return_1y")),
            ]
        )
    focus = []
    for name in ("货币", "债券", "股票", "混合"):
        hit = next((x for x in (types.get("categories") or []) if x.get("category") == name), None)
        if hit:
            focus.append(
                f"{name}规模 {_s(hit.get('scale'))} 亿（{ _s(hit.get('count'), 0) } 只），"
                f"平均 1 年收益 {_s(hit.get('avg_return_1y'))}%"
            )
    types_txt = "；".join(focus) if focus else "类型结构暂无有效分类。"

    perf_items = list(perf.get("items") or [])[:5]
    perf_tbl = _md_table(
        ["代码", "名称", "类型", "1年收益%", "回撤%", "夏普"],
        [
            [
                str(r.get("fund_code") or ""),
                str(r.get("name") or ""),
                str(r.get("category") or r.get("type") or ""),
                _s(r.get("return")),
                _s(r.get("drawdown")),
                _s(r.get("sharpe")),
            ]
            for r in perf_items
        ],
    )

    flows_txt = (
        f"近 90 天 ifund 新发 { _s(flows.get('new_count'), 0) } 只（自 {flows.get('since') or '—'}）；"
        f"tushare 对照 { _s(flows.get('tushare_new_count'), 0) } 只。"
        f"份额流入 {len(flows.get('share_inflow') or [])} 条 / 流出 {len(flows.get('share_outflow') or [])} 条"
        "（近 10 日首末差，无序列则空）。"
    )
    etf_txt = (
        f"ETF/指数 { _s(etf.get('etf_count'), 0) } 只，合计规模 { _s(etf.get('etf_scale')) } 亿；"
        f"tushare ETF 对照 { _s(etf.get('tushare_etf_count'), 0) if etf.get('tushare_etf_count') is not None else '—'}。"
    )

    risks = []
    eq = _f(ov.get("equity_pct"))
    if eq is not None and eq >= 30:
        risks.append(f"主动权益占比 {_s(eq)}%，波动可能高于固收主导结构")
    elif eq is not None:
        risks.append(f"主动权益占比 {_s(eq)}%，结构偏固收/货币")
    cr10 = _f(companies.get("cr10_pct")) or _f(ov.get("head_concentration_pct"))
    if cr10 is not None and cr10 >= 40:
        risks.append(f"头部公司 CR10={_s(cr10)}%，规模集中度偏高")
    rets = [_f(r.get("return")) for r in perf_items]
    rets = [x for x in rets if x is not None]
    if len(rets) >= 2 and (max(rets) - min(rets)) >= 20:
        risks.append(f"业绩榜 top5 收益极差 {round(max(rets) - min(rets), 2)} 个百分点，分化明显")
    if not (etf.get("share_inflow") or etf.get("share_outflow") or flows.get("share_inflow")):
        risks.append("份额申赎序列缺失，资金流结论不可外推")
    inherited = _inherit_freshness([ov, types, perf, etf, flows, companies])
    risks = _stale_risk_lines(ov, types, perf, etf, flows, companies) + risks
    inherited_alert = str(inherited.get("freshness_alert") or "")
    if inherited_alert and inherited_alert not in risks:
        risks.insert(0, inherited_alert)
    if not risks:
        risks.append("未见规则触发的额外风险项；规模为披露口径，非实时")

    snap_date = today_bj().isoformat()
    sections = [
        {"id": "overview", "title": "总览摘要", "text": overview_txt},
        {"id": "types", "title": "类型结构", "text": types_txt},
        {"id": "performance", "title": "业绩榜 top5", "text": perf_tbl},
        {"id": "flows", "title": "新发与资金流", "text": flows_txt},
        {"id": "etf", "title": "ETF 要点", "text": etf_txt},
        {"id": "risk", "title": "风险提示", "text": "；".join(risks)},
    ]
    md = (
        f"# 基金市场周报（{snap_date}）\n\n"
        f"## 总览摘要\n\n{overview_txt}\n\n"
        f"## 类型结构\n\n{types_txt}\n\n"
        f"{_md_table(['类别', '数量', '规模(亿)', '平均1年收益%'], cat_rows[:10])}\n\n"
        f"## 业绩榜 top5（默认 1y / 收益）\n\n{perf_tbl}\n\n"
        f"## 新发与资金流\n\n{flows_txt}\n\n"
        f"## ETF 要点\n\n{etf_txt}\n\n"
        f"## 风险提示\n\n- " + "\n- ".join(risks) + "\n"
    )
    input_from = {
        name: (payload.get("_from") if isinstance(payload, dict) else None)
        for name, payload in sources.items()
    }
    used_live = [k for k, v in input_from.items() if v == "live"]
    note = (
        "周报只拼装已有快照/聚合，不新采集；"
        + (
            f"下列端点快照缺失、当场聚合：{', '.join(used_live)}；"
            if used_live
            else "全部读自当日快照；"
        )
        + "规模为 ifund 最新披露；不构成投资建议。"
    )
    body = {
        "success": True,
        "fetch_time": now_iso(),
        "source": "snapshot_or_aggregate",
        "snap_date": snap_date,
        "sections": sections,
        "markdown": md,
        "inputs": input_from,
        "note": note,
    }
    body.update(inherited)
    return body


# ---------------------------------------------------------------------------
# AI 洞察（规则引擎，非 LLM）：共享最新季股票持仓 + 行业映射
# ---------------------------------------------------------------------------

_AI_HOLDINGS_DS: dict[str, Any] | None = None


def _norm_sw(v: Any) -> str:
    s = str(v or "").strip()
    return s if s else "未分类"


def _load_ai_holdings_dataset() -> dict[str, Any]:
    """最新完整季股票持仓 + 行业映射 + 基金规模。进程内复用，避免重复全表扫。"""
    global _AI_HOLDINGS_DS
    if _AI_HOLDINGS_DS is not None:
        return _AI_HOLDINGS_DS

    conn = _connect()
    try:
        quarter, stock_type, notes = _pick_holdings_quarter(conn)
        if not quarter:
            ds = {
                "quarter": None,
                "stock_type": stock_type,
                "notes": notes,
                "rows": [],
                "industry": {},
                "funds": {},
                "row_count": 0,
            }
            _AI_HOLDINGS_DS = ds
            return ds

        where_sql, params = _holdings_stock_where(quarter, stock_type)
        hold_rows = conn.execute(
            f"""
            SELECT h.fund_code, h.asset_code, h.asset_name,
                   h.hold_market_value, h.hold_ratio
            FROM fund_holdings h
            WHERE {where_sql}
            """,
            params,
        ).fetchall()
        rows = [
            (
                str(r["fund_code"] or ""),
                str(r["asset_code"] or ""),
                str(r["asset_name"] or ""),
                _f(r["hold_market_value"]),
                _f(r["hold_ratio"]),
            )
            for r in hold_rows
        ]

        industry: dict[str, tuple[str, str, str]] = {}
        for r in conn.execute(
            "SELECT stock_code, stock_name, sw_l1, sw_l2 FROM stock_industry"
        ).fetchall():
            code = str(r["stock_code"] or "").strip()
            if not code:
                continue
            industry[code] = (
                str(r["stock_name"] or ""),
                _norm_sw(r["sw_l1"]),
                _norm_sw(r["sw_l2"]),
            )

        funds: dict[str, tuple[str | None, str | None, float | None]] = {}
        for r in conn.execute(
            "SELECT fund_code, fund_name, fund_company, scale FROM fund_details"
        ).fetchall():
            funds[str(r["fund_code"] or "")] = (
                r["fund_name"],
                r["fund_company"],
                _f(r["scale"]),
            )

        notes.append(
            f"AI 共享集 quarter={quarter} 股票持仓 {len(rows)} 行 / "
            f"行业映射 {len(industry)} / fund_details {len(funds)}"
        )
        ds = {
            "quarter": str(quarter),
            "stock_type": stock_type,
            "notes": notes,
            "rows": rows,
            "industry": industry,
            "funds": funds,
            "row_count": len(rows),
        }
        _AI_HOLDINGS_DS = ds
        return ds
    finally:
        conn.close()


def _empty_ai_payload(kind: str, notes: list[str]) -> dict[str, Any]:
    base = {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro",
        "quarter": None,
        "note": "；".join(notes) if notes else "无持仓数据，未伪造",
    }
    if kind == "themes":
        base.update(
            {
                "theme_funds": [],
                "crowded_themes": [],
                "market_l2": [],
                "deviation_top10": [],
                "rules": {},
            }
        )
    else:
        base.update({"herding_top20": [], "theme_herding": [], "signals": [], "rules": {}})
    return base


def _ai_theme_rules() -> dict[str, Any]:
    return {
        "engine": "rule",
        "llm": False,
        "holding_type": "stock",
        "theme_bet": (
            f"每只基金按 sw_l2 聚合持有市值；top1 赛道市值/该基金股票总市值 "
            f"≥ {THEME_BET_MIN_PCT:g}% 且规模 ≥ {THEME_BET_MIN_SCALE:g} 亿 → 赛道押注基金"
        ),
        "crowded": (
            f"重仓某赛道（该赛道市值/该基金股票总市值 ≥ {THEME_CONCENTRATED_PCT:g}%）"
            "的基金数，取 top20"
        ),
        "market": "全市场 sw_l2 持有市值占比 top20（仅股票持仓）",
        "deviation": "押注基金合计的赛道市值占比 − 全市场该赛道占比，取偏离 top10（从大到小）",
        "scale_unit": "亿",
        "mv_field": "hold_market_value 原文未换算",
    }


def _ai_herding_rules() -> dict[str, Any]:
    return {
        "engine": "rule",
        "llm": False,
        "holding_type": "stock",
        "herding_stocks": "重仓 top50（按持有市值）再按持有基金数排序，取 top20",
        "theme_herding": (
            f"sw_l2 综合分 = 重仓基金数（占比≥{THEME_CONCENTRATED_PCT:g}%）× 这些基金平均占比"
        ),
        "signals": {
            "heavy_herding_ge200": f"重仓 top50 中持有基金数 ≥ {HERDING_FUND_WARN} 的股票只数",
            "top3_l2_concentrate": f"市值前 3 个 sw_l2 合计占股票总市值 ≥ {TOP3_L2_CONCENTRATE_PCT:g}%",
            "same_l1_top5": "抱团 top5 股票全部来自同一 sw_l1",
        },
    }


@_with_ifund_freshness
def build_ai_themes() -> dict[str, Any]:
    ds = _load_ai_holdings_dataset()
    notes = list(ds.get("notes") or [])
    quarter = ds.get("quarter")
    rules = _ai_theme_rules()
    if not quarter or not ds.get("rows"):
        out = _empty_ai_payload("themes", notes)
        out["rules"] = rules
        return out

    industry: dict[str, tuple[str, str, str]] = ds["industry"]
    funds: dict[str, tuple[str | None, str | None, float | None]] = ds["funds"]
    fund_l2: dict[str, dict[str, float]] = {}
    fund_total: dict[str, float] = {}
    market_l2_mv: dict[str, float] = {}
    market_l2_l1: dict[str, str] = {}
    market_total = 0.0

    for fund_code, asset_code, _name, mv, _ratio in ds["rows"]:
        if not fund_code or mv is None or mv <= 0:
            continue
        _iname, sw_l1, sw_l2 = industry.get(asset_code) or ("", "未分类", "未分类")
        fl = fund_l2.setdefault(fund_code, {})
        fl[sw_l2] = fl.get(sw_l2, 0.0) + mv
        fund_total[fund_code] = fund_total.get(fund_code, 0.0) + mv
        market_l2_mv[sw_l2] = market_l2_mv.get(sw_l2, 0.0) + mv
        if sw_l2 not in market_l2_l1:
            market_l2_l1[sw_l2] = sw_l1
        market_total += mv

    theme_funds: list[dict[str, Any]] = []
    concentrated: dict[str, list[float]] = {}
    for fc, total in fund_total.items():
        if total <= 0:
            continue
        top_theme, top_mv = max(fund_l2[fc].items(), key=lambda kv: kv[1])
        top_pct = top_mv / total * 100
        name, company, scale = funds.get(fc) or (None, None, None)
        if top_pct >= THEME_BET_MIN_PCT and scale is not None and scale >= THEME_BET_MIN_SCALE:
            theme_funds.append(
                {
                    "fund_code": fc,
                    "name": name,
                    "company": company,
                    "scale": _round(scale, 2),
                    "theme": top_theme,
                    "theme_pct": round(top_pct, 2),
                    "theme_mv": _round(top_mv, 2),
                    "sw_l1": market_l2_l1.get(top_theme) or "未分类",
                }
            )
        for theme, tmv in fund_l2[fc].items():
            tpct = tmv / total * 100
            if tpct >= THEME_CONCENTRATED_PCT:
                concentrated.setdefault(theme, []).append(tpct)

    theme_funds.sort(key=lambda x: float(x["scale"] or 0), reverse=True)
    theme_top20 = theme_funds[:20]

    crowded_themes = []
    for theme, pcts in concentrated.items():
        crowded_themes.append(
            {
                "sw_l2": theme,
                "sw_l1": market_l2_l1.get(theme) or "未分类",
                "concentrated_funds": len(pcts),
                "avg_pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
            }
        )
    crowded_themes.sort(key=lambda x: int(x["concentrated_funds"] or 0), reverse=True)
    crowded_top20 = crowded_themes[:20]

    market_l2 = []
    for theme, mv in market_l2_mv.items():
        market_l2.append(
            {
                "sw_l2": theme,
                "sw_l1": market_l2_l1.get(theme) or "未分类",
                "market_value": _round(mv, 2),
                "pct": round(mv / market_total * 100, 2) if market_total else None,
            }
        )
    market_l2.sort(key=lambda x: float(x["market_value"] or 0), reverse=True)
    market_top20 = market_l2[:20]
    market_pct = {x["sw_l2"]: float(x["pct"] or 0) for x in market_l2}

    bet_l2_mv: dict[str, float] = {}
    bet_total = 0.0
    bet_codes = {x["fund_code"] for x in theme_funds}
    for fc in bet_codes:
        for theme, mv in fund_l2.get(fc, {}).items():
            bet_l2_mv[theme] = bet_l2_mv.get(theme, 0.0) + mv
            bet_total += mv
    deviation = []
    if bet_total > 0:
        for theme, mv in bet_l2_mv.items():
            bet_pct = mv / bet_total * 100
            mkt = market_pct.get(theme, 0.0)
            deviation.append(
                {
                    "sw_l2": theme,
                    "sw_l1": market_l2_l1.get(theme) or "未分类",
                    "bet_pct": round(bet_pct, 2),
                    "market_pct": round(mkt, 2),
                    "deviation": round(bet_pct - mkt, 2),
                }
            )
        deviation.sort(key=lambda x: float(x["deviation"] or 0), reverse=True)
    deviation_top10 = deviation[:10]

    below_pct = sum(1 for x in theme_funds if float(x.get("theme_pct") or 0) < THEME_BET_MIN_PCT)
    notes.append(
        f"赛道押注基金 {len(theme_funds)} 只（top1≥{THEME_BET_MIN_PCT:g}% 且规模≥{THEME_BET_MIN_SCALE:g}亿），"
        f"输出规模 top20；拥挤赛道 {len(crowded_themes)} 个；"
        f"占比阈值校验：入选清单低于 {THEME_BET_MIN_PCT:g}% 的 {below_pct} 只"
    )
    notes.append("仅股票持仓；规模为 fund_details.scale 最新披露亿元；未分类未剔除")
    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro",
        "quarter": quarter,
        "row_count": int(ds.get("row_count") or 0),
        "theme_fund_count": len(theme_funds),
        "theme_funds": theme_top20,
        "crowded_themes": crowded_top20,
        "market_l2": market_top20,
        "deviation_top10": deviation_top10,
        "rules": rules,
        "note": "；".join(notes),
    }


@_with_ifund_freshness
def build_ai_herding() -> dict[str, Any]:
    ds = _load_ai_holdings_dataset()
    notes = list(ds.get("notes") or [])
    quarter = ds.get("quarter")
    rules = _ai_herding_rules()
    if not quarter or not ds.get("rows"):
        out = _empty_ai_payload("herding", notes)
        out["rules"] = rules
        return out

    industry: dict[str, tuple[str, str, str]] = ds["industry"]
    stock_mv: dict[str, float] = {}
    stock_funds: dict[str, set[str]] = {}
    stock_name: dict[str, str] = {}
    fund_l2: dict[str, dict[str, float]] = {}
    fund_total: dict[str, float] = {}
    market_l2_mv: dict[str, float] = {}
    market_l2_l1: dict[str, str] = {}
    market_total = 0.0

    for fund_code, asset_code, asset_name, mv, _ratio in ds["rows"]:
        if not fund_code or not asset_code:
            continue
        stock_funds.setdefault(asset_code, set()).add(fund_code)
        if asset_name and not stock_name.get(asset_code):
            stock_name[asset_code] = asset_name
        if mv is None or mv <= 0:
            continue
        stock_mv[asset_code] = stock_mv.get(asset_code, 0.0) + mv
        _iname, sw_l1, sw_l2 = industry.get(asset_code) or ("", "未分类", "未分类")
        fl = fund_l2.setdefault(fund_code, {})
        fl[sw_l2] = fl.get(sw_l2, 0.0) + mv
        fund_total[fund_code] = fund_total.get(fund_code, 0.0) + mv
        market_l2_mv[sw_l2] = market_l2_mv.get(sw_l2, 0.0) + mv
        if sw_l2 not in market_l2_l1:
            market_l2_l1[sw_l2] = sw_l1
        market_total += mv

    ranked_stocks = sorted(stock_mv.items(), key=lambda kv: kv[1], reverse=True)
    top50_codes = [c for c, _mv in ranked_stocks[:50]]
    herding_rows = []
    for code in top50_codes:
        _iname, sw_l1, sw_l2 = industry.get(code) or ("", "未分类", "未分类")
        herding_rows.append(
            {
                "asset_code": code,
                "asset_name": stock_name.get(code) or _iname or None,
                "funds": len(stock_funds.get(code) or []),
                "market_value": _round(stock_mv.get(code), 2),
                "sw_l1": sw_l1,
                "sw_l2": sw_l2,
            }
        )
    herding_rows.sort(key=lambda x: int(x["funds"] or 0), reverse=True)
    herding_top20 = herding_rows[:20]

    concentrated: dict[str, list[float]] = {}
    for fc, total in fund_total.items():
        if total <= 0:
            continue
        for theme, tmv in fund_l2[fc].items():
            tpct = tmv / total * 100
            if tpct >= THEME_CONCENTRATED_PCT:
                concentrated.setdefault(theme, []).append(tpct)
    theme_herding = []
    for theme, pcts in concentrated.items():
        n = len(pcts)
        avg_pct = sum(pcts) / n if n else 0.0
        theme_herding.append(
            {
                "sw_l2": theme,
                "sw_l1": market_l2_l1.get(theme) or "未分类",
                "concentrated_funds": n,
                "avg_pct": round(avg_pct, 2),
                "score": round(n * avg_pct, 2),
            }
        )
    theme_herding.sort(key=lambda x: float(x["score"] or 0), reverse=True)
    theme_herding_top15 = theme_herding[:15]

    ge200 = sum(1 for x in herding_rows if int(x["funds"] or 0) >= HERDING_FUND_WARN)
    l2_sorted = sorted(market_l2_mv.items(), key=lambda kv: kv[1], reverse=True)
    top3_mv = sum(mv for _t, mv in l2_sorted[:3])
    top3_pct = round(top3_mv / market_total * 100, 2) if market_total else None
    top3_names = [t for t, _mv in l2_sorted[:3]]
    top5 = herding_top20[:5]
    top5_l1 = [x.get("sw_l1") or "未分类" for x in top5]
    same_l1 = bool(top5) and len(top5) >= 5 and len(set(top5_l1)) == 1 and top5_l1[0] != "未分类"

    signals: list[dict[str, Any]] = []
    signals.append(
        {
            "code": "heavy_herding_ge200",
            "level": "warn" if ge200 >= 1 else "info",
            "message": (
                f"重仓 top50 中持有基金数≥{HERDING_FUND_WARN} 的股票 {ge200} 只"
                + ("，抱团偏高" if ge200 >= 1 else "")
            ),
            "value": ge200,
        }
    )
    if top3_pct is None:
        signals.append(
            {
                "code": "top3_l2_concentrate",
                "level": "info",
                "message": "股票总市值为空，无法判定赛道集中度",
                "value": None,
            }
        )
    else:
        hi = top3_pct >= TOP3_L2_CONCENTRATE_PCT
        signals.append(
            {
                "code": "top3_l2_concentrate",
                "level": "warn" if hi else "info",
                "message": (
                    f"市值前 3 赛道（{'、'.join(top3_names) or '—'}）合计 {top3_pct}%"
                    + ("，高度集中" if hi else f"，低于 {TOP3_L2_CONCENTRATE_PCT:g}% 阈值")
                ),
                "value": top3_pct,
            }
        )
    if len(top5) < 5:
        signals.append(
            {
                "code": "same_l1_top5",
                "level": "info",
                "message": f"抱团股不足 5 只（{len(top5)}），无法判定行业抱团",
                "value": None,
            }
        )
    else:
        signals.append(
            {
                "code": "same_l1_top5",
                "level": "warn" if same_l1 else "info",
                "message": (
                    f"抱团 top5 全部来自申万一「{top5_l1[0]}」，行业抱团"
                    if same_l1
                    else f"抱团 top5 申万一分散：{'、'.join(dict.fromkeys(top5_l1))}"
                ),
                "value": top5_l1[0] if same_l1 else None,
            }
        )

    notes.append(
        f"重仓宇宙 {len(herding_rows)} 只；抱团 top20 按持有基金数；"
        f"赛道抱团 {len(theme_herding)} 个 sw_l2，输出 top15；信号 {len(signals)} 条"
    )
    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro",
        "quarter": quarter,
        "row_count": int(ds.get("row_count") or 0),
        "herding_top20": herding_top20,
        "theme_herding": theme_herding_top15,
        "signals": signals,
        "rules": rules,
        "note": "；".join(notes),
    }


@_with_ifund_freshness
def build_daily_brief() -> dict[str, Any]:
    ov = _snap_or_build("overview", build_overview)
    types = _snap_or_build("types", build_types)
    perf = _snap_or_build(
        "performance",
        lambda: build_performance(
            DEFAULT_PERF["type"],
            DEFAULT_PERF["period"],
            DEFAULT_PERF["sort"],
            int(DEFAULT_PERF["limit"]),
        ),
    )
    etf = _snap_or_build("etf", build_etf)
    flows = _snap_or_build("flows", build_flows)
    companies = _snap_or_build("companies", build_companies)
    report = _snap_or_build("report", build_report)
    themes = _snap_or_build("ai_themes", build_ai_themes)
    herding = _snap_or_build("ai_herding", build_ai_herding)

    sources = {
        "overview": ov,
        "types": types,
        "performance": perf,
        "etf": etf,
        "flows": flows,
        "companies": companies,
        "report": report,
        "ai_themes": themes,
        "ai_herding": herding,
    }
    if any(isinstance(p, dict) and p.get("success") is False for p in sources.values()):
        return _ifund_inputs_failed("日报", sources)

    def _s(v: Any, nd: int | None = 2) -> str:
        if v is None or v == "":
            return "—"
        if nd is None:
            return str(v)
        try:
            return f"{float(v):.{nd}f}"
        except (TypeError, ValueError):
            return str(v)

    snap_date = today_bj().isoformat()
    overview_txt = (
        f"公募名单 {_s(ov.get('fund_total'), 0)} 只，有规模 {_s(ov.get('funds_with_scale'), 0)} 只，"
        f"合计规模 {_s(ov.get('total_scale'))} 亿元。"
        f"主动权益（股票+混合）占比 {_s(ov.get('equity_pct'))}%，"
        f"货币占比 {_s(ov.get('money_pct'))}%，"
        f"规模前 10 公司集中度 {_s(ov.get('head_concentration_pct'))}%。"
        f"公司 CR5 {_s(companies.get('cr5_pct'))}% / CR10 {_s(companies.get('cr10_pct'))}%。"
    )

    type_hint = "无近日 types 快照，仅描述当日结构，未伪造变化。"
    prev = None
    for back in range(1, 4):
        prev = read_snapshot("types", today_bj() - timedelta(days=back))
        if prev and isinstance(prev.get("payload"), dict):
            type_hint = f"对照 {today_bj() - timedelta(days=back)} types 快照。"
            break
        prev = None
    focus = []
    today_map = {x.get("category"): x for x in (types.get("categories") or []) if x.get("category")}
    if prev:
        prev_map = {
            x.get("category"): x
            for x in (prev["payload"].get("categories") or [])
            if isinstance(x, dict) and x.get("category")
        }
        deltas = []
        for name in ("股票", "混合", "债券", "货币", "指数"):
            a = _f((today_map.get(name) or {}).get("scale"))
            b = _f((prev_map.get(name) or {}).get("scale"))
            if a is None or b is None:
                continue
            deltas.append(f"{name}规模 {_s(b)}→{_s(a)} 亿（{round(a - b, 2):+.2f}）")
        type_hint = type_hint + (" " + "；".join(deltas) if deltas else " 可比类别规模变化字段不足。")
    else:
        for name in ("货币", "债券", "股票", "混合"):
            hit = today_map.get(name)
            if hit:
                focus.append(
                    f"{name}规模 {_s(hit.get('scale'))} 亿（{_s(hit.get('count'), 0)} 只），"
                    f"平均 1 年收益 {_s(hit.get('avg_return_1y'))}%"
                )
        type_hint = type_hint + (" " + "；".join(focus) if focus else "")

    perf_items = list(perf.get("items") or [])[:5]
    perf_txt = _md_table(
        ["代码", "名称", "类型", "1年收益%", "回撤%", "夏普"],
        [
            [
                str(r.get("fund_code") or ""),
                str(r.get("name") or ""),
                str(r.get("category") or r.get("type") or ""),
                _s(r.get("return")),
                _s(r.get("drawdown")),
                _s(r.get("sharpe")),
            ]
            for r in perf_items
        ],
    )
    flows_txt = (
        f"近 90 天 ifund 新发 {_s(flows.get('new_count'), 0)} 只（自 {flows.get('since') or '—'}）；"
        f"tushare 对照 {_s(flows.get('tushare_new_count'), 0)} 只。"
        f"份额流入 {len(flows.get('share_inflow') or [])} 条 / 流出 {len(flows.get('share_outflow') or [])} 条。"
        f"ETF/指数 {_s(etf.get('etf_count'), 0)} 只，规模 {_s(etf.get('etf_scale'))} 亿。"
    )

    crowded = list(themes.get("crowded_themes") or [])
    theme_bits = []
    for r in crowded[:3]:
        theme_bits.append(
            f"{r.get('sw_l2') or '—'}（重仓基金 { _s(r.get('concentrated_funds'), 0) } 只，"
            f"平均占比 {_s(r.get('avg_pct'))}%）"
        )
    if not theme_bits:
        theme_bits.append("无拥挤赛道（未伪造）")
    sigs = list(herding.get("signals") or [])
    sigs.sort(key=lambda x: 0 if x.get("level") == "warn" else 1)
    sig_bits = []
    for s in sigs[:3]:
        sig_bits.append(f"[{s.get('level') or 'info'}] {s.get('message') or ''}")
    if not sig_bits:
        sig_bits.append("无抱团信号（未伪造）")
    ai_txt = "押注/拥挤赛道 top3：" + "；".join(theme_bits) + "。抱团预警：" + "；".join(sig_bits)

    risks = []
    eq = _f(ov.get("equity_pct"))
    if eq is not None and eq >= EQUITY_RISK_PCT:
        risks.append(f"主动权益占比 {_s(eq)}% ≥ {EQUITY_RISK_PCT:g}%，波动可能高于固收主导结构")
    elif eq is not None:
        risks.append(f"主动权益占比 {_s(eq)}%，结构偏固收/货币")
    cr10 = _f(companies.get("cr10_pct")) or _f(ov.get("head_concentration_pct"))
    if cr10 is not None and cr10 >= CR10_RISK_PCT:
        risks.append(f"头部公司 CR10={_s(cr10)}% ≥ {CR10_RISK_PCT:g}%，规模集中度偏高")
    crowded_n = sum(
        1 for r in crowded if int(r.get("concentrated_funds") or 0) >= CROWDED_THEME_MIN_FUNDS
    )
    if crowded_n >= CROWDED_THEME_COUNT_WARN:
        risks.append(
            f"拥挤赛道（重仓基金≥{CROWDED_THEME_MIN_FUNDS}）{crowded_n} 个 "
            f"≥ {CROWDED_THEME_COUNT_WARN}，赛道拥挤面偏宽"
        )
    elif crowded:
        risks.append(
            f"拥挤赛道（重仓基金≥{CROWDED_THEME_MIN_FUNDS}）{crowded_n} 个，未达数量阈值"
        )
    inherited = _inherit_freshness([ov, types, perf, etf, flows, companies, themes, herding])
    risks = _stale_risk_lines(ov, types, perf, etf, flows, companies, themes, herding) + risks
    inherited_alert = str(inherited.get("freshness_alert") or "")
    if inherited_alert and inherited_alert not in risks:
        risks.insert(0, inherited_alert)
    if not risks:
        risks.append("未见规则触发的额外风险项；规模为披露口径，非实时")

    rules = {
        "engine": "rule",
        "llm": False,
        "assemble": "只拼装当日快照/已有聚合，不新采集",
        "type_change": "有近日 types 快照则比规模变化，否则只描述当日结构",
        "ai_summary": "拥挤赛道 top3 + 抱团信号优先 warn 的 top3",
        "risk": {
            "equity_pct": f">= {EQUITY_RISK_PCT:g}%",
            "cr10_pct": f">= {CR10_RISK_PCT:g}%",
            "crowded_themes": (
                f"重仓基金≥{CROWDED_THEME_MIN_FUNDS} 的赛道数 ≥ {CROWDED_THEME_COUNT_WARN}"
            ),
        },
    }
    sections = [
        {"id": "overview", "title": "市场总览", "text": overview_txt},
        {"id": "today", "title": "今日要点", "text": f"{type_hint}\n\n{perf_txt}\n\n{flows_txt}"},
        {"id": "ai", "title": "AI 洞察摘要", "text": ai_txt},
        {"id": "risk", "title": "风险提示", "text": "；".join(risks)},
    ]
    md = (
        f"# 基金市场日报（{snap_date}）\n\n"
        f"## 市场总览\n\n{overview_txt}\n\n"
        f"## 今日要点\n\n{type_hint}\n\n"
        f"### 业绩榜 top5（1y）\n\n{perf_txt}\n\n"
        f"### 新发与资金流\n\n{flows_txt}\n\n"
        f"## AI 洞察摘要\n\n{ai_txt}\n\n"
        f"## 风险提示\n\n- " + "\n- ".join(risks) + "\n"
    )
    input_from = {
        name: (payload.get("_from") if isinstance(payload, dict) else None)
        for name, payload in sources.items()
    }
    used_live = [k for k, v in input_from.items() if v == "live"]
    note = (
        "日报只拼装已有快照/聚合，规则引擎非 LLM；"
        + (
            f"下列端点快照缺失、当场聚合：{', '.join(used_live)}；"
            if used_live
            else "全部读自当日快照；"
        )
        + "规模为 ifund 最新披露；不构成投资建议。"
    )
    body = {
        "success": True,
        "fetch_time": now_iso(),
        "source": "snapshot_or_aggregate",
        "snap_date": snap_date,
        "sections": sections,
        "markdown": md,
        "inputs": input_from,
        "rules": rules,
        "note": note,
    }
    body.update(inherited)
    return body


# ---------------------------------------------------------------------------
# AI 选基：规则 NLU（先行）+ DeepSeek 增强 + 硬筛选 + 多因子打分
# 交互式，不进 snapshot / 30min 端点缓存。赛道映射 30min 模块缓存。
# ---------------------------------------------------------------------------

AI_PICK_Q_MAX = 200
AI_PICK_LLM_TIMEOUT_DEFAULT = 5.0
AI_PICK_FEEDBACK_ACTIONS = frozenset({"like", "dislike", "reshuffle"})
AI_PICK_EXPLAIN_MAX_CHARS = 150
AI_PICK_SECTOR_TTL = 30 * 60
AI_PICK_BASE_SCORE = 40.0
AI_PICK_SECTOR_MAX = 20.0
AI_PICK_SCALE_MAX = 5.0
AI_PICK_RET_STAB_POOL = 35.0
AI_PICK_DEFAULT_WEIGHTS = {
    "return": 0.35,
    "stability": 0.35,
    "sector": 0.20,
    "scale": 0.10,
}
AI_PICK_RET_FIELDS = {
    "1m": "return_1m",
    "3m": "return_3m",
    "6m": "return_6m",
    "1y": "return_1y",
    "3y": "return_3y",
    "5y": "return_5y",
    "ytd": "return_ytd",
}
AI_PICK_TYPE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("REITs", ("reits", "reit", "房地产信托")),
    ("QDII", ("qdii",)),
    ("FOF", ("fof",)),
    ("ETF", ("etf",)),
    ("货币", ("货币型", "货币基金", "货基")),
    ("商品", ("商品型", "商品基金")),
    ("指数", ("指数型", "指数基金")),
    ("债券型", ("债券型", "债券基金", "债基", "纯债")),
    ("混合型", ("混合型", "混合基金")),
    ("股票型", ("股票型", "股票基金")),
)
AI_PICK_SECTORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("半导体", ("半导体", "芯片", "集成电路", "元件")),
    ("新能源", ("新能源", "光伏", "风电", "电池", "锂电", "储能", "电力设备")),
    ("医药", ("医药", "生物制品", "医疗", "中药", "化学制药")),
    ("科技", ("科技", "计算机", "软件", "互联网", "IT服务")),
    ("通信", ("通信", "通信设备", "运营商")),
    ("电子", ("电子", "光学光电子", "消费电子")),
    ("军工", ("军工", "国防", "航空装备")),
    ("银行", ("银行",)),
    ("券商", ("证券", "券商", "非银")),
    ("消费", ("消费", "食品饮料", "白酒", "零售", "家电")),
    ("红利", ("红利", "高股息", "煤炭", "石化")),
    ("AI", ("AI", "人工智能", "算力", "智算", "计算机", "软件开发", "半导体")),
)
AI_PICK_CONSTRAINT_KEYS = (
    "fund_type",
    "scale_min",
    "vol_max",
    "dd_max",
    "ret_min",
    "ret_period",
    "sectors",
    "style",
    "tenure_min",
    "hold_period",
    "weights",
)

_AI_PICK_SECTOR_CACHE: dict[str, Any] | None = None
_AI_PICK_SECTOR_TS = 0.0


def _ai_pick_llm_timeout() -> float:
    raw = os.getenv("FIN_DATA_AI_PICK_LLM_TIMEOUT", str(AI_PICK_LLM_TIMEOUT_DEFAULT))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return AI_PICK_LLM_TIMEOUT_DEFAULT


def _blank_ai_pick_constraint() -> dict[str, Any]:
    return {
        "fund_type": None,
        "scale_min": None,
        "vol_max": None,
        "dd_max": None,
        "ret_min": None,
        "ret_period": "1y",
        "sectors": [],
        "style": None,
        "tenure_min": None,
        "hold_period": None,
        "weights": dict(AI_PICK_DEFAULT_WEIGHTS),
        "_sources": {},
    }


def _renorm_weights(weights: dict[str, float]) -> dict[str, float]:
    out = {k: max(0.0, float(weights.get(k, 0) or 0)) for k in AI_PICK_DEFAULT_WEIGHTS}
    total = sum(out.values())
    if total <= 0:
        return dict(AI_PICK_DEFAULT_WEIGHTS)
    return {k: round(v / total, 4) for k, v in out.items()}


def _apply_weight_nudge(weights: dict[str, float], ret_delta: float, stab_delta: float) -> None:
    weights["return"] = float(weights.get("return") or 0) + ret_delta
    weights["stability"] = float(weights.get("stability") or 0) + stab_delta


def parse_ai_pick_rules(q: str) -> dict[str, Any]:
    """规则 NLU。返回约束 dict（含 _sources）。"""
    c = _blank_ai_pick_constraint()
    src: dict[str, str] = {}
    text = (q or "").strip()
    low = text.lower()

    for ftype, keys in AI_PICK_TYPE_PATTERNS:
        hit = False
        for key in keys:
            if key.isascii():
                if key in low:
                    hit = True
                    break
            elif key in text:
                hit = True
                break
        if hit:
            c["fund_type"] = ftype
            src["fund_type"] = "rule"
            break

    if re.search(r"不要太小|别太小|规模不能太小", text):
        c["scale_min"] = 5.0
        src["scale_min"] = "rule"
    elif re.search(r"规模大|大一点规模|规模大一点", text):
        c["scale_min"] = 50.0
        src["scale_min"] = "rule"
    m_scale = re.search(r"(?:规模|大于|>|超过|至少)?\s*(\d+(?:\.\d+)?)\s*亿", text)
    if m_scale:
        c["scale_min"] = float(m_scale.group(1))
        src["scale_min"] = "rule"

    if re.search(r"稳健|波动小|波动不要太大|不要太波动|低波动|别太激进|不要太激进", text):
        c["vol_max"] = 15.0
        src["vol_max"] = "rule"
        _apply_weight_nudge(c["weights"], -0.15, 0.15)
        src["weights"] = "rule"
    m_vol = re.search(r"波动(?:率)?\s*(?:低于|小于|<|≤|不超过)?\s*(\d+(?:\.\d+)?)\s*%?", text)
    if m_vol:
        c["vol_max"] = float(m_vol.group(1))
        src["vol_max"] = "rule"

    m_dd = re.search(
        r"(?:能承受|承受|回撤(?:不超过|低于|小于|<)?)\s*(\d+(?:\.\d+)?)\s*%?\s*回撤?",
        text,
    )
    if not m_dd:
        m_dd = re.search(r"回撤\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_dd:
        c["dd_max"] = float(m_dd.group(1))
        src["dd_max"] = "rule"

    m_ret = re.search(
        r"(?:年化|收益(?:率)?)\s*(?:达到|超过|大于|>)?\s*(\d+(?:\.\d+)?)\s*%",
        text,
    )
    if not m_ret:
        m_ret = re.search(r"(\d+(?:\.\d+)?)\s*%\s*以上", text)
    if m_ret:
        c["ret_min"] = float(m_ret.group(1))
        src["ret_min"] = "rule"
        src["ret_period"] = "rule"

    if re.search(r"近\s*3\s*年|三年", text):
        c["ret_period"] = "3y"
        src["ret_period"] = "rule"
    elif re.search(r"近\s*5\s*年|五年", text):
        c["ret_period"] = "5y"
        src["ret_period"] = "rule"
    elif re.search(r"今年|ytd", text, re.I):
        c["ret_period"] = "ytd"
        src["ret_period"] = "rule"
    elif re.search(r"近\s*6\s*月|半年", text):
        c["ret_period"] = "6m"
        src["ret_period"] = "rule"
    elif re.search(r"近\s*3\s*月|季度", text):
        c["ret_period"] = "3m"
        src["ret_period"] = "rule"
    elif re.search(r"近\s*1\s*月|一个月", text):
        c["ret_period"] = "1m"
        src["ret_period"] = "rule"

    if re.search(r"高收益|成长性", text):
        _apply_weight_nudge(c["weights"], 0.15, -0.15)
        src["weights"] = "rule"
        if "成长" in text and not c.get("style"):
            c["style"] = "成长"
            src["style"] = "rule"
    elif re.search(r"收益好", text):
        _apply_weight_nudge(c["weights"], 0.10, -0.10)
        src["weights"] = "rule"

    hits: list[tuple[int, str]] = []
    for name, _aliases in AI_PICK_SECTORS:
        if name == "AI":
            m = re.search(r"(?<![A-Za-z])AI(?![A-Za-z])|人工智能|算力", text, re.I)
            if m:
                hits.append((m.start(), name))
        else:
            pos = text.find(name)
            if pos >= 0:
                hits.append((pos, name))
    if hits:
        hits.sort(key=lambda x: x[0])
        c["sectors"] = [name for _pos, name in hits]
        src["sectors"] = "rule"

    if re.search(r"大盘", text):
        c["style"] = "大盘"
        src["style"] = "rule"
    elif re.search(r"小盘", text):
        c["style"] = "小盘"
        src["style"] = "rule"
    elif re.search(r"价值", text):
        c["style"] = "价值"
        src["style"] = "rule"
    elif re.search(r"成长", text) and not c.get("style"):
        c["style"] = "成长"
        src["style"] = "rule"

    m_ten = re.search(r"(?:任职|从业|管理)\s*(\d+(?:\.\d+)?)\s*年", text)
    if m_ten:
        c["tenure_min"] = float(m_ten.group(1))
        src["tenure_min"] = "rule"

    if re.search(r"长期持有|长期", text):
        c["hold_period"] = "长期（建议≥3年）"
        src["hold_period"] = "rule"
    elif re.search(r"短期|1年以内", text):
        c["hold_period"] = "短期（1年以内）"
        src["hold_period"] = "rule"

    c["weights"] = _renorm_weights(c["weights"])
    c["_sources"] = src
    return c


def _constraints_public(c: dict[str, Any]) -> list[dict[str, Any]]:
    src = c.get("_sources") or {}
    out: list[dict[str, Any]] = []
    for key in AI_PICK_CONSTRAINT_KEYS:
        val = c.get(key)
        if val is None or val == "" or val == []:
            continue
        if key == "ret_period" and "ret_period" not in src and c.get("ret_min") is None:
            continue
        if key == "weights" and "weights" not in src:
            continue
        out.append({"key": key, "value": val, "source": src.get(key) or "rule"})
    return out


def insert_ai_pick_feedback(
    q: str,
    constraints: Any,
    candidates_top: Any,
    action: str,
    fund_code: str | None = None,
    picked_at: datetime | str | None = None,
) -> int:
    """同步写入 fin-data.ai_pick_feedback。失败抛异常，由路由映射 500。"""
    text = (q or "").strip()
    act = (action or "").strip().lower()
    if not text:
        raise ValueError("q 不能为空")
    if len(text) > AI_PICK_Q_MAX:
        text = text[:AI_PICK_Q_MAX]
    if act not in AI_PICK_FEEDBACK_ACTIONS:
        raise ValueError("action 必须是 like|dislike|reshuffle")
    code = (fund_code or "").strip() or None
    if code and len(code) > 10:
        code = code[:10]
    if isinstance(picked_at, datetime):
        picked = picked_at
    elif isinstance(picked_at, str) and picked_at.strip():
        picked = picked_at.strip()[:19]
    else:
        picked = now_naive()
    try:
        cons_json = json.dumps(
            constraints if constraints is not None else [],
            ensure_ascii=False,
            default=str,
        )
        cand_json = json.dumps(
            candidates_top if candidates_top is not None else [],
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"constraints/candidates_top 无法序列化：{exc}") from exc
    conn = _get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO ai_pick_feedback "
            "(q, constraints, candidates_top, action, fund_code, picked_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (text, cons_json, cand_json, act, code, picked),
        )
        conn.commit()
        row_id = int(getattr(cur, "lastrowid", 0) or 0)
        if row_id <= 0:
            raise RuntimeError("反馈写入成功但未返回 id")
        return row_id
    except Exception:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _extract_json_obj(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if fence:
        raw = fence.group(1).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(raw[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _ai_pick_llm_chat(
    system: str,
    user: str,
    *,
    max_tokens: int = 800,
    temperature: float = 0.1,
) -> tuple[str | None, str | None]:
    """DeepSeek chat。独立 5s 超时，失败返回 (None, reason)，不抛。"""
    timeout = _ai_pick_llm_timeout()
    if timeout <= 0:
        return None, "timeout_disabled"
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None, "no_key"
    base_url = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip().rstrip("/")
    model = (os.getenv("DEEPSEEK_MODEL") or "deepseek-chat").strip() or "deepseek-chat"
    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if "deepseek" in model.lower() or "deepseek" in base_url.lower():
        payload["thinking"] = {"type": "disabled"}
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=timeout, read=timeout)) as client:
            r = client.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            r.raise_for_status()
            body = r.json()
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            return None, "empty_choices"
        message = choices[0].get("message") if isinstance(choices[0], dict) else {}
        content = (message or {}).get("content") if isinstance(message, dict) else ""
        if isinstance(content, list):
            content = "".join(
                str(it.get("text", "")) if isinstance(it, dict) else str(it) for it in content
            )
        text = str(content or "").strip()
        return (text or None), (None if text else "empty_content")
    except Exception as exc:  # noqa: BLE001
        log.info("ai-pick LLM fallback: %s", str(exc)[:180])
        return None, str(exc)[:120]


def _llm_enhance_ai_pick(q: str, rule: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """DeepSeek 增强解析。失败/超时降级纯规则，不抛。"""
    merged = dict(rule)
    merged["weights"] = dict(rule.get("weights") or AI_PICK_DEFAULT_WEIGHTS)
    merged["_sources"] = dict(rule.get("_sources") or {})
    public_rule = {k: rule.get(k) for k in AI_PICK_CONSTRAINT_KEYS}
    system = (
        "你是基金约束解析器。只输出一个 JSON 对象，不要解释、不要 markdown。"
        "字段：fund_type, scale_min, vol_max, dd_max, ret_min, ret_period, "
        "sectors, style, tenure_min, hold_period, weights。"
        "fund_type 只能是 股票型/混合型/债券型/货币/指数/ETF/QDII/FOF/REITs/商品 或空字符串。"
        "ret_period 只能是 1m/3m/6m/1y/3y/5y/ytd。"
        "sectors 为字符串数组。weights 为 {return,stability,sector,scale} 且和为 1。"
        "无法判断的字段留空（null / \"\" / []）。不要编造用户没说的数字。"
    )
    user = (
        f"用户原话：{q}\n"
        f"规则引擎已解析：{json.dumps(public_rule, ensure_ascii=False)}\n"
        "请输出同构 JSON，补全或修正规则结果。"
    )
    content, _err = _ai_pick_llm_chat(system, user, max_tokens=800, temperature=0.1)
    obj = _extract_json_obj(content or "")
    if not obj:
        return merged, "LLM 解析不可用，降级规则引擎"

    def _num(v: Any) -> float | None:
        n = _f(v)
        return n

    def _str(v: Any) -> str | None:
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    overrides: list[tuple[str, Any]] = []
    ft = _str(obj.get("fund_type"))
    if ft:
        overrides.append(("fund_type", ft))
    for key in ("scale_min", "vol_max", "dd_max", "ret_min", "tenure_min"):
        n = _num(obj.get(key))
        if n is not None:
            overrides.append((key, n))
    rp = _str(obj.get("ret_period"))
    if rp and rp.lower() in AI_PICK_RET_FIELDS:
        overrides.append(("ret_period", rp.lower()))
    secs = obj.get("sectors")
    if isinstance(secs, list):
        cleaned = []
        seen: set[str] = set()
        for item in secs:
            name = str(item or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            cleaned.append(name)
        if cleaned:
            overrides.append(("sectors", cleaned))
    st = _str(obj.get("style"))
    if st:
        overrides.append(("style", st))
    hp = _str(obj.get("hold_period"))
    if hp:
        overrides.append(("hold_period", hp))
    wobj = obj.get("weights")
    if isinstance(wobj, dict):
        w = {
            "return": _f(wobj.get("return")),
            "stability": _f(wobj.get("stability")),
            "sector": _f(wobj.get("sector")),
            "scale": _f(wobj.get("scale")),
        }
        if any(v is not None for v in w.values()):
            base = dict(merged["weights"])
            for k, v in w.items():
                if v is not None:
                    base[k] = v
            overrides.append(("weights", _renorm_weights(base)))

    for key, val in overrides:
        merged[key] = val
        merged["_sources"][key] = "llm"
    return merged, None


def _constraint_summary(c: dict[str, Any]) -> str:
    pub = _constraints_public(c)
    if not pub:
        return "无显式约束"
    parts: list[str] = []
    for item in pub:
        val = item.get("value")
        if isinstance(val, (dict, list)):
            val = json.dumps(val, ensure_ascii=False)
        parts.append(f"{item.get('key')}={val}")
    return "；".join(parts)


def _llm_explain_ai_pick(
    q: str,
    constraint: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    """候选打分后的组合解读。失败/超时 → (None, 组合解读不可用)。"""
    top3 = candidates[:3]
    if not top3:
        return None, "组合解读不可用"
    lines: list[str] = []
    for i, item in enumerate(top3, 1):
        lines.append(
            f"{i}. {item.get('name') or '—'}（{item.get('fund_type') or '—'}）"
            f" 1y收益{_reason_num(item.get('return_1y'))}%"
            f" 波动{_reason_num(item.get('volatility_1y'))}%"
            f" 回撤{_reason_num(_dd_abs(item.get('max_drawdown_1y')))}%"
        )
    system = (
        "你是基金组合解读助手。只用 3-5 句中文、总共不超过 150 字。"
        "必须覆盖：这批推荐的整体特征、组合搭配逻辑、风险提示、一句话建议持有期或适合人群。"
        "只输出纯文本，不要 markdown、不要标题、不要编号。"
        "不要编造用户或列表里没有的数字，不要给出具体买入价或收益承诺。"
    )
    user = (
        f"用户需求：{q}\n"
        f"约束摘要：{_constraint_summary(constraint)}\n"
        f"Top3 候选：\n" + "\n".join(lines)
    )
    content, _err = _ai_pick_llm_chat(system, user, max_tokens=220, temperature=0.3)
    if not content:
        return None, "组合解读不可用"
    text = re.sub(r"\s+", " ", content).strip()
    if not text:
        return None, "组合解读不可用"
    if len(text) > AI_PICK_EXPLAIN_MAX_CHARS:
        text = text[:AI_PICK_EXPLAIN_MAX_CHARS].rstrip()
    return text, None


def _match_fund_type(fund_type: str | None, constraint: str | None, default_equity: bool) -> bool:
    ft = str(fund_type or "").strip()
    if constraint:
        key = constraint
        if key in ("股票型", "混合型", "债券型"):
            return ft.startswith(key)
        if key == "ETF":
            return "ETF" in ft.upper()
        if key == "指数":
            return "指数" in ft or "ETF" in ft.upper()
        if key == "REITs":
            return "REIT" in ft.upper() or "房地产信托" in ft
        if key == "QDII":
            return "QDII" in ft.upper() and "非QDII" not in ft
        if key == "FOF":
            return "FOF" in ft.upper()
        if key == "货币":
            return "货币" in ft
        if key == "商品":
            return "商品" in ft
        return ft.startswith(key) or key in ft
    if default_equity:
        return ft.startswith("股票型") or ft.startswith("混合型") or ft.startswith("股票") or ft.startswith("混合")
    return True


def _dd_abs(v: Any) -> float | None:
    n = _f(v)
    if n is None:
        return None
    return abs(n)


def _parse_establish(raw: Any) -> date | None:
    if raw is None or raw == "":
        return None
    s = str(raw).strip()[:10]
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(s.replace("/", "-") if fmt == "%Y-%m-%d" else s, fmt).date()
        except ValueError:
            continue
    return None


def _load_ai_pick_sector_map() -> dict[str, Any]:
    """基金×sw_l2 市值占比。复用 ai_themes 持仓读取，30min 失效。"""
    global _AI_PICK_SECTOR_CACHE, _AI_PICK_SECTOR_TS
    now = time.time()
    if _AI_PICK_SECTOR_CACHE is not None and now - _AI_PICK_SECTOR_TS < AI_PICK_SECTOR_TTL:
        return _AI_PICK_SECTOR_CACHE

    ds = _load_ai_holdings_dataset()
    industry: dict[str, tuple[str, str, str]] = ds.get("industry") or {}
    l3_map: dict[str, str] = {}
    conn = _connect()
    try:
        for r in conn.execute("SELECT stock_code, sw_l3 FROM stock_industry"):
            code = str(r["stock_code"] or "").strip()
            if code:
                l3_map[code] = _norm_sw(r["sw_l3"])
    finally:
        conn.close()

    fund_l2: dict[str, dict[str, float]] = {}
    fund_total: dict[str, float] = {}
    fund_labels: dict[str, dict[str, float]] = {}
    for fund_code, asset_code, _name, mv, _ratio in ds.get("rows") or []:
        if not fund_code or mv is None or mv <= 0:
            continue
        _iname, sw_l1, sw_l2 = industry.get(asset_code) or ("", "未分类", "未分类")
        sw_l3 = l3_map.get(asset_code) or "未分类"
        fund_l2.setdefault(fund_code, {})
        fund_l2[fund_code][sw_l2] = fund_l2[fund_code].get(sw_l2, 0.0) + mv
        fund_total[fund_code] = fund_total.get(fund_code, 0.0) + mv
        labels = fund_labels.setdefault(fund_code, {})
        for lab in (sw_l1, sw_l2, sw_l3):
            if lab and lab != "未分类":
                labels[lab] = labels.get(lab, 0.0) + mv

    pct_map: dict[str, dict[str, Any]] = {}
    for fc, total in fund_total.items():
        if total <= 0:
            continue
        l2_pct = {k: v / total * 100 for k, v in fund_l2.get(fc, {}).items()}
        top = max(l2_pct.items(), key=lambda kv: kv[1]) if l2_pct else (None, 0.0)
        pct_map[fc] = {
            "l2_pct": l2_pct,
            "label_mv": fund_labels.get(fc) or {},
            "total": total,
            "top_l2": top[0],
            "top_pct": top[1],
        }

    cache = {
        "quarter": ds.get("quarter"),
        "notes": list(ds.get("notes") or []),
        "funds": pct_map,
    }
    _AI_PICK_SECTOR_CACHE = cache
    _AI_PICK_SECTOR_TS = now
    return cache


def _sector_keywords(sectors: list[str]) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    alias_map = {name: aliases for name, aliases in AI_PICK_SECTORS}
    for sec in sectors:
        for token in (sec, *alias_map.get(sec, ())):
            t = str(token or "").strip()
            if not t or t in seen:
                continue
            seen.add(t)
            keys.append(t)
    return keys


def _sector_match(fund_map: dict[str, Any] | None, sectors: list[str]) -> tuple[float, str | None, float]:
    """返回 (匹配市值占比%, 主匹配 sw_l2, 该 sw_l2 占比)。"""
    if not fund_map or not sectors:
        return 0.0, None, 0.0
    keys = _sector_keywords(sectors)
    if not keys:
        return 0.0, None, 0.0
    label_mv: dict[str, float] = fund_map.get("label_mv") or {}
    total = float(fund_map.get("total") or 0)
    if total <= 0:
        return 0.0, None, 0.0
    matched = 0.0
    best_lab = None
    best_mv = 0.0
    for lab, mv in label_mv.items():
        hit = False
        for key in keys:
            if key.isascii():
                if key.lower() in lab.lower():
                    hit = True
                    break
            elif key in lab:
                hit = True
                break
        if hit:
            matched += mv
            if mv > best_mv:
                best_mv = mv
                best_lab = lab
    l2_pct = fund_map.get("l2_pct") or {}
    top_l2 = None
    top_l2_pct = 0.0
    if best_lab and best_lab in l2_pct:
        top_l2, top_l2_pct = best_lab, float(l2_pct[best_lab])
    else:
        for lab, pct in l2_pct.items():
            for key in keys:
                if key in lab and pct > top_l2_pct:
                    top_l2, top_l2_pct = lab, float(pct)
    return matched / total * 100, top_l2, top_l2_pct


def _pctile_sorted(sorted_vals: list[float], x: float, higher_better: bool) -> float:
    n = len(sorted_vals)
    if n <= 0:
        return 0.5
    if higher_better:
        i = bisect.bisect_right(sorted_vals, x)
        return i / n
    i = bisect.bisect_left(sorted_vals, x)
    return (n - i) / n


def _load_ai_pick_universe() -> tuple[list[dict[str, Any]], dict[str, float], str | None]:
    """fund_details 全量 + 在任经理最长任期（年）。"""
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT fund_code, fund_name, fund_type, fund_company, fund_manager,
                   scale, establish_date,
                   return_1m, return_3m, return_6m, return_1y, return_3y, return_5y, return_ytd,
                   volatility_1y, max_drawdown_1y, sharpe_1y
            FROM fund_details
            """
        ).fetchall()
        tenures = conn.execute(
            """
            SELECT fund_code, MAX(tenure_days) AS tenure_days
            FROM fund_manager_tenure
            WHERE is_current = 1
            GROUP BY fund_code
            """
        ).fetchall()
        tenure_years = {
            str(r["fund_code"] or ""): float(r["tenure_days"]) / 365.0
            for r in tenures
            if r["tenure_days"] is not None
        }
        details = []
        for r in rows:
            details.append(
                {
                    "fund_code": str(r["fund_code"] or ""),
                    "name": r["fund_name"],
                    "fund_type": r["fund_type"],
                    "company": r["fund_company"],
                    "manager": r["fund_manager"],
                    "scale": _f(r["scale"]),
                    "establish_date": r["establish_date"],
                    "return_1m": _f(r["return_1m"]),
                    "return_3m": _f(r["return_3m"]),
                    "return_6m": _f(r["return_6m"]),
                    "return_1y": _f(r["return_1y"]),
                    "return_3y": _f(r["return_3y"]),
                    "return_5y": _f(r["return_5y"]),
                    "return_ytd": _f(r["return_ytd"]),
                    "volatility_1y": _f(r["volatility_1y"]),
                    "max_drawdown_1y": _f(r["max_drawdown_1y"]),
                    "sharpe_1y": _f(r["sharpe_1y"]),
                }
            )
        return details, tenure_years, None
    except Exception as exc:  # noqa: BLE001 - 选基必须降级，不把驱动异常抛到页面
        if not is_ifund_db_error(exc):
            raise
        return [], {}, f"ifund 读取失败：{exc}"
    finally:
        conn.close()


def _scale_points(scale: float | None) -> float:
    if scale is None:
        return 0.0
    if scale >= 50:
        return AI_PICK_SCALE_MAX
    if scale <= 1:
        return 0.0
    return AI_PICK_SCALE_MAX * (scale - 1.0) / 49.0


def _reason_num(v: Any, nd: int = 2) -> str:
    n = _f(v)
    if n is None:
        return "—"
    return f"{n:.{nd}f}"


@_with_ifund_freshness
def build_ai_pick(q: str, top_n: int = 10) -> dict[str, Any]:
    """自然语言选基。纯同步，须在 to_thread 内调用。"""
    notes: list[str] = []
    text = (q or "").strip()
    n = max(1, min(20, int(top_n or 10)))
    if not text:
        return {
            "success": False,
            "constraints": [],
            "count": 0,
            "candidates": [],
            "explain": None,
            "note": "q 不能为空",
        }

    rule = parse_ai_pick_rules(text)
    constraint, llm_note = _llm_enhance_ai_pick(text, rule)
    if llm_note:
        notes.append(llm_note)
    else:
        notes.append("约束由规则引擎 + DeepSeek 合并（LLM 覆盖标 llm）")

    default_equity = constraint.get("fund_type") is None
    if default_equity:
        notes.append("未指定类型，候选限定为权益类（股票型/混合型 前缀）")

    cutoff = today_bj() - timedelta(days=365)
    ret_period = str(constraint.get("ret_period") or "1y")
    ret_field = AI_PICK_RET_FIELDS.get(ret_period, "return_1y")
    details, tenure_years, load_err = _load_ai_pick_universe()
    if load_err:
        try:
            cfg = resolve_ifund_config()
        except Exception:  # noqa: BLE001
            cfg = None
        if cfg is not None and cfg.backend == "sqlite":
            tail = "未改用其他数据源"
        else:
            tail = "未回退 SQLite"
        notes.append(load_err)
        notes.append(tail)
        alert = f"{load_err}；{tail}"
        return {
            "success": False,
            "fetch_time": now_iso(),
            "source": cfg.source_token if cfg else "ifund_mysql_ro",
            "stale": True,
            "freshness_status": "unavailable",
            "freshness_alert": alert,
            "data_source": cfg.data_source if cfg else "ifund_mysql",
            "data_locator": cfg.locator if cfg else None,
            "constraints": _constraints_public(constraint),
            "count": 0,
            "candidates": [],
            "explain": None,
            "note": "；".join(notes),
            "error": "ifund_read_failed",
        }

    sector_ds = _load_ai_pick_sector_map()
    sector_funds = sector_ds.get("funds") or {}
    quarter = sector_ds.get("quarter")
    if quarter:
        notes.append(f"持仓口径截至 {quarter}（股票持仓）")
    sectors = list(constraint.get("sectors") or [])

    skipped = {"type": 0, "age": 0, "scale": 0, "vol": 0, "dd": 0, "ret": 0, "tenure": 0}
    pool: list[dict[str, Any]] = []
    for row in details:
        if not _match_fund_type(row.get("fund_type"), constraint.get("fund_type"), default_equity):
            skipped["type"] += 1
            continue
        est = _parse_establish(row.get("establish_date"))
        if est is None or est > cutoff:
            skipped["age"] += 1
            continue
        scale = row.get("scale")
        scale_min = constraint.get("scale_min")
        if scale_min is not None and (scale is None or scale < float(scale_min)):
            skipped["scale"] += 1
            continue
        vol_max = constraint.get("vol_max")
        vol = row.get("volatility_1y")
        if vol_max is not None and (vol is None or vol > float(vol_max)):
            skipped["vol"] += 1
            continue
        dd_max = constraint.get("dd_max")
        dd = _dd_abs(row.get("max_drawdown_1y"))
        if dd_max is not None and (dd is None or dd > float(dd_max)):
            skipped["dd"] += 1
            continue
        ret_min = constraint.get("ret_min")
        ret_v = row.get(ret_field)
        if ret_min is not None and (ret_v is None or ret_v < float(ret_min)):
            skipped["ret"] += 1
            continue
        tenure_min = constraint.get("tenure_min")
        years = tenure_years.get(row["fund_code"])
        if tenure_min is not None and (years is None or years < float(tenure_min)):
            skipped["tenure"] += 1
            continue
        match_pct, match_l2, match_l2_pct = _sector_match(sector_funds.get(row["fund_code"]), sectors)
        item = dict(row)
        item["tenure_years"] = years
        item["sector_pct"] = match_pct
        item["sector_l2"] = match_l2
        item["sector_l2_pct"] = match_l2_pct
        item["ret_value"] = ret_v
        pool.append(item)

    if not pool:
        notes.append(
            "无匹配基金（未伪造）。过滤："
            + "、".join(f"{k}={v}" for k, v in skipped.items() if v)
        )
        return {
            "success": True,
            "fetch_time": now_iso(),
            "source": "ifund_sqlite_ro",
            "quarter": quarter,
            "constraints": _constraints_public(constraint),
            "count": 0,
            "candidates": [],
            "explain": None,
            "note": "；".join(notes),
        }

    rets = sorted(v for v in (x.get("ret_value") for x in pool) if v is not None)
    vols = sorted(v for v in (x.get("volatility_1y") for x in pool) if v is not None)
    dds = sorted(v for v in (_dd_abs(x.get("max_drawdown_1y")) for x in pool) if v is not None)
    weights = _renorm_weights(constraint.get("weights") or AI_PICK_DEFAULT_WEIGHTS)
    w_ret = float(weights["return"])
    w_stab = float(weights["stability"])
    w_den = w_ret + w_stab
    if w_den <= 0:
        w_den = 1.0

    scored: list[dict[str, Any]] = []
    for item in pool:
        ret_v = item.get("ret_value")
        vol = item.get("volatility_1y")
        dd = _dd_abs(item.get("max_drawdown_1y"))
        ret_p = _pctile_sorted(rets, ret_v, True) if ret_v is not None else 0.0
        vol_p = _pctile_sorted(vols, vol, False) if vol is not None else 0.0
        dd_p = _pctile_sorted(dds, dd, False) if dd is not None else 0.0
        if vol is not None and dd is not None:
            stab_p = (vol_p + dd_p) / 2.0
        elif vol is not None:
            stab_p = vol_p
        elif dd is not None:
            stab_p = dd_p
        else:
            stab_p = 0.0
        ret_stab = AI_PICK_RET_STAB_POOL * (w_ret * ret_p + w_stab * stab_p) / w_den
        sector_pts = min(AI_PICK_SECTOR_MAX, float(item.get("sector_pct") or 0) * AI_PICK_SECTOR_MAX / 100.0)
        scale_pts = _scale_points(item.get("scale"))
        score = AI_PICK_BASE_SCORE + ret_stab + sector_pts + scale_pts
        score = max(0.0, min(100.0, round(score, 2)))
        item["score"] = score
        item["ret_pctile"] = round(ret_p * 100, 1)
        item["stab_pctile"] = round(stab_p * 100, 1)
        scored.append(item)

    scored.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
    top = scored[:n]

    candidates = []
    for item in top:
        reasons: list[str] = []
        vol = item.get("volatility_1y")
        vol_max = constraint.get("vol_max")
        if vol is not None and vol_max is not None:
            if vol <= float(vol_max):
                reasons.append(
                    f"近 1 年年化波动率 { _reason_num(vol) }%，低于您要求的 { _reason_num(vol_max) }%"
                )
            else:
                reasons.append(
                    f"近 1 年年化波动率 { _reason_num(vol) }%"
                )
        elif vol is not None:
            reasons.append(f"近 1 年年化波动率 { _reason_num(vol) }%")

        dd = _dd_abs(item.get("max_drawdown_1y"))
        dd_max = constraint.get("dd_max")
        if dd is not None and dd_max is not None:
            reasons.append(
                f"近 1 年最大回撤 { _reason_num(dd) }%，未超过您能承受的 { _reason_num(dd_max) }%"
            )
        elif dd is not None:
            reasons.append(f"近 1 年最大回撤 { _reason_num(dd) }%")

        ret_v = item.get("ret_value")
        if ret_v is not None:
            period_label = {
                "1m": "近 1 月",
                "3m": "近 3 月",
                "6m": "近 6 月",
                "1y": "近 1 年",
                "3y": "近 3 年",
                "5y": "近 5 年",
                "ytd": "今年以来",
            }.get(ret_period, "近 1 年")
            peer = max(0.1, round(100.0 - float(item.get("ret_pctile") or 0), 1))
            reasons.append(
                f"{period_label}收益 { _reason_num(ret_v) }%，同类前 { _reason_num(peer, 1) }%"
            )

        if sectors and item.get("sector_l2") and item.get("sector_l2_pct"):
            reasons.append(
                f"重仓 {item['sector_l2']} 板块占股票持仓 { _reason_num(item['sector_l2_pct']) }%，"
                f"匹配您关注的{'/'.join(sectors)}"
            )
        elif sectors and item.get("sector_pct"):
            reasons.append(
                f"股票持仓中与 {'/'.join(sectors)} 相关市值占比 { _reason_num(item['sector_pct']) }%"
            )

        if item.get("scale") is not None:
            reasons.append(f"规模 { _reason_num(item['scale']) } 亿")

        years = item.get("tenure_years")
        manager = split_names(item.get("manager"))
        manager_s = "、".join(manager[:2]) if manager else None
        if years is not None and manager_s:
            reasons.append(f"基金经理 {manager_s} 任职 { _reason_num(years, 1) } 年")
        elif years is not None:
            reasons.append(f"现任经理任职 { _reason_num(years, 1) } 年")

        if constraint.get("hold_period"):
            reasons.append(f"持有期建议：{constraint['hold_period']}")

        if constraint.get("style") and constraint["style"] in str(item.get("name") or ""):
            reasons.append(f"名称含「{constraint['style']}」，呼应风格偏好")

        candidates.append(
            {
                "fund_code": item.get("fund_code"),
                "name": item.get("name"),
                "fund_type": item.get("fund_type"),
                "company": item.get("company"),
                "scale": _round(item.get("scale"), 2),
                "return_1y": _round(item.get("return_1y"), 2),
                "volatility_1y": _round(item.get("volatility_1y"), 2),
                "max_drawdown_1y": _round(item.get("max_drawdown_1y"), 2),
                "sharpe_1y": _round(item.get("sharpe_1y"), 2),
                "score": item.get("score"),
                "reasons": reasons,
            }
        )

    explain, explain_note = _llm_explain_ai_pick(text, constraint, candidates)
    if explain_note:
        notes.append(explain_note)

    notes.append(
        f"硬筛选后 {len(pool)} 只，输出 top {len(candidates)}；"
        f"打分=基础{AI_PICK_BASE_SCORE:g}+收益/稳健分位×权重（池 {AI_PICK_RET_STAB_POOL:g}）"
        f"+赛道最高{AI_PICK_SECTOR_MAX:g}+规模最高{AI_PICK_SCALE_MAX:g}；默认成立满 1 年；"
        "历史业绩不代表未来表现，不构成投资建议"
    )
    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "ifund_sqlite_ro",
        "quarter": quarter,
        "q": text,
        "constraints": _constraints_public(constraint),
        "count": len(pool),
        "candidates": candidates,
        "explain": explain,
        "note": "；".join(notes),
    }


def build_endpoint(endpoint: str) -> dict[str, Any]:
    """采集脚本入口：13 个规范端点（performance 用默认参数）。纯同步，线程内调用。"""
    if endpoint == "overview":
        return build_overview()
    if endpoint == "types":
        return build_types()
    if endpoint == "performance":
        return build_performance(
            DEFAULT_PERF["type"],
            DEFAULT_PERF["period"],
            DEFAULT_PERF["sort"],
            int(DEFAULT_PERF["limit"]),
        )
    if endpoint == "etf":
        return build_etf()
    if endpoint == "flows":
        return build_flows()
    if endpoint == "companies":
        return build_companies()
    if endpoint == "holdings":
        return build_holdings()
    if endpoint == "style":
        return build_style()
    if endpoint == "managers":
        return build_managers()
    if endpoint == "report":
        return build_report()
    if endpoint == "ai_themes":
        return build_ai_themes()
    if endpoint == "ai_herding":
        return build_ai_herding()
    if endpoint == "daily_brief":
        return build_daily_brief()
    raise ValueError(f"unknown endpoint={endpoint}")


def is_default_performance(type_key: str | None, period: str, sort: str, limit: int) -> bool:
    return (
        type_key is None
        and period == DEFAULT_PERF["period"]
        and sort == DEFAULT_PERF["sort"]
        and int(limit) == int(DEFAULT_PERF["limit"])
    )
