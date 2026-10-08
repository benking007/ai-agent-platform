# -*- coding: utf-8 -*-
"""新库优先读取（text.* / flow.*），响应结构对齐老表 API。

非资源类失败或空结果返回 None，由 db.py 回退老表。
连接池耗尽与端到端超时必须向上抛出，禁止再用同一池回退。
SQLite / 显式 db_path（单测）下直接跳过。
禁止 DROP/ALTER；本模块只读。
"""

from __future__ import annotations

import json
import logging
import time
from calendar import timegm
from datetime import date, datetime, timezone, timedelta
from typing import Any, Callable, Optional

from core.db_config import is_mysql
from core.db_connection import (
    DatabaseDeadlineExceeded,
    DatabaseUnavailableError,
    get_connection,
)

logger = logging.getLogger("fin_data.new_read")

BEIJING = timezone(timedelta(hours=8))
YP_MARKET_REV = {"SZ": 0, "SH": 1, "BJ": 7}

MAX_FLASH_PER_DAY = 5000
MAX_FLASH_RANGE_ROWS = 50000
MAX_SEARCH_LIMIT = 1000
API_DB_CHECKOUT_TIMEOUT_SECONDS = 2.0
NEWS_FLASH_QUERY_TIMEOUT_SECONDS = 8.0


def prefer_new(db_path: Optional[str] = None) -> bool:
    if db_path is not None:
        return False
    try:
        return bool(is_mysql())
    except Exception:
        return False


