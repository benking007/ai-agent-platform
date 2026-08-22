# -*- coding: utf-8 -*-
"""基金市场看板：ifund 聚合（公共函数）+ fund_market_snapshot 读写。

供 composite 路由与 crawl/crawl_fund_market.py 复用。
写快照失败仅日志，不抛、不阻塞调用方。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

log = logging.getLogger("fin-data.fund-market")

BJ_TZ = timezone(timedelta(hours=8))
IFUND_DB_URI = "file:/root/workspace/ifund/backend/data.db?mode=ro"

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
)
DEFAULT_PERF = {"type": None, "period": "1y", "sort": "return", "limit": 20}
HOLDINGS_MIN_STOCK_ROWS = 10000
CIRC_MV_YI_WAN = 10000.0  # tushare daily_basic circ_mv/total_mv 单位：万元；1 亿 = 10000 万元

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
    return now_naive().strftime("%Y-%m-%d %H:%M:%S")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(IFUND_DB_URI, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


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
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v or "")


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
        return {"payload": payload, "fetched_at": _fmt_fetched(item.get("fetched_at"))}
    except Exception as exc:  # noqa: BLE001
        log.warning("fund_market_snapshot read fail endpoint=%s: %s", ep, exc)
        return None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def annotate_from_snapshot(payload: dict[str, Any], fetched_at: str) -> dict[str, Any]:
    out = dict(payload)
    out["source"] = "db_snapshot"
    out["fetched_at"] = fetched_at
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
            GROUP BY fund_type
            ORDER BY scale DESC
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
            GROUP BY category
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
            ORDER BY scale DESC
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
            GROUP BY category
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

    end = date.today()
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


def build_flows() -> dict[str, Any]:
    since_d = date.today() - timedelta(days=90)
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

    end = date.today()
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
            ORDER BY scale DESC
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
                GROUP BY fund_company, category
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

def _pick_holdings_quarter(conn: sqlite3.Connection) -> tuple[str | None, bool, list[str]]:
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
            GROUP BY sw_l1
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
            GROUP BY sw_l2, sw_l1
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

def _latest_trade_ymd(conn: sqlite3.Connection) -> str | None:
    today = today_bj().isoformat()
    queries = (
        "SELECT MAX(trade_date) AS d FROM trade_dates WHERE trade_date <= ?",
        "SELECT MAX(trade_date) AS d FROM fund_details WHERE trade_date <= ?",
    )
    for sql in queries:
        try:
            row = conn.execute(sql, (today,)).fetchone()
        except sqlite3.Error:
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


def build_style() -> dict[str, Any]:
    snap = read_snapshot("holdings")
    if snap and isinstance(snap.get("payload"), dict) and snap["payload"].get("success") is not False:
        hold = snap["payload"]
        notes = ["持仓取当日 holdings 快照"]
    else:
        hold = build_holdings()
        notes = [hold.get("note") or "持仓现场聚合"]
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
        "overview": ov.get("_from"),
        "types": types.get("_from"),
        "performance": perf.get("_from"),
        "etf": etf.get("_from"),
        "flows": flows.get("_from"),
        "companies": companies.get("_from"),
    }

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
    used_live = [k for k, v in sources.items() if v == "live"]
    note = (
        "周报只拼装已有快照/聚合，不新采集；"
        + (
            f"下列端点快照缺失、当场聚合：{', '.join(used_live)}；"
            if used_live
            else "全部读自当日快照；"
        )
        + "规模为 ifund 最新披露；不构成投资建议。"
    )
    return {
        "success": True,
        "fetch_time": now_iso(),
        "source": "snapshot_or_aggregate",
        "snap_date": snap_date,
        "sections": sections,
        "markdown": md,
        "inputs": sources,
        "note": note,
    }


def build_endpoint(endpoint: str) -> dict[str, Any]:
    """采集脚本入口：10 个规范端点（performance 用默认参数）。纯同步，线程内调用。"""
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
    raise ValueError(f"unknown endpoint={endpoint}")


def is_default_performance(type_key: str | None, period: str, sort: str, limit: int) -> bool:
    return (
        type_key is None
        and period == DEFAULT_PERF["period"]
        and sort == DEFAULT_PERF["sort"]
        and int(limit) == int(DEFAULT_PERF["limit"])
    )
