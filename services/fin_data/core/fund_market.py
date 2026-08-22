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

ENDPOINTS = ("overview", "types", "performance", "etf", "flows")
DEFAULT_PERF = {"type": None, "period": "1y", "sort": "return", "limit": 20}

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


def build_endpoint(endpoint: str) -> dict[str, Any]:
    """采集脚本入口：5 个规范端点（performance 用默认参数）。纯同步，线程内调用。"""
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
    raise ValueError(f"unknown endpoint={endpoint}")


def is_default_performance(type_key: str | None, period: str, sort: str, limit: int) -> bool:
    return (
        type_key is None
        and period == DEFAULT_PERF["period"]
        and sort == DEFAULT_PERF["sort"]
        and int(limit) == int(DEFAULT_PERF["limit"])
    )