def try_new(db_path: Optional[str], fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """调用新表读取；失败/空返回 None（caller 回退老表）。"""
    if not prefer_new(db_path):
        return None
    try:
        result = fn(*args, **kwargs)
    except DatabaseUnavailableError:
        raise
    except Exception:
        logger.exception("new_read %s failed, fallback old table", getattr(fn, "__name__", fn))
        return None
    if result is None:
        return None
    if isinstance(result, (list, tuple)) and not result:
        return None
    if isinstance(result, int) and result <= 0:
        return None
    if isinstance(result, dict):
        if "pools" in result and not result.get("pools"):
            return None
    return result


def _conn(*, deadline: float | None = None):
    """API 读取使用短 checkout；快讯读取再共享端到端 deadline。"""
    if not is_mysql():
        return get_connection()
    if deadline is None:
        return get_connection(checkout_timeout=API_DB_CHECKOUT_TIMEOUT_SECONDS)

    remaining = deadline - time.monotonic()
    # checkout、必要时新建 TCP 连接、SQL read 各至少保留 1 秒。
    if remaining < 3:
        raise DatabaseDeadlineExceeded("news/ths_flash query deadline exceeded")
    phase_timeout = max(1, min(2, int(remaining / 3)))
    read_timeout = max(1, min(5, int(remaining - 2 * phase_timeout)))
    return get_connection(
        checkout_timeout=float(phase_timeout),
        connect_timeout=phase_timeout,
        read_timeout=read_timeout,
    )


def _news_select_hint(deadline: float | None) -> str:
    """MySQL server-side SELECT 上限；SQLite 会返回空 hint。"""
    if deadline is None or not is_mysql():
        return ""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DatabaseDeadlineExceeded("news/ths_flash query deadline exceeded")
    max_execution_ms = max(100, min(5000, int(remaining * 1000)))
    return f"/*+ MAX_EXECUTION_TIME({max_execution_ms}) */ "


def _iso_date(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.strftime("%Y-%m-%d")
    s = str(raw).strip()
    if not s:
        return ""
    digits = s.replace("-", "")[:8]
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return s[:10]


def _dt_to_unix(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        n = int(raw)
        if n > 10**12:
            n //= 1000
        return n
    if isinstance(raw, datetime):
        dt = raw
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING)
        return int(dt.timestamp())
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        n = int(s)
        if n > 10**12:
            n //= 1000
        return n
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00")[:19])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING)
        return int(dt.timestamp())
    except (TypeError, ValueError):
        return None


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        if isinstance(default, dict) and not isinstance(value, dict):
            return default
        if isinstance(default, list) and not isinstance(value, list):
            return default
        return value
    try:
        parsed = json.loads(str(value))
    except Exception:
        return default
    if isinstance(default, dict) and not isinstance(parsed, dict):
        return default
    if isinstance(default, list) and not isinstance(parsed, list):
        return default
    return parsed


def _as_int(raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return None


def _market_int(market: Any) -> Optional[int]:
    if market is None:
        return None
    if isinstance(market, int):
        return market
    s = str(market).strip().upper()
    if s in YP_MARKET_REV:
        return YP_MARKET_REV[s]
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _xgb_symbol(symbol: Any, code: Any, market: Any) -> str:
    """选股宝历史约定沪市用 .SS。"""
    m = str(market or "").upper()
    c = str(code or "").strip()
    if m == "SH" and c:
        return f"{c}.SS"
    if symbol:
        return str(symbol)
    if c and m:
        return f"{c}.{m}"
    return c


# ---------- text.news_flash ← ths_flash ----------


def _flash_item(row: Any) -> dict:
    d = dict(row)
    create_unix = _dt_to_unix(d.get("create_time"))
    date_str = _iso_date(d.get("date") or d.get("create_time"))
    seq = d.get("seq")
    seq_int = _as_int(seq)
    item = {
        "id": d.get("id"),
        "seq": seq_int if seq_int is not None else seq,
        "title": d.get("title") or "",
        "summary": d.get("summary") or "",
        "create_time": create_unix,
        "createTime": create_unix,
        "update_time": None,
        "updateTime": None,
        "url": None,
        "app_url": None,
        "appUrl": None,
        "share_url": None,
        "shareUrl": None,
        "type": None,
        "pic_url": None,
        "source": d.get("source") or "ths_flash",
        "read_amount": None,
        "share_amount": None,
        "stocks": _loads(d.get("stocks_json"), []),
        "fields": [],
        "tags": _loads(d.get("tags_json"), []),
        "date": date_str,
        "created_at": None,
    }
    return item


def list_news_flash_by_date(
    date_str: str, *, deadline: float | None = None
) -> list[dict]:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash' AND DATE(create_time) = ?
             ORDER BY create_time ASC
             LIMIT ?
            """,
            (date_str, MAX_FLASH_PER_DAY),
        )
        return [_flash_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_news_flash_by_range(
    start_date: str,
    end_date: str,
    *,
    deadline: float | None = None,
) -> list[dict]:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash'
               AND DATE(create_time) >= ? AND DATE(create_time) <= ?
             ORDER BY create_time ASC
             LIMIT ?
            """,
            (start_date, end_date, MAX_FLASH_RANGE_ROWS),
        )
        return [_flash_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_news_flash_premarket(
    date_str: str, *, deadline: float | None = None
) -> list[dict]:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash'
               AND DATE(create_time) = ?
               AND TIME(create_time) < '09:30:00'
             ORDER BY create_time ASC
             LIMIT ?
            """,
            (date_str, MAX_FLASH_PER_DAY),
        )
        return [_flash_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_news_flash(
    keyword: str,
    limit: int = 100,
    *,
    deadline: float | None = None,
) -> list[dict]:
    safe_limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    conn = _conn(deadline=deadline)
    try:
        pattern = f"%{keyword}%"
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash'
               AND (title LIKE ? OR summary LIKE ?)
             ORDER BY create_time DESC
             LIMIT ?
            """,
            (pattern, pattern, safe_limit),
        )
        return [_flash_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_news_flash_latest(
    limit: int = 20, *, deadline: float | None = None
) -> list[dict]:
    limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash'
             ORDER BY create_time DESC
             LIMIT ?
            """,
            (limit,),
        )
        return [_flash_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_news_flash_by_id(
    flash_id: int,
    *,
    deadline: float | None = None,
) -> dict | None:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}id, source, seq, title, summary, create_time, stocks_json, tags_json,
                   DATE(create_time) AS date
              FROM `text_news_flash`
             WHERE source = 'ths_flash' AND (id = ? OR seq = ?)
             LIMIT 1
            """,
            (flash_id, str(flash_id)),
        )
        row = cur.fetchone()
        return _flash_item(row) if row else None
    finally:
        conn.close()


def count_news_flash_by_date(date_str: str, *, deadline: float | None = None) -> int:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}COUNT(*) AS n
              FROM `text_news_flash`
             WHERE source = 'ths_flash' AND DATE(create_time) = ?
            """,
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


def list_news_flash_dates(*, deadline: float | None = None) -> list[str]:
    conn = _conn(deadline=deadline)
    try:
        cur = conn.execute(
            f"""
            SELECT {_news_select_hint(deadline)}DISTINCT DATE(create_time) AS d
              FROM `text_news_flash`
             WHERE source = 'ths_flash' AND create_time IS NOT NULL
             ORDER BY d DESC
            """
        )
        return [_iso_date(r["d"]) for r in cur.fetchall() if r and r["d"]]
    finally:
        conn.close()


# ---------- flow.concept_topic + topic_stocks ← yp_topic_* ----------


def _apply_score(topic: dict, row: Any) -> None:
    rowd = dict(row)
    score = rowd.get("score")
    if score is None:
        return
    try:
        topic["score"] = round(float(score), 6)
    except (TypeError, ValueError):
        return
    topic["factors"] = _loads(rowd.get("factors_json"), {})
    topic["tags"] = _loads(rowd.get("tags_json"), [])
    topic["decay_applied"] = []
    topic["score_multiplier"] = None
    topic["factor_sources"] = {
        "heat": "score_cache",
        "fund": "score_cache",
        "emotion": "score_cache",
        "persistence": "score_cache",
    }


def _topic_from_row(row: Any, source_id: str) -> dict:
    date_str = _iso_date(row["date"])
    return {
        "id": row["id"],
        "source_id": source_id or row.get("source") or "yp_topic",
        "date": date_str,
        "theme_date": date_str,
        "plate_code": row["plate_code"],
        "plate_name": row["plate_name"],
        "parent_name": row["parent_name"],
        "drive_logic": row["drive_logic"],
        "level": _as_int(row["level"]),
        "cons_total": row["cons_total"],
        "market": None,
    }


def _attach_topic_stocks(
    conn,
    topics: list[dict],
    date_str: Optional[str],
    max_stocks_per_topic: int,
) -> None:
    if not topics or max_stocks_per_topic <= 0:
        return
    by_id = {int(t["id"]): t for t in topics}
    ids = list(by_id.keys())
    placeholders = ", ".join("?" for _ in ids)
    params: list[Any] = list(ids)
    date_sql = ""
    if date_str:
        date_sql = " AND s.date = ?"
        params.append(date_str)
    cur = conn.execute(
        f"""
        SELECT s.topic_id, s.reason, i.code, i.name, i.market, i.symbol
          FROM `flow_topic_stocks` s
          JOIN `core_instruments` i ON i.id = s.instrument_id
         WHERE s.topic_id IN ({placeholders})
         {date_sql}
         ORDER BY s.topic_id ASC, i.symbol ASC
        """,
        params,
    )
    counts: dict[int, int] = {}
    for r in cur.fetchall():
        tid = int(r["topic_id"])
        used = counts.get(tid, 0)
        if used >= max_stocks_per_topic:
            continue
        topic = by_id.get(tid)
        if topic is None:
            continue
        topic.setdefault("stocks", []).append(
            {
                "code": r["code"],
                "name": r["name"],
                "market": _market_int(r["market"]),
                "reason": r["reason"] or "",
                "rank": used + 1,
            }
        )
        counts[tid] = used + 1


def list_concept_topic_dates(source_id: str = "yp_topic") -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT DISTINCT date
              FROM `flow_concept_topic`
             WHERE source = ?
             ORDER BY date DESC
            """,
            (source_id,),
        )
        return [_iso_date(r["date"]) for r in cur.fetchall() if r and r["date"]]
    finally:
        conn.close()


