# -*- coding: utf-8 -*-
"""A 股市场看板：纯同步聚合 + a_share_market_snapshot 读写。

供 composite 路由与 crawl/crawl_a_share.py 复用。
写快照失败仅日志，不抛、不阻塞调用方。上游失败该项 null + note，不伪造。
"""

from __future__ import annotations

import bisect
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

log = logging.getLogger("fin-data.a-share-market")

BJ_TZ = timezone(timedelta(hours=8))

ENDPOINTS = ("overview", "indices", "sectors", "flows", "sentiment", "news")

INDEX_UNIVERSE: tuple[dict[str, str], ...] = (
    {"ts_code": "000001.SH", "symbol": "sh000001", "name": "上证指数"},
    {"ts_code": "399001.SZ", "symbol": "sz399001", "name": "深证成指"},
    {"ts_code": "399006.SZ", "symbol": "sz399006", "name": "创业板指"},
    {"ts_code": "000688.SH", "symbol": "sh000688", "name": "科创50"},
    {"ts_code": "000300.SH", "symbol": "sh000300", "name": "沪深300"},
    {"ts_code": "000905.SH", "symbol": "sh000905", "name": "中证500"},
    {"ts_code": "000852.SH", "symbol": "sh000852", "name": "中证1000"},
    {"ts_code": "000016.SH", "symbol": "sh000016", "name": "上证50"},
)
INDEX_BY_TS = {x["ts_code"]: x for x in INDEX_UNIVERSE}
INDEX_BY_SYMBOL = {x["symbol"]: x for x in INDEX_UNIVERSE}
INDEX_TS_CODES = tuple(x["ts_code"] for x in INDEX_UNIVERSE)
REALTIME_SYMBOLS = ",".join(x["symbol"] for x in INDEX_UNIVERSE)

# 申万一（SW2021）硬编码兜底；优先走 tushare index/classify
SW_L1_FALLBACK = (
    "801010.SI", "801020.SI", "801030.SI", "801040.SI", "801050.SI",
    "801080.SI", "801110.SI", "801120.SI", "801130.SI", "801140.SI",
    "801150.SI", "801160.SI", "801170.SI", "801180.SI", "801200.SI",
    "801210.SI", "801230.SI", "801710.SI", "801720.SI", "801730.SI",
    "801740.SI", "801750.SI", "801760.SI", "801770.SI", "801780.SI",
    "801790.SI", "801880.SI", "801890.SI", "801950.SI", "801960.SI",
    "801970.SI", "801980.SI",
)

THERMOMETER_WEIGHTS = {
    "sentiment": 0.30,
    "up_down": 0.20,
    "limit_up": 0.20,
    "amount": 0.15,
    "hsgt": 0.15,
}
LIMIT_UP_SCALE = 80.0  # 80 家涨停 → 该因子 100
HSGT_SCALE_YI = 200.0  # ±200 亿 → 0/100，0 亿 → 50
VALUATION_FIRST_START = "20230822"

# tushare daily.amount 单位：千元；1 亿 = 100000 千元
AMOUNT_QIAN_PER_YI = 100000.0


def today_bj() -> date:
    return datetime.now(BJ_TZ).date()


def now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def now_iso() -> str:
    return now_naive().strftime("%Y-%m-%d %H:%M:%S")


