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

ENDPOINTS = (
    "overview",
    "indices",
    "sectors",
    "flows",
    "sentiment",
    "news",
    "screener",
    "dragon_tiger",
    "valuation_risk",
    "supply_demand",
    "insights",
    "ai_daily_brief",
    "ai_limit_review",
    "ai_rotation_map",
    "ai_sentiment_cycle",
)

# 三节点日报的独立快照 key：crawl 写入，不进收盘 15 键，避免 close 轮次误写。
BRIEF_SNAPSHOT_KEYS = (
    "ai_daily_brief_preview",
    "ai_daily_brief_evening",
)
SNAPSHOT_READ_KEYS = ENDPOINTS + BRIEF_SNAPSHOT_KEYS

AI_BRIEF_LLM_TIMEOUT_DEFAULT = 5.0
AI_BRIEF_LLM_MAX_TOKENS_DEFAULT = 400

# 申万一（SW2021）中文名，与 core_industry_classification / 前端下拉一致
SW_L1_NAMES: tuple[str, ...] = (
    "农林牧渔", "基础化工", "钢铁", "有色金属", "电子", "汽车",
    "家用电器", "食品饮料", "纺织服饰", "轻工制造", "医药生物",
    "公用事业", "交通运输", "房地产", "商贸零售", "社会服务",
    "银行", "非银金融", "综合", "建筑材料", "建筑装饰", "电力设备",
    "机械设备", "国防军工", "计算机", "传媒", "通信", "煤炭",
    "石油石化", "环保", "美容护理",
)

# tushare daily_basic.total_mv 单位：万元；1 亿 = 10000 万元
MV_WAN_PER_YI = 10000.0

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

# 原 5 因子按比例缩到 0.75，腾出 0.25 给指数涨跌
THERMOMETER_WEIGHTS = {
    "sentiment": 0.225,
    "up_down": 0.15,
    "limit_up": 0.15,
    "amount": 0.1125,
    "hsgt": 0.1125,
    "index": 0.25,
}
THERMOMETER_FACTOR_LABELS = {
    "sentiment": "情绪分",
    "up_down": "涨跌比",
    "limit_up": "涨停家数",
    "amount": "成交额/20日均",
    "hsgt": "北向净流入",
    "index": "指数涨跌",
}
INDEX_THERMO_CODES = ("000001.SH", "399001.SZ", "399006.SZ")
INDEX_SCALE_PCT = 2.5  # ±2.5% → 0/100
LIMIT_UP_SCALE = 80.0  # 80 家涨停 → 该因子 100
HSGT_SCALE_YI = 200.0  # ±200 亿 → 0/100，0 亿 → 50
VALUATION_FIRST_START = "20230822"
XGB_LIMIT_UP_ALIASES = {
    "涨停池": "limit_up",
    "跌停池": "limit_down",
    "炸板": "limit_up_broken",
    "limit_up_broken": "limit_up_broken",
}

# tushare daily.amount 单位：千元；1 亿 = 100000 千元
AMOUNT_QIAN_PER_YI = 100000.0

# 盘中窗口：本地周一至五 09:15–16:15（含端点）。用 datetime.now()。
INTRADAY_START_MIN = 9 * 60 + 15
INTRADAY_END_MIN = 16 * 60 + 15
TTL_INTRADAY = 15  # 行情敏感：overview / indices / sentiment / flows
TTL_INTRADAY_NEWS = 60

# 选股通池名 → 看板涨跌停键。空列表不得记 0。
XGB_POOL_KEYS = {
    "limit_up": "limit_up",
    "limit_down": "limit_down",
    "limit_z": "limit_up_broken",
}


def today_bj() -> date:
    from core.trade_date import today_bj as _f

    return _f()


def now_naive() -> datetime:
    from core.trade_date import now_naive as _f

    return _f()


def now_iso() -> str:
    from core.trade_date import now_iso as _f

    return _f()


def is_intraday_session(now: datetime | None = None) -> bool:
    from core.trade_date import is_intraday_session as _f

    return _f(now)


def session_trade_date(now: datetime | None = None) -> str:
    from core.trade_date import session_trade_date as _f

    return _f(now)


def _naive_bj(now: datetime | None = None) -> datetime:
    from core.trade_date import _naive_bj as _f

    return _f(now)


def _weekday_prev_open(d: date) -> date:
    from core.trade_date import _weekday_prev_open as _f

    return _f(d)


def _is_open_trade_date(d: date) -> bool:
    from core.trade_date import _is_open_trade_date as _f

    return _f(d)


def _prev_open_trade_date(d: date) -> str:
    from core.trade_date import _prev_open_trade_date as _f

    return _f(d)


def last_completed_trade_date(
    now: datetime | None = None, cutoff: str = "15:00"
) -> str:
    from core.trade_date import last_completed_trade_date as _f

    return _f(now, cutoff)


def _quote_data_time(quotes: list[dict[str, Any]]) -> str | None:
    for q in quotes or []:
        if not isinstance(q, dict):
            continue
        t = q.get("time")
        if t is not None and str(t).strip():
            return str(t).strip()
    return None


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


def fetch_tushare_api(api_name: str, **kwargs: Any) -> tuple[list[dict[str, Any]], str | None]:
    """直连 tushare 连接池（无 HTTP 路由的接口：new_share / stk_holdertrade / hm_detail）。"""
    try:
        from clients.tushare_client_pool import TushareSkillUnavailable
        from routes.tushare.routes_util import call as ts_call
        from routes.tushare.routes_util import df_to_records
    except Exception as exc:  # noqa: BLE001
        return [], f"tushare 客户端不可用：{str(exc)[:180]}"
    try:
        df = ts_call(api_name, **kwargs)
        rows = df_to_records(df)
        return rows if isinstance(rows, list) else [], None
    except TushareSkillUnavailable as exc:
        return [], str(exc)[:240]
    except Exception as exc:  # noqa: BLE001
        return [], f"tushare {api_name} 不可用：{str(exc)[:180]}"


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
        return v.strftime("%Y-%m-%d %H:%M:%S+08:00")
    return str(v or "")


def read_snapshot(endpoint: str, snap_date: date | None = None) -> dict[str, Any] | None:
    """读当日某端点快照。返回 {payload, fetched_at}；无行/失败返回 None。"""
    ep = (endpoint or "").strip()
    if ep not in SNAPSHOT_READ_KEYS:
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