def list_concept_topic_by_date(
    date_str: str,
    source_id: str = "yp_topic",
    max_stocks_per_topic: int = 5,
    limit_topics: Optional[int] = None,
) -> list[dict]:
    conn = _conn()
    try:
        params: list[Any] = [source_id, date_str]
        limit_sql = ""
        if limit_topics is not None:
            limit_sql = " LIMIT ?"
            params.append(max(1, int(limit_topics)))
        cur = conn.execute(
            f"""
            SELECT id, source, date, plate_code, plate_name, parent_name, drive_logic,
                   level, cons_total, score, factors_json, tags_json
              FROM `flow_concept_topic`
             WHERE source = ? AND date = ?
             ORDER BY CASE WHEN score IS NULL THEN 1 ELSE 0 END,
                      score DESC, cons_total DESC, plate_name
             {limit_sql}
            """,
            params,
        )
        topics: list[dict] = []
        for row in cur.fetchall():
            t = _topic_from_row(row, source_id)
            _apply_score(t, row)
            t["stocks"] = []
            topics.append(t)
        _attach_topic_stocks(conn, topics, date_str, max_stocks_per_topic)
        if max_stocks_per_topic > 0 and topics and not any(t.get("stocks") for t in topics):
            return []
        for idx, topic in enumerate(topics):
            topic.setdefault("rank", idx + 1)
        return topics
    finally:
        conn.close()


def search_concept_topic(
    keyword: str,
    source_id: str = "yp_topic",
    limit_topics: int = 50,
    max_stocks_per_topic: int = 5,
) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword}%"
        cur = conn.execute(
            """
            SELECT DISTINCT d.id, d.source, d.date, d.plate_code, d.plate_name,
                            d.parent_name, d.drive_logic, d.level, d.cons_total,
                            d.score, d.factors_json, d.tags_json
              FROM `flow_concept_topic` d
              LEFT JOIN `flow_topic_stocks` s ON d.id = s.topic_id
              LEFT JOIN `core_instruments` i ON i.id = s.instrument_id
             WHERE d.source = ?
               AND (d.plate_name LIKE ? OR d.drive_logic LIKE ? OR i.name LIKE ?)
             ORDER BY d.date DESC, d.cons_total DESC
             LIMIT ?
            """,
            (source_id, kw, kw, kw, limit_topics),
        )
        topics: list[dict] = []
        for row in cur.fetchall():
            t = _topic_from_row(row, source_id)
            _apply_score(t, row)
            t["stocks"] = []
            topics.append(t)
        _attach_topic_stocks(conn, topics, None, max_stocks_per_topic)
        return topics
    finally:
        conn.close()