def ymd_iso(v: Any) -> str | None:
    """YYYYMMDD / YYYY-MM-DD / date → YYYY-MM-DD。"""
    if v is None:
        return None
    if isinstance(v, date) and not isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, datetime):
        return v.date().isoformat()
    s = str(v).strip().replace("/", "-")
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    digits = "".join(c for c in s if c.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def ymd_compact(v: Any) -> str | None:
    iso = ymd_iso(v)
    return iso.replace("-", "") if iso else None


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


def _i(v: Any) -> int | None:
    n = _f(v)
    if n is None:
        return None
    return int(n)


def _clip(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _get_conn():
    from core.db import get_connection

    return get_connection()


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


def _internal_base() -> str:
    return os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")


def fetch_tushare(
    path: str,
    params: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[list[dict[str, Any]], str | None]:
    """同步打本机 tushare 路由。须在线程池内调用。"""
    try:
        with httpx.Client(
            base_url=_internal_base(),
            timeout=httpx.Timeout(timeout, connect=3.0),
            follow_redirects=True,
        ) as client:
            r = client.get(path, params=params or {})
            r.raise_for_status()
            return _safe_tushare(r.json())
    except Exception as exc:  # noqa: BLE001
        return [], f"tushare {path} 不可用：{str(exc)[:180]}"


def fetch_json(
    path: str,
    params: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[Any | None, str | None]:
    """同步打本机任意 JSON 端点。失败 (None, note)。"""
    try:
        with httpx.Client(
            base_url=_internal_base(),
            timeout=httpx.Timeout(timeout, connect=3.0),
            follow_redirects=True,
        ) as client:
            r = client.get(path, params=params or {})
            r.raise_for_status()
            return r.json(), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{path} 不可用：{str(exc)[:180]}"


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
        log.warning("a_share_market_snapshot read connect fail: %s", exc)
        return None
    try:
        row = conn.execute(
            "SELECT payload, fetched_at FROM a_share_market_snapshot "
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
        log.warning("a_share_market_snapshot read fail endpoint=%s: %s", ep, exc)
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
        log.warning("a_share_market_snapshot json fail endpoint=%s: %s", ep, exc)
        return False
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("a_share_market_snapshot write connect fail: %s", exc)
        return False
    try:
        conn.execute(
            "INSERT INTO a_share_market_snapshot (snap_date, endpoint, payload, fetched_at) "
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
        log.warning("a_share_market_snapshot upsert fail endpoint=%s: %s", ep, exc)
        return False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def snapshot_exists(endpoint: str, snap_date: date | None = None) -> bool:
    return read_snapshot(endpoint, snap_date) is not None


def _snapshot_get(endpoint: str, snap_date: date | None = None) -> dict[str, Any] | None:
    return read_snapshot(endpoint, snap_date)


def _snapshot_set(endpoint: str, payload: dict[str, Any], snap_date: date | None = None) -> bool:
    return upsert_snapshot(endpoint, payload, snap_date)


# ---------------------------------------------------------------------------
# 交易日 / 宽度表
# ---------------------------------------------------------------------------

def resolve_trade_date() -> tuple[str | None, list[str]]:
    """最近交易日 YYYY-MM-DD。优先宽度表 / kline / tushare daily 回退。"""
    notes: list[str] = []
    today = today_bj()
    candidates: list[str] = []
    for back in range(0, 12):
        d = today - timedelta(days=back)
        if d.weekday() < 5:
            candidates.append(d.isoformat())

    row = _query_one(
        "SELECT trade_date FROM a_share_breadth_daily "
        "WHERE up_count IS NOT NULL ORDER BY trade_date DESC LIMIT 1"
    )
    if row and row.get("trade_date"):
        iso = ymd_iso(row.get("trade_date"))
        if iso:
            return iso, notes

    row = _query_one("SELECT MAX(trade_date) AS d FROM market_daily_kline")
    if row and row.get("d"):
        iso = ymd_iso(row.get("d"))
        if iso:
            notes.append(f"交易日取 market_daily_kline 最新 {iso}")
            return iso, notes

    for iso in candidates:
        items, err = fetch_tushare(
            "/api/v1/tushare/stock/quote/daily",
            {"trade_date": iso.replace("-", ""), "limit": 5},
            timeout=30.0,
        )
        if err:
            notes.append(err)
            continue
        if items:
            return iso, notes
    notes.append("未能解析最近交易日")
    return None, notes


def _open_long_conn():
    """crawl 重查询专用：read_timeout=180，不走 30s 线程池连接。"""
    from core.db_config import (
        DB_CHARSET,
        DB_HOST,
        DB_NAME,
        DB_PASSWORD,
        DB_PORT,
        DB_USER,
        is_mysql,
    )

    if not is_mysql():
        return _get_conn()
    import pymysql
    import pymysql.cursors

    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=180,
        write_timeout=60,
    )


def _query_long(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        conn = _open_long_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("db long connect fail: %s", exc)
        return []
    try:
        from core.db_config import is_mysql

        sql_exec = sql.replace("?", "%s") if is_mysql() else sql
        cur = conn.cursor() if hasattr(conn, "cursor") else None
        if cur is not None:
            cur.execute(sql_exec, params)
            rows = cur.fetchall()
        else:
            rows = conn.execute(sql_exec, params).fetchall()
        return [dict(r) if not isinstance(r, dict) else r for r in (rows or [])]
    except Exception as exc:  # noqa: BLE001
        log.warning("db long query fail: %s", exc)
        return []
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _query_one(sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("db connect fail: %s", exc)
        return None
    try:
        row = conn.execute(sql, params).fetchone()
        if not row:
            return None
        return dict(row) if not isinstance(row, dict) else row
    except Exception as exc:  # noqa: BLE001
        log.warning("db query fail: %s", exc)
        return None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _query_all(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("db connect fail: %s", exc)
        return []
    try:
        rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows or []:
            out.append(dict(r) if not isinstance(r, dict) else r)
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("db query fail: %s", exc)
        return []
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def read_breadth(trade_date: str | None) -> dict[str, Any] | None:
    iso = ymd_iso(trade_date)
    if not iso:
        return None
    row = _query_one(
        "SELECT * FROM a_share_breadth_daily WHERE trade_date = ?",
        (iso,),
    )
    return row


def read_latest_breadth() -> dict[str, Any] | None:
    return _query_one("SELECT * FROM a_share_breadth_daily ORDER BY trade_date DESC LIMIT 1")


def upsert_breadth(trade_date: str, fields: dict[str, Any]) -> bool:
    iso = ymd_iso(trade_date)
    if not iso:
        return False
    cols = [
        "up_count",
        "down_count",
        "flat_count",
        "limit_up",
        "limit_down",
        "amount_total",
        "breadth20",
        "new_high20",
        "new_low20",
        "new_high60",
        "new_low60",
        "new_high250",
        "new_low250",
    ]
    data = {k: fields.get(k) for k in cols if k in fields}
    if not data:
        return False
    col_sql = ", ".join(["trade_date", "updated_at"] + list(data.keys()))
    placeholders = ", ".join(["?"] * (2 + len(data)))
    updates = ", ".join(
        [f"`{k}`=COALESCE(VALUES(`{k}`), `{k}`)" for k in data]
        + ["updated_at=VALUES(updated_at)"]
    )
    values = [iso, now_naive()] + [data[k] for k in data]
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("breadth write connect fail: %s", exc)
        return False
    try:
        conn.execute(
            f"INSERT INTO a_share_breadth_daily ({col_sql}) VALUES ({placeholders}) "
            f"ON DUPLICATE KEY UPDATE {updates}",
            tuple(values),
        )
        conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("breadth upsert fail date=%s: %s", iso, exc)
        return False
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def amount_ma20(trade_date: str | None) -> float | None:
    """不含当日的近 20 日成交额均值（亿）。不足 5 日返回 None。"""
    iso = ymd_iso(trade_date)
    if not iso:
        return None
    rows = _query_all(
        "SELECT amount_total FROM a_share_breadth_daily "
        "WHERE trade_date < ? AND amount_total IS NOT NULL "
        "ORDER BY trade_date DESC LIMIT 20",
        (iso,),
    )
    vals = [_f(r.get("amount_total")) for r in rows]
    vals = [v for v in vals if v is not None]
    if len(vals) < 5:
        return None
    return sum(vals) / len(vals)


# ---------------------------------------------------------------------------
# 估值落表
# ---------------------------------------------------------------------------

def valuation_row_count(ts_code: str | None = None) -> int:
    if ts_code:
        row = _query_one(
            "SELECT COUNT(*) AS n FROM index_valuation_daily WHERE ts_code = ?",
            (ts_code,),
        )
    else:
        row = _query_one("SELECT COUNT(*) AS n FROM index_valuation_daily")
    return int(row["n"]) if row and row.get("n") is not None else 0


def upsert_valuation_rows(rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    written = 0
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("valuation write connect fail: %s", exc)
        return 0
    try:
        for r in rows:
            ts = str(r.get("ts_code") or "").strip()
            td = ymd_iso(r.get("trade_date"))
            if not ts or not td:
                continue
            conn.execute(
                "INSERT INTO index_valuation_daily "
                "(ts_code, trade_date, pe, pe_ttm, pb, total_mv, turnover_rate, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON DUPLICATE KEY UPDATE "
                "pe=VALUES(pe), pe_ttm=VALUES(pe_ttm), pb=VALUES(pb), "
                "total_mv=VALUES(total_mv), turnover_rate=VALUES(turnover_rate), "
                "updated_at=VALUES(updated_at)",
                (
                    ts,
                    td,
                    _f(r.get("pe")),
                    _f(r.get("pe_ttm")),
                    _f(r.get("pb")),
                    _f(r.get("total_mv")),
                    _f(r.get("turnover_rate")),
                    now_naive(),
                ),
            )
            written += 1
        conn.commit()
        return written
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("valuation upsert fail: %s", exc)
        return written
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def fetch_index_dailybasic_range(ts_code: str, start: str, end: str) -> tuple[list[dict[str, Any]], str | None]:
    return fetch_tushare(
        "/api/v1/tushare/stock/index-daily-basic",
        {
            "ts_code": ts_code,
            "start_date": ymd_compact(start),
            "end_date": ymd_compact(end),
            "limit": 6000,
        },
        timeout=40.0,
    )


# ---------------------------------------------------------------------------
# 宽度计算（crawl 专用，不在端点算）
# ---------------------------------------------------------------------------

def aggregate_daily_breadth(trade_date: str) -> tuple[dict[str, Any] | None, str | None]:
    """tushare daily 全市场 → up/down/flat + 成交额（亿）。"""
    compact = ymd_compact(trade_date)
    if not compact:
        return None, "trade_date 无效"
    items, err = fetch_tushare(
        "/api/v1/tushare/stock/quote/daily",
        {"trade_date": compact, "limit": 6000},
        timeout=90.0,
    )
    if err or not items:
        local, lerr = _aggregate_daily_from_kline(trade_date)
        if local:
            local["note"] = f"tushare daily 失败（{err or '空'}），改用 market_daily_kline"
            return local, None
        return None, err or lerr or f"tushare daily {compact} 空"
    up = down = flat = 0
    amount_qian = 0.0
    for it in items:
        if not isinstance(it, dict):
            continue
        chg = _f(it.get("pct_chg") if it.get("pct_chg") is not None else it.get("change"))
        if chg is None:
            close = _f(it.get("close"))
            pre = _f(it.get("pre_close"))
            if close is not None and pre not in (None, 0):
                chg = (close - pre) / pre * 100.0
        if chg is None:
            flat += 1
        elif chg > 1e-9:
            up += 1
        elif chg < -1e-9:
            down += 1
        else:
            flat += 1
        amt = _f(it.get("amount"))
        if amt is not None:
            amount_qian += amt
    return {
        "trade_date": ymd_iso(trade_date),
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
        "amount_total": round(amount_qian / AMOUNT_QIAN_PER_YI, 4),
        "sample": len(items),
    }, None


def _aggregate_daily_from_kline(trade_date: str) -> tuple[dict[str, Any] | None, str | None]:
    """本地日线聚合涨跌家数/成交额。amount 按千元（与 tushare daily 同口径）。"""
    iso = ymd_iso(trade_date)
    compact = ymd_compact(trade_date)
    if not iso:
        return None, "trade_date 无效"
    row = _query_one(
        """
        SELECT
          SUM(CASE WHEN k.pct_chg > 1e-9 THEN 1 ELSE 0 END) AS up_count,
          SUM(CASE WHEN k.pct_chg < -1e-9 THEN 1 ELSE 0 END) AS down_count,
          SUM(CASE WHEN k.pct_chg IS NULL OR ABS(k.pct_chg) <= 1e-9 THEN 1 ELSE 0 END) AS flat_count,
          SUM(k.amount) AS amount_qian,
          COUNT(*) AS n
        FROM market_daily_kline k
        JOIN core_instruments i ON i.id = k.instrument_id
        WHERE k.trade_date IN (?, ?)
          AND i.market IN ('SH','SZ','BJ')
          AND (i.is_index = 0 OR i.is_index IS NULL)
        """,
        (iso, compact),
    )
    if not row or not row.get("n"):
        return None, f"market_daily_kline {iso} 无行"
    amt = _f(row.get("amount_qian"))
    return {
        "trade_date": iso,
        "up_count": _i(row.get("up_count")),
        "down_count": _i(row.get("down_count")),
        "flat_count": _i(row.get("flat_count")),
        "amount_total": round((amt or 0) / AMOUNT_QIAN_PER_YI, 4),
        "sample": _i(row.get("n")),
    }, None


def fetch_limit_counts(trade_date: str) -> tuple[dict[str, int | None], list[str]]:
    compact = ymd_compact(trade_date)
    out: dict[str, int | None] = {"limit_up": None, "limit_down": None, "limit_z": None}
    notes: list[str] = []
    if not compact:
        notes.append("涨跌停日期无效")
        return out, notes
    for key, lt in (("limit_up", "U"), ("limit_down", "D"), ("limit_z", "Z")):
        items, err = fetch_tushare(
            "/api/v1/tushare/stock/limit/list",
            {"trade_date": compact, "limit_type": lt, "limit": 6000},
            timeout=30.0,
        )
        if err:
            notes.append(err)
            continue
        out[key] = len(items)
    return out, notes


def aggregate_kline_breadth(trade_date: str | None = None) -> tuple[dict[str, Any] | None, str | None]:
    """market_daily_kline 窗口聚合：站上 MA20 比例 + 20/60/250 新高新低。

    大表窗口函数在 30s 连接上会超时，改为：先取最近 250 个交易日，
    再拉 close 序列，在 Python 里按标的计算（crawl 专用）。
    """
    notes: list[str] = []
    iso = ymd_iso(trade_date)
    if not iso:
        row = _query_one("SELECT MAX(trade_date) AS d FROM market_daily_kline")
        iso = ymd_iso(row.get("d")) if row else None
    if not iso:
        return None, "market_daily_kline 无交易日"
    date_rows = _query_long(
        "SELECT DISTINCT trade_date FROM market_daily_kline "
        "WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT 250",
        (iso,),
    )
    dates = [ymd_iso(r.get("trade_date")) for r in date_rows]
    dates = [d for d in dates if d]
    if not dates:
        return None, f"market_daily_kline {iso} 无交易日列表"
    start = dates[-1]
    rows = _query_long(
        """
        SELECT k.instrument_id, k.trade_date, k.close
        FROM market_daily_kline k
        JOIN core_instruments i ON i.id = k.instrument_id
        WHERE k.trade_date >= ? AND k.trade_date <= ?
          AND i.market IN ('SH','SZ','BJ')
          AND (i.is_index = 0 OR i.is_index IS NULL)
          AND k.close IS NOT NULL
        ORDER BY k.instrument_id, k.trade_date
        """,
        (start, iso),
    )
    if not rows:
        return None, f"market_daily_kline {iso} 无 A 股日线"
    by: dict[Any, list[tuple[str, float]]] = {}
    for r in rows:
        iid = r.get("instrument_id")
        td = ymd_iso(r.get("trade_date"))
        cl = _f(r.get("close"))
        if iid is None or not td or cl is None:
            continue
        by.setdefault(iid, []).append((td, cl))
    n = above20 = n_ma20 = 0
    nh20 = nl20 = nh60 = nl60 = nh250 = nl250 = 0
    short_hist = 0
    for series in by.values():
        series.sort(key=lambda x: x[0])
        if series[-1][0] != iso:
            continue
        closes = [x[1] for x in series]
        last = closes[-1]
        n += 1
        w20 = closes[-20:] if len(closes) >= 20 else None
        w60 = closes[-60:] if len(closes) >= 60 else None
        w250 = closes[-250:] if len(closes) >= 250 else None
        if w20:
            n_ma20 += 1
            ma20 = sum(w20) / len(w20)
            if last > ma20:
                above20 += 1
            if last >= max(w20) - 1e-9:
                nh20 += 1
            if last <= min(w20) + 1e-9:
                nl20 += 1
        if w60:
            if last >= max(w60) - 1e-9:
                nh60 += 1
            if last <= min(w60) + 1e-9:
                nl60 += 1
        if w250:
            if last >= max(w250) - 1e-9:
                nh250 += 1
            if last <= min(w250) + 1e-9:
                nl250 += 1
        else:
            short_hist += 1
    if n <= 0:
        return None, f"market_daily_kline {iso} 无当日收盘"
    if short_hist:
        notes.append(f"250 日窗口不足的标的 {short_hist} 只不计入 250 日新高新低（本地约 {len(dates)} 个交易日）")
    return {
        "trade_date": iso,
        "breadth20": round(above20 / n_ma20, 4) if n_ma20 else None,
        "new_high20": nh20,
        "new_low20": nl20,
        "new_high60": nh60,
        "new_low60": nl60,
        "new_high250": nh250,
        "new_low250": nl250,
        "sample": n,
        "notes": notes,
    }, None


# ---------------------------------------------------------------------------
# 温度计 / 摘要
# ---------------------------------------------------------------------------

def _sentiment_score() -> tuple[float | None, str | None, str | None]:
    data, err = fetch_json("/api/v1/sentiment/analysis", timeout=8.0)
    if err or not isinstance(data, dict):
        return None, None, err or "情绪分析无数据"
    score = _f(data.get("composite_score"))
    if score is None:
        return None, data.get("level"), "情绪 composite_score 空"
    if score < 0:
        score = 0.0
    if score > 100:
        score = 100.0
    return score, data.get("level"), None


def _up_down_score(up: int | None, down: int | None) -> float | None:
    if up is None or down is None:
        return None
    denom = up + down
    if denom <= 0:
        return None
    return _clip(up / denom * 100.0)


def _limit_up_score(n: int | None) -> float | None:
    if n is None:
        return None
    return _clip(n / LIMIT_UP_SCALE * 100.0)


def _amount_score(amount: float | None, ma20: float | None) -> float | None:
    if amount is None or ma20 in (None, 0):
        return None
    ratio = amount / ma20
    return _clip(50.0 + (ratio - 1.0) * 50.0)


def _hsgt_score(net_yi: float | None) -> float | None:
    if net_yi is None:
        return None
    return _clip(50.0 + net_yi / HSGT_SCALE_YI * 50.0)


def compute_thermometer(
    *,
    sentiment: float | None,
    up: int | None,
    down: int | None,
    limit_up: int | None,
    amount: float | None,
    amount_avg20: float | None,
    hsgt_net: float | None,
) -> dict[str, Any]:
    raw = {
        "sentiment": sentiment,
        "up_down": _up_down_score(up, down),
        "limit_up": _limit_up_score(limit_up),
        "amount": _amount_score(amount, amount_avg20),
        "hsgt": _hsgt_score(hsgt_net),
    }
    used: dict[str, float] = {}
    missing: list[str] = []
    for k, w in THERMOMETER_WEIGHTS.items():
        if raw[k] is None:
            missing.append(k)
        else:
            used[k] = w
    factors = []
    score = None
    renorm = False
    if used:
        total_w = sum(used.values())
        renorm = bool(missing)
        acc = 0.0
        for k, w in THERMOMETER_WEIGHTS.items():
            w_used = used.get(k)
            w_eff = (w_used / total_w) if w_used is not None else None
            contrib = (raw[k] * w_eff) if (raw[k] is not None and w_eff) else None
            if contrib is not None:
                acc += contrib
            factors.append(
                {
                    "key": k,
                    "label": {
                        "sentiment": "情绪分",
                        "up_down": "涨跌比",
                        "limit_up": "涨停家数",
                        "amount": "成交额/20日均",
                        "hsgt": "北向净流入",
                    }[k],
                    "weight": w,
                    "weight_used": _round(w_eff, 4) if w_eff is not None else None,
                    "raw": _round(raw[k], 2),
                    "contrib": _round(contrib, 2),
                }
            )
        score = _round(_clip(acc), 1)
    else:
        for k, w in THERMOMETER_WEIGHTS.items():
            factors.append(
                {
                    "key": k,
                    "label": k,
                    "weight": w,
                    "weight_used": None,
                    "raw": None,
                    "contrib": None,
                }
            )
    note_parts = []
    if missing:
        note_parts.append(
            "温度计缺项 "
            + ",".join(missing)
            + "，已按剩余权重重归一"
        )
    level = thermometer_level(score)
    return {
        "score": score,
        "level": level,
        "factors": factors,
        "renormalized": renorm,
        "missing": missing,
        "rules": {
            "sentiment": "composite_score 原值 0-100，权重 30%",
            "up_down": "上涨/(上涨+下跌)*100，权重 20%",
            "limit_up": f"min(100, 涨停家数/{int(LIMIT_UP_SCALE)}*100)，权重 20%",
            "amount": "50+(成交额/20日均-1)*50，夹到 0-100，权重 15%；20 日均不含当日且至少 5 日",
            "hsgt": f"50+北向净流入亿/{int(HSGT_SCALE_YI)}*50，夹到 0-100，权重 15%",
            "missing": "缺项按剩余权重重归一，不伪造",
        },
        "note": "；".join(note_parts) if note_parts else None,
    }


def thermometer_level(score: float | None) -> str | None:
    if score is None:
        return None
    if score < 30:
        return "冰点"
    if score < 45:
        return "偏冷"
    if score < 55:
        return "中性"
    if score < 70:
        return "偏热"
    return "过热"


def build_summary(
    *,
    index_name: str | None,
    index_pct: float | None,
    amount: float | None,
    amount_avg20: float | None,
    hsgt_net: float | None,
    thermo: dict[str, Any],
    up: int | None,
    down: int | None,
    breadth20: float | None,
) -> str:
    parts: list[str] = []
    if index_pct is None:
        parts.append("今日指数涨跌暂缺")
    else:
        if index_pct > 0.5:
            direction = "偏多"
        elif index_pct < -0.5:
            direction = "偏空"
        else:
            direction = "震荡"
        name = index_name or "上证"
        sign = "+" if index_pct > 0 else ""
        parts.append(f"今日{direction}（{name}{sign}{index_pct:.2f}%）")
    if amount is not None:
        if amount_avg20:
            ratio = amount / amount_avg20
            parts.append(f"两市成交{amount:.0f}亿（约20日均{ratio:.2f}倍）")
        else:
            parts.append(f"两市成交{amount:.0f}亿（20日均不足，未对比）")
    if hsgt_net is not None:
        sign = "+" if hsgt_net > 0 else ""
        parts.append(f"北向{sign}{hsgt_net:.1f}亿")
    level = thermo.get("level")
    score = thermo.get("score")
    if level and score is not None:
        parts.append(f"情绪{level}（温度计{score:.0f}）")
    elif level:
        parts.append(f"情绪{level}")
    if up is not None and down is not None:
        parts.append(f"涨{up}/跌{down}")
    if breadth20 is not None:
        parts.append(f"站上20日均线{breadth20 * 100:.1f}%")
    text = "，".join(parts) + "。"
    if len(text) < 100:
        extra = (
            "口径：温度计=情绪30%+涨跌比20%+涨停20%+量能15%+北向15%，"
            "缺项重归一；数据未到项已留空。"
        )
        text = text.rstrip("。") + "。" + extra
    return text[:200]


# ---------------------------------------------------------------------------
# 实时指数 / 北向 / 10Y
# ---------------------------------------------------------------------------

def fetch_index_quotes() -> tuple[list[dict[str, Any]], str | None]:
    data, err = fetch_json(
        "/api/v1/realtime/quotes",
        {"symbols": REALTIME_SYMBOLS},
        timeout=8.0,
    )
    if err or not isinstance(data, dict):
        return [], err or "实时指数无数据"
    items = data.get("items") or []
    if not isinstance(items, list):
        return [], "实时指数 items 非列表"
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sym = str(it.get("symbol") or "")
        meta = INDEX_BY_SYMBOL.get(sym) or {}
        out.append(
            {
                "ts_code": meta.get("ts_code"),
                "symbol": sym,
                "name": it.get("name") or meta.get("name"),
                "last": _round(it.get("last"), 2),
                "change": _round(it.get("change"), 2),
                "pct_chg": _round(it.get("change_percent"), 2),
                "prev_close": _round(it.get("prev_close"), 2),
                "time": it.get("time"),
            }
        )
    if not out:
        return [], "实时指数空"
    return out, None


def fetch_hsgt_net() -> tuple[dict[str, Any] | None, str | None]:
    data, err = fetch_json("/api/v1/realtime/hsgt/intraday", timeout=8.0)
    notes: list[str] = []
    if err:
        notes.append(err)
        data = None
    north = None
    payload: dict[str, Any] = {}
    if isinstance(data, dict) and data.get("success") is not False:
        north = _f(data.get("north_money_yi"))
        status = (data.get("_status") or {}) if isinstance(data.get("_status"), dict) else {}
        after = str(status.get("hk2sh_status") or "") == "3"
        if after or north in (None, 0):
            notes.append("intraday 盘后/归零，改走 /realtime/hsgt 日频")
            stale_zero = after or north == 0
            day, err2 = fetch_json("/api/v1/realtime/hsgt", timeout=10.0)
            if err2:
                notes.append(err2)
                if stale_zero:
                    north = None
            elif isinstance(day, dict):
                if day.get("success") is False:
                    notes.append(str(day.get("error") or "realtime/hsgt 失败")[:180])
                    if stale_zero:
                        north = None
                else:
                    picked = _pick_hsgt_north(day)
                    if picked is not None:
                        north = picked
                    elif stale_zero:
                        north = None
                    payload["daily"] = _hsgt_daily_view(day)
        payload.update(
            {
                "north_money_yi": _round(north, 2),
                "south_money_yi": _round(data.get("south_money_yi"), 2),
                "hgt_yi": _round(data.get("hgt_yi"), 2),
                "sgt_yi": _round(data.get("sgt_yi"), 2),
                "ggt_sh_yi": _round(data.get("ggt_sh_yi"), 2),
                "ggt_sz_yi": _round(data.get("ggt_sz_yi"), 2),
                "trade_date": ymd_iso(data.get("trade_date")),
                "source": data.get("source"),
            }
        )
    if north is None:
        day, err2 = fetch_json("/api/v1/realtime/hsgt", timeout=10.0)
        if not err2 and isinstance(day, dict):
            north = _pick_hsgt_north(day)
            payload = _hsgt_daily_view(day)
            payload["north_money_yi"] = _round(north, 2)
        elif err2:
            notes.append(err2)
    if north is None and not payload:
        return None, "；".join(notes) or "北向无数据"
    payload["north_money_yi"] = _round(north, 2) if north is not None else payload.get("north_money_yi")
    if notes:
        payload["note"] = "；".join(notes)
    return payload, None


def _pick_hsgt_north(day: dict[str, Any]) -> float | None:
    for k in ("north_money_yi", "north_net", "northbound", "hgt_sgt_net"):
        v = _f(day.get(k))
        if v is not None:
            return v
    items = day.get("items") or day.get("data") or []
    if isinstance(items, list):
        total = 0.0
        hit = False
        for it in items:
            if not isinstance(it, dict):
                continue
            typ = str(it.get("mutual_type") or it.get("type") or it.get("name") or "")
            net = _f(it.get("net") or it.get("north_money_yi") or it.get("NET_DEAL_AMT") or it.get("net_deal_amt"))
            if net is None:
                continue
            if "001" in typ or "004" in typ or "北" in typ or "沪股通" in typ or "深股通" in typ:
                total += net
                hit = True
        if hit:
            return total
    return None


def _hsgt_daily_view(day: dict[str, Any]) -> dict[str, Any]:
    return {
        "trade_date": ymd_iso(day.get("trade_date") or day.get("date")),
        "source": day.get("source") or "realtime/hsgt",
        "raw_keys": list(day.keys())[:12],
    }


def fetch_cn_10y() -> tuple[float | None, str | None]:
    row = _query_one(
        "SELECT trade_date, cn_10y FROM bond_curve_daily "
        "WHERE cn_10y IS NOT NULL ORDER BY trade_date DESC LIMIT 1"
    )
    if row and _f(row.get("cn_10y")) is not None:
        return _round(row.get("cn_10y"), 4), ymd_iso(row.get("trade_date"))
    return None, None


def fetch_margin(trade_date: str) -> tuple[dict[str, Any] | None, str | None]:
    compact = ymd_compact(trade_date)
    items, err = fetch_tushare(
        "/api/v1/tushare/flow/margin",
        {"trade_date": compact, "limit": 20},
        timeout=20.0,
    )
    if err:
        return None, err
    if not items:
        # 当日可能未出，回退最近 5 日
        for back in range(1, 6):
            d = datetime.strptime(ymd_iso(trade_date), "%Y-%m-%d").date() - timedelta(days=back)
            items, err = fetch_tushare(
                "/api/v1/tushare/flow/margin",
                {"trade_date": d.strftime("%Y%m%d"), "limit": 20},
                timeout=20.0,
            )
            if items:
                compact = d.strftime("%Y%m%d")
                break
        if not items:
            return None, err or f"两融 {compact} 空"
    rzye = rqye = rzmre = 0.0
    for it in items:
        if not isinstance(it, dict):
            continue
        rzye += _f(it.get("rzye")) or 0.0
        rqye += _f(it.get("rqye")) or 0.0
        rzmre += _f(it.get("rzmre")) or 0.0
    # tushare margin 余额单位：元 → 亿
    return {
        "trade_date": ymd_iso(compact),
        "rzye_yi": _round(rzye / 1e8, 2),
        "rqye_yi": _round(rqye / 1e8, 2),
        "rzmre_yi": _round(rzmre / 1e8, 2),
        "exchanges": len(items),
        "note": "tushare margin 按交易所汇总，余额单位元÷1e8=亿",
    }, None


def _pctile(values: list[float], x: float) -> float | None:
    """当前值在历史样本中的百分位（0-100）。越高=当前值越大。"""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    i = bisect.bisect_right(vals, x)
    return round(i / len(vals) * 100.0, 1)


def valuation_level(pctile: float | None) -> str | None:
    if pctile is None:
        return None
    if pctile < 20:
        return "低"
    if pctile < 40:
        return "中低"
    if pctile < 60:
        return "中"
    if pctile < 80:
        return "中高"
    return "高"


# ---------------------------------------------------------------------------
# 宽度兜底（端点内，不回写）
# ---------------------------------------------------------------------------

def _breadth_or_live(trade_date: str | None) -> tuple[dict[str, Any] | None, list[str]]:
    notes: list[str] = []
    row = read_breadth(trade_date) if trade_date else None
    if not row:
        row = read_latest_breadth()
        if row:
            notes.append(f"宽度表当日缺，改用 {row.get('trade_date')}")
    if row and row.get("up_count") is not None:
        return row, notes
    td = trade_date or (row.get("trade_date") if row else None)
    if not td:
        td, n2 = resolve_trade_date()
        notes.extend(n2)
    if not td:
        return row, notes
    live, err = aggregate_daily_breadth(td)
    if err:
        notes.append(f"tushare daily 兜底失败：{err}")
        return row, notes
    notes.append("涨跌家数/成交额来自 tushare daily 实时兜底，未回写")
    if row:
        merged = dict(row)
        for k, v in live.items():
            if k != "sample":
                merged[k] = v
        return merged, notes
    return live, notes


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------

def build_overview() -> dict[str, Any]:
    notes: list[str] = []
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    quotes, qerr = fetch_index_quotes()
    if qerr:
        notes.append(qerr)
    breadth, bn = _breadth_or_live(trade_date)
    notes.extend(bn)
    if breadth and breadth.get("trade_date"):
        trade_date = ymd_iso(breadth.get("trade_date")) or trade_date

    limit_up = _i(breadth.get("limit_up")) if breadth else None
    limit_down = _i(breadth.get("limit_down")) if breadth else None
    if limit_up is None and trade_date:
        counts, ln = fetch_limit_counts(trade_date)
        notes.extend(ln)
        limit_up = counts.get("limit_up")
        limit_down = counts.get("limit_down")

    hsgt, herr = fetch_hsgt_net()
    if herr:
        notes.append(herr)
    hsgt_net = _f((hsgt or {}).get("north_money_yi"))

    margin, merr = fetch_margin(trade_date) if trade_date else (None, "无交易日，两融未查")
    if merr:
        notes.append(merr)

    amount = _f((breadth or {}).get("amount_total"))
    avg20 = amount_ma20(trade_date)
    if avg20 is None:
        notes.append("成交额 20 日均不足 5 日，温度计量能因子缺省")

    sent_score, sent_level, serr = _sentiment_score()
    if serr:
        notes.append(serr)

    up = _i((breadth or {}).get("up_count"))
    down = _i((breadth or {}).get("down_count"))
    thermo = compute_thermometer(
        sentiment=sent_score,
        up=up,
        down=down,
        limit_up=limit_up,
        amount=amount,
        amount_avg20=avg20,
        hsgt_net=hsgt_net,
    )
    if thermo.get("note"):
        notes.append(thermo["note"])

    sh = next((x for x in quotes if x.get("ts_code") == "000001.SH"), None)
    summary = build_summary(
        index_name=(sh or {}).get("name") or "上证指数",
        index_pct=_f((sh or {}).get("pct_chg")),
        amount=amount,
        amount_avg20=avg20,
        hsgt_net=hsgt_net,
        thermo=thermo,
        up=up,
        down=down,
        breadth20=_f((breadth or {}).get("breadth20")),
    )
    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "indices": quotes,
        "breadth": {
            "up_count": up,
            "down_count": down,
            "flat_count": _i((breadth or {}).get("flat_count")),
            "limit_up": limit_up,
            "limit_down": limit_down,
            "amount_total": _round(amount, 2),
            "amount_avg20": _round(avg20, 2),
            "breadth20": _round((breadth or {}).get("breadth20"), 4) if breadth else None,
        },
        "hsgt": hsgt,
        "margin": margin,
        "thermometer": thermo,
        "sentiment_level": sent_level,
        "summary": summary,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_indices() -> dict[str, Any]:
    notes: list[str] = []
    quotes, qerr = fetch_index_quotes()
    if qerr:
        notes.append(qerr)
    quote_map = {q.get("ts_code"): q for q in quotes if q.get("ts_code")}
    y10, y10_date = fetch_cn_10y()
    if y10 is None:
        notes.append("10Y 国债缺失，风险溢价未算")
    rows = []
    for meta in INDEX_UNIVERSE:
        ts = meta["ts_code"]
        hist = _query_all(
            "SELECT trade_date, pe, pe_ttm, pb FROM index_valuation_daily "
            "WHERE ts_code = ? ORDER BY trade_date ASC",
            (ts,),
        )
        if not hist:
            notes.append(f"{ts} 估值日线空")
        pe_hist = [_f(r.get("pe_ttm")) or _f(r.get("pe")) for r in hist]
        pe_hist = [v for v in pe_hist if v is not None and v > 0]
        pb_hist = [_f(r.get("pb")) for r in hist]
        pb_hist = [v for v in pb_hist if v is not None and v > 0]
        latest = hist[-1] if hist else {}
        pe = _f(latest.get("pe"))
        pe_ttm = _f(latest.get("pe_ttm"))
        pb = _f(latest.get("pb"))
        pe_for_pct = pe_ttm if pe_ttm and pe_ttm > 0 else pe
        pe_pctile = _pctile(pe_hist, pe_for_pct) if pe_for_pct else None
        pb_pctile = _pctile(pb_hist, pb) if pb else None
        rp = None
        ey = None
        if pe_ttm and pe_ttm > 0:
            ey = _round(100.0 / pe_ttm, 2)
            if y10 is not None:
                rp = _round(ey - y10, 2)
        cutoff = (today_bj() - timedelta(days=365)).isoformat()
        points = []
        for r in hist:
            td = ymd_iso(r.get("trade_date"))
            if not td or td < cutoff:
                continue
            val = _f(r.get("pe_ttm")) or _f(r.get("pe"))
            if val is None:
                continue
            points.append({"date": td, "pe": _round(val, 2)})
        q = quote_map.get(ts) or {}
        rows.append(
            {
                "ts_code": ts,
                "name": meta["name"],
                "last": q.get("last"),
                "pct_chg": q.get("pct_chg"),
                "pe": _round(pe, 2),
                "pe_ttm": _round(pe_ttm, 2),
                "pb": _round(pb, 2),
                "pe_pctile": pe_pctile,
                "pb_pctile": pb_pctile,
                "valuation_level": valuation_level(pe_pctile),
                "earnings_yield_pct": ey,
                "cn_10y_pct": y10,
                "risk_premium_pct": rp,
                "hist_n": len(pe_hist),
                "val_date": ymd_iso(latest.get("trade_date")) if latest else None,
                "points": points,
            }
        )
    return {
        "success": True,
        "as_of": now_iso(),
        "cn_10y": {"value": y10, "date": y10_date},
        "items": rows,
        "rules": {
            "pctile": "当前 PE_TTM（缺则 PE）在近 3 年日线中的百分位 = count(hist<=x)/n*100",
            "level": "<20 低 / 20-40 中低 / 40-60 中 / 60-80 中高 / >80 高",
            "risk_premium": "100/pe_ttm − 10Y国债（百分点）；10Y 来自 bond_curve_daily.cn_10y",
        },
        "note": "；".join([x for x in notes if x]) or None,
    }


def _sw_l1_codes() -> tuple[set[str], str | None]:
    items, err = fetch_tushare(
        "/api/v1/tushare/index/classify",
        {"level": "L1", "src": "SW2021", "limit": 200},
        timeout=15.0,
    )
    codes: set[str] = set()
    if not err:
        for it in items:
            if not isinstance(it, dict):
                continue
            c = it.get("index_code") or it.get("ts_code") or it.get("code")
            if c:
                c = str(c).strip()
                if not c.endswith(".SI"):
                    c = f"{c}.SI" if "." not in c else c
                codes.add(c)
    if len(codes) >= 20:
        return codes, None
    return set(SW_L1_FALLBACK), err or "申万一分类不足，改用内置 31 行业"


def build_sectors() -> dict[str, Any]:
    notes: list[str] = []
    latest = _query_one("SELECT MAX(trade_date) AS d FROM mirror_sw_sector_daily")
    raw_date = str((latest or {}).get("d") or "").strip()
    sector_date = ymd_iso(raw_date)
    today = today_bj().isoformat()
    if not raw_date:
        notes.append("mirror_sw_sector_daily 空")
        return {
            "success": True,
            "as_of": now_iso(),
            "sector_date": None,
            "top10": [],
            "bottom10": [],
            "note": "；".join(notes),
        }
    if sector_date and sector_date < today:
        notes.append(f"行业数据截至 {sector_date}（当日 {today} 尚未入库）")
    l1, l1err = _sw_l1_codes()
    if l1err:
        notes.append(l1err)
    date_keys = tuple({x for x in (raw_date, sector_date, ymd_compact(raw_date)) if x})
    placeholders = ",".join(["?"] * len(l1))
    date_ph = ",".join(["?"] * len(date_keys))
    rows = _query_all(
        f"SELECT ts_code, name, trade_date, pct_change, change, "
        f"amount, pe, pb, close FROM mirror_sw_sector_daily "
        f"WHERE trade_date IN ({date_ph}) AND ts_code IN ({placeholders})",
        (*date_keys, *sorted(l1)),
    )
    if not rows:
        rows = _query_all(
            f"SELECT ts_code, name, trade_date, pct_change, change, "
            f"amount, pe, pb, close FROM mirror_sw_sector_daily "
            f"WHERE trade_date IN ({date_ph})",
            date_keys,
        )
        notes.append("按 L1 代码未命中，回退该日全表（可能含 L2/L3）")
    hist_start_iso = (today_bj() - timedelta(days=366 * 3)).isoformat()
    hist_start_c = hist_start_iso.replace("-", "")
    hist = _query_all(
        f"SELECT ts_code, pe, pb FROM mirror_sw_sector_daily "
        f"WHERE ts_code IN ({placeholders}) AND (trade_date >= ? OR trade_date >= ?)",
        (*sorted(l1), hist_start_iso, hist_start_c),
    )
    pe_map: dict[str, list[float]] = {}
    pb_map: dict[str, list[float]] = {}
    for r in hist:
        ts = str(r.get("ts_code") or "")
        pe = _f(r.get("pe"))
        pb = _f(r.get("pb"))
        if pe and pe > 0:
            pe_map.setdefault(ts, []).append(pe)
        if pb and pb > 0:
            pb_map.setdefault(ts, []).append(pb)

    def _pct_of(r: dict[str, Any]) -> float | None:
        return _f(r.get("pct_change") if r.get("pct_change") is not None else r.get("change"))

    items = []
    for r in rows:
        ts = str(r.get("ts_code") or "")
        pe = _f(r.get("pe"))
        pb = _f(r.get("pb"))
        items.append(
            {
                "ts_code": ts,
                "name": r.get("name"),
                "pct_chg": _round(_pct_of(r), 2),
                "amount": _round(r.get("amount"), 2),
                "pe": _round(pe, 2),
                "pb": _round(pb, 2),
                "pe_pctile": _pctile(pe_map.get(ts) or [], pe) if pe else None,
                "pb_pctile": _pctile(pb_map.get(ts) or [], pb) if pb else None,
                "close": _round(r.get("close"), 2),
            }
        )
    ranked = [x for x in items if x.get("pct_chg") is not None]
    ranked.sort(key=lambda x: x["pct_chg"], reverse=True)
    notes.append("行业 PE/PB 分位按 mirror_sw_sector_daily 近 3 年自身历史；未调用 industry-valuation 成分股聚合（过重）")
    return {
        "success": True,
        "as_of": now_iso(),
        "sector_date": sector_date,
        "count": len(items),
        "top10": ranked[:10],
        "bottom10": list(reversed(ranked[-10:])) if ranked else [],
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_flows() -> dict[str, Any]:
    notes: list[str] = ["主力资金市场级排行暂缺（东财直连受限），个股级走 ASPD"]
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    hsgt, herr = fetch_hsgt_net()
    if herr:
        notes.append(herr)
        hsgt = None
    top10 = None
    if trade_date:
        items, err = fetch_tushare(
            "/api/v1/tushare/flow/hsgt/top10",
            {"trade_date": ymd_compact(trade_date), "limit": 20},
            timeout=20.0,
        )
        if err:
            notes.append(err)
        elif items:
            top10 = [
                {
                    "ts_code": it.get("ts_code"),
                    "name": it.get("name"),
                    "close": _round(it.get("close"), 2),
                    "pct_chg": _round(it.get("pct_change") if it.get("pct_change") is not None else it.get("pct_chg"), 2),
                    "net_amount": _round(it.get("net_amount"), 2),
                    "amount": _round(it.get("amount"), 2),
                    "market_type": it.get("market_type"),
                }
                for it in items[:10]
                if isinstance(it, dict)
            ]
        else:
            notes.append("北向十大成交空")
    margin, merr = fetch_margin(trade_date) if trade_date else (None, "无交易日")
    if merr:
        notes.append(merr)
        margin = None

    dt_date = None
    drow = _query_one("SELECT MAX(trade_date) AS d FROM flow_dragon_tiger")
    if drow:
        dt_date = ymd_iso(drow.get("d"))
    dragon = []
    if dt_date:
        dragon = _query_all(
            "SELECT i.symbol AS ts_code, i.name, t.trade_date, "
            "SUM(t.buy_amt) AS buy_amt, SUM(t.sell_amt) AS sell_amt, "
            "SUM(t.net_buy) AS net_buy "
            "FROM flow_dragon_tiger t "
            "JOIN core_instruments i ON i.id = t.instrument_id "
            "WHERE t.trade_date = ? "
            "GROUP BY i.symbol, i.name, t.trade_date "
            "ORDER BY net_buy DESC LIMIT 10",
            (dt_date,),
        )
        for r in dragon:
            r["buy_amt"] = _round(r.get("buy_amt"), 2)
            r["sell_amt"] = _round(r.get("sell_amt"), 2)
            r["net_buy"] = _round(r.get("net_buy"), 2)
            r["trade_date"] = ymd_iso(r.get("trade_date"))
        if dt_date != trade_date:
            notes.append(f"龙虎榜截至 {dt_date}")
    else:
        notes.append("flow_dragon_tiger 空")

    blocks = []
    if trade_date:
        items, err = fetch_tushare(
            "/api/v1/tushare/flow/block-trade",
            {"trade_date": ymd_compact(trade_date), "limit": 200},
            timeout=20.0,
        )
        if err:
            notes.append(err)
        elif items:
            scored = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                scored.append(
                    {
                        "ts_code": it.get("ts_code"),
                        "name": it.get("name"),
                        "price": _round(it.get("price"), 2),
                        "amount": _round(it.get("amount"), 2),
                        "vol": _round(it.get("vol"), 2),
                        "buyer": it.get("buyer"),
                        "seller": it.get("seller"),
                    }
                )
            scored.sort(key=lambda x: x.get("amount") or 0, reverse=True)
            blocks = scored[:10]
        else:
            notes.append("大宗当日空")

    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "hsgt": hsgt,
        "hsgt_top10": top10,
        "margin": margin,
        "dragon_tiger": {"trade_date": dt_date, "items": dragon},
        "block_trade": blocks,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_sentiment() -> dict[str, Any]:
    notes: list[str] = []
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    counts, ln = fetch_limit_counts(trade_date) if trade_date else ({}, ["无交易日"])
    notes.extend(ln)
    ladder: dict[str, Any] = {"dist": [], "top": []}
    if trade_date:
        items, err = fetch_tushare(
            "/api/v1/tushare/stock/limit/step",
            {"trade_date": ymd_compact(trade_date), "nums": "2,3,4,5,6,7,8,9,10", "limit": 2000},
            timeout=30.0,
        )
        if err:
            notes.append(err)
        else:
            dist: dict[int, int] = {}
            rows = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                n = _i(it.get("nums"))
                if n is None:
                    continue
                dist[n] = dist.get(n, 0) + 1
                rows.append(
                    {
                        "ts_code": it.get("ts_code"),
                        "name": it.get("name"),
                        "nums": n,
                    }
                )
            ladder["dist"] = [
                {"nums": k, "count": dist[k]} for k in sorted(dist.keys())
            ]
            rows.sort(key=lambda x: x.get("nums") or 0, reverse=True)
            ladder["top"] = rows[:5]
            ladder["highest"] = rows[0]["nums"] if rows else None
    cpt = []
    if trade_date:
        items, err = fetch_tushare(
            "/api/v1/tushare/stock/limit/cpt",
            {"trade_date": ymd_compact(trade_date), "limit": 20},
            timeout=20.0,
        )
        if err:
            notes.append(err)
        else:
            cpt = [
                {
                    "ts_code": it.get("ts_code"),
                    "name": it.get("name"),
                    "days": _i(it.get("days")),
                    "up_stat": it.get("up_stat"),
                    "cons_nums": _i(it.get("cons_nums")),
                    "up_nums": _i(it.get("up_nums")),
                }
                for it in items[:10]
                if isinstance(it, dict)
            ]
    breadth, bn = _breadth_or_live(trade_date)
    notes.extend(bn)
    amount = _f((breadth or {}).get("amount_total"))
    avg20 = amount_ma20(trade_date or (breadth or {}).get("trade_date"))
    hsgt, herr = fetch_hsgt_net()
    if herr:
        notes.append(herr)
    sent_score, sent_level, serr = _sentiment_score()
    if serr:
        notes.append(serr)
    thermo = compute_thermometer(
        sentiment=sent_score,
        up=_i((breadth or {}).get("up_count")),
        down=_i((breadth or {}).get("down_count")),
        limit_up=counts.get("limit_up"),
        amount=amount,
        amount_avg20=avg20,
        hsgt_net=_f((hsgt or {}).get("north_money_yi")),
    )
    if thermo.get("note"):
        notes.append(thermo["note"])
    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "limit": {
            "up": counts.get("limit_up"),
            "down": counts.get("limit_down"),
            "zha": counts.get("limit_z"),
        },
        "ladder": ladder,
        "strongest_boards": cpt,
        "breadth": {
            "up_count": _i((breadth or {}).get("up_count")),
            "down_count": _i((breadth or {}).get("down_count")),
            "flat_count": _i((breadth or {}).get("flat_count")),
            "amount_total": _round(amount, 2),
            "breadth20": _round((breadth or {}).get("breadth20"), 4) if breadth else None,
            "new_high20": _i((breadth or {}).get("new_high20")),
            "new_low20": _i((breadth or {}).get("new_low20")),
            "new_high60": _i((breadth or {}).get("new_high60")),
            "new_low60": _i((breadth or {}).get("new_low60")),
            "new_high250": _i((breadth or {}).get("new_high250")),
            "new_low250": _i((breadth or {}).get("new_low250")),
        },
        "thermometer": thermo,
        "sentiment_level": sent_level,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_news() -> dict[str, Any]:
    notes: list[str] = []
    flash = _query_all(
        "SELECT title, summary, create_time FROM text_news_flash "
        "ORDER BY create_time DESC LIMIT 10"
    )
    anns = _query_all(
        "SELECT title, type, publish_date, url FROM text_announcement "
        "ORDER BY publish_date DESC, id DESC LIMIT 10"
    )
    reports = _query_all(
        "SELECT title, institution, rating, author, publish_date "
        "FROM text_research_report ORDER BY publish_date DESC, id DESC LIMIT 10"
    )
    if not flash:
        notes.append("快讯空")
    if not anns:
        notes.append("公告空")
    if not reports:
        notes.append("研报空")

    def _ts(v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%d %H:%M:%S")
        s = str(v)
        return s[:19] if len(s) >= 19 else s

    return {
        "success": True,
        "as_of": now_iso(),
        "flash": [
            {"title": r.get("title"), "summary": r.get("summary"), "time": _ts(r.get("create_time"))}
            for r in flash
        ],
        "announcements": [
            {
                "title": r.get("title"),
                "type": r.get("type"),
                "date": ymd_iso(r.get("publish_date")),
                "url": r.get("url"),
            }
            for r in anns
        ],
        "research": [
            {
                "title": r.get("title"),
                "institution": r.get("institution"),
                "rating": r.get("rating"),
                "author": r.get("author"),
                "date": ymd_iso(r.get("publish_date")),
            }
            for r in reports
        ],
        "note": "；".join(notes) or None,
    }


def build_endpoint(endpoint: str) -> dict[str, Any]:
    mapping = {
        "overview": build_overview,
        "indices": build_indices,
        "sectors": build_sectors,
        "flows": build_flows,
        "sentiment": build_sentiment,
        "news": build_news,
    }
    fn = mapping.get(endpoint)
    if not fn:
        return {"success": False, "note": f"未知 endpoint={endpoint}"}
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        log.exception("build_endpoint fail ep=%s", endpoint)
        return {"success": False, "error": str(exc)[:300], "note": "聚合失败，未伪造数据"}


def payload_row_hint(endpoint: str, data: dict[str, Any]) -> int:
    if not isinstance(data, dict):
        return 0
    if endpoint == "overview":
        return len(data.get("indices") or [])
    if endpoint == "indices":
        return len(data.get("items") or [])
    if endpoint == "sectors":
        return int(data.get("count") or 0)
    if endpoint == "flows":
        return len((data.get("hsgt_top10") or [])) + len((data.get("block_trade") or []))
    if endpoint == "sentiment":
        lim = data.get("limit") or {}
        return int(lim.get("up") or 0)
    if endpoint == "news":
        return len(data.get("flash") or []) + len(data.get("announcements") or []) + len(data.get("research") or [])
    return 0