def read_latest_snapshot(endpoint: str) -> dict[str, Any] | None:
    """最近一日快照（盘中回落昨收定稿）。返回 {payload, fetched_at, snap_date}。"""
    ep = (endpoint or "").strip()
    if ep not in SNAPSHOT_READ_KEYS:
        return None
    try:
        conn = _get_conn()
    except Exception as exc:  # noqa: BLE001
        log.warning("a_share_market_snapshot latest connect fail: %s", exc)
        return None
    try:
        row = conn.execute(
            "SELECT payload, fetched_at, snap_date FROM a_share_market_snapshot "
            "WHERE endpoint = ? ORDER BY snap_date DESC LIMIT 1",
            (ep,),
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
            "snap_date": ymd_iso(item.get("snap_date")),
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("a_share_market_snapshot latest fail endpoint=%s: %s", ep, exc)
        return None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _close_fallback(endpoint: str) -> dict[str, Any]:
    """昨收定稿：最新宽度行 + 对应端点快照字段。不伪造。"""
    snap = read_latest_snapshot(endpoint)
    payload = (snap or {}).get("payload") if snap else None
    if not isinstance(payload, dict):
        payload = {}
    br = read_latest_breadth() or {}
    snap_br = payload.get("breadth") if isinstance(payload.get("breadth"), dict) else {}
    merged = dict(snap_br)
    for k, v in br.items():
        if v is not None:
            merged[k] = v
    return {
        "payload": payload,
        "breadth": merged,
        "hsgt": payload.get("hsgt") if isinstance(payload.get("hsgt"), dict) else None,
        "snap_date": (snap or {}).get("snap_date"),
        "breadth_date": ymd_iso(br.get("trade_date")) if br else None,
    }


def fetch_tushare_latest_trade_date(
    path: str,
    *,
    extra: dict[str, Any] | None = None,
    days: int = 10,
    timeout: float = 20.0,
    limit: int = 200,
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """从本地今天往回找最近有行的交易日。返回 (items, trade_date_iso, err)。"""
    extra = extra or {}
    today = today_bj()
    last_err: str | None = None
    for back in range(0, days):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        params: dict[str, Any] = {
            "trade_date": d.strftime("%Y%m%d"),
            "limit": extra.get("limit", limit),
        }
        for k, v in extra.items():
            if k != "limit":
                params[k] = v
        items, err = fetch_tushare(path, params, timeout=timeout)
        if err:
            last_err = err
            continue
        if items:
            return items, d.isoformat(), None
    return [], None, last_err


def is_empty_sectors_payload(payload: dict[str, Any] | None) -> bool:
    """sectors 成功但无行业项：空 items / count=0 / 空 top10+bottom10。"""
    if not isinstance(payload, dict):
        return True
    items = payload.get("items")
    if isinstance(items, list):
        return len(items) == 0
    try:
        count = int(payload.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    top10 = payload.get("top10") or []
    bottom10 = payload.get("bottom10") or []
    if count == 0 and not top10 and not bottom10:
        return True
    return not top10 and not bottom10


def snapshot_usable(endpoint: str, payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict) or payload.get("success") is False:
        return False
    # LLM 降级快照不可复用；内存 30min 缓存不受影响，到期后会重建。
    if str(endpoint).startswith("ai_daily_brief") and payload.get("degraded") is True:
        return False
    if endpoint == "sectors" and is_empty_sectors_payload(payload):
        return False
    if endpoint == "overview" and not isinstance(payload.get("limit"), dict):
        return False
    note = str(payload.get("note") or "")
    if endpoint == "insights" and "无实时行业源" in note:
        return False
    if endpoint == "screener" and "行情非当日更新" in note and "行情实时" not in note:
        return False
    return True


def sectors_snapshot_fresh(payload: dict[str, Any] | None) -> bool:
    """sectors 快照的涨跌幅日期须覆盖最近已完成交易日，否则盘后会钉住镜像表旧日。"""
    if not snapshot_usable("sectors", payload):
        return False
    snap_date = ymd_iso((payload or {}).get("sector_date"))
    if not snap_date:
        return True
    try:
        expected = last_completed_trade_date()
    except Exception:  # noqa: BLE001
        return True
    if not expected:
        return True
    return snap_date >= expected


def upsert_snapshot(
    endpoint: str,
    payload: dict[str, Any],
    snap_date: date | None = None,
) -> bool:
    """幂等 upsert。失败仅日志，返回 False。"""
    ep = (endpoint or "").strip()
    if ep not in ENDPOINTS or not isinstance(payload, dict):
        return False
    if ep == "sectors" and is_empty_sectors_payload(payload):
        log.info("a_share_market_snapshot skip empty sectors")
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

    from core.db_connection import get_connection

    return get_connection(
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
        "pb_below1",
        "low_price3",
        "low_price5",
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
        sql = (
            "INSERT INTO index_valuation_daily "
            "(ts_code, trade_date, pe, pe_ttm, pb, total_mv, turnover_rate, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE "
            "pe=VALUES(pe), pe_ttm=VALUES(pe_ttm), pb=VALUES(pb), "
            "total_mv=VALUES(total_mv), turnover_rate=VALUES(turnover_rate), "
            "updated_at=VALUES(updated_at)"
        )
        batch: list[tuple] = []
        for r in rows:
            ts = str(r.get("ts_code") or "").strip()
            td = ymd_iso(r.get("trade_date"))
            if not ts or not td:
                continue
            batch.append(
                (
                    ts,
                    td,
                    _f(r.get("pe")),
                    _f(r.get("pe_ttm")),
                    _f(r.get("pb")),
                    _f(r.get("total_mv")),
                    _f(r.get("turnover_rate")),
                    now_naive(),
                )
            )
            if len(batch) >= 200:  # 分批：远程 RDS 大事务易超时
                conn.executemany(sql, batch)
                conn.commit()
                written += len(batch)
                batch = []
        if batch:
            conn.executemany(sql, batch)
            conn.commit()
            written += len(batch)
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


def counts_from_xgb_pools(pools: dict[str, Any] | None) -> tuple[dict[str, int | None], list[str]]:
    """空列表 / 缺池 → None，禁止 0 冒充。有名单才记 len。"""
    out: dict[str, int | None] = {"limit_up": None, "limit_down": None, "limit_z": None}
    notes: list[str] = []
    src = pools if isinstance(pools, dict) else {}
    any_hit = False
    for key, pname in XGB_POOL_KEYS.items():
        items = src.get(pname)
        if isinstance(items, list) and items:
            out[key] = len(items)
            any_hit = True
        else:
            out[key] = None
    if not any_hit:
        notes.append("选股通涨跌停池为空，家数记空不记 0")
    return out, notes


def _xgb_pools_for_date(trade_date: str) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """优先直查 xuangubao_pool 本地表；空则走 db API（新表优先 + 老表回退）。"""
    iso = ymd_iso(trade_date)
    if not iso:
        return {}, "涨跌停日期无效"
    rows = _query_all(
        "SELECT pool_name, symbol, stock_chi_name, price, change_percent, "
        "limit_up_days, break_limit_up_times, rank, surge_reason, raw_json "
        "FROM xuangubao_pool "
        "WHERE date IN (?, ?) AND pool_name != '_empty' "
        "ORDER BY pool_name, rank",
        (iso, iso.replace("-", "")),
    )
    if not rows:
        rows = _query_all(
            "SELECT pool_name, symbol, stock_chi_name, price, change_percent, "
            "limit_up_days, break_limit_up_times, rank FROM xuangubao_pool "
            "WHERE date IN (?, ?) AND pool_name != '_empty' "
            "ORDER BY pool_name, rank",
            (iso, iso.replace("-", "")),
        )
    pools: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        pn = str(r.get("pool_name") or "")
        if not pn:
            continue
        pn = XGB_LIMIT_UP_ALIASES.get(pn, pn)
        pools.setdefault(pn, []).append(r)
    if pools:
        return pools, None
    try:
        from core.db import list_xuangubao_pool_by_date

        data = list_xuangubao_pool_by_date(iso)
    except Exception as exc:  # noqa: BLE001
        return {}, f"选股通 xuangubao_pool 不可用：{str(exc)[:180]}"
    if isinstance(data, dict):
        raw = data.get("pools") or {}
        if isinstance(raw, dict) and raw:
            return raw, None
    return {}, f"选股通 xuangubao_pool {iso} 无池数据"


def fetch_limit_counts(trade_date: str) -> tuple[dict[str, int | None], list[str]]:
    """盘中涨跌停/炸板家数：选股通 xuangubao_pool。取不到 → null + note，禁止空列表记 0。"""
    out: dict[str, int | None] = {"limit_up": None, "limit_down": None, "limit_z": None}
    notes: list[str] = []
    iso = ymd_iso(trade_date)
    if not iso:
        notes.append("涨跌停日期无效")
        return out, notes
    pools, err = _xgb_pools_for_date(iso)
    if err:
        notes.append(err)
        notes.append("涨跌停家数空（不记 0）")
        return out, notes
    out, cn = counts_from_xgb_pools(pools)
    notes.extend(cn)
    if any(v is not None for v in out.values()):
        notes.append("涨跌停家数来自选股通 xuangubao_pool")
        missing = [k for k, v in out.items() if v is None]
        if missing:
            notes.append("选股通缺 " + ",".join(missing) + "，记空不记 0")
    return out, notes


def _limit_reason(it: dict[str, Any]) -> str | None:
    """涨停原因：surge_reason 文本，或 raw_json 内 stock_reason / related_plates。"""
    sr = it.get("surge_reason")
    if isinstance(sr, str) and sr.strip():
        return sr.strip()[:200]
    raw = it.get("raw_json")
    obj: Any = None
    if isinstance(raw, dict):
        obj = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            obj = None
    if isinstance(sr, dict):
        obj = sr if obj is None else {**sr, **(obj if isinstance(obj, dict) else {})}
        src = sr
    elif isinstance(obj, dict):
        src = obj.get("surge_reason") if isinstance(obj.get("surge_reason"), dict) else obj
    else:
        src = None
    if isinstance(src, dict):
        parts = [str(src.get("stock_reason") or "").strip()]
        plates = src.get("related_plates") or []
        if isinstance(plates, list) and plates and isinstance(plates[0], dict):
            parts.append(str(plates[0].get("plate_reason") or plates[0].get("name") or "").strip())
        text = " | ".join(p for p in parts if p)
        if text:
            return text[:200]
    if isinstance(obj, dict):
        for k in ("reason", "limit_reason", "concept", "stock_reason"):
            v = obj.get(k)
            if v and str(v).strip() and not isinstance(v, (dict, list)):
                return str(v).strip()[:200]
    return None


def _xgb_primary_plate(it: dict[str, Any]) -> str | None:
    """选股通同题材/同板块主键：related_plates 首项 > industry > surge_reason。"""
    sr = it.get("surge_reason")
    raw = it.get("raw_json")
    obj: Any = None
    if isinstance(raw, dict):
        obj = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            obj = None
    src: Any = None
    if isinstance(sr, dict):
        src = sr
    elif isinstance(obj, dict):
        src = obj.get("surge_reason") if isinstance(obj.get("surge_reason"), dict) else obj
    if isinstance(src, dict):
        plates = src.get("related_plates") or []
        if isinstance(plates, list):
            for p in plates:
                if isinstance(p, dict):
                    nm = str(p.get("name") or p.get("plate_reason") or "").strip()
                    if nm:
                        return nm[:40]
                elif p and str(p).strip():
                    return str(p).strip()[:40]
        for k in ("stock_reason", "plate_reason", "concept"):
            v = src.get(k)
            if v and str(v).strip() and not isinstance(v, (dict, list)):
                return str(v).strip()[:40]
    if it.get("industry"):
        return str(it["industry"]).strip()[:40]
    if isinstance(sr, str) and sr.strip():
        return sr.strip().split("|")[0].strip()[:40]
    return None


def _ladder_from_xgb(items: list[dict[str, Any]]) -> dict[str, Any]:
    """按 limit_up_days / limit_times 分布构建连板天梯（与 tushare limit/step 字段对齐）。"""
    dist: dict[int, int] = {}
    rows: list[dict[str, Any]] = []
    for it in items:
        n = _i(it.get("limit_times") if it.get("limit_times") is not None else it.get("limit_up_days"))
        if n is None or n < 1:
            continue
        dist[n] = dist.get(n, 0) + 1
        rows.append({"ts_code": it.get("ts_code"), "name": it.get("name"), "nums": n})
    rows.sort(key=lambda x: x.get("nums") or 0, reverse=True)
    return {
        "dist": [{"nums": k, "count": dist[k]} for k in sorted(dist.keys())],
        "top": rows[:5],
        "highest": rows[0]["nums"] if rows else None,
    }


def _strongest_boards_from_xgb(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按同题材/同板块涨停家数聚合最强板块（字段对齐 tushare limit/cpt）。"""
    buckets: dict[str, dict[str, Any]] = {}
    for it in items:
        name = _xgb_primary_plate(it)
        if not name:
            continue
        b = buckets.setdefault(
            name,
            {
                "ts_code": None,
                "name": name,
                "days": 0,
                "up_stat": None,
                "cons_nums": 0,
                "up_nums": 0,
            },
        )
        b["up_nums"] = int(b["up_nums"] or 0) + 1
        b["cons_nums"] = int(b["cons_nums"] or 0) + 1
        n = _i(it.get("limit_times") if it.get("limit_times") is not None else it.get("limit_up_days")) or 0
        if n > int(b["days"] or 0):
            b["days"] = n
    return sorted(
        buckets.values(),
        key=lambda x: (x.get("up_nums") or 0, x.get("days") or 0),
        reverse=True,
    )[:10]


def fetch_limit_pool_items(trade_date: str, kind: str) -> list[dict[str, Any]]:
    """选股通名单；price/连板多为 null，只保证代码/名称。kind=limit_up/limit_down/limit_z。"""
    pools, _err = _xgb_pools_for_date(trade_date)
    pname = XGB_POOL_KEYS.get(kind, kind)
    items = pools.get(pname) or []
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        out.append(
            {
                "ts_code": it.get("symbol") or it.get("ts_code"),
                "name": it.get("stock_chi_name") or it.get("name"),
                "industry": it.get("industry"),
                "fd_amount": None,
                "open_times": _i(it.get("break_limit_up_times")),
                "limit_times": _i(it.get("limit_up_days")),
                "pct_chg": _round(it.get("change_percent"), 2),
                "amount": None,
                "price": _round(it.get("price"), 2),
                "reason": _limit_reason(it),
            }
        )
    return out


def _to_qq_symbol(code: str | None) -> str | None:
    """A 股代码 → 腾讯 qt symbol（sh600519 / sz000001）。港股前缀不转换。"""
    s = str(code or "").strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith(("sh", "sz", "bj")) and len(low) >= 8:
        return low
    if "." in s:
        num, mkt = s.split(".", 1)
        digits = "".join(c for c in num if c.isdigit())[-6:]
        mkt_u = mkt.upper()
        if len(digits) == 6 and mkt_u == "SH":
            return f"sh{digits}"
        if len(digits) == 6 and mkt_u == "SZ":
            return f"sz{digits}"
        if len(digits) == 6 and mkt_u == "BJ":
            return f"bj{digits}"
    digits = "".join(c for c in s if c.isdigit())
    if len(digits) >= 6:
        digits = digits[-6:]
        if digits.startswith("6"):
            return f"sh{digits}"
        if digits.startswith(("4", "8", "9")):
            return f"bj{digits}"
        return f"sz{digits}"
    return None


def fetch_stock_quotes(symbols: list[str]) -> tuple[dict[str, dict[str, Any]], str | None]:
    """批量 /api/v1/realtime/quotes。返回 {qq_symbol: item}。"""
    qq: list[str] = []
    for s in symbols:
        q = _to_qq_symbol(s)
        if q:
            qq.append(q)
    qq = list(dict.fromkeys(qq))
    out: dict[str, dict[str, Any]] = {}
    err: str | None = None
    chunk = 80
    for i in range(0, len(qq), chunk):
        part = qq[i : i + chunk]
        data, e = fetch_json(
            "/api/v1/realtime/quotes",
            {"symbols": ",".join(part)},
            timeout=8.0,
        )
        if e:
            err = e
            continue
        items = (data or {}).get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        for it in items:
            if isinstance(it, dict) and it.get("symbol"):
                out[str(it["symbol"])] = it
    return out, err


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


def aggregate_basic_stats(trade_date: str) -> tuple[dict[str, Any] | None, str | None]:
    """market_daily_basic 当日：破净 / 低价<3 / 低价<5。收盘价来自同日 kline。走 trade_date 索引。"""
    iso = ymd_iso(trade_date)
    if not iso:
        return None, "trade_date 无效"
    row = _query_one(
        """
        SELECT
          SUM(CASE WHEN b.pb IS NOT NULL AND b.pb > 0 AND b.pb < 1 THEN 1 ELSE 0 END) AS pb_below1,
          SUM(CASE WHEN k.close IS NOT NULL AND k.close > 0 AND k.close < 3 THEN 1 ELSE 0 END) AS low_price3,
          SUM(CASE WHEN k.close IS NOT NULL AND k.close > 0 AND k.close < 5 THEN 1 ELSE 0 END) AS low_price5,
          COUNT(*) AS n
        FROM market_daily_basic b
        JOIN core_instruments i ON i.id = b.instrument_id
        LEFT JOIN market_daily_kline k
          ON k.instrument_id = b.instrument_id AND k.trade_date = b.trade_date
        WHERE b.trade_date = ?
          AND i.market IN ('SH','SZ','BJ')
          AND (i.is_index = 0 OR i.is_index IS NULL)
        """,
        (iso,),
    )
    if not row or not row.get("n"):
        return None, f"market_daily_basic {iso} 无行"
    return {
        "trade_date": iso,
        "pb_below1": _i(row.get("pb_below1")),
        "low_price3": _i(row.get("low_price3")),
        "low_price5": _i(row.get("low_price5")),
        "sample": _i(row.get("n")),
    }, None


# ---------------------------------------------------------------------------
# 温度计 / 摘要
# ---------------------------------------------------------------------------

def normalize_sentiment_score(score: float | None) -> float | None:
    """情绪分刻度：0–1 → ×100；已是 0–100 保持。禁止把 0.48 当 0–100 原值。"""
    if score is None:
        return None
    if score < 0:
        return 0.0
    if score <= 1.0:
        return _round(_clip(score * 100.0), 2)
    if score > 100:
        return 100.0
    return _round(score, 2)


def _sentiment_score() -> tuple[float | None, str | None, str | None]:
    data, err = fetch_json("/api/v1/sentiment/analysis", timeout=8.0)
    if err or not isinstance(data, dict):
        return None, None, err or "情绪分析无数据"
    raw = _f(data.get("composite_score"))
    if raw is None:
        return None, data.get("level"), "情绪 composite_score 空"
    score = normalize_sentiment_score(raw)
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


def _index_score(pct: float | None) -> float | None:
    """r% → 50+(r/2.5)*50；-2.5→0、0→50、+2.5→100，clip。"""
    if pct is None:
        return None
    return _clip(50.0 + (pct / INDEX_SCALE_PCT) * 50.0)


def _index_mean_pct(quotes: list[dict[str, Any]] | None) -> float | None:
    vals: list[float] = []
    for q in quotes or []:
        if not isinstance(q, dict):
            continue
        if q.get("ts_code") not in INDEX_THERMO_CODES:
            continue
        p = _f(q.get("pct_chg"))
        if p is not None:
            vals.append(p)
    if not vals:
        return None
    return sum(vals) / len(vals)


def compute_thermometer(
    *,
    sentiment: float | None,
    up: int | None,
    down: int | None,
    limit_up: int | None,
    amount: float | None,
    amount_avg20: float | None,
    hsgt_net: float | None,
    index_pct: float | None = None,
    stale: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    raw = {
        "sentiment": sentiment,
        "up_down": _up_down_score(up, down),
        "limit_up": _limit_up_score(limit_up),
        "amount": _amount_score(amount, amount_avg20),
        "hsgt": _hsgt_score(hsgt_net),
        "index": _index_score(index_pct),
    }
    stale_keys = set(stale or ())
    used: dict[str, float] = {}
    missing: list[str] = []
    for k, w in THERMOMETER_WEIGHTS.items():
        if raw[k] is None or k in stale_keys:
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
            # 昨值/缺项：不计入 used，weight_used=0
            if k in stale_keys or raw[k] is None:
                w_eff = None
                contrib = None
            else:
                contrib = (raw[k] * w_eff) if (raw[k] is not None and w_eff) else None
            if contrib is not None:
                acc += contrib
            factors.append(
                {
                    "key": k,
                    "label": THERMOMETER_FACTOR_LABELS.get(k, k),
                    "weight": w,
                    "weight_used": _round(w_eff, 4) if w_eff is not None else (0.0 if k in stale_keys else None),
                    "raw": _round(raw[k], 2),
                    "contrib": _round(contrib, 2),
                    "stale": k in stale_keys,
                }
            )
        score = _round(_clip(acc), 1)
    else:
        for k, w in THERMOMETER_WEIGHTS.items():
            factors.append(
                {
                    "key": k,
                    "label": THERMOMETER_FACTOR_LABELS.get(k, k),
                    "weight": w,
                    "weight_used": 0.0 if k in stale_keys else None,
                    "raw": _round(raw[k], 2),
                    "contrib": None,
                    "stale": k in stale_keys,
                }
            )
    note_parts = []
    if missing:
        stale_hit = [k for k in missing if k in stale_keys]
        miss_hit = [k for k in missing if k not in stale_keys]
        if stale_hit:
            note_parts.append(
                "温度计昨值不计 "
                + ",".join(stale_hit)
                + "，已按剩余权重重归一"
            )
        if miss_hit:
            note_parts.append(
                "温度计缺项 "
                + ",".join(miss_hit)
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
            "sentiment": "composite_score：0–1 则 ×100，已是 0–100 保持，权重 22.5%",
            "up_down": "上涨/(上涨+下跌)*100，权重 15%；盘中昨值不计",
            "limit_up": f"min(100, 涨停家数/{int(LIMIT_UP_SCALE)}*100)，权重 15%",
            "amount": "50+(成交额/20日均-1)*50，夹到 0-100，权重 11.25%；盘中昨值不计",
            "hsgt": f"50+北向净流入亿/{int(HSGT_SCALE_YI)}*50，夹到 0-100，权重 11.25%；盘中昨值不计",
            "index": f"上证+深成+创业板涨跌%均值，50+(r/{INDEX_SCALE_PCT})*50，权重 25%",
            "missing": "缺项/昨值按剩余权重重归一，不伪造",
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
            "口径：温度计=指数25%+情绪22.5%+涨跌比15%+涨停15%+量能11.25%+北向11.25%，"
            "盘中昨值不计，缺项重归一。"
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


def _live_hsgt_with_fallback(
    fb_hsgt: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    """盘中北向：先 fetch_hsgt_net（realtime/hsgt），失败回退昨值快照。

    返回 (hsgt, notes, used_fallback)。成功判定：north_money_yi 非 None（0 亿算成功）。
    """
    notes: list[str] = []
    hsgt, herr = fetch_hsgt_net()
    if hsgt and _f(hsgt.get("north_money_yi")) is not None:
        notes.append("北向为盘中实时（realtime hsgt/net）")
        return hsgt, notes, False
    if herr:
        notes.append(herr)
    notes.append("北向实时失败，回退上一交易日快照")
    return fb_hsgt, notes, True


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
    live = is_intraday_session()
    quotes, qerr = fetch_index_quotes()
    if qerr:
        notes.append(qerr)
    data_time = _quote_data_time(quotes)

    stale: set[str] = set()
    if live:
        trade_date = session_trade_date()
        fb = _close_fallback("overview")
        fb_br = fb.get("breadth") or {}
        up = down = flat = None
        amount: float | None = None
        # ① 腾讯全市场实时（首选：tushare 当日盘中不出数已反复验证）
        try:
            from services.realtime_market_breadth import fetch_market_breadth
            mb = fetch_market_breadth()
            if mb and mb.get("success") is not False and mb.get("up") is not None:
                up = _i(mb.get("up"))
                down = _i(mb.get("down"))
                flat = _i(mb.get("flat"))
                amount = _f(mb.get("amount_yi"))
                notes.append("涨跌家数/成交额为实时（腾讯全市场）")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"市场实时统计失败：{exc}")
        if up is None:
            # ② tushare 当日（盘后早期可能有值）
            live_daily, derr = aggregate_daily_breadth(trade_date)
            if derr or not live_daily:
                notes.append("涨跌家数为盘前值")
                if derr:
                    notes.append(f"tushare daily 当日失败：{derr}")
                up = _i(fb_br.get("up_count"))
                down = _i(fb_br.get("down_count"))
                flat = _i(fb_br.get("flat_count"))
                amount = _f(fb_br.get("amount_total"))
                stale.update({"up_down", "amount"})
            else:
                up = _i(live_daily.get("up_count"))
                down = _i(live_daily.get("down_count"))
                flat = _i(live_daily.get("flat_count"))
                amount = _f(live_daily.get("amount_total"))
        breadth20 = _f(fb_br.get("breadth20"))
        new_high20 = _i(fb_br.get("new_high20"))
        new_low20 = _i(fb_br.get("new_low20"))
        new_high60 = _i(fb_br.get("new_high60"))
        new_low60 = _i(fb_br.get("new_low60"))
        new_high250 = _i(fb_br.get("new_high250"))
        new_low250 = _i(fb_br.get("new_low250"))
        notes.append("宽度为昨日收盘")
        hsgt, hn, hsgt_stale = _live_hsgt_with_fallback(fb.get("hsgt"))
        notes.extend(hn)
        if hsgt_stale:
            stale.add("hsgt")
        hsgt_net = _f((hsgt or {}).get("north_money_yi"))
        margin, merr = fetch_margin(trade_date) if trade_date else (None, "无交易日，两融未查")
        if merr:
            notes.append(merr)
    else:
        trade_date, n0 = resolve_trade_date()
        notes.extend(n0)
        breadth, bn = _breadth_or_live(trade_date)
        notes.extend(bn)
        if breadth and breadth.get("trade_date"):
            trade_date = ymd_iso(breadth.get("trade_date")) or trade_date
        new_high20 = _i((breadth or {}).get("new_high20")) if breadth else None
        new_low20 = _i((breadth or {}).get("new_low20")) if breadth else None
        new_high60 = _i((breadth or {}).get("new_high60")) if breadth else None
        new_low60 = _i((breadth or {}).get("new_low60")) if breadth else None
        new_high250 = _i((breadth or {}).get("new_high250")) if breadth else None
        new_low250 = _i((breadth or {}).get("new_low250")) if breadth else None
        hsgt, herr = fetch_hsgt_net()
        if herr:
            notes.append(herr)
        hsgt_net = _f((hsgt or {}).get("north_money_yi"))
        margin, merr = fetch_margin(trade_date) if trade_date else (None, "无交易日，两融未查")
        if merr:
            notes.append(merr)
        amount = _f((breadth or {}).get("amount_total"))
        flat = _i((breadth or {}).get("flat_count")) if breadth else None
        up = _i((breadth or {}).get("up_count")) if breadth else None
        down = _i((breadth or {}).get("down_count")) if breadth else None
        breadth20 = _f((breadth or {}).get("breadth20")) if breadth else None

    counts, ladder, _cpt = _fetch_limit_ladder(trade_date, notes)
    limit_up = counts.get("limit_up")
    limit_down = counts.get("limit_down")

    avg20 = amount_ma20(trade_date)
    if avg20 is None:
        notes.append("成交额 20 日均不足 5 日，温度计量能因子缺省")

    sent_score, sent_level, serr = _sentiment_score()
    if serr:
        notes.append(serr)

    thermo = compute_thermometer(
        sentiment=sent_score,
        up=up,
        down=down,
        limit_up=limit_up,
        amount=amount,
        amount_avg20=avg20,
        hsgt_net=hsgt_net,
        index_pct=_index_mean_pct(quotes),
        stale=stale,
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
        breadth20=breadth20,
    )
    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "indices": quotes,
        "limit": {
            "up": counts.get("limit_up"),
            "down": counts.get("limit_down"),
            "zha": counts.get("limit_z"),
        },
        "ladder": ladder,
        "breadth": {
            "up_count": up,
            "down_count": down,
            "flat_count": flat,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "amount_total": _round(amount, 2),
            "amount_avg20": _round(avg20, 2),
            "breadth20": _round(breadth20, 4) if breadth20 is not None else None,
            "new_high20": new_high20,
            "new_low20": new_low20,
            "new_high60": new_high60,
            "new_low60": new_low60,
            "new_high250": new_high250,
            "new_low250": new_low250,
        },
        "hsgt": hsgt,
        "margin": margin,
        "thermometer": thermo,
        "sentiment_level": sent_level,
        "summary": summary,
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
        out["data_time"] = data_time
    return out


def _md_slash(iso: str | None) -> str | None:
    d = ymd_iso(iso)
    if not d or len(d) < 10:
        return None
    try:
        return f"{int(d[5:7])}/{int(d[8:10])}"
    except (TypeError, ValueError):
        return d


def build_indices() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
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
                "change": q.get("change"),
                "pct_chg": q.get("pct_chg"),
                "time": q.get("time"),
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
    heatmap, hn = _industry_heatmap()
    notes.extend(hn)
    val_dates = [r.get("val_date") for r in rows if r.get("val_date")]
    val_latest = max(val_dates) if val_dates else None
    if live and val_latest:
        slash = _md_slash(val_latest)
        notes.append(f"估值截至 {slash}，行情实时" if slash else "估值日频，行情实时")
    elif live:
        notes.append("估值日频，行情实时")
    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "cn_10y": {"value": y10, "date": y10_date},
        "items": rows,
        "rules": {
            "pctile": "当前 PE_TTM（缺则 PE）在近 3 年日线中的百分位 = count(hist<=x)/n*100",
            "level": "<20 低 / 20-40 中低 / 40-60 中 / 60-80 中高 / >80 高",
            "risk_premium": "100/pe_ttm − 10Y国债（百分点）；10Y 来自 bond_curve_daily.cn_10y",
            "quote": "last/change/pct_chg/time 腾讯实时；PE/PB/分位/风险溢价日频",
        },
        "industry_heatmap": heatmap,
        "val_date": val_latest,
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
        out["data_time"] = _quote_data_time(quotes)
    return out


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


def _sw_read_relation() -> str:
    """Route SW reads through the Phase 1-4 abstraction (currently mirror fallback)."""
    from data_mirror import source_relation

    return source_relation("sw_sector_daily")


def _industry_heatmap() -> tuple[list[dict[str, Any]], list[str]]:
    """申万一 PE/PB 自身近 3 年分位，供热力图。不调 industry-valuation 成分股聚合。"""
    notes: list[str] = []
    relation = _sw_read_relation()
    latest = _query_one(f"SELECT MAX(trade_date) AS d FROM {relation}")
    raw_date = str((latest or {}).get("d") or "").strip()
    sector_date = ymd_iso(raw_date)
    if not raw_date:
        notes.append("mirror_sw_sector_daily 空，行业热力图缺")
        return [], notes
    l1, l1err = _sw_l1_codes()
    if l1err:
        notes.append(l1err)
    date_keys = tuple({x for x in (raw_date, sector_date, ymd_compact(raw_date)) if x})
    placeholders = ",".join(["?"] * len(l1))
    date_ph = ",".join(["?"] * len(date_keys))
    rows = _query_all(
        f"SELECT ts_code, name, trade_date, pct_change, change, "
        f"pe, pb FROM {relation} "
        f"WHERE trade_date IN ({date_ph}) AND ts_code IN ({placeholders})",
        (*date_keys, *sorted(l1)),
    )
    if not rows:
        notes.append("行业热力图按 L1 代码未命中")
        return [], notes
    hist_start_iso = (today_bj() - timedelta(days=366 * 3)).isoformat()
    hist_start_c = hist_start_iso.replace("-", "")
    hist = _query_all(
        f"SELECT ts_code, pe, pb FROM {relation} "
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
    items = []
    for r in rows:
        ts = str(r.get("ts_code") or "")
        pe = _f(r.get("pe"))
        pb = _f(r.get("pb"))
        items.append(
            {
                "ts_code": ts,
                "name": r.get("name"),
                "pe": _round(pe, 2),
                "pb": _round(pb, 2),
                "pe_pctile": _pctile(pe_map.get(ts) or [], pe) if pe else None,
                "pb_pctile": _pctile(pb_map.get(ts) or [], pb) if pb else None,
                "pct_chg": _round(
                    _f(r.get("pct_change") if r.get("pct_change") is not None else r.get("change")),
                    2,
                ),
                "sector_date": sector_date,
            }
        )
    items.sort(key=lambda x: (x.get("pe_pctile") is None, x.get("pe_pctile") or 0))
    notes.append("行业估值热力图=mirror_sw_sector_daily 近 3 年自身 PE 分位（指数级，非成分股聚合）")
    return items, notes


def build_sectors() -> dict[str, Any]:
    notes: list[str] = []
    live_sectors = is_intraday_session()
    rt_ok = False
    relation = _sw_read_relation()
    latest = _query_one(f"SELECT MAX(trade_date) AS d FROM {relation}")
    raw_date = str((latest or {}).get("d") or "").strip()
    valuation_date = ymd_iso(raw_date)
    sector_date = valuation_date
    l1, l1err = _sw_l1_codes()
    if l1err:
        notes.append(l1err)
    rows: list[dict[str, Any]] = []
    pe_map: dict[str, list[float]] = {}
    pb_map: dict[str, list[float]] = {}
    if not raw_date:
        notes.append("mirror_sw_sector_daily 空，PE/PB 分位缺")
    else:
        date_keys = tuple({x for x in (raw_date, valuation_date, ymd_compact(raw_date)) if x})
        placeholders = ",".join(["?"] * len(l1))
        date_ph = ",".join(["?"] * len(date_keys))
        rows = _query_all(
            f"SELECT ts_code, name, trade_date, pct_change, change, "
            f"amount, pe, pb, close FROM {relation} "
            f"WHERE trade_date IN ({date_ph}) AND ts_code IN ({placeholders})",
            (*date_keys, *sorted(l1)),
        )
        if not rows:
            rows = _query_all(
                f"SELECT ts_code, name, trade_date, pct_change, change, "
                f"amount, pe, pb, close FROM {relation} "
                f"WHERE trade_date IN ({date_ph})",
                date_keys,
            )
            notes.append("按 L1 代码未命中，回退该日全表（可能含 L2/L3）")
        hist_start_iso = (today_bj() - timedelta(days=366 * 3)).isoformat()
        hist_start_c = hist_start_iso.replace("-", "")
        hist = _query_all(
            f"SELECT ts_code, pe, pb FROM {relation} "
            f"WHERE ts_code IN ({placeholders}) AND (trade_date >= ? OR trade_date >= ?)",
            (*sorted(l1), hist_start_iso, hist_start_c),
        )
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
    # 聚合优先：盘中/盘后都用腾讯等权当日值；镜像表只补 PE/PB 分位与收盘价。
    realtime_by_name: dict[str, dict[str, Any]] = {}
    try:
        from services.realtime_market_breadth import fetch_market_breadth
        mb = fetch_market_breadth()
        for s in (mb or {}).get("sectors") or []:
            if isinstance(s, dict) and s.get("name"):
                realtime_by_name[str(s["name"])] = s
    except Exception as exc:  # noqa: BLE001
        notes.append(f"行业实时聚合失败：{exc}")
    if realtime_by_name:
        merged = []
        seen: set[str] = set()
        for r in rows:
            ts = str(r.get("ts_code") or "")
            pe, pb = _f(r.get("pe")), _f(r.get("pb"))
            name = str(r.get("name") or "")
            rt = realtime_by_name.get(name)
            if rt:
                seen.add(name)
            merged.append(
                {
                    "ts_code": ts,
                    "name": name,
                    "pct_chg": _round(_f(rt.get("pct")) if rt else _pct_of(r), 2),
                    "amount": _round(_f(rt.get("amount_yi")) * 1e4 if rt else r.get("amount"), 2),
                    "pe": _round(pe, 2),
                    "pb": _round(pb, 2),
                    "pe_pctile": _pctile(pe_map.get(ts) or [], pe) if pe else None,
                    "pb_pctile": _pctile(pb_map.get(ts) or [], pb) if pb else None,
                    "close": _round(r.get("close"), 2),
                    "up": (rt or {}).get("up"),
                    "down": (rt or {}).get("down"),
                    "count": (rt or {}).get("count"),
                    "leaders": (rt or {}).get("leaders"),
                }
            )
        for name, rt in realtime_by_name.items():
            if name in seen:
                continue
            merged.append(
                {
                    "ts_code": None,
                    "name": name,
                    "pct_chg": _round(_f(rt.get("pct")), 2),
                    "amount": _round(_f(rt.get("amount_yi")) * 1e4, 2),
                    "pe": None,
                    "pb": None,
                    "pe_pctile": None,
                    "pb_pctile": None,
                    "close": None,
                    "up": rt.get("up"),
                    "down": rt.get("down"),
                    "count": rt.get("count"),
                    "leaders": rt.get("leaders"),
                }
            )
        items = merged
        rt_ok = bool(live_sectors)
        sector_date = last_completed_trade_date() if not live_sectors else session_trade_date()
        val_label = _md_slash(valuation_date) or valuation_date or "—"
        if live_sectors:
            notes.append(f"行业涨跌幅盘中实时（申万 L1 等权聚合）；PE/PB 分位截至 {val_label}")
            notes.append(
                f"行业涨跌幅为盘中实时（申万 L1 等权聚合，腾讯全市场）；PE/PB 分位与收盘价截至 {val_label}"
            )
        else:
            notes.append(f"行业涨跌幅当日收盘聚合（申万 L1 等权）；PE/PB 分位截至 {val_label}")
            notes.append(
                f"行业涨跌幅为当日收盘聚合（申万 L1 等权聚合，腾讯全市场）；PE/PB 分位与收盘价截至 {val_label}"
            )
    elif not items:
        notes.append("行业数据截至 —（腾讯聚合无数据且镜像表空/未命中）")
        return {
            "success": True,
            "as_of": now_iso(),
            "sector_date": None,
            "sector_realtime": False,
            "count": 0,
            "items": [],
            "top10": [],
            "bottom10": [],
            "note": "；".join(notes),
        }
    else:
        notes.append(
            f"行业实时聚合无数据，涨跌幅回退镜像表 {valuation_date}；PE/PB 分位截至 {_md_slash(valuation_date) or valuation_date}"
        )
    ranked = [x for x in items if x.get("pct_chg") is not None]
    ranked.sort(key=lambda x: x["pct_chg"], reverse=True)
    notes.append("行业 PE/PB 分位按 mirror_sw_sector_daily 近 3 年自身历史；未调用 industry-valuation 成分股聚合（过重）")
    return {
        "success": True,
        "as_of": now_iso(),
        "sector_date": sector_date,
        "sector_realtime": bool(rt_ok),
        "count": len(items),
        "items": items,
        "top10": ranked[:10],
        "bottom10": list(reversed(ranked[-10:])) if ranked else [],
        "note": "；".join([x for x in notes if x]) or None,
    }


def _map_hsgt_top10(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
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


def _map_block_trade(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
    return scored[:10]


def build_flows() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
    fund_flow: dict[str, Any] | None = None
    block_date: str | None = None
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    if live:
        notes.append("主力资金盘中实时（同花顺全市场）；两融/龙虎榜/大宗为最新可用日")
        trade_date = session_trade_date()
        # 主力资金：同花顺全市场即时（120s 缓存）；失败不伪造
        try:
            from services.realtime_market_flow import fetch_market_flow
            ff = fetch_market_flow()
            if ff and ff.get("success") is not False:
                fund_flow = ff
                notes.append("主力资金为盘中实时（同花顺全市场）")
            else:
                notes.append("主力资金实时源不可用（同花顺），暂缺")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"主力资金实时源异常：{exc}")
        fb = _close_fallback("flows")
        hsgt, hn, hsgt_stale = _live_hsgt_with_fallback(fb.get("hsgt"))
        notes.extend(hn)
        if hsgt_stale:
            hsgt_date = ymd_iso((hsgt or {}).get("trade_date")) or fb.get("snap_date")
            if hsgt_date:
                notes.append(f"北向截至 {hsgt_date}")
        items, top_date, top_err = fetch_tushare_latest_trade_date(
            "/api/v1/tushare/flow/hsgt/top10", extra={"limit": 20}
        )
        top10 = _map_hsgt_top10(items) if items else None
        if top_err and not items:
            notes.append(top_err)
        elif top_date:
            notes.append(f"北向十大截至 {top_date}")
        elif not items:
            notes.append("北向十大成交空")
        items, blk_date, blk_err = fetch_tushare_latest_trade_date(
            "/api/v1/tushare/flow/block-trade", extra={"limit": 200}
        )
        blocks = _map_block_trade(items) if items else []
        if blk_err and not items:
            notes.append(blk_err)
        elif blk_date:
            notes.append(f"大宗截至 {blk_date}")
            block_date = blk_date
        elif not items:
            notes.append("大宗最新日空")
    else:
        hsgt, herr = fetch_hsgt_net()
        if herr:
            notes.append(herr)
            hsgt = None
        top10 = None
        blocks = []
        if trade_date:
            items, err = fetch_tushare(
                "/api/v1/tushare/flow/hsgt/top10",
                {"trade_date": ymd_compact(trade_date), "limit": 20},
                timeout=20.0,
            )
            if err:
                notes.append(err)
            elif items:
                top10 = _map_hsgt_top10(items)
            else:
                notes.append("北向十大成交空")
            items, err = fetch_tushare(
                "/api/v1/tushare/flow/block-trade",
                {"trade_date": ymd_compact(trade_date), "limit": 200},
                timeout=20.0,
            )
            if err:
                notes.append(err)
            elif items:
                blocks = _map_block_trade(items)
                block_date = trade_date
            else:
                notes.append("大宗当日空")

    margin, merr = fetch_margin(trade_date) if trade_date else (None, "无交易日")
    if merr:
        notes.append(merr)
        margin = None
    elif margin and margin.get("trade_date"):
        notes.append(f"两融截至 {margin.get('trade_date')}")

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

    etf, eerr = fetch_json("/api/v1/composite/fund-market-etf", timeout=12.0)
    etf_view = None
    if eerr or not isinstance(etf, dict) or etf.get("success") is False:
        notes.append(eerr or "ETF 资金端点失败")
    else:
        etf_view = {
            "etf_count": etf.get("etf_count"),
            "etf_scale": _round(etf.get("etf_scale"), 2),
            "share_inflow": (etf.get("share_inflow") or [])[:8],
            "share_outflow": (etf.get("share_outflow") or [])[:8],
            "note": etf.get("note"),
        }

    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "hsgt": hsgt,
        "hsgt_top10": top10,
        "margin": margin,
        "dragon_tiger": {"trade_date": dt_date, "items": dragon},
        "block_trade": blocks,
        "etf": etf_view,
        "fund_flow": fund_flow,
        "dates": {
            "hsgt": ymd_iso((hsgt or {}).get("trade_date")),
            "margin": ymd_iso((margin or {}).get("trade_date")),
            "dragon": dt_date,
            "block": block_date,
            "fund_flow": None if not fund_flow else "盘中实时",
        },
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
    return out


def _fetch_limit_ladder(
    trade_date: str | None, notes: list[str]
) -> tuple[dict[str, int | None], dict[str, Any], list[dict[str, Any]]]:
    """涨跌停家数 + 连板天梯 + 最强板块。与 sentiment / overview 同款。

    家数走选股通 xuangubao_pool；天梯/最强板块优先 tushare，当日空则回退当日池。
    """
    empty_counts: dict[str, int | None] = {
        "limit_up": None,
        "limit_down": None,
        "limit_z": None,
    }
    ladder: dict[str, Any] = {"dist": [], "top": [], "highest": None}
    cpt: list[dict[str, Any]] = []
    if not trade_date:
        notes.append("无交易日")
        return empty_counts, ladder, cpt
    counts, ln = fetch_limit_counts(trade_date)
    notes.extend(ln)
    items, err = fetch_tushare(
        "/api/v1/tushare/stock/limit/step",
        {"trade_date": ymd_compact(trade_date), "nums": "2,3,4,5,6,7,8,9,10", "limit": 2000},
        timeout=30.0,
    )
    if err:
        notes.append(err)
    else:
        dist: dict[int, int] = {}
        rows: list[dict[str, Any]] = []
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
        ladder["dist"] = [{"nums": k, "count": dist[k]} for k in sorted(dist.keys())]
        rows.sort(key=lambda x: x.get("nums") or 0, reverse=True)
        ladder["top"] = rows[:5]
        ladder["highest"] = rows[0]["nums"] if rows else None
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
    tushare_ladder_ok = bool(ladder.get("dist"))
    tushare_cpt_ok = bool(cpt)
    if not tushare_ladder_ok or not tushare_cpt_ok:
        xgb_items = fetch_limit_pool_items(trade_date, "limit_up")
        if xgb_items:
            if not tushare_ladder_ok:
                xgb_ladder = _ladder_from_xgb(xgb_items)
                if xgb_ladder.get("dist"):
                    ladder = xgb_ladder
                    notes.append("连板天梯来自选股通 xuangubao_pool（tushare limit/step 当日空）")
                else:
                    notes.append("选股通涨停池无连板分布，连板天梯保持空")
            if not tushare_cpt_ok:
                xgb_cpt = _strongest_boards_from_xgb(xgb_items)
                if xgb_cpt:
                    cpt = xgb_cpt
                    notes.append("最强板块来自选股通题材聚合（tushare limit/cpt 当日空）")
        elif not tushare_ladder_ok and not tushare_cpt_ok:
            notes.append(f"选股通 {trade_date} 涨停池空，连板/最强板块保持空")
    if tushare_ladder_ok:
        notes.append("连板天梯来自 tushare limit/step")
    if tushare_cpt_ok:
        notes.append("最强板块来自 tushare limit/cpt")
    return counts, ladder, cpt


def build_sentiment() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
    if live:
        trade_date = session_trade_date()
    else:
        trade_date, n0 = resolve_trade_date()
        notes.extend(n0)
    counts, ladder, cpt = _fetch_limit_ladder(trade_date, notes)
    stale: set[str] = set()
    if live:
        fb = _close_fallback("sentiment")
        fb_br = fb.get("breadth") or {}
        up = down = flat = None
        amount: float | None = None
        # ① 腾讯全市场实时（首选）
        try:
            from services.realtime_market_breadth import fetch_market_breadth
            mb = fetch_market_breadth()
            if mb and mb.get("success") is not False and mb.get("up") is not None:
                up = _i(mb.get("up"))
                down = _i(mb.get("down"))
                flat = _i(mb.get("flat"))
                amount = _f(mb.get("amount_yi"))
                notes.append("涨跌家数/成交额为实时（腾讯全市场）")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"市场实时统计失败：{exc}")
        if up is None:
            live_daily, derr = aggregate_daily_breadth(trade_date) if trade_date else (None, "无交易日")
            if derr or not live_daily:
                notes.append("涨跌家数为盘前值")
                if derr:
                    notes.append(f"tushare daily 当日失败：{derr}")
                up = _i(fb_br.get("up_count"))
                down = _i(fb_br.get("down_count"))
                flat = _i(fb_br.get("flat_count"))
                amount = _f(fb_br.get("amount_total"))
                stale.update({"up_down", "amount"})
            else:
                up = _i(live_daily.get("up_count"))
                down = _i(live_daily.get("down_count"))
                flat = _i(live_daily.get("flat_count"))
                amount = _f(live_daily.get("amount_total"))
            notes.append("新高新低/宽度为昨日收盘")
        breadth20 = _f(fb_br.get("breadth20"))
        new_high20 = _i(fb_br.get("new_high20"))
        new_low20 = _i(fb_br.get("new_low20"))
        new_high60 = _i(fb_br.get("new_high60"))
        new_low60 = _i(fb_br.get("new_low60"))
        new_high250 = _i(fb_br.get("new_high250"))
        new_low250 = _i(fb_br.get("new_low250"))
        hsgt = fb.get("hsgt")
        stale.add("hsgt")
        avg20 = amount_ma20(trade_date)
        if counts.get("limit_up") is None and counts.get("limit_down") is None:
            notes.append("涨跌停家数空（不记 0）")
    else:
        breadth, bn = _breadth_or_live(trade_date)
        notes.extend(bn)
        amount = _f((breadth or {}).get("amount_total"))
        avg20 = amount_ma20(trade_date or (breadth or {}).get("trade_date"))
        hsgt, herr = fetch_hsgt_net()
        if herr:
            notes.append(herr)
        up = _i((breadth or {}).get("up_count"))
        down = _i((breadth or {}).get("down_count"))
        flat = _i((breadth or {}).get("flat_count"))
        breadth20 = _f((breadth or {}).get("breadth20")) if breadth else None
        new_high20 = _i((breadth or {}).get("new_high20")) if breadth else None
        new_low20 = _i((breadth or {}).get("new_low20")) if breadth else None
        new_high60 = _i((breadth or {}).get("new_high60")) if breadth else None
        new_low60 = _i((breadth or {}).get("new_low60")) if breadth else None
        new_high250 = _i((breadth or {}).get("new_high250")) if breadth else None
        new_low250 = _i((breadth or {}).get("new_low250")) if breadth else None
    sent_score, sent_level, serr = _sentiment_score()
    if serr:
        notes.append(serr)
    quotes, qerr = fetch_index_quotes()
    if qerr:
        notes.append(qerr)
    thermo = compute_thermometer(
        sentiment=sent_score,
        up=up,
        down=down,
        limit_up=counts.get("limit_up"),
        amount=amount,
        amount_avg20=avg20,
        hsgt_net=_f((hsgt or {}).get("north_money_yi")),
        index_pct=_index_mean_pct(quotes),
        stale=stale,
    )
    if thermo.get("note"):
        notes.append(thermo["note"])
    out: dict[str, Any] = {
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
            "up_count": up,
            "down_count": down,
            "flat_count": flat,
            "amount_total": _round(amount, 2),
            "breadth20": _round(breadth20, 4) if breadth20 is not None else None,
            "new_high20": new_high20,
            "new_low20": new_low20,
            "new_high60": new_high60,
            "new_low60": new_low60,
            "new_high250": new_high250,
            "new_low250": new_low250,
        },
        "thermometer": thermo,
        "sentiment_level": sent_level,
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
    return out


def _flash_time(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (int, float)) and v > 1e9:
        try:
            return datetime.fromtimestamp(int(v), BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            return None
    s = str(v).strip()
    if not s:
        return None
    return s[:19] if len(s) >= 19 else s


def build_news() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
    # 新表优先：crawl 在 FIN_DATA_LEGACY_WRITE=0 时只写 text_news_flash，
    # 老表 ths_flash 会停在历史切片。先读老表会把今日快讯挡掉。
    flash = _query_all(
        "SELECT title, summary, create_time FROM text_news_flash "
        "ORDER BY create_time DESC LIMIT 10"
    )
    if flash:
        notes.append("快讯来自 text_news_flash")
    else:
        flash = _query_all(
            "SELECT title, summary, create_time FROM ths_flash "
            "ORDER BY create_time DESC LIMIT 10"
        )
        if flash:
            notes.append("text_news_flash 空，回退 ths_flash")
        else:
            notes.append("快讯空")
    if flash:
        latest_flash = _flash_time(flash[0].get("create_time")) or ""
        today = datetime.now(BJ_TZ).strftime("%Y-%m-%d")
        if latest_flash[:10] and latest_flash[:10] < today:
            notes.append(
                f"快讯最新 {latest_flash[:10]}，滞后于今日；全球资讯走 ASPD"
            )
    anns = _query_all(
        "SELECT title, type, publish_date, url FROM text_announcement "
        "ORDER BY publish_date DESC, id DESC LIMIT 10"
    )
    reports = _query_all(
        "SELECT title, institution, rating, author, publish_date "
        "FROM text_research_report ORDER BY publish_date DESC, id DESC LIMIT 10"
    )
    if not anns:
        notes.append("公告空")
    if not reports:
        notes.append("研报空")

    global_news: list[dict[str, Any]] = []
    gdata, gerr = fetch_json("/api/v1/aspd/news/global", {"page_size": 10}, timeout=12.0)
    if gerr:
        notes.append(gerr)
    elif isinstance(gdata, dict):
        recs = gdata.get("records") or gdata.get("items") or []
        if isinstance(recs, list):
            for it in recs[:10]:
                if not isinstance(it, dict):
                    continue
                global_news.append(
                    {
                        "title": it.get("title"),
                        "summary": it.get("summary"),
                        "time": it.get("time") or it.get("showtime") or it.get("ctime"),
                    }
                )
        if global_news:
            notes.append("全球资讯来自 /api/v1/aspd/news/global")
        else:
            notes.append("ASPD 全球资讯空")

    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "flash": [
            {"title": r.get("title"), "summary": r.get("summary"), "time": _flash_time(r.get("create_time"))}
            for r in flash
        ],
        "global": global_news,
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
    if live:
        out["intraday"] = True
    return out


# ---------------------------------------------------------------------------
# 阶段 2 builders
# ---------------------------------------------------------------------------

def _latest_basic_date() -> str | None:
    row = _query_one("SELECT MAX(trade_date) AS d FROM market_daily_basic")
    return ymd_iso((row or {}).get("d"))


def _prev_trade_date(trade_date: str | None) -> str | None:
    iso = ymd_iso(trade_date)
    if not iso:
        return None
    row = _query_one(
        "SELECT MAX(trade_date) AS d FROM market_daily_kline WHERE trade_date < ?",
        (iso,),
    )
    return ymd_iso((row or {}).get("d")) if row else None


def _latest_closes(symbols: list[str]) -> dict[str, float]:
    """最近一日 close，按 symbol。空列表返回 {}。"""
    codes = [str(s).strip() for s in symbols if s]
    if not codes:
        return {}
    latest = _query_one("SELECT MAX(trade_date) AS d FROM market_daily_kline")
    td = ymd_iso((latest or {}).get("d"))
    if not td:
        return {}
    out: dict[str, float] = {}
    chunk = 400
    for i in range(0, len(codes), chunk):
        part = codes[i : i + chunk]
        ph = ",".join(["?"] * len(part))
        rows = _query_all(
            f"SELECT i.symbol, k.close FROM market_daily_kline k "
            f"JOIN core_instruments i ON i.id = k.instrument_id "
            f"WHERE k.trade_date = ? AND i.symbol IN ({ph})",
            (td, *part),
        )
        for r in rows:
            cl = _f(r.get("close"))
            sym = str(r.get("symbol") or "")
            if sym and cl is not None:
                out[sym] = cl
    return out


def normalize_screener_filters(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw or {}
    industry = str(src.get("industry") or "").strip()
    top_n = _i(src.get("top_n")) or 30
    if top_n < 1:
        top_n = 30
    if top_n > 100:
        top_n = 100
    sort = str(src.get("sort") or "mv").strip().lower()
    if sort not in ("mv", "pct"):
        sort = "mv"
    return {
        "industry": industry or None,
        "min_mv": _f(src.get("min_mv")),
        "max_mv": _f(src.get("max_mv")),
        "min_pe": _f(src.get("min_pe")),
        "max_pe": _f(src.get("max_pe")),
        "min_pct": _f(src.get("min_pct")),
        "max_pct": _f(src.get("max_pct")),
        "min_turnover": _f(src.get("min_turnover")),
        "max_turnover": _f(src.get("max_turnover")),
        "top_n": top_n,
        "sort": sort,
    }


def is_default_screener(filters: dict[str, Any] | None) -> bool:
    f = normalize_screener_filters(filters)
    return (
        f["industry"] is None
        and f["min_mv"] is None
        and f["max_mv"] is None
        and f["min_pe"] is None
        and f["max_pe"] is None
        and f["min_pct"] is None
        and f["max_pct"] is None
        and f["min_turnover"] is None
        and f["max_turnover"] is None
        and f["top_n"] == 30
        and f["sort"] == "mv"
    )


def build_screener(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    notes: list[str] = []
    f = normalize_screener_filters(filters)
    trade_date = _latest_basic_date()
    if not trade_date:
        return {
            "success": True,
            "as_of": now_iso(),
            "trade_date": None,
            "filters": f,
            "industries": list(SW_L1_NAMES),
            "items": [],
            "note": "market_daily_basic 无交易日",
        }
    clauses = [
        "b.trade_date = ?",
        "i.market IN ('SH','SZ','BJ')",
        "(i.is_index = 0 OR i.is_index IS NULL)",
    ]
    params: list[Any] = [trade_date]
    if f["industry"]:
        clauses.append("c.name = ?")
        params.append(f["industry"])
    if f["min_mv"] is not None:
        clauses.append("b.total_mv >= ?")
        params.append(f["min_mv"] * MV_WAN_PER_YI)
    if f["max_mv"] is not None:
        clauses.append("b.total_mv <= ?")
        params.append(f["max_mv"] * MV_WAN_PER_YI)
    if f["min_pe"] is not None:
        clauses.append("b.pe_ttm >= ?")
        params.append(f["min_pe"])
    if f["max_pe"] is not None:
        clauses.append("b.pe_ttm <= ?")
        params.append(f["max_pe"])
    if f["min_turnover"] is not None:
        clauses.append("b.turnover_rate >= ?")
        params.append(f["min_turnover"])
    if f["max_turnover"] is not None:
        clauses.append("b.turnover_rate <= ?")
        params.append(f["max_turnover"])
    if f["min_pct"] is not None:
        clauses.append("k.pct_chg >= ?")
        params.append(f["min_pct"])
    if f["max_pct"] is not None:
        clauses.append("k.pct_chg <= ?")
        params.append(f["max_pct"])
    order = "k.pct_chg DESC" if f["sort"] == "pct" else "b.total_mv DESC"
    sql = f"""
        SELECT i.symbol, i.name, c.name AS industry, k.close, k.pct_chg,
               b.pe_ttm, b.pb, b.total_mv, b.turnover_rate
        FROM market_daily_basic b
        JOIN core_instruments i ON i.id = b.instrument_id
        LEFT JOIN market_daily_kline k
          ON k.instrument_id = b.instrument_id AND k.trade_date = b.trade_date
        LEFT JOIN core_instrument_industry_map m
          ON m.instrument_id = i.id AND m.standard = 'SW' AND m.level = 1
        LEFT JOIN core_industry_classification c ON c.id = m.industry_id
        WHERE {' AND '.join(clauses)}
        ORDER BY {order}
        LIMIT ?
    """
    params.append(int(f["top_n"]))
    rows = _query_all(sql, tuple(params))
    items = []
    for r in rows:
        items.append(
            {
                "ts_code": r.get("symbol"),
                "name": r.get("name"),
                "industry": r.get("industry"),
                "close": _round(r.get("close"), 2),
                "pct_chg": _round(r.get("pct_chg"), 2),
                "pe_ttm": _round(r.get("pe_ttm"), 2),
                "pb": _round(r.get("pb"), 2),
                "total_mv_yi": _round((_f(r.get("total_mv")) or 0) / MV_WAN_PER_YI, 2),
                "turnover_rate": _round(r.get("turnover_rate"), 2),
            }
        )
    notes.append(
        "筛选走 market_daily_basic.trade_date 索引 + 申万一 map（standard=SW,level=1）；"
        "市值单位亿=total_mv万元/10000"
    )
    n_ov = 0
    if items:
        quotes, qerr = fetch_stock_quotes([str(it.get("ts_code") or "") for it in items])
        if qerr:
            notes.append(f"实时价叠加失败：{qerr}")
        else:
            for it in items:
                qq = _to_qq_symbol(str(it.get("ts_code") or ""))
                q = quotes.get(qq or "") if qq else None
                if not q:
                    continue
                last = _round(q.get("last"), 2)
                pct = _round(q.get("change_percent"), 2)
                if last is not None:
                    it["last"] = last
                if pct is not None:
                    it["change_pct"] = pct
                if last is not None or pct is not None:
                    n_ov += 1
            if n_ov:
                notes.append(f"已叠加 {n_ov} 只腾讯实时 last/change_pct")
    if n_ov:
        notes.insert(0, f"行情实时叠加；财务/估值截至 {trade_date}（T+1）")
    else:
        notes.insert(0, f"财务/估值截至 {trade_date}，行情非当日更新（T+1）")
    if f["industry"] and f["industry"] not in SW_L1_NAMES:
        notes.append(f"行业「{f['industry']}」不在内置 31 个申万一名称中，仍按原名匹配")
    if not items:
        notes.append("筛选无结果")
    out = {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "basic_date": trade_date,
        "filters": f,
        "industries": list(SW_L1_NAMES),
        "count": len(items),
        "items": items,
        "note": "；".join(notes) or None,
    }
    if is_intraday_session():
        out["intraday"] = True
    return out


def build_dragon_tiger() -> dict[str, Any]:
    notes: list[str] = []
    drow = _query_one("SELECT MAX(trade_date) AS d FROM flow_dragon_tiger")
    dt_date = ymd_iso((drow or {}).get("d"))
    summary: dict[str, Any] | None = None
    if not dt_date:
        notes.append("flow_dragon_tiger 空")
    else:
        agg = _query_one(
            """
            SELECT COUNT(DISTINCT t.instrument_id) AS n,
                   SUM(t.net_buy) AS net_buy,
                   SUM(t.buy_amt) AS buy_amt,
                   SUM(t.sell_amt) AS sell_amt
            FROM flow_dragon_tiger t
            WHERE t.trade_date = ?
            """,
            (dt_date,),
        )
        updown = _query_one(
            """
            SELECT
              SUM(CASE WHEN k.pct_chg > 1e-9 THEN 1 ELSE 0 END) AS up_n,
              SUM(CASE WHEN k.pct_chg < -1e-9 THEN 1 ELSE 0 END) AS down_n,
              SUM(CASE WHEN k.pct_chg IS NULL OR ABS(k.pct_chg) <= 1e-9 THEN 1 ELSE 0 END) AS flat_n
            FROM (
              SELECT DISTINCT instrument_id FROM flow_dragon_tiger WHERE trade_date = ?
            ) t
            LEFT JOIN market_daily_kline k
              ON k.instrument_id = t.instrument_id AND k.trade_date = ?
            """,
            (dt_date, dt_date),
        )
        if not updown or (
            _i((updown or {}).get("up_n")) is None
            and _query_one(
                "SELECT 1 AS x FROM market_daily_kline WHERE trade_date = ? LIMIT 1",
                (dt_date,),
            )
            is None
        ):
            notes.append(f"龙虎榜日 {dt_date} 无对应日线，涨跌分布未算")
        summary = {
            "trade_date": dt_date,
            "count": _i((agg or {}).get("n")),
            "net_buy_yi": _round((_f((agg or {}).get("net_buy")) or 0) / 1e8, 2),
            "buy_yi": _round((_f((agg or {}).get("buy_amt")) or 0) / 1e8, 2),
            "sell_yi": _round((_f((agg or {}).get("sell_amt")) or 0) / 1e8, 2),
            "up_n": _i((updown or {}).get("up_n")),
            "down_n": _i((updown or {}).get("down_n")),
            "flat_n": _i((updown or {}).get("flat_n")),
            "note": "flow_dragon_tiger 按标的去重；金额单位元÷1e8=亿；seat_name 实为上榜理由",
        }

    # 机构席位优先 flow_dragon_tiger（seat_type=机构；旧表本就是机构买卖榜）。
    # 日期用库表 MAX（数据就绪），不用 last_completed_trade_date：17:30 cutoff
    # 会让现有 17:00 eod 抓到上一交易日。
    org_items: list[dict[str, Any]] = []
    org_net = None
    org_from_flow = False
    orow = _query_one(
        "SELECT MAX(trade_date) AS d FROM flow_dragon_tiger WHERE seat_type = '机构'"
    )
    org_date = ymd_iso((orow or {}).get("d"))
    if org_date:
        org_items_raw = _query_all(
            """
            SELECT i.symbol AS ts_code, i.name,
                   t.net_buy, t.buy_amt, t.sell_amt, t.seat_name,
                   k.close, k.pct_chg
            FROM flow_dragon_tiger t
            JOIN core_instruments i ON i.id = t.instrument_id
            LEFT JOIN market_daily_kline k
              ON k.instrument_id = t.instrument_id AND k.trade_date = ?
            WHERE t.trade_date = ? AND t.seat_type = '机构'
            ORDER BY t.net_buy DESC LIMIT 15
            """,
            (org_date, org_date),
        )
        org_sum = _query_one(
            "SELECT SUM(net_buy) AS net FROM flow_dragon_tiger "
            "WHERE trade_date = ? AND seat_type = '机构'",
            (org_date,),
        )
        if org_items_raw:
            org_from_flow = True
            org_net = _round((_f((org_sum or {}).get("net")) or 0) / 1e8, 2)
            for r in org_items_raw:
                org_items.append(
                    {
                        "ts_code": r.get("ts_code"),
                        "name": r.get("name"),
                        "net_buy_yi": _round((_f(r.get("net_buy")) or 0) / 1e8, 2),
                        "buy_yi": _round((_f(r.get("buy_amt")) or 0) / 1e8, 2),
                        "sell_yi": _round((_f(r.get("sell_amt")) or 0) / 1e8, 2),
                        "close": _round(r.get("close"), 2),
                        "pct_chg": _round(r.get("pct_chg"), 2),
                        "explanation": r.get("seat_name"),
                    }
                )
            if org_date != dt_date:
                notes.append(f"机构席位表截至 {org_date}")

    if not org_from_flow:
        orow = _query_one("SELECT MAX(date) AS d FROM eastmoney_org_trade")
        org_date = ymd_iso((orow or {}).get("d"))
        if not org_date:
            notes.append("eastmoney_org_trade 空")
        else:
            org_items_raw = _query_all(
                "SELECT secucode, security_name_abbr, net_buy_amt, buy_amt, sell_amt, "
                "close_price, change_rate, explanation "
                "FROM eastmoney_org_trade WHERE date = ? "
                "ORDER BY net_buy_amt DESC LIMIT 15",
                (org_date,),
            )
            org_sum = _query_one(
                "SELECT SUM(net_buy_amt) AS net FROM eastmoney_org_trade WHERE date = ?",
                (org_date,),
            )
            org_net = _round((_f((org_sum or {}).get("net")) or 0) / 1e8, 2)
            for r in org_items_raw:
                org_items.append(
                    {
                        "ts_code": r.get("secucode"),
                        "name": r.get("security_name_abbr"),
                        "net_buy_yi": _round((_f(r.get("net_buy_amt")) or 0) / 1e8, 2),
                        "buy_yi": _round((_f(r.get("buy_amt")) or 0) / 1e8, 2),
                        "sell_yi": _round((_f(r.get("sell_amt")) or 0) / 1e8, 2),
                        "close": _round(r.get("close_price"), 2),
                        "pct_chg": _round(r.get("change_rate"), 2),
                        "explanation": r.get("explanation"),
                    }
                )
            if org_date != dt_date:
                notes.append(f"机构席位表截至 {org_date}")

    org_trend: list[dict[str, Any]] = []
    if org_from_flow:
        trend_rows = _query_all(
            "SELECT trade_date AS date, SUM(net_buy) AS net, COUNT(*) AS n "
            "FROM flow_dragon_tiger WHERE seat_type = '机构' "
            "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 5"
        )
    else:
        trend_rows = _query_all(
            "SELECT date, SUM(net_buy_amt) AS net, COUNT(*) AS n "
            "FROM eastmoney_org_trade GROUP BY date ORDER BY date DESC LIMIT 5"
        )
    for r in reversed(trend_rows):
        org_trend.append(
            {
                "date": ymd_iso(r.get("date")),
                "net_buy_yi": _round((_f(r.get("net")) or 0) / 1e8, 2),
                "count": _i(r.get("n")),
            }
        )

    youzi: list[dict[str, Any]] = []
    youzi_top = None
    hm_date = ymd_compact(dt_date) or ymd_compact(org_date)
    if hm_date:
        items, err = fetch_tushare_api("hm_detail", trade_date=hm_date)
        if err:
            items2, err2 = fetch_tushare(
                "/api/v1/tushare/flow/hm-detail",
                {"trade_date": hm_date, "limit": 2000},
                timeout=25.0,
            )
            if err2:
                notes.append(
                    f"游资明细不可用（本地 seat_name 为上榜理由，非营业部）：{err}；{err2}"
                )
            else:
                items = items2
        if items:
            by: dict[str, float] = {}
            for it in items:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("hm_name") or it.get("exalter") or it.get("hm_orgs") or "").strip()
                if not name:
                    continue
                net = _f(it.get("net_amount") if it.get("net_amount") is not None else it.get("net_buy"))
                if net is None:
                    buy = _f(it.get("buy_amount") if it.get("buy_amount") is not None else it.get("buy")) or 0.0
                    sell = _f(it.get("sell_amount") if it.get("sell_amount") is not None else it.get("sell")) or 0.0
                    net = buy - sell
                by[name] = by.get(name, 0.0) + net
            ranked = sorted(by.items(), key=lambda x: x[1], reverse=True)
            youzi = [
                {"name": n, "net_buy_yi": _round(v / 1e8, 2)}
                for n, v in ranked[:10]
            ]
            if youzi:
                youzi_top = youzi[0]
            notes.append(f"游资席位来自 tushare hm_detail {ymd_iso(hm_date)}，按游资名聚合净买额（元÷1e8）")
        if not youzi:
            items2, err2 = fetch_tushare(
                "/api/v1/tushare/flow/top-inst",
                {"trade_date": hm_date, "limit": 6000},
                timeout=25.0,
            )
            if err2:
                notes.append(f"top_inst 兜底失败：{err2}")
            elif items2:
                by2: dict[str, float] = {}
                for it in items2:
                    if not isinstance(it, dict):
                        continue
                    name = str(it.get("exalter") or "").strip()
                    if not name or "机构专用" in name:
                        continue
                    net = _f(it.get("net_buy"))
                    if net is None:
                        continue
                    by2[name] = by2.get(name, 0.0) + net
                ranked2 = sorted(by2.items(), key=lambda x: x[1], reverse=True)
                youzi = [
                    {"name": n, "net_buy_yi": _round(v / 1e8, 2)}
                    for n, v in ranked2[:10]
                ]
                if youzi:
                    youzi_top = youzi[0]
                    notes.append(
                        f"游资/营业部来自 tushare top_inst {ymd_iso(hm_date)}"
                        "（hm_detail 无权限），已排除机构专用，净买额元÷1e8"
                    )
            else:
                notes.append(f"tushare top_inst {ymd_iso(hm_date)} 空")

    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": dt_date,
        "summary": summary,
        "org_date": org_date,
        "org_net_yi": org_net,
        "org_items": org_items,
        "org_trend": org_trend,
        "youzi": youzi,
        "youzi_top": youzi_top,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_valuation_risk() -> dict[str, Any]:
    notes: list[str] = []
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    breadth = read_breadth(trade_date) if trade_date else None
    if not breadth:
        breadth = read_latest_breadth()
        if breadth:
            notes.append(f"宽度表当日缺，改用 {breadth.get('trade_date')}")
    if breadth and breadth.get("trade_date"):
        trade_date = ymd_iso(breadth.get("trade_date")) or trade_date
    cheap = {
        "pb_below1": _i((breadth or {}).get("pb_below1")) if breadth else None,
        "low_price3": _i((breadth or {}).get("low_price3")) if breadth else None,
        "low_price5": _i((breadth or {}).get("low_price5")) if breadth else None,
    }
    if cheap["pb_below1"] is None:
        notes.append("破净/低价列尚未由 crawl 回写")

    heatmap, hn = _industry_heatmap()
    notes.extend(hn)

    y10, y10_date = fetch_cn_10y()
    if y10 is None:
        notes.append("10Y 国债缺失，股债性价比未算")
    idx_rows = []
    for ts, name in (("000300.SH", "沪深300"), ("000001.SH", "上证指数")):
        latest = _query_one(
            "SELECT trade_date, pe, pe_ttm, pb FROM index_valuation_daily "
            "WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 1",
            (ts,),
        )
        hist = _query_all(
            "SELECT pe, pe_ttm FROM index_valuation_daily WHERE ts_code = ?",
            (ts,),
        )
        pe_hist = [_f(r.get("pe_ttm")) or _f(r.get("pe")) for r in hist]
        pe_hist = [v for v in pe_hist if v is not None and v > 0]
        pe_ttm = _f((latest or {}).get("pe_ttm"))
        pe = _f((latest or {}).get("pe"))
        pe_for = pe_ttm if pe_ttm and pe_ttm > 0 else pe
        ey = _round(100.0 / pe_for, 2) if pe_for and pe_for > 0 else None
        rp = _round(ey - y10, 2) if ey is not None and y10 is not None else None
        idx_rows.append(
            {
                "ts_code": ts,
                "name": name,
                "pe": _round(pe, 2),
                "pe_ttm": _round(pe_ttm, 2),
                "pb": _round((latest or {}).get("pb"), 2),
                "pe_pctile": _pctile(pe_hist, pe_for) if pe_for else None,
                "earnings_yield_pct": ey,
                "cn_10y_pct": y10,
                "equity_bond_spread_pct": rp,
                "val_date": ymd_iso((latest or {}).get("trade_date")) if latest else None,
            }
        )
        if latest:
            break
    if not any(r.get("pe_ttm") or r.get("pe") for r in idx_rows):
        notes.append("index_valuation_daily 空，指数 PE 分位缺")

    hs = next((r for r in idx_rows if r.get("ts_code") == "000300.SH"), idx_rows[0] if idx_rows else {})
    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "cheap_stats": cheap,
        "industry_heatmap": heatmap,
        "index_valuation": idx_rows,
        "equity_bond": {
            "name": hs.get("name"),
            "pe_ttm": hs.get("pe_ttm"),
            "earnings_yield_pct": hs.get("earnings_yield_pct"),
            "cn_10y_pct": y10,
            "cn_10y_date": y10_date,
            "spread_pct": hs.get("equity_bond_spread_pct"),
            "rule": "股债性价比 = 100/pe_ttm − 10Y国债（百分点）",
        },
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_supply_demand() -> dict[str, Any]:
    notes: list[str] = []
    today = today_bj()
    start = today.strftime("%Y%m%d")
    end30 = (today + timedelta(days=30)).strftime("%Y%m%d")
    start10 = (today - timedelta(days=10)).strftime("%Y%m%d")
    start_rep = (today - timedelta(days=30)).strftime("%Y%m%d")

    ipo_items: list[dict[str, Any]] = []
    ipo, ipo_err = fetch_tushare_api("new_share", start_date=start, end_date=end30)
    if ipo_err:
        notes.append(ipo_err)
        ipo = []
    for it in ipo:
        if not isinstance(it, dict):
            continue
        ipo_items.append(
            {
                "ts_code": it.get("ts_code"),
                "sub_code": it.get("sub_code"),
                "name": it.get("name"),
                "ipo_date": ymd_iso(it.get("ipo_date")),
                "issue_date": ymd_iso(it.get("issue_date")),
                "price": _round(it.get("price"), 2),
                "pe": _round(it.get("pe"), 2),
                "funds_yi": _round((_f(it.get("funds")) or 0) / MV_WAN_PER_YI, 2),
                "market_amount": _round(it.get("market_amount"), 2),
                "amount": _round(it.get("amount"), 2),
                "limit_amount": _round(it.get("limit_amount"), 2),
                "ballot": _round(it.get("ballot"), 4),
            }
        )
    ipo_items.sort(key=lambda x: x.get("ipo_date") or "9999")
    if not ipo_items and not ipo_err:
        notes.append("未来 30 日 new_share 空")

    floats, ferr = fetch_tushare(
        "/api/v1/tushare/fina/share-float",
        {"start_date": start, "end_date": end30, "limit": 2000},
        timeout=30.0,
    )
    if ferr:
        notes.append(ferr)
        floats = []
    codes = [str(it.get("ts_code") or "") for it in floats if isinstance(it, dict)]
    closes = _latest_closes(codes)
    float_rows = []
    total_mv = 0.0
    mv_hit = 0
    for it in floats:
        if not isinstance(it, dict):
            continue
        ts = str(it.get("ts_code") or "")
        sh = _f(it.get("float_share"))
        px = closes.get(ts)
        mv_yi = None
        if sh is not None and px is not None:
            # float_share 单位=股 × 元 / 1e8 = 亿（tushare share_float 的 float_share 是股）
            mv_yi = sh * px / 1e8
            total_mv += mv_yi
            mv_hit += 1
        float_rows.append(
            {
                "ts_code": ts,
                "name": it.get("holder_name"),
                "float_date": ymd_iso(it.get("float_date")),
                "float_share": _round(sh, 2),
                "float_ratio": _round(it.get("float_ratio"), 4),
                "share_type": it.get("share_type"),
                "close": _round(px, 2),
                "float_mv_yi": _round(mv_yi, 2),
            }
        )
    float_rows.sort(key=lambda x: x.get("float_mv_yi") or 0, reverse=True)
    codes_u = {r["ts_code"] for r in float_rows if r.get("ts_code")}
    if floats and mv_hit < len(codes_u):
        notes.append(f"解禁市值：{len(codes_u) - mv_hit} 只缺最新收盘，未计入合计")

    holders, herr = fetch_tushare_api("stk_holdertrade", start_date=start10, end_date=start)
    if herr:
        notes.append(herr)
        holders = []
    holder_rows = []
    for it in holders:
        if not isinstance(it, dict):
            continue
        vol = _f(it.get("change_vol"))
        px = _f(it.get("avg_price"))
        amt = None
        if vol is not None and px is not None:
            amt = vol * px / MV_WAN_PER_YI
        holder_rows.append(
            {
                "ts_code": it.get("ts_code"),
                "name": it.get("holder_name"),
                "ann_date": ymd_iso(it.get("ann_date")),
                "in_de": it.get("in_de"),
                "change_vol": _round(vol, 2),
                "change_ratio": _round(it.get("change_ratio"), 4),
                "avg_price": _round(px, 2),
                "amount_yi": _round(amt, 2),
            }
        )
    de_rows = [x for x in holder_rows if str(x.get("in_de") or "").upper() == "DE"]
    in_rows = [x for x in holder_rows if str(x.get("in_de") or "").upper() == "IN"]
    de_rows.sort(key=lambda x: abs(x.get("amount_yi") or 0), reverse=True)
    in_rows.sort(key=lambda x: abs(x.get("amount_yi") or 0), reverse=True)
    if not holder_rows and not herr:
        notes.append("近 10 日 stk_holdertrade 空")

    reps, rerr = fetch_tushare(
        "/api/v1/tushare/fina/repurchase",
        {"start_date": start_rep, "end_date": start, "limit": 2000},
        timeout=30.0,
    )
    if rerr:
        notes.append(rerr)
        reps = []
    rep_rows = []
    for it in reps:
        if not isinstance(it, dict):
            continue
        amt = _f(it.get("amount") if it.get("amount") is not None else it.get("vol"))
        # tushare repurchase.amount 多为万元
        amt_yi = amt / MV_WAN_PER_YI if amt is not None else None
        rep_rows.append(
            {
                "ts_code": it.get("ts_code"),
                "ann_date": ymd_iso(it.get("ann_date") or it.get("end_date")),
                "end_date": ymd_iso(it.get("end_date")),
                "amount_yi": _round(amt_yi, 2),
                "proc": it.get("proc") or it.get("progress"),
            }
        )
    rep_rows.sort(key=lambda x: x.get("amount_yi") or 0, reverse=True)
    if not rep_rows and not rerr:
        notes.append("近 30 日回购空")

    return {
        "success": True,
        "as_of": now_iso(),
        "window": {"ipo": f"{ymd_iso(start)}~{ymd_iso(end30)}", "holder": "近10日", "repurchase": "近30日"},
        "ipo": {"count": len(ipo_items), "items": ipo_items[:30]},
        "unlock": {
            "count": len(codes_u),
            "float_mv_yi": _round(total_mv, 2) if mv_hit else None,
            "items": float_rows[:5],
        },
        "holder_trade": {
            "de_count": len(de_rows),
            "in_count": len(in_rows),
            "de_top": de_rows[:5],
            "in_top": in_rows[:5],
            "unit": "change_vol万股×均价元/10000=亿",
        },
        "repurchase": {
            "count": len(rep_rows),
            "items": rep_rows[:5],
            "unit": "amount万元/10000=亿",
        },
        "note": "；".join([x for x in notes if x]) or None,
    }


def _yesterday_limit_live(prev: str, today: str) -> tuple[dict[str, Any] | None, list[str]]:
    """昨涨停今表现：选股通昨涨停池 + 腾讯实时涨跌。失败个股保持昨值+note。"""
    notes: list[str] = []
    pools, err = _xgb_pools_for_date(prev)
    src = list(pools.get("limit_up") or [])
    if not src:
        notes.append(err or f"选股通涨停池 {prev} 空")
        return None, notes
    detail: list[dict[str, Any]] = []
    for it in src:
        if not isinstance(it, dict):
            continue
        detail.append(
            {
                "ts_code": it.get("symbol") or it.get("ts_code"),
                "name": it.get("stock_chi_name") or it.get("name"),
                "pct_chg": _round(it.get("change_percent"), 2),
                "yest_pct": _round(it.get("change_percent"), 2),
                "price": _round(it.get("price"), 2),
            }
        )
    quotes, qerr = fetch_stock_quotes([str(x.get("ts_code") or "") for x in detail])
    if qerr:
        notes.append(f"昨涨停实时报价失败：{qerr}")
    fail_n = 0
    pcts: list[float] = []
    red = 0
    for d in detail:
        qq = _to_qq_symbol(str(d.get("ts_code") or ""))
        q = quotes.get(qq or "") if qq else None
        live_pct = _round((q or {}).get("change_percent"), 2) if q else None
        if live_pct is not None:
            d["pct_chg"] = live_pct
            d["last"] = _round(q.get("last"), 2)
            d["live"] = True
        else:
            d["note"] = "实时报价失败，保持昨值"
            fail_n += 1
        p = _f(d.get("pct_chg"))
        if p is None:
            continue
        pcts.append(p)
        if p > 1e-9:
            red += 1
    if fail_n:
        notes.append(f"昨涨停 {fail_n} 只实时报价失败，已保持昨值")
    detail.sort(key=lambda x: x.get("pct_chg") if x.get("pct_chg") is not None else -999, reverse=True)
    notes.append(f"昨涨停今表现来自选股通 {prev} + 腾讯实时")
    return {
        "prev_date": prev,
        "trade_date": today,
        "limit_up_n": len(detail),
        "matched": len(detail) - fail_n,
        "avg_pct": _round(sum(pcts) / len(pcts), 2) if pcts else None,
        "red_rate": _round(red / len(pcts), 4) if pcts else None,
        "top5": detail[:5],
        "items": detail,
    }, notes


def _live_sw_sector_1d() -> tuple[dict[str, float], str | None]:
    """申万 L1 等权 1 日涨跌：{行业名: pct}。盘中=实时，盘后=当日收盘聚合。失败返回 ({}, err)。"""
    try:
        from services.realtime_market_breadth import fetch_market_breadth
        mb = fetch_market_breadth()
    except Exception as exc:  # noqa: BLE001
        return {}, f"行业实时聚合失败：{exc}"
    if not mb or mb.get("success") is False:
        return {}, "行业实时聚合无数据"
    out: dict[str, float] = {}
    for s in mb.get("sectors") or []:
        if not isinstance(s, dict):
            continue
        name = s.get("name")
        pct = _f(s.get("pct"))
        if name and pct is not None:
            out[str(name)] = pct
    if not out:
        return {}, "行业实时聚合无数据"
    return out, None


def build_insights() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
    if live:
        trade_date = session_trade_date()
    else:
        trade_date, n0 = resolve_trade_date()
        notes.extend(n0)
    l1, l1err = _sw_l1_codes()
    if l1err:
        notes.append(l1err)
    relation = _sw_read_relation()
    dates_rows = _query_all(
        f"SELECT DISTINCT trade_date FROM {relation} ORDER BY trade_date DESC LIMIT 25"
    )
    dates = [ymd_iso(r.get("trade_date")) for r in dates_rows]
    dates = [d for d in dates if d]
    mover_up: list[dict[str, Any]] = []
    mover_down: list[dict[str, Any]] = []
    movers: list[dict[str, Any]] = []
    if len(dates) < 2:
        notes.append("行业日线不足 2 日，轮动未算")
    else:
        d0 = dates[0]
        # 窗口与 rotation-map 统一为 20 日（2026-08-24 loop 修复）
        d5 = dates[min(19, len(dates) - 1)]
        keys0 = tuple({x for x in (d0, d0.replace("-", ""), ymd_compact(d0)) if x})
        keys5 = tuple({x for x in (d5, d5.replace("-", ""), ymd_compact(d5)) if x})
        ph = ",".join(["?"] * len(l1))
        ph0 = ",".join(["?"] * len(keys0))
        ph5 = ",".join(["?"] * len(keys5))
        rows0 = _query_all(
            f"SELECT ts_code, name, pct_change, change FROM {relation} "
            f"WHERE trade_date IN ({ph0}) AND ts_code IN ({ph})",
            (*keys0, *sorted(l1)),
        )
        rows5 = _query_all(
            f"SELECT ts_code, name, pct_change, change FROM {relation} "
            f"WHERE trade_date IN ({ph5}) AND ts_code IN ({ph})",
            (*keys5, *sorted(l1)),
        )

        def _pct(r: dict[str, Any]) -> float | None:
            return _f(r.get("pct_change") if r.get("pct_change") is not None else r.get("change"))

        def _rank_map(rows: list[dict[str, Any]]) -> dict[str, tuple[int, dict[str, Any]]]:
            scored = [( _pct(r), r) for r in rows if _pct(r) is not None]
            scored.sort(key=lambda x: x[0], reverse=True)
            return {str(r.get("ts_code") or ""): (i + 1, r) for i, (_, r) in enumerate(scored)}

        m0 = _rank_map(rows0)
        m5 = _rank_map(rows5)
        movers = []
        for ts, (rk0, r0) in m0.items():
            if ts not in m5:
                continue
            rk5, r5 = m5[ts]
            delta = rk5 - rk0  # 正=排名上升（数字变小）
            movers.append(
                {
                    "ts_code": ts,
                    "name": r0.get("name") or r5.get("name"),
                    "rank_now": rk0,
                    "rank_prev": rk5,
                    "rank_delta": delta,
                    "pct_now": _round(_pct(r0), 2),
                    "pct_prev": _round(_pct(r5), 2),
                    "from_date": d5,
                    "to_date": d0,
                }
            )
        movers.sort(key=lambda x: x["rank_delta"], reverse=True)
        mover_up = [x for x in movers if x["rank_delta"] > 0][:5]
        mover_down = [x for x in movers if x["rank_delta"] < 0]
        mover_down.sort(key=lambda x: x["rank_delta"])
        mover_down = mover_down[:5]
        if not movers:
            notes.append("行业轮动：两日 L1 无法对齐")
    live_1d_ok = False
    if movers:
        live_pcts, lerr = _live_sw_sector_1d()
        if live_pcts:
            scored_live = sorted(live_pcts.items(), key=lambda x: x[1], reverse=True)
            live_rank = {name: i + 1 for i, (name, _) in enumerate(scored_live)}
            for m in movers:
                nm = str(m.get("name") or "")
                if nm not in live_pcts:
                    continue
                m["pct_now"] = _round(live_pcts[nm], 2)
                m["rank_now"] = live_rank.get(nm)
                if m.get("rank_prev") is not None and m["rank_now"] is not None:
                    m["rank_delta"] = m["rank_prev"] - m["rank_now"]
                m["pct1d_live"] = True
            movers.sort(key=lambda x: x["rank_delta"] if x.get("rank_delta") is not None else -999, reverse=True)
            mover_up = [x for x in movers if (x.get("rank_delta") or 0) > 0][:5]
            mover_down = [x for x in movers if (x.get("rank_delta") or 0) < 0]
            mover_down.sort(key=lambda x: x["rank_delta"])
            mover_down = mover_down[:5]
            live_1d_ok = True
            if live:
                notes.append("1 日行业涨跌为盘中实时（等权）")
            else:
                notes.append("1 日行业涨跌为当日收盘聚合（申万 L1 等权）")
        elif lerr:
            notes.append(lerr)
    if not live_1d_ok:
        notes.append("1 日行业涨跌回退镜像表（腾讯聚合不可用）")

    prev = None
    if trade_date:
        try:
            prev = _prev_open_trade_date(date.fromisoformat(trade_date))
        except ValueError:
            prev = _prev_trade_date(trade_date)
        if not prev:
            prev = _prev_trade_date(trade_date)
    yday: dict[str, Any] | None = None
    if trade_date and prev:
        yday, yn = _yesterday_limit_live(prev, trade_date)
        notes.extend(yn)
    else:
        notes.append("无昨/今日交易日，涨停次日表现未算")

    hist = _query_all(
        "SELECT trade_date, up_count, down_count, limit_up, breadth20 "
        "FROM a_share_breadth_daily ORDER BY trade_date DESC LIMIT 20"
    )
    series = []
    for r in reversed(hist):
        up = _f(r.get("up_count"))
        down = _f(r.get("down_count"))
        ratio = None
        if up is not None and down is not None and (up + down) > 0:
            ratio = _round(up / (up + down), 4)
        series.append(
            {
                "date": ymd_iso(r.get("trade_date")),
                "up_count": _i(r.get("up_count")),
                "down_count": _i(r.get("down_count")),
                "limit_up": _i(r.get("limit_up")),
                "breadth20": _round(r.get("breadth20"), 4),
                "up_down_ratio": ratio,
            }
        )
    if len(series) < 5:
        notes.append(f"情绪趋势仅 {len(series)} 日（不足 20）")

    limit_board: dict[str, Any] = {"items": [], "dist": [], "count": None}
    if trade_date:
        xgb_counts, xln = fetch_limit_counts(trade_date)
        notes.extend(xln)
        limit_board["count"] = xgb_counts.get("limit_up")
        rows: list[dict[str, Any]] = []
        dist: dict[int, int] = {}
        if live:
            rows = fetch_limit_pool_items(trade_date, "limit_up")
            for it in rows:
                n = _i(it.get("limit_times"))
                if n is not None:
                    bucket = n if n < 5 else 5
                    dist[bucket] = dist.get(bucket, 0) + 1
            if rows:
                notes.append(f"涨停复盘来自选股通 {trade_date}")
            else:
                notes.append(f"选股通 {trade_date} 涨停池空，涨停复盘保持空名单")
        else:
            u_items, uerr = fetch_tushare(
                "/api/v1/tushare/stock/limit/list",
                {"trade_date": ymd_compact(trade_date), "limit_type": "U", "limit": 6000},
                timeout=30.0,
            )
            if uerr:
                notes.append(uerr)
            for it in u_items or []:
                if not isinstance(it, dict):
                    continue
                n = _i(it.get("limit_times") if it.get("limit_times") is not None else it.get("nums"))
                if n is not None:
                    bucket = n if n < 5 else 5
                    dist[bucket] = dist.get(bucket, 0) + 1
                rows.append(
                    {
                        "ts_code": it.get("ts_code"),
                        "name": it.get("name"),
                        "industry": it.get("industry"),
                        "close": _round(it.get("close"), 2),
                        "pct_chg": _round(it.get("pct_chg"), 2),
                        "amount": _round(it.get("amount"), 2),
                        "fd_amount": _round(it.get("fd_amount"), 2),
                        "limit_times": n,
                        "up_stat": it.get("up_stat"),
                    }
                )
            if not rows:
                rows = fetch_limit_pool_items(trade_date, "limit_up")
        rows.sort(key=lambda x: x.get("amount") or x.get("limit_times") or 0, reverse=True)
        limit_board["items"] = rows[:10]
        limit_board["dist"] = [
            {"nums": k, "label": (f"{k}板" if k < 5 else "5板+"), "count": dist[k]}
            for k in sorted(dist.keys())
        ]
        if limit_board["count"] is None:
            notes.append("涨停复盘家数空（不记 0）")

    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "rotation": {"up": mover_up, "down": mover_down},
        "yesterday_limit": yday,
        "emotion_trend": series,
        "limit_review": limit_board,
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
    return out


# ---------------------------------------------------------------------------
# 阶段 3：AI 洞察（规则生成 + 可选 LLM 润色）
# ---------------------------------------------------------------------------

def _ai_brief_llm_timeout() -> float:
    raw = os.getenv("FIN_DATA_AI_PICK_LLM_TIMEOUT", str(AI_BRIEF_LLM_TIMEOUT_DEFAULT))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return AI_BRIEF_LLM_TIMEOUT_DEFAULT


def _ai_brief_max_tokens() -> int:
    raw = os.getenv("DEEPSEEK_MAX_TOKENS", str(AI_BRIEF_LLM_MAX_TOKENS_DEFAULT))
    try:
        n = int(raw)
        return n if n > 0 else AI_BRIEF_LLM_MAX_TOKENS_DEFAULT
    except (TypeError, ValueError):
        return AI_BRIEF_LLM_MAX_TOKENS_DEFAULT


def _ai_brief_llm_chat(system: str, user: str) -> tuple[str | None, str | None]:
    """DeepSeek chat。独立 5s 超时，失败 (None, reason)，不抛、不重试。"""
    timeout = _ai_brief_llm_timeout()
    if timeout <= 0:
        return None, "timeout_disabled"
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None, "no_key"
    base_url = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip().rstrip("/")
    model = (os.getenv("DEEPSEEK_MODEL") or "deepseek-chat").strip() or "deepseek-chat"
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": _ai_brief_max_tokens(),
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
        log.info("ai-daily-brief LLM fallback: %s", str(exc)[:180])
        return None, str(exc)[:120]


def _snapshot_or_build(endpoint: str, builder) -> tuple[dict[str, Any] | None, str | None]:
    """优先读当日快照，miss 再调 builder。失败 (None, note)。"""
    snap = read_snapshot(endpoint)
    if snap and isinstance(snap.get("payload"), dict):
        payload = snap["payload"]
        if payload.get("success") is not False:
            return payload, None
    try:
        data = builder()
    except Exception as exc:  # noqa: BLE001
        return None, f"{endpoint} 聚合失败：{str(exc)[:160]}"
    if not isinstance(data, dict):
        return None, f"{endpoint} 返回空"
    if data.get("success") is False:
        return None, str(data.get("note") or data.get("error") or f"{endpoint} 失败")[:240]
    return data, None


def _fmt_signed(v: Any, nd: int = 2, suffix: str = "") -> str:
    n = _f(v)
    if n is None:
        return "—"
    sign = "+" if n > 0 else ""
    return f"{sign}{n:.{nd}f}{suffix}"


def _fmt_num(v: Any, nd: int = 2, suffix: str = "") -> str:
    n = _f(v)
    if n is None:
        return "—"
    if nd == 0:
        return f"{int(round(n))}{suffix}"
    return f"{n:.{nd}f}{suffix}"


def _cycle_thermo_level(score: float | None) -> str | None:
    """与 overview 温度计档位统一（复用 thermometer_level）。"""
    return thermometer_level(score)


def _yesterday_limit_perf(trade_date: str | None) -> tuple[dict[str, Any] | None, list[str]]:
    """昨涨停今表现。avg_pct / up_ratio（红盘率）。"""
    notes: list[str] = []
    prev = _prev_trade_date(trade_date)
    if not trade_date or not prev:
        return None, ["无昨/今日交易日，涨停次日表现未算"]
    y_items, yerr = fetch_tushare(
        "/api/v1/tushare/stock/limit/list",
        {"trade_date": ymd_compact(prev), "limit_type": "U", "limit": 6000},
        timeout=30.0,
    )
    if yerr:
        return None, [yerr]
    if not y_items:
        return None, [f"limit_list_d {prev} 涨停空"]
    codes = [str(it.get("ts_code") or "") for it in y_items if isinstance(it, dict) and it.get("ts_code")]
    today_rows: list[dict[str, Any]] = []
    if codes:
        ph = ",".join(["?"] * len(codes))
        today_rows = _query_all(
            f"SELECT i.symbol, i.name, k.pct_chg FROM market_daily_kline k "
            f"JOIN core_instruments i ON i.id = k.instrument_id "
            f"WHERE k.trade_date = ? AND i.symbol IN ({ph})",
            (trade_date, *codes),
        )
    pcts: list[float] = []
    red = 0
    for r in today_rows:
        p = _f(r.get("pct_chg"))
        if p is None:
            continue
        pcts.append(p)
        if p > 1e-9:
            red += 1
    if len(pcts) < len(codes):
        notes.append(f"昨日涨停 {len(codes)} 只，今日日线命中 {len(pcts)}")
    return {
        "prev_date": prev,
        "trade_date": trade_date,
        "limit_up_n": len(codes),
        "matched": len(pcts),
        "avg_pct": _round(sum(pcts) / len(pcts), 2) if pcts else None,
        "up_ratio": _round(red / len(pcts), 4) if pcts else None,
    }, notes


def build_ai_daily_brief() -> dict[str, Any]:
    notes: list[str] = []
    overview, e1 = _snapshot_or_build("overview", build_overview)
    if e1:
        notes.append(e1)
    flows, e2 = _snapshot_or_build("flows", build_flows)
    if e2:
        notes.append(e2)
    sentiment, e3 = _snapshot_or_build("sentiment", build_sentiment)
    if e3:
        notes.append(e3)
    supply, e4 = _snapshot_or_build("supply_demand", build_supply_demand)
    if e4:
        notes.append(e4)
    insights, e5 = _snapshot_or_build("insights", build_insights)
    if e5:
        notes.append(e5)

    trade_date = None
    for src in (overview, sentiment, flows):
        if src and src.get("trade_date"):
            trade_date = ymd_iso(src.get("trade_date"))
            break
    if not trade_date:
        trade_date, n0 = resolve_trade_date()
        notes.extend(n0)

    ov = overview or {}
    fl = flows or {}
    se = sentiment or {}
    sd = supply or {}
    ig = insights or {}
    breadth = ov.get("breadth") or se.get("breadth") or {}
    thermo = ov.get("thermometer") or se.get("thermometer") or {}
    indices = ov.get("indices") or []
    sh = next((x for x in indices if x.get("ts_code") == "000001.SH"), None)
    sz = next((x for x in indices if x.get("ts_code") == "399001.SZ"), None)
    cy = next((x for x in indices if x.get("ts_code") == "399006.SZ"), None)

    s1 = [
        f"上证{_fmt_signed((sh or {}).get('pct_chg'), 2, '%')}、"
        f"深成{_fmt_signed((sz or {}).get('pct_chg'), 2, '%')}、"
        f"创业板{_fmt_signed((cy or {}).get('pct_chg'), 2, '%')}",
        f"涨{ _fmt_num(breadth.get('up_count'), 0) } / 跌{ _fmt_num(breadth.get('down_count'), 0) }",
        f"两市成交{_fmt_num(breadth.get('amount_total'), 0, '亿')}"
        + (
            f"（20日均{_fmt_num(breadth.get('amount_avg20'), 0, '亿')}）"
            if breadth.get("amount_avg20") is not None
            else ""
        ),
        f"温度计{_fmt_num(thermo.get('score'), 1)}（{thermo.get('level') or '—'}）",
    ]
    if not overview:
        s1.append("总览数据不足，上列为可得字段")

    hsgt = fl.get("hsgt") or ov.get("hsgt") or {}
    margin = fl.get("margin") or ov.get("margin") or {}
    dt = fl.get("dragon_tiger") or {}
    dt_items = dt.get("items") or []
    dt_net = None
    if dt_items:
        vals = [_f(x.get("net_buy")) for x in dt_items if isinstance(x, dict)]
        vals = [v for v in vals if v is not None]
        if vals:
            dt_net = _round(sum(vals) / 1e8, 2)
    blocks = fl.get("block_trade") or []
    block_amt = _round(sum((_f(x.get("amount")) or 0) for x in blocks if isinstance(x, dict)), 2) if blocks else None
    s2 = [
        f"北向净流入{_fmt_signed((hsgt or {}).get('north_money_yi'), 1, '亿')}",
        f"融资余额{_fmt_num((margin or {}).get('rzye_yi'), 0, '亿')}、"
        f"融资买入{_fmt_num((margin or {}).get('rzmre_yi'), 0, '亿')}",
        f"龙虎榜净买合计{_fmt_num(dt_net, 2, '亿')}（{len(dt_items)} 家上榜）"
        if dt_items
        else "龙虎榜净买暂缺",
        f"大宗成交{len(blocks)} 笔、金额合计{_fmt_num(block_amt, 2)}"
        if blocks
        else "大宗当日空或未出",
    ]
    if not flows:
        s2.append("资金端点不足，部分字段留空")

    rot = (ig.get("rotation") or {}) if ig else {}
    up3 = (rot.get("up") or [])[:3]
    down3 = (rot.get("down") or [])[:3]
    s3: list[str] = []
    if up3:
        s3.append(
            "近5日排名上升："
            + "、".join(
                f"{x.get('name') or x.get('ts_code')}(Δ{ _fmt_signed(x.get('rank_delta'), 0) })" for x in up3
            )
        )
    else:
        s3.append("近5日排名上升：暂无")
    if down3:
        s3.append(
            "近5日排名下降："
            + "、".join(
                f"{x.get('name') or x.get('ts_code')}(Δ{ _fmt_signed(x.get('rank_delta'), 0) })" for x in down3
            )
        )
    else:
        s3.append("近5日排名下降：暂无")
    if not insights:
        s3.append("洞察端点不足，轮动未对齐")

    lim = se.get("limit") or {}
    ladder = se.get("ladder") or {}
    cpt = (se.get("strongest_boards") or [])[:3]
    s4 = [
        f"涨停{_fmt_num(lim.get('up'), 0)} / 跌停{_fmt_num(lim.get('down'), 0)} / 炸板{_fmt_num(lim.get('zha'), 0)}",
        f"连板最高{_fmt_num(ladder.get('highest'), 0, '板')}，分布 "
        + (
            "、".join(f"{x.get('nums')}板×{x.get('count')}" for x in (ladder.get("dist") or [])[:6])
            or "—"
        ),
    ]
    if cpt:
        s4.append(
            "最强板块："
            + "、".join(
                f"{x.get('name') or x.get('ts_code')}(涨停{ _fmt_num(x.get('up_nums'), 0) }/连板{ _fmt_num(x.get('days'), 0) }日)"
                for x in cpt
            )
        )
    else:
        s4.append("最强板块暂缺")
    if not sentiment:
        s4.append("情绪端点不足")

    ipo = sd.get("ipo") or {}
    unlock = sd.get("unlock") or {}
    ht = sd.get("holder_trade") or {}
    rp = sd.get("repurchase") or {}
    s5 = [
        f"未来30日 IPO 申购{_fmt_num(ipo.get('count'), 0)} 只",
        f"解禁{_fmt_num(unlock.get('count'), 0)} 家、市值{_fmt_num(unlock.get('float_mv_yi'), 1, '亿')}",
        f"近10日减持{_fmt_num(ht.get('de_count'), 0)} / 增持{_fmt_num(ht.get('in_count'), 0)}",
        f"近30日回购{_fmt_num(rp.get('count'), 0)} 条",
    ]
    if not supply:
        s5.append("供需端点不足")

    risk: list[str] = []
    score = _f(thermo.get("score"))
    if score is not None and (score < 20 or score > 80):
        risk.append(f"温度计极值 {score:.1f}（{thermo.get('level') or '—'}）")
    b20 = _f(breadth.get("breadth20"))
    if b20 is not None and b20 < 0.10:
        risk.append(f"宽度偏低（站上20日均线 {b20 * 100:.1f}%）")
    unlock_n = _i(unlock.get("count"))
    unlock_mv = _f(unlock.get("float_mv_yi"))
    if unlock_n is not None and unlock_n >= 50:
        risk.append(f"解禁高峰：未来30日 {unlock_n} 家")
    elif unlock_mv is not None and unlock_mv >= 200:
        risk.append(f"解禁市值偏高 {_fmt_num(unlock_mv, 1, '亿')}")
    val_high = []
    idx_items = []
    idx_payload, _ie = _snapshot_or_build("indices", build_indices)
    if idx_payload:
        idx_items = idx_payload.get("items") or []
        for it in idx_items:
            if not isinstance(it, dict):
                continue
            pc = _f(it.get("pe_pctile"))
            if pc is not None and pc >= 80:
                val_high.append(f"{it.get('name') or it.get('ts_code')} PE分位{pc:.0f}%")
    if val_high:
        risk.append("估值高分区：" + "、".join(val_high[:4]))
    s6 = risk if risk else ["暂无明显预警"]

    sections = [
        {"title": "今日概览", "lines": s1},
        {"title": "资金动向", "lines": s2},
        {"title": "行业轮动", "lines": s3},
        {"title": "涨停复盘摘要", "lines": s4},
        {"title": "供需动态", "lines": s5},
        {"title": "风险与关注", "lines": s6},
    ]
    md_parts = [f"# A股市场日报（{trade_date or '—'}）"]
    for sec in sections:
        md_parts.append(f"## {sec['title']}")
        for line in sec["lines"]:
            md_parts.append(f"- {line}")
    brief_md = "\n".join(md_parts)

    summary_llm = None
    llm_used = False
    llm_err = None
    degraded = False
    content, llm_err = _ai_brief_llm_chat(
        "你是A股盘面编辑。根据给定的6节事实，用100-150字写一段中文摘要。"
        "只改写、不编造数字；不要投资建议；不要标题。",
        brief_md[:4000],
    )
    if content:
        summary_llm = content[:400]
        llm_used = True
    elif llm_err:
        notes.append(f"LLM 摘要降级：{llm_err}")
        degraded = True

    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "brief_md": brief_md,
        "sections": sections,
        "summary_llm": summary_llm,
        "llm_used": llm_used,
        "degraded": degraded,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_ai_limit_review() -> dict[str, Any]:
    notes: list[str] = []
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    up_items: list[dict[str, Any]] = []
    z_items: list[dict[str, Any]] = []
    down_n: int | None = None
    up_n: int | None = None
    z_n: int | None = None
    if not trade_date:
        notes.append("无交易日，涨停复盘未算")
    else:
        xgb_counts, xln = fetch_limit_counts(trade_date)
        notes.extend(xln)
        up_n = xgb_counts.get("limit_up")
        down_n = xgb_counts.get("limit_down")
        z_n = xgb_counts.get("limit_z")
        compact = ymd_compact(trade_date)
        u_raw, uerr = fetch_tushare(
            "/api/v1/tushare/stock/limit/list",
            {"trade_date": compact, "limit_type": "U", "limit": 6000},
            timeout=30.0,
        )
        if uerr:
            notes.append(uerr)
        for it in u_raw or []:
            if not isinstance(it, dict):
                continue
            up_items.append(
                {
                    "ts_code": it.get("ts_code"),
                    "name": it.get("name"),
                    "industry": it.get("industry"),
                    "fd_amount": _round(
                        it.get("fd_amount") if it.get("fd_amount") is not None else it.get("limit_amount"),
                        2,
                    ),
                    "open_times": _i(it.get("open_times") if it.get("open_times") is not None else it.get("open_num")),
                    "limit_times": _i(
                        it.get("limit_times") if it.get("limit_times") is not None else it.get("nums")
                    ),
                    "pct_chg": _round(it.get("pct_chg"), 2),
                    "amount": _round(it.get("amount"), 2),
                }
            )
        if up_items:
            up_items.sort(key=lambda x: x.get("fd_amount") or x.get("amount") or 0, reverse=True)
        else:
            up_items = fetch_limit_pool_items(trade_date, "limit_up")
        z_raw, zerr = fetch_tushare(
            "/api/v1/tushare/stock/limit/list",
            {"trade_date": compact, "limit_type": "Z", "limit": 6000},
            timeout=30.0,
        )
        if zerr:
            notes.append(zerr)
        for it in z_raw or []:
            if not isinstance(it, dict):
                continue
            z_items.append(
                {
                    "ts_code": it.get("ts_code"),
                    "name": it.get("name"),
                    "industry": it.get("industry"),
                    "fd_amount": _round(it.get("fd_amount"), 2),
                    "open_times": _i(it.get("open_times") if it.get("open_times") is not None else it.get("open_num")),
                    "limit_times": _i(
                        it.get("limit_times") if it.get("limit_times") is not None else it.get("nums")
                    ),
                    "pct_chg": _round(it.get("pct_chg"), 2),
                    "amount": _round(it.get("amount"), 2),
                }
            )
        if z_items:
            z_items.sort(key=lambda x: x.get("amount") or 0, reverse=True)
        else:
            z_items = fetch_limit_pool_items(trade_date, "limit_z")

    ladder_dist: dict[str, int] = {f"{n}板": 0 for n in range(2, 8)}
    ladder_top: list[dict[str, Any]] = []
    if trade_date:
        step_items, serr = fetch_tushare(
            "/api/v1/tushare/stock/limit/step",
            {"trade_date": ymd_compact(trade_date), "nums": "2,3,4,5,6,7,8,9,10", "limit": 2000},
            timeout=30.0,
        )
        if serr:
            notes.append(serr)
        else:
            rows = []
            for it in step_items:
                if not isinstance(it, dict):
                    continue
                n = _i(it.get("nums"))
                if n is None:
                    continue
                if 2 <= n <= 7:
                    ladder_dist[f"{n}板"] = ladder_dist.get(f"{n}板", 0) + 1
                elif n > 7:
                    ladder_dist["7板"] = ladder_dist.get("7板", 0) + 1
                rows.append({"ts_code": it.get("ts_code"), "name": it.get("name"), "nums": n})
            rows.sort(key=lambda x: x.get("nums") or 0, reverse=True)
            ladder_top = rows[:5]

    cpt: list[dict[str, Any]] = []
    if trade_date:
        cpt_items, cerr = fetch_tushare(
            "/api/v1/tushare/stock/limit/cpt",
            {"trade_date": ymd_compact(trade_date), "limit": 20},
            timeout=20.0,
        )
        if cerr:
            notes.append(cerr)
        else:
            cpt = [
                {
                    "name": it.get("name"),
                    "ts_code": it.get("ts_code"),
                    "up_nums": _i(it.get("up_nums") if it.get("up_nums") is not None else it.get("cons_nums")),
                    "days": _i(it.get("days")),
                    "up_stat": it.get("up_stat"),
                }
                for it in cpt_items[:5]
                if isinstance(it, dict)
            ]

    yday, yn = _yesterday_limit_perf(trade_date)
    notes.extend(yn)

    if up_n is not None and z_n is not None and (up_n + z_n) > 0:
        break_rate = _round(z_n / (up_n + z_n), 4)
    else:
        break_rate = None

    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "limit_up_count": up_n,
        "limit_down_count": down_n,
        "break_count": z_n,
        "break_rate": break_rate,
        "ladder": ladder_dist,
        "ladder_top": ladder_top,
        "pools": {
            "up": up_items[:20],
            "break": z_items[:10],
            "cpt": cpt,
        },
        "yesterday": {
            "avg_pct": (yday or {}).get("avg_pct"),
            "up_ratio": (yday or {}).get("up_ratio"),
            "prev_date": (yday or {}).get("prev_date"),
            "limit_up_n": (yday or {}).get("limit_up_n"),
            "matched": (yday or {}).get("matched"),
        },
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_ai_rotation_map() -> dict[str, Any]:
    notes: list[str] = []
    live = is_intraday_session()
    trade_date, n0 = resolve_trade_date()
    notes.extend(n0)
    l1, l1err = _sw_l1_codes()
    if l1err:
        notes.append(l1err)
    relation = _sw_read_relation()
    dates_rows = _query_all(
        f"SELECT DISTINCT trade_date FROM {relation} ORDER BY trade_date DESC LIMIT 80"
    )
    dates = [ymd_iso(r.get("trade_date")) for r in dates_rows]
    dates = [d for d in dates if d]
    if not dates:
        notes.append("mirror_sw_sector_daily 无交易日")
        return {
            "success": True,
            "as_of": now_iso(),
            "trade_date": trade_date,
            "matrix": [],
            "inflow_top": [],
            "outflow_top": [],
            "note": "；".join(notes),
        }
    sector_date = dates[0]
    if len(dates) < 60:
        notes.append(f"行业日线仅 {len(dates)} 日（不足 60），按现有历史计算")
    use_dates = dates[:60]
    date_keys: list[str] = []
    seen_k: set[str] = set()
    for d in use_dates:
        for k in (d, d.replace("-", ""), ymd_compact(d)):
            if k and k not in seen_k:
                seen_k.add(k)
                date_keys.append(k)
    ph_c = ",".join(["?"] * len(l1)) if l1 else ""
    ph_d = ",".join(["?"] * len(date_keys))
    rows: list[dict[str, Any]] = []
    if l1 and date_keys:
        rows = _query_all(
            f"SELECT ts_code, name, trade_date, pct_change, change, close "
            f"FROM {relation} "
            f"WHERE trade_date IN ({ph_d}) AND ts_code IN ({ph_c})",
            (*date_keys, *sorted(l1)),
        )
    if not rows:
        notes.append("按 L1 代码未命中，回退日期窗口全表")
        rows = _query_all(
            f"SELECT ts_code, name, trade_date, pct_change, change, close "
            f"FROM {relation} WHERE trade_date IN ({ph_d})",
            tuple(date_keys),
        )

    def _row_pct(r: dict[str, Any]) -> float | None:
        return _f(r.get("pct_change") if r.get("pct_change") is not None else r.get("change"))

    by_ts: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        ts = str(r.get("ts_code") or "")
        if not ts:
            continue
        r = dict(r)
        r["_iso"] = ymd_iso(r.get("trade_date"))
        by_ts.setdefault(ts, []).append(r)
    for ts, lst in by_ts.items():
        lst.sort(key=lambda x: x.get("_iso") or "")

    def _cum_pct(series: list[dict[str, Any]], n: int) -> float | None:
        if not series:
            return None
        last = series[-1]
        if n <= 1:
            return _row_pct(last)
        use_n = min(n, len(series))
        if use_n < 2:
            return None
        c0 = _f(series[-use_n].get("close"))
        c1 = _f(last.get("close"))
        if c0 and c1 and c0 != 0:
            return (c1 / c0 - 1.0) * 100.0
        acc = 1.0
        hit = 0
        for r in series[-use_n:]:
            p = _row_pct(r)
            if p is None:
                continue
            acc *= 1.0 + p / 100.0
            hit += 1
        if hit < max(1, use_n // 2):
            return None
        return (acc - 1.0) * 100.0

    raw_rows: list[dict[str, Any]] = []
    for ts, series in by_ts.items():
        name = None
        for r in reversed(series):
            if r.get("name"):
                name = r.get("name")
                break
        if name in SW_L1_NAMES:
            industry = name
        else:
            industry = name or ts
        raw_rows.append(
            {
                "ts_code": ts,
                "industry": industry,
                "pct1d": _round(_cum_pct(series, 1), 2),
                "pct5d": _round(_cum_pct(series, 5), 2),
                "pct20d": _round(_cum_pct(series, 20), 2),
                "pct60d": _round(_cum_pct(series, 60), 2),
                "n_days": len(series),
            }
        )

    # 优先保留申万一中文名；否则按库内名称归并后取前 31
    named = [x for x in raw_rows if x.get("industry") in SW_L1_NAMES]
    if len(named) >= 20:
        picked = named
    else:
        picked = raw_rows
        notes.append("申万一名称对齐不足，按库内 industry 归并")
    # 同名归并：取 n_days 最多的一条
    merged: dict[str, dict[str, Any]] = {}
    for x in picked:
        key = str(x.get("industry") or x.get("ts_code"))
        prev = merged.get(key)
        if prev is None or (x.get("n_days") or 0) > (prev.get("n_days") or 0):
            merged[key] = x
    items = list(merged.values())
    if len(items) > 31:
        sw_only = [x for x in items if x.get("industry") in SW_L1_NAMES]
        items = sw_only if len(sw_only) >= 20 else items[:31]
    max_n = max((x.get("n_days") or 0) for x in items) if items else 0
    if max_n and max_n < 60:
        notes.append(f"申万一最长序列 {max_n} 日（不足 60），60 日涨幅按现有历史计算")

    live_1d_names: set[str] = set()
    if live:
        live_pcts, lerr = _live_sw_sector_1d()
        if live_pcts:
            for x in items:
                ind = str(x.get("industry") or "")
                if ind in live_pcts:
                    x["pct1d"] = _round(live_pcts[ind], 2)
                    live_1d_names.add(ind)
            if live_1d_names:
                notes.append("1 日行业涨跌为盘中实时（等权）")
        elif lerr:
            notes.append(lerr)

    def _rank_field(field: str) -> dict[str, int]:
        scored = [( _f(x.get(field)), x) for x in items if _f(x.get(field)) is not None]
        scored.sort(key=lambda t: t[0], reverse=True)
        return {str(x.get("industry")): i + 1 for i, (_, x) in enumerate(scored)}

    r1 = _rank_field("pct1d")
    r5 = _rank_field("pct5d")
    r20 = _rank_field("pct20d")
    r60 = _rank_field("pct60d")
    pct20_vals = [_f(x.get("pct20d")) for x in items]
    pct20_vals = [v for v in pct20_vals if v is not None]
    mean20 = (sum(pct20_vals) / len(pct20_vals)) if pct20_vals else None

    matrix: list[dict[str, Any]] = []
    for x in items:
        ind = str(x.get("industry"))
        p20 = _f(x.get("pct20d"))
        if mean20 is None or p20 is None:
            state = None
        else:
            state = "强" if p20 >= mean20 else "弱"
        row: dict[str, Any] = {
            "industry": ind,
            "r1d": r1.get(ind),
            "r5d": r5.get(ind),
            "r20d": r20.get(ind),
            "r60d": r60.get(ind),
            "pct1d": x.get("pct1d"),
            "pct5d": x.get("pct5d"),
            "pct20d": x.get("pct20d"),
            "pct60d": x.get("pct60d"),
            "state": state,
        }
        if ind in live_1d_names:
            row["pct1d_live"] = True
        matrix.append(row)

    # 近 20 日 rank 升幅：用 1 日排名 vs 约 20 日前的 1 日排名
    rank_now = r1
    rank_prev: dict[str, int] = {}
    if len(use_dates) >= 6:
        prev_iso = use_dates[min(19, len(use_dates) - 1)]
        prev_keys = tuple({x for x in (prev_iso, prev_iso.replace("-", ""), ymd_compact(prev_iso)) if x})
        ph_p = ",".join(["?"] * len(prev_keys))
        ph_i = ",".join(["?"] * len(l1)) if l1 else ""
        prev_rows = []
        if l1:
            prev_rows = _query_all(
                f"SELECT ts_code, name, pct_change, change FROM {relation} "
                f"WHERE trade_date IN ({ph_p}) AND ts_code IN ({ph_i})",
                (*prev_keys, *sorted(l1)),
            )
        scored_p = []
        for r in prev_rows:
            p = _row_pct(r)
            if p is None:
                continue
            nm = r.get("name") or r.get("ts_code")
            scored_p.append((p, str(nm)))
        scored_p.sort(key=lambda t: t[0], reverse=True)
        rank_prev = {nm: i + 1 for i, (_, nm) in enumerate(scored_p)}
        if not rank_prev:
            notes.append(f"{prev_iso} 行业排名无法对齐，流入/流出改用 20 日涨幅排名")
    movers = []
    for row in matrix:
        ind = row["industry"]
        now_r = rank_now.get(ind)
        prev_r = rank_prev.get(ind)
        if now_r is None:
            continue
        if prev_r is not None:
            delta = prev_r - now_r
        elif row.get("r20d") is not None and row.get("r1d") is not None:
            delta = (row.get("r20d") or 0) - (row.get("r1d") or 0)
        else:
            continue
        movers.append(
            {
                "industry": ind,
                "rank_now": now_r,
                "rank_prev": prev_r,
                "rank_delta": delta,
                "pct20d": row.get("pct20d"),
                "state": row.get("state"),
            }
        )
    movers.sort(key=lambda x: x["rank_delta"], reverse=True)
    inflow = [x for x in movers if x["rank_delta"] > 0][:5]
    outflow = [x for x in movers if x["rank_delta"] < 0]
    outflow.sort(key=lambda x: x["rank_delta"])
    outflow = outflow[:5]
    if not movers:
        notes.append("轮动方向：无法计算排名变化")

    matrix.sort(key=lambda x: (x.get("r1d") is None, x.get("r1d") or 999))
    out: dict[str, Any] = {
        "success": True,
        "as_of": now_iso(),
        "trade_date": sector_date or trade_date,
        "matrix": matrix,
        "inflow_top": inflow,
        "outflow_top": outflow,
        "count": len(matrix),
        "hist_days": len(use_dates),
        "note": "；".join([x for x in notes if x]) or None,
    }
    if live:
        out["intraday"] = True
    return out


def build_ai_sentiment_cycle() -> dict[str, Any]:
    notes: list[str] = []
    overview = None
    if is_intraday_session():
        try:
            live_ov = build_overview()
            if isinstance(live_ov, dict) and live_ov.get("success") is not False:
                overview = live_ov
                notes.append("盘中走实时温度计（不读 overview 快照）")
            else:
                notes.append("盘中实时温度计失败，回退快照")
                overview, e1 = _snapshot_or_build("overview", build_overview)
                if e1:
                    notes.append(e1)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"盘中实时温度计失败，回退快照：{str(exc)[:120]}")
            overview, e1 = _snapshot_or_build("overview", build_overview)
            if e1:
                notes.append(e1)
    else:
        overview, e1 = _snapshot_or_build("overview", build_overview)
        if e1:
            notes.append(e1)
    trade_date = ymd_iso((overview or {}).get("trade_date"))
    if not trade_date:
        trade_date, n0 = resolve_trade_date()
        notes.extend(n0)

    thermo_src = (overview or {}).get("thermometer") or {}
    score = _f(thermo_src.get("score"))
    cycle_level = thermometer_level(score)
    hist_n = 0
    brow = _query_one("SELECT COUNT(*) AS n FROM a_share_breadth_daily WHERE up_count IS NOT NULL")
    hist_n = _i((brow or {}).get("n")) or 0
    if hist_n <= 1:
        notes.append("温度计历史自今日累积")

    val_rows: list[dict[str, Any]] = []
    pctiles: list[float] = []
    for meta in INDEX_UNIVERSE:
        ts = meta["ts_code"]
        hist = _query_all(
            "SELECT trade_date, pe, pe_ttm FROM index_valuation_daily "
            "WHERE ts_code = ? ORDER BY trade_date ASC",
            (ts,),
        )
        pes: list[float] = []
        last_pe = None
        for r in hist:
            pe = _f(r.get("pe_ttm") if r.get("pe_ttm") is not None else r.get("pe"))
            if pe and pe > 0:
                pes.append(pe)
                last_pe = pe
        if last_pe is None:
            continue
        pc = _pctile(pes, last_pe)
        if pc is not None:
            pctiles.append(pc)
        val_rows.append(
            {
                "ts_code": ts,
                "name": meta["name"],
                "pe_ttm": _round(last_pe, 2),
                "percentile": pc,
                "hist_n": len(pes),
            }
        )
    if len(val_rows) < 6:
        notes.append(f"估值分位仅 {len(val_rows)} 个指数（目标 6）")
    market_pct = _round(sum(pctiles) / len(pctiles), 1) if pctiles else None
    val_level = valuation_level(market_pct)

    breadth = (overview or {}).get("breadth") or {}
    b20 = _f(breadth.get("breadth20"))
    if b20 is None:
        brow2 = read_latest_breadth()
        if brow2:
            b20 = _f(brow2.get("breadth20"))
            if not trade_date:
                trade_date = ymd_iso(brow2.get("trade_date"))
    if hist_n <= 1:
        notes.append("宽度仅 1 日历史，20 日均线参考不足")

    signals: list[dict[str, Any]] = []
    if score is not None and score < 20 and b20 is not None and b20 < 0.10:
        signals.append(
            {
                "type": "ice",
                "level": "极冷",
                "text": f"温度计 {score:.1f} 且宽度 {b20 * 100:.1f}% < 10%，极冷预警",
            }
        )
    if score is not None and score > 80:
        signals.append(
            {
                "type": "hot",
                "level": "极热",
                "text": f"温度计 {score:.1f} > 80，极热预警",
            }
        )
    if market_pct is not None and market_pct > 80 and b20 is not None and b20 < 0.20:
        signals.append(
            {
                "type": "high_risk",
                "level": "高位风险",
                "text": f"估值分位 {market_pct:.1f}% > 80% 且宽度 {b20 * 100:.1f}% < 20%，高位风险",
            }
        )
    if market_pct is not None and market_pct < 20:
        signals.append(
            {
                "type": "low_opp",
                "level": "低位机会",
                "text": f"估值分位 {market_pct:.1f}% < 20%，低位机会",
            }
        )
    if not signals:
        signals.append({"type": "none", "level": "无", "text": "无拐点信号"})

    return {
        "success": True,
        "as_of": now_iso(),
        "trade_date": trade_date,
        "thermometer": {
            "score": _round(score, 1) if score is not None else None,
            "level": cycle_level,
            "raw_level": thermo_src.get("level"),
        },
        "valuation": {
            "level": val_level,
            "percentile": market_pct,
            "indices": val_rows,
        },
        "breadth": {"breadth20": _round(b20, 4) if b20 is not None else None},
        "signals": signals,
        "note": "；".join([x for x in notes if x]) or None,
    }


def build_endpoint(endpoint: str) -> dict[str, Any]:
    mapping = {
        "overview": build_overview,
        "indices": build_indices,
        "sectors": build_sectors,
        "flows": build_flows,
        "sentiment": build_sentiment,
        "news": build_news,
        "screener": build_screener,
        "dragon_tiger": build_dragon_tiger,
        "valuation_risk": build_valuation_risk,
        "supply_demand": build_supply_demand,
        "insights": build_insights,
        "ai_daily_brief": build_ai_daily_brief,
        "ai_limit_review": build_ai_limit_review,
        "ai_rotation_map": build_ai_rotation_map,
        "ai_sentiment_cycle": build_ai_sentiment_cycle,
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
    if endpoint == "screener":
        return int(data.get("count") or len(data.get("items") or []))
    if endpoint == "dragon_tiger":
        return int(((data.get("summary") or {}).get("count") or 0))
    if endpoint == "valuation_risk":
        return len(data.get("industry_heatmap") or [])
    if endpoint == "supply_demand":
        return int(((data.get("ipo") or {}).get("count") or 0))
    if endpoint == "insights":
        return len((data.get("emotion_trend") or []))
    if endpoint == "ai_daily_brief":
        return len(data.get("sections") or [])
    if endpoint == "ai_limit_review":
        return int(data.get("limit_up_count") or 0)
    if endpoint == "ai_rotation_map":
        return len(data.get("matrix") or [])
    if endpoint == "ai_sentiment_cycle":
        return len(((data.get("valuation") or {}).get("indices") or []))
    return 0