def get_concept_topic_detail(topic_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT id, source, date, plate_code, plate_name, parent_name, drive_logic,
                   level, cons_total, score, factors_json, tags_json
              FROM `flow_concept_topic`
             WHERE id = ?
             LIMIT 1
            """,
            (topic_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        topic = _topic_from_row(row, row.get("source") or "yp_topic")
        _apply_score(topic, row)
        topic["stocks"] = []
        _attach_topic_stocks(conn, [topic], None, 10**6)
        return topic
    finally:
        conn.close()


def count_concept_topic_by_date(date_str: str, source_id: str = "yp_topic") -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT COUNT(*) AS n
              FROM `flow_concept_topic`
             WHERE source = ? AND date = ?
            """,
            (source_id, date_str),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


def get_concept_topic_latest(source_id: str = "yp_topic", limit: int = 20) -> list[dict]:
    dates = list_concept_topic_dates(source_id)
    if not dates:
        return []
    rows = list_concept_topic_by_date(
        dates[0],
        source_id=source_id,
        max_stocks_per_topic=0,
        limit_topics=limit,
    )
    for t in rows:
        t.pop("stocks", None)
    return rows


# ---------- flow.stock_pool ← xuangubao_pool ----------


def _pool_row(r: Any) -> dict:
    return {
        "date": _iso_date(r.get("date")),
        "pool_name": r["pool_type"] if "pool_type" in r.keys() else r.get("pool_name"),
        "symbol": _xgb_symbol(r.get("symbol"), r.get("code"), r.get("market")),
        "stock_chi_name": r.get("name"),
        "price": None,
        "change_percent": None,
        "limit_up_days": None,
        "break_limit_up_times": None,
        "first_limit_up": None,
        "last_limit_up": None,
        "surge_reason": r.get("reason") or "",
        "rank": _as_int(r.get("rn")) if r.get("rn") is not None else 0,
    }


def list_stock_pool_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT DISTINCT date
              FROM `flow_stock_pool`
             WHERE source = 'xuangubao'
             ORDER BY date DESC
            """
        )
        return [_iso_date(r["date"]) for r in cur.fetchall() if r and r["date"]]
    finally:
        conn.close()


def list_stock_pool_by_date(date_str: str, pool_name: Optional[str] = None) -> Any:
    conn = _conn()
    try:
        extra = ""
        params: list[Any] = [date_str]
        if pool_name:
            extra = " AND p.pool_type = ?"
            params.append(pool_name)
        cur = conn.execute(
            f"""
            SELECT p.date, p.pool_type, p.reason, i.symbol, i.code, i.name, i.market
              FROM `flow_stock_pool` p
              JOIN `core_instruments` i ON i.id = p.instrument_id
             WHERE p.source = 'xuangubao' AND p.date = ?
             {extra}
             ORDER BY p.pool_type, i.symbol
            """,
            params,
        )
        rows = list(cur.fetchall())
        if pool_name:
            out = []
            for idx, r in enumerate(rows):
                item = _pool_row(dict(r))
                item["rank"] = idx
                out.append(item)
            return out
        pools: dict[str, list[dict]] = {}
        for r in rows:
            item = _pool_row(dict(r))
            pn = item["pool_name"]
            if pn == "_empty":
                continue
            pools.setdefault(pn, [])
            item["rank"] = len(pools[pn])
            pools[pn].append(item)
        return {"date": date_str, "pools": pools}
    finally:
        conn.close()


def search_stock_pool(keyword: str, limit: int = 100) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT p.date, p.pool_type, p.reason, i.symbol, i.code, i.name, i.market
              FROM `flow_stock_pool` p
              JOIN `core_instruments` i ON i.id = p.instrument_id
             WHERE p.source = 'xuangubao'
               AND (i.symbol LIKE ? OR i.code LIKE ? OR i.name LIKE ? OR p.reason LIKE ?)
             ORDER BY p.date DESC, p.pool_type, i.symbol
             LIMIT ?
            """,
            (kw, kw, kw, kw, limit),
        )
        out = []
        for idx, r in enumerate(cur.fetchall()):
            item = _pool_row(dict(r))
            item["rank"] = idx
            out.append(item)
        return out
    finally:
        conn.close()


def count_stock_pool_by_date(date_str: str) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT COUNT(*) AS n
              FROM `flow_stock_pool`
             WHERE source = 'xuangubao' AND date = ?
            """,
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


# ---------- flow.dragon_tiger ← eastmoney_org_trade ----------


def _org_item(r: Any) -> dict:
    d = dict(r)
    date_str = _iso_date(d.get("trade_date") or d.get("date"))
    symbol = d.get("symbol") or ""
    code = d.get("code") or ""
    name = d.get("name") or ""
    return {
        "date": date_str,
        "secucode": symbol,
        "security_code": code,
        "security_name_abbr": name,
        "symbol": symbol,
        "name": name,
        "close_price": None,
        "change_rate": None,
        "buy_amt": d.get("buy_amt"),
        "sell_amt": d.get("sell_amt"),
        "net_buy_amt": d.get("net_buy"),
        "explanation": d.get("seat_name") or "",
        "market": d.get("market"),
        "buy_count": None,
        "sell_count": None,
        "rank": _as_int(d.get("seq")) if d.get("seq") is not None else 0,
        "raw": None,
    }


def list_dragon_tiger_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT DISTINCT trade_date FROM `flow_dragon_tiger` ORDER BY trade_date DESC"
        )
        return [_iso_date(r["trade_date"]) for r in cur.fetchall() if r and r["trade_date"]]
    finally:
        conn.close()


def list_dragon_tiger_by_date(date_str: str) -> list[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT t.trade_date, t.seat_type, t.seq, t.seat_name,
                   t.buy_amt, t.sell_amt, t.net_buy,
                   i.symbol, i.code, i.name, i.market
              FROM `flow_dragon_tiger` t
              JOIN `core_instruments` i ON i.id = t.instrument_id
             WHERE t.trade_date = ?
             ORDER BY t.seq ASC, t.id ASC
            """,
            (date_str,),
        )
        return [_org_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_dragon_tiger(keyword: str, limit: int = 100) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT t.trade_date, t.seat_type, t.seq, t.seat_name,
                   t.buy_amt, t.sell_amt, t.net_buy,
                   i.symbol, i.code, i.name, i.market
              FROM `flow_dragon_tiger` t
              JOIN `core_instruments` i ON i.id = t.instrument_id
             WHERE i.code LIKE ? OR i.name LIKE ? OR t.seat_name LIKE ?
             ORDER BY t.trade_date DESC, t.net_buy DESC
             LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        out = [_org_item(r) for r in cur.fetchall()]
        for item in out:
            item.pop("raw", None)
        return out
    finally:
        conn.close()


def count_dragon_tiger_by_date(date_str: str) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT COUNT(*) AS n FROM `flow_dragon_tiger` WHERE trade_date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


# ---------- text.opinion ← emo_mover_interpret ----------


def _opinion_item(r: Any) -> dict:
    d = dict(r)
    ts_unix = _dt_to_unix(d.get("ts"))
    date_str = _iso_date(d.get("date") or d.get("ts"))
    return {
        "ts": ts_unix,
        "date": date_str,
        "symbol": d.get("symbol"),
        "name": d.get("name"),
        "mover_type": d.get("mover_type"),
        "title": None,
        "content": d.get("content"),
        "tags": _loads(d.get("tags_json"), []),
        "source": d.get("source") or "emo_mover",
        "raw_json": None,
    }


def list_opinion_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT DISTINCT DATE(ts) AS d
              FROM `text_opinion`
             WHERE source = 'emo_mover'
             ORDER BY d DESC
            """
        )
        return [_iso_date(r["d"]) for r in cur.fetchall() if r and r["d"]]
    finally:
        conn.close()


def list_opinion_by_date(
    date_str: str,
    symbol: Optional[str] = None,
    limit: Optional[int] = None,
) -> list[dict]:
    conn = _conn()
    try:
        extra = ""
        params: list[Any] = [date_str]
        if symbol:
            extra = " AND (i.symbol = ? OR i.code = ?)"
            params.extend([symbol, symbol.split(".")[0] if symbol else symbol])
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            params.append(int(limit))
        cur = conn.execute(
            f"""
            SELECT o.ts, o.content, o.mover_type, o.tags_json, o.source,
                   i.symbol, i.name, DATE(o.ts) AS date
              FROM `text_opinion` o
              JOIN `core_instruments` i ON i.id = o.instrument_id
             WHERE o.source = 'emo_mover' AND DATE(o.ts) = ?
             {extra}
             ORDER BY o.ts ASC
             {limit_sql}
            """,
            params,
        )
        return [_opinion_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_opinion_by_range(
    start_date: str,
    end_date: str,
    symbol: Optional[str] = None,
) -> list[dict]:
    conn = _conn()
    try:
        extra = ""
        params: list[Any] = [start_date, end_date]
        if symbol:
            extra = " AND (i.symbol = ? OR i.code = ?)"
            params.extend([symbol, symbol.split(".")[0] if symbol else symbol])
        cur = conn.execute(
            f"""
            SELECT o.ts, o.content, o.mover_type, o.tags_json, o.source,
                   i.symbol, i.name, DATE(o.ts) AS date
              FROM `text_opinion` o
              JOIN `core_instruments` i ON i.id = o.instrument_id
             WHERE o.source = 'emo_mover'
               AND DATE(o.ts) >= ? AND DATE(o.ts) <= ?
             {extra}
             ORDER BY o.ts ASC
            """,
            params,
        )
        return [_opinion_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_opinion(keyword: str, limit: int = 100) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT o.ts, o.content, o.mover_type, o.tags_json, o.source,
                   i.symbol, i.name, DATE(o.ts) AS date
              FROM `text_opinion` o
              JOIN `core_instruments` i ON i.id = o.instrument_id
             WHERE o.source = 'emo_mover'
               AND (o.content LIKE ? OR i.name LIKE ? OR i.symbol LIKE ?)
             ORDER BY o.ts DESC
             LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        return [_opinion_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_opinion_by_date(date_str: str) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT COUNT(*) AS n
              FROM `text_opinion`
             WHERE source = 'emo_mover' AND DATE(ts) = ?
            """,
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


# ---------- flow.popularity ← sentiment_popular ----------


def _popular_item(r: Any) -> dict:
    d = dict(r)
    return {
        "date": _iso_date(d.get("date")),
        "symbol_code": d.get("code") or "",
        "symbol_name": d.get("name") or "",
        "circulation_value": d.get("circulation_value"),
        "last_price": None,
        "last_pct": d.get("last_pct"),
        "rank": d.get("rank"),
        "rank_diff": d.get("rank_diff"),
        "update_time": None,
        "raw_json": None,
    }


def list_popularity_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM `flow_popularity` ORDER BY date DESC"
        )
        return [_iso_date(r["date"]) for r in cur.fetchall() if r and r["date"]]
    finally:
        conn.close()


def list_popularity_by_date(date_str: str) -> list[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT p.date, p.rank, p.rank_diff, p.last_pct, p.circulation_value,
                   i.code, i.name
              FROM `flow_popularity` p
              JOIN `core_instruments` i ON i.id = p.instrument_id
             WHERE p.date = ?
             ORDER BY p.rank ASC, i.code ASC
            """,
            (date_str,),
        )
        return [_popular_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_popularity(keyword: str, limit: int = 100) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword.strip()}%"
        cur = conn.execute(
            """
            SELECT p.date, p.rank, p.rank_diff, p.last_pct, p.circulation_value,
                   i.code, i.name
              FROM `flow_popularity` p
              JOIN `core_instruments` i ON i.id = p.instrument_id
             WHERE i.code LIKE ? OR i.name LIKE ? OR i.symbol LIKE ?
             ORDER BY p.date DESC, p.rank ASC
             LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        return [_popular_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_popularity_by_date(date_str: str) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT COUNT(*) AS n FROM `flow_popularity` WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


# ---------- flow.sentiment ← sentiment_cache ----------


def _sentiment_item(r: Any) -> dict:
    d = dict(r)
    date_str = _iso_date(d.get("date"))
    time_str = str(d.get("time") or "")[:16]
    created = f"{date_str}T{time_str}:00" if date_str and time_str else None
    if created and len(time_str) == 5:
        created = f"{date_str}T{time_str}:00"
    return {
        "date": date_str,
        "time": time_str,
        "composite_score": d.get("composite_score"),
        "level": d.get("level"),
        "action": d.get("action"),
        "direction": d.get("direction"),
        "factors": _loads(d.get("factors_json"), {}),
        "advice": _loads(d.get("advice_json"), {}),
        "distribution": _loads(d.get("distribution_json"), {}),
        "keywords": [],
        "market_summary": {},
        "dynamic_tips": [],
        "report_filename": None,
        "is_mock": 0,
        "post_count": 0,
        "flash_count": 0,
        "elapsed_seconds": None,
        "created_at": created,
    }


def get_sentiment_latest(limit: int = 1) -> list[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT date, time, composite_score, level, action, direction,
                   factors_json, advice_json, distribution_json
              FROM `flow_sentiment`
             ORDER BY date DESC, time DESC
             LIMIT ?
            """,
            (limit,),
        )
        return [_sentiment_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_sentiment_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT DISTINCT date FROM `flow_sentiment` ORDER BY date DESC"
        )
        return [_iso_date(r["date"]) for r in cur.fetchall() if r and r["date"]]
    finally:
        conn.close()


def list_sentiment_by_date(date_str: str) -> list[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT date, time, composite_score, level, action, direction,
                   factors_json, advice_json, distribution_json
              FROM `flow_sentiment`
             WHERE date = ?
             ORDER BY time DESC
            """,
            (date_str,),
        )
        return [_sentiment_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_sentiment(keyword: str, limit: int = 50) -> list[dict]:
    conn = _conn()
    try:
        kw = f"%{keyword}%"
        cur = conn.execute(
            """
            SELECT date, time, composite_score, level, action, direction,
                   factors_json, advice_json, distribution_json
              FROM `flow_sentiment`
             WHERE level LIKE ? OR action LIKE ? OR direction LIKE ?
             ORDER BY date DESC, time DESC
             LIMIT ?
            """,
            (kw, kw, kw, limit),
        )
        return [_sentiment_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_sentiment_by_date(date_str: str) -> int:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT COUNT(*) AS n FROM `flow_sentiment` WHERE date = ?",
            (date_str,),
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


# ---------- market.kline_stats ← kline_stats ----------


KLINE_ORDER_ALLOWED = {
    "consecutive_red_days",
    "red_days_in_period",
    "natural_red_days",
    "period_change_pct",
    "latest_pct_chg",
    "limit_up_days",
    "pseudo_red_days",
    "weighted_red_score",
}


def _kline_item(r: Any) -> dict:
    d = dict(r)
    date_str = _iso_date(d.get("trade_date") or d.get("date"))
    created = d.get("created_at")
    if hasattr(created, "isoformat"):
        created = created.isoformat()
    elif created is not None:
        created = str(created)
    return {
        "id": d.get("id"),
        "date": date_str,
        "ts_code": d.get("ts_code") or d.get("symbol") or "",
        "code": d.get("code") or "",
        "name": d.get("name") or "",
        "latest_close": d.get("latest_close"),
        "latest_pct_chg": d.get("latest_pct_chg"),
        "consecutive_red_days": d.get("consecutive_red_days") or 0,
        "red_days_in_period": d.get("red_days_in_period") or 0,
        "period_days": d.get("period_days") or 30,
        "period_change_pct": d.get("period_change_pct") or 0,
        "volume": d.get("volume"),
        "volume_ma5": d.get("volume_ma5"),
        "volume_ratio": d.get("volume_ratio"),
        "natural_red_days": d.get("natural_red_days") or 0,
        "limit_up_days": d.get("limit_up_days") or 0,
        "pseudo_red_days": d.get("pseudo_red_days") or 0,
        "weighted_red_score": d.get("weighted_red_score") or 0,
        "created_at": created,
    }


def _kline_where(
    *,
    date_str: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
    with_volume: int = 0,
    alias: str = "k",
) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    col = f"{alias}.trade_date"
    if date_str:
        where.append(f"{col} = ?")
        params.append(date_str)
    elif start_date and end_date:
        where.append(f"{col} BETWEEN ? AND ?")
        params.extend([start_date, end_date])
    if min_consecutive > 0:
        where.append(f"{alias}.consecutive_red_days >= ?")
        params.append(int(min_consecutive))
    if min_red_days > 0:
        where.append(f"{alias}.red_days_in_period >= ?")
        params.append(int(min_red_days))
    if min_period_days > 0:
        where.append(f"{alias}.period_days >= ?")
        params.append(int(min_period_days))
    if with_volume:
        where.append(f"{alias}.volume > {alias}.volume_ma5 * 1.2")
    return ((" WHERE " + " AND ".join(where)) if where else ""), params


def _kline_select_sql(where_sql: str, order_sql: str, extra: str = "") -> str:
    return f"""
        SELECT k.id, k.trade_date, k.latest_close, k.latest_pct_chg,
               k.consecutive_red_days, k.red_days_in_period, k.period_days,
               k.period_change_pct, k.volume, k.volume_ma5, k.volume_ratio,
               k.natural_red_days, k.limit_up_days, k.pseudo_red_days,
               k.weighted_red_score, k.created_at,
               i.symbol AS ts_code, i.code, i.name
          FROM `market_kline_stats` k
          JOIN `core_instruments` i ON i.id = k.instrument_id
         {where_sql}
         {order_sql}
         {extra}
    """


def list_kline_stats_dates() -> list[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT DISTINCT trade_date FROM `market_kline_stats` ORDER BY trade_date DESC"
        )
        return [_iso_date(r["trade_date"]) for r in cur.fetchall() if r and r["trade_date"]]
    finally:
        conn.close()


def get_kline_stats_latest_date() -> Optional[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT trade_date FROM `market_kline_stats` ORDER BY trade_date DESC LIMIT 1"
        )
        row = cur.fetchone()
        return _iso_date(row["trade_date"]) if row and row["trade_date"] else None
    finally:
        conn.close()


def list_kline_stats_by_date(
    date_str: str,
    order_by: str = "consecutive_red_days",
    limit: int = 500,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
    with_volume: int = 0,
) -> list[dict]:
    if order_by not in KLINE_ORDER_ALLOWED:
        order_by = "consecutive_red_days"
    where_sql, params = _kline_where(
        date_str=date_str,
        min_consecutive=min_consecutive,
        min_red_days=min_red_days,
        min_period_days=min_period_days,
        with_volume=with_volume,
    )
    params.append(int(limit))
    conn = _conn()
    try:
        cur = conn.execute(
            _kline_select_sql(where_sql, f"ORDER BY k.{order_by} DESC, i.code ASC", "LIMIT ?"),
            params,
        )
        return [_kline_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def list_kline_stats_by_date_range(
    start_date: str,
    end_date: str,
    order_by: str = "consecutive_red_days",
    limit: int = 50000,
) -> list[dict]:
    if order_by not in KLINE_ORDER_ALLOWED:
        order_by = "consecutive_red_days"
    where_sql, params = _kline_where(start_date=start_date, end_date=end_date)
    params.append(int(limit))
    conn = _conn()
    try:
        cur = conn.execute(
            _kline_select_sql(
                where_sql, f"ORDER BY k.trade_date DESC, k.{order_by} DESC, i.code ASC", "LIMIT ?"
            ),
            params,
        )
        return [_kline_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def search_kline_stats(keyword: str, limit: int = 100) -> list[dict]:
    kw = f"%{keyword}%"
    conn = _conn()
    try:
        cur = conn.execute(
            _kline_select_sql(
                "WHERE i.symbol LIKE ? OR i.code LIKE ?",
                "ORDER BY k.trade_date DESC, k.consecutive_red_days DESC",
                "LIMIT ?",
            ),
            (kw, kw, int(limit)),
        )
        return [_kline_item(r) for r in cur.fetchall()]
    finally:
        conn.close()


def count_kline_stats_by_date(
    date_str: str,
    min_consecutive: int = 0,
    min_red_days: int = 0,
    min_period_days: int = 0,
    with_volume: int = 0,
) -> int:
    where_sql, params = _kline_where(
        date_str=date_str,
        min_consecutive=min_consecutive,
        min_red_days=min_red_days,
        min_period_days=min_period_days,
        with_volume=with_volume,
    )
    conn = _conn()
    try:
        cur = conn.execute(
            f"SELECT COUNT(*) AS n FROM `market_kline_stats` k {where_sql}",
            params,
        )
        row = cur.fetchone()
        return int(row["n"] if row and "n" in row.keys() else (row[0] if row else 0))
    finally:
        conn.close()


def query_kline_top(
    target_date: Optional[str],
    order_by: str,
    by: str,
    limit: int,
    min_consecutive: int,
    min_red_days: int,
    min_period_days: int,
    with_volume: int,
) -> Optional[dict]:
    if order_by not in KLINE_ORDER_ALLOWED:
        order_by = "consecutive_red_days"
    if not target_date:
        target_date = get_kline_stats_latest_date()
    if not target_date:
        return None
    items = list_kline_stats_by_date(
        target_date,
        order_by=order_by,
        limit=limit,
        min_consecutive=min_consecutive,
        min_red_days=min_red_days,
        min_period_days=min_period_days,
        with_volume=with_volume,
    )
    total = count_kline_stats_by_date(
        target_date,
        min_consecutive=min_consecutive,
        min_red_days=min_red_days,
        min_period_days=min_period_days,
        with_volume=with_volume,
    )
    if total <= 0 and not items:
        return None
    return {
        "date": target_date,
        "order_by": by,
        "count": len(items),
        "total_filtered": total,
        "items": items,
    }


def kline_stats_summary(date_str: str) -> Optional[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            """
            SELECT
                COUNT(*) as total,
                MAX(consecutive_red_days) as max_consecutive,
                AVG(consecutive_red_days) as avg_consecutive,
                AVG(red_days_in_period) as avg_red_days,
                AVG(natural_red_days) as avg_natural_red_days,
                SUM(limit_up_days) as limit_up_days,
                SUM(pseudo_red_days) as pseudo_red_days,
                AVG(weighted_red_score) as avg_weighted_red_score,
                AVG(period_change_pct) as avg_change,
                SUM(CASE WHEN period_change_pct > 0 THEN 1 ELSE 0 END) as up_count,
                SUM(CASE WHEN period_change_pct < 0 THEN 1 ELSE 0 END) as down_count,
                SUM(CASE WHEN period_change_pct = 0 THEN 1 ELSE 0 END) as flat_count,
                SUM(CASE WHEN consecutive_red_days >= 3 THEN 1 ELSE 0 END) as streak_3_plus,
                SUM(CASE WHEN consecutive_red_days >= 5 THEN 1 ELSE 0 END) as streak_5_plus,
                SUM(CASE WHEN consecutive_red_days >= 8 THEN 1 ELSE 0 END) as streak_8_plus,
                MAX(period_change_pct) as max_change,
                MIN(period_change_pct) as min_change
              FROM `market_kline_stats`
             WHERE trade_date = ?
            """,
            (date_str,),
        )
        row = cur.fetchone()
        if not row or not row["total"]:
            return None

        def _round_or_none(value, digits):
            return round(float(value), digits) if value is not None else None

        return {
            "date": date_str,
            "total_stocks": row["total"],
            "max_consecutive_red": row["max_consecutive"],
            "avg_consecutive_red": _round_or_none(row["avg_consecutive"], 1),
            "avg_red_days": _round_or_none(row["avg_red_days"], 1),
            "avg_natural_red_days": _round_or_none(row["avg_natural_red_days"], 1),
            "limit_up_days": row["limit_up_days"],
            "pseudo_red_days": row["pseudo_red_days"],
            "avg_weighted_red_score": _round_or_none(row["avg_weighted_red_score"], 2),
            "avg_change_pct": _round_or_none(row["avg_change"], 2),
            "up_count": row["up_count"],
            "down_count": row["down_count"],
            "flat_count": row["flat_count"],
            "streak_3_plus": row["streak_3_plus"],
            "streak_5_plus": row["streak_5_plus"],
            "streak_8_plus": row["streak_8_plus"],
            "max_change_pct": _round_or_none(row["max_change"], 2),
            "min_change_pct": _round_or_none(row["min_change"], 2),
        }
    finally:
        conn.close()


def get_hk_kline_stats_latest_date() -> Optional[str]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT trade_date FROM `market_hk_kline_stats` ORDER BY trade_date DESC LIMIT 1"
        )
        row = cur.fetchone()
        return _iso_date(row["trade_date"]) if row and row["trade_date"] else None
    finally:
        conn.close()


# 排行列。港股表没有量能 / 自然红 K 列，不要套 A 股的排序字段。
# 新鲜度仍读整表 MAX(trade_date)，不走这里。
HK_KLINE_ORDER_ALLOWED = (
    "consecutive_red_days",
    "red_days_in_period",
    "period_change_pct",
    "latest_pct_chg",
)


def hk_kline_rank_sql(order_by: str = "consecutive_red_days") -> str:
    """港股红 K 排行。只含 HK listed equity，ETF 即使已在表里也不出现。"""
    from core.symbol_utils import listed_equity_sql

    if order_by not in HK_KLINE_ORDER_ALLOWED:
        order_by = "consecutive_red_days"
    equity = listed_equity_sql("i")
    return f"""
        SELECT k.trade_date, k.latest_close, k.latest_pct_chg,
               k.consecutive_red_days, k.red_days_in_period, k.period_days,
               k.period_change_pct, k.created_at,
               i.symbol AS ts_code, i.code, i.name
          FROM `market_hk_kline_stats` k
          JOIN `core_instruments` i ON i.id = k.instrument_id
         WHERE k.trade_date = ?
           AND UPPER(TRIM(COALESCE(i.market, ''))) = 'HK'
           AND {equity}
         ORDER BY k.{order_by} DESC, i.code ASC
         LIMIT ?
    """


def _hk_kline_item(row: Any) -> dict:
    data = dict(row)
    created = data.get("created_at")
    if hasattr(created, "isoformat"):
        created = created.isoformat()
    elif created is not None:
        created = str(created)
    return {
        "date": _iso_date(data.get("trade_date")),
        "ts_code": data.get("ts_code") or "",
        "code": data.get("code") or "",
        "name": data.get("name") or "",
        "latest_close": data.get("latest_close"),
        "latest_pct_chg": data.get("latest_pct_chg"),
        "consecutive_red_days": data.get("consecutive_red_days") or 0,
        "red_days_in_period": data.get("red_days_in_period") or 0,
        "period_days": data.get("period_days") or 30,
        "period_change_pct": data.get("period_change_pct") or 0,
        "created_at": created,
    }


def fetch_hk_kline_rank(
    conn,
    date_str: str,
    order_by: str = "consecutive_red_days",
    limit: int = 500,
) -> list[dict]:
    cur = conn.execute(hk_kline_rank_sql(order_by), (date_str, int(limit)))
    return [_hk_kline_item(row) for row in cur.fetchall()]


def list_hk_kline_stats_by_date(
    date_str: str,
    order_by: str = "consecutive_red_days",
    limit: int = 500,
) -> list[dict]:
    """某日港股红 K 排行。ETF 不返回。"""
    conn = _conn()
    try:
        return fetch_hk_kline_rank(conn, date_str, order_by=order_by, limit=limit)
    finally:
        conn.close()


# silence unused import if timegm stays unused
_ = timegm
