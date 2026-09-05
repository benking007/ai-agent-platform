#!/usr/bin/env python3
"""已退役的 XTick 采集实现，仅保留历史审计。

采集自 2026-09-04 起永久硬停；CLI 会在数据库和第三方客户端初始化前退出，
不得将本模块用于补采、回填或新增调度。
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import _repo_root  # noqa: F401
from clients.xtick_client import (
    XTickClient,
    XTickHistoryWindowError,
    XTickRequestError,
    extract_rows,
)
from core.db_config import (
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
    is_mysql,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_xtick")

BEIJING_TZ = timezone(timedelta(hours=8))
AUCTION_SYMBOLS = ("szm", "shm", "cyb", "kcb", "bj")
MINUTE_SYMBOLS = ("szm", "shm", "cyb", "kcb", "bj", "index")
BATCH_SIZE = 4000
DAYUPDATE_INTERVAL = 8.0
MONEYFLOW_INTERVAL = 0.5
XTICK_A_SHARE = 1
XTICK_INDEX = 2

# 2026-09-04 operator-approved stop: keep every XTick collector fail-closed.
# The running APScheduler process may still hold jobs registered before the DB
# update, but each launch imports this file afresh and exits before any client
# or upstream request is created.
XTICK_COLLECTION_ENABLED = False


@dataclass
class SyncStats:
    fetched: int = 0
    written: int = 0
    skipped: int = 0
    elapsed: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out = {
            "fetched": self.fetched,
            "written": self.written,
            "skipped": self.skipped,
            "elapsed_sec": round(self.elapsed, 2),
        }
        out.update(self.extra)
        return out


@dataclass
class InstrumentCache:
    by_symbol: dict[str, int]
    by_code_market: dict[tuple[str, str], int]
    by_index_code: dict[str, int]
    a_share_rows: list[dict[str, Any]]


def _now_naive() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def _as_float(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s or s.lower() in ("nan", "null", "none", "inf", "-inf"):
            return None
        try:
            n = float(s)
        except ValueError:
            return None
        if math.isnan(n) or math.isinf(n):
            return None
        return n
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(n) or math.isinf(n):
        return None
    return n


def _as_int(v: Any) -> int | None:
    n = _as_float(v)
    if n is None:
        return None
    return int(n)


def _clip(s: Any, n: int) -> str:
    text = "" if s is None else str(s)
    return text[:n]


def _open_mysql():
    if not is_mysql():
        raise RuntimeError(f"DB_TYPE 不是 mysql，拒绝写入。host={DB_HOST} db={DB_NAME}")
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
        write_timeout=300,
    )


def _latest_trade_date(cur) -> str:
    today = datetime.now(BEIJING_TZ).date()
    cur.execute(
        "SELECT trade_date FROM `core_trade_calendar` "
        "WHERE market IN ('SH','SZ') AND is_trade_day = 1 "
        "AND trade_date <= %s "
        "ORDER BY trade_date DESC LIMIT 1",
        (today.isoformat(),),
    )
    row = cur.fetchone()
    if row and row.get("trade_date"):
        d = row["trade_date"]
        return d.isoformat() if isinstance(d, date) else str(d)[:10]
    return today.isoformat()


def _load_instrument_cache(cur) -> InstrumentCache:
    cur.execute(
        "SELECT id, symbol, code, market, is_index, list_status "
        "FROM `core_instruments` "
        "WHERE market IN ('SH','SZ','BJ')"
    )
    by_symbol: dict[str, int] = {}
    by_code_market: dict[tuple[str, str], int] = {}
    by_index_code: dict[str, int] = {}
    a_share_rows: list[dict[str, Any]] = []
    for r in cur.fetchall() or []:
        iid = int(r["id"])
        symbol = (r.get("symbol") or "").strip().upper()
        code = "".join(ch for ch in str(r.get("code") or "") if ch.isdigit())
        if code:
            code = code.zfill(6)
        market = (r.get("market") or "").strip().upper()
        is_index = int(r.get("is_index") or 0)
        if symbol:
            by_symbol[symbol] = iid
        if code and market:
            by_code_market[(code, market)] = iid
        if is_index and code:
            by_index_code.setdefault(code, iid)
        if (not is_index) and code and market in ("SH", "SZ", "BJ"):
            status = (r.get("list_status") or "L").strip().upper()
            if status in ("", "L"):
                a_share_rows.append({"id": iid, "symbol": symbol, "code": code, "market": market})
    a_share_rows.sort(key=lambda x: x["symbol"] or x["code"])
    logger.info(
        "instrument cache: symbols=%s a_share=%s indexes=%s",
        len(by_symbol),
        len(a_share_rows),
        len(by_index_code),
    )
    return InstrumentCache(by_symbol, by_code_market, by_index_code, a_share_rows)


def _load_instrument_cache_short() -> InstrumentCache:
    """短暂 checkout 读取代码映射，网络抓取开始前即归还连接。"""
    with _open_mysql() as db_conn:
        return _load_instrument_cache(db_conn.cursor())


def _xtick_symbol(code: Any, xtype: int) -> list[str]:
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if not digits:
        return []
    code6 = digits.zfill(6)
    if xtype == XTICK_A_SHARE:
        if code6.startswith("6"):
            return [f"{code6}.SH"]
        if code6.startswith(("0", "2", "3")):
            return [f"{code6}.SZ"]
        if code6.startswith(("8", "4")):
            return [f"{code6}.BJ"]
        if code6.startswith("9"):
            return [f"{code6}.BJ", f"{code6}.SH"]
        return []
    if xtype == XTICK_INDEX:
        if code6.startswith("399"):
            return [f"{code6}.SZ", f"{code6}.SH"]
        return [f"{code6}.SH", f"{code6}.SZ", f"{code6}.BJ"]
    return []


def resolve_instrument_id(cache: InstrumentCache, code: Any, xtype: Any) -> int | None:
    try:
        t = int(xtype)
    except (TypeError, ValueError):
        return None
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    code6 = digits.zfill(6) if digits else ""
    for symbol in _xtick_symbol(code, t):
        iid = cache.by_symbol.get(symbol)
        if iid:
            return iid
        if "." in symbol:
            c, m = symbol.split(".", 1)
            iid = cache.by_code_market.get((c, m))
            if iid:
                return iid
    if t == XTICK_INDEX and code6:
        return cache.by_index_code.get(code6)
    return None


def _parse_ts(v: Any, trade_date: str | None = None) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, (int, float)):
        n = float(v)
        if n > 1e12:
            return datetime.fromtimestamp(n / 1000.0, tz=BEIJING_TZ).replace(tzinfo=None)
        if n > 1e9:
            return datetime.fromtimestamp(n, tz=BEIJING_TZ).replace(tzinfo=None)
        hhmmss = int(n)
        if trade_date and 0 <= hhmmss <= 235959:
            hh, rem = divmod(hhmmss, 10000)
            mm, ss = divmod(rem, 100)
            try:
                return datetime.strptime(
                    f"{trade_date} {hh:02d}:{mm:02d}:{ss:02d}", "%Y-%m-%d %H:%M:%S"
                ).replace(tzinfo=BEIJING_TZ).replace(tzinfo=None)
            except ValueError:
                return None
        return None
    s = str(v).strip()
    if not s:
        return None
    if s.isdigit():
        return _parse_ts(int(s), trade_date)
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%H:%M:%S",
        "%H:%M",
    ):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=BEIJING_TZ).replace(tzinfo=None)
        except ValueError:
            continue
        if fmt.startswith("%H") and trade_date:
            base = datetime.strptime(trade_date, "%Y-%m-%d").replace(tzinfo=BEIJING_TZ)
            return dt.replace(year=base.year, month=base.month, day=base.day)
        return dt
    return None


def _row_trade_date(row: dict[str, Any], fallback: str) -> str:
    ts = _parse_ts(row.get("time") or row.get("updateTime"))
    if ts:
        return ts.strftime("%Y-%m-%d")
    return fallback


def _executemany(cur, conn, sql: str, rows: list[tuple]) -> int:
    """把单行 VALUES 模板扩成多值 INSERT，减少 RDS 往返。"""
    if not rows:
        return 0
    upper = sql.upper()
    vpos = upper.find("VALUES")
    odku = upper.find("ON DUPLICATE")
    if vpos < 0:
        raise ValueError("upsert SQL 缺少 VALUES")
    prefix = sql[: vpos + 6]
    one = sql[vpos + 6 : odku if odku >= 0 else None].strip()
    suffix = sql[odku:] if odku >= 0 else ""
    written = 0
    for i in range(0, len(rows), BATCH_SIZE):
        chunk = rows[i : i + BATCH_SIZE]
        flat: list[Any] = []
        for row in chunk:
            flat.extend(row)
        cur.execute(prefix + ",".join([one] * len(chunk)) + (" " + suffix if suffix else ""), flat)
        conn.commit()
        written += len(chunk)
        if len(rows) > BATCH_SIZE:
            logger.info("  upsert progress %s/%s", written, len(rows))
    return written


def _write_rows(sql: str, rows: list[tuple], conn=None) -> int:
    """仅在实际写库阶段 checkout；调用结束立即归还。"""
    if conn is not None:
        return _executemany(conn.cursor(), conn, sql, rows)
    with _open_mysql() as db_conn:
        return _executemany(db_conn.cursor(), db_conn, sql, rows)


def _client(interval: float = 0.35) -> XTickClient:
    return XTickClient(request_interval=interval)


def sync_news(
    trade_date: str | None = None,
    minutes: int = 10,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    client = client or _client()
    params: dict[str, Any]
    if trade_date:
        params = {"tradeDate": trade_date, "minutes": 0}
    else:
        params = {"minutes": minutes}
    payload = client.get_json("/doc/hot/news", params, history=False)
    rows = extract_rows(payload)
    stats.fetched = len(rows)
    now = _now_naive()
    payload_rows: list[tuple] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
        plat_id = _clip(r.get("platId") if r.get("platId") is not None else r.get("plat_id"), 16)
        news_id = _clip(r.get("id") if r.get("id") is not None else r.get("news_id"), 32)
        title = _clip(r.get("title"), 512)
        if not news_id or not title:
            stats.skipped += 1
            continue
        key = (plat_id, news_id)
        if key in seen:
            stats.skipped += 1
            continue
        seen.add(key)
        pub = _parse_ts(r.get("time")) or now
        payload_rows.append(
            (
                plat_id,
                _clip(r.get("platName") or r.get("plat_name") or "unknown", 64),
                news_id,
                pub,
                title,
                r.get("info"),
                _clip(r.get("url"), 512) or None,
                now,
            )
        )
    sql = (
        "INSERT INTO `text_news_multi_source` "
        "(`plat_id`,`plat_name`,`news_id`,`pub_time`,`title`,`info`,`url`,`cached_at`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`plat_name`=VALUES(`plat_name`), `pub_time`=VALUES(`pub_time`), "
        "`title`=VALUES(`title`), `info`=VALUES(`info`), "
        "`url`=VALUES(`url`), `cached_at`=VALUES(`cached_at`)"
    )
    stats.written = _write_rows(sql, payload_rows, conn)
    stats.elapsed = time.time() - t0
    return stats


def sync_limit_board(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    client = client or _client()
    cache = cache or _load_instrument_cache_short()
    now = _now_naive()
    payload_rows: list[tuple] = []
    for flag in (1, 2, 3):
        payload = client.get_json(
            "/doc/hot/board",
            {"type": 1, "flag": flag, "tradeDate": trade_date},
            history=False,
        )
        rows = extract_rows(payload)
        stats.fetched += len(rows)
        for r in rows:
            iid = resolve_instrument_id(cache, r.get("code"), r.get("type") or XTICK_A_SHARE)
            if not iid:
                stats.skipped += 1
                continue
            first_t = _parse_ts(r.get("ftime"), trade_date)
            last_t = _parse_ts(r.get("time"), trade_date) or first_t
            payload_rows.append(
                (
                    iid,
                    trade_date,
                    int(r.get("flag") or flag),
                    _as_int(r.get("days")),
                    _as_int(r.get("count")),
                    first_t,
                    last_t,
                    _as_float(r.get("price")),
                    _as_float(r.get("amount")),
                    _as_float(r.get("bv1")),
                    _as_float(r.get("sv1")),
                    _as_float(r.get("bp1")),
                    _as_float(r.get("sp1")),
                    now,
                )
            )
    sql = (
        "INSERT INTO `market_limit_board_daily` "
        "(`instrument_id`,`trade_date`,`flag`,`days`,`count`,`first_time`,`last_time`,"
        "`price`,`amount`,`bv1`,`sv1`,`bp1`,`sp1`,`cached_at`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`days`=VALUES(`days`), `count`=VALUES(`count`), "
        "`first_time`=VALUES(`first_time`), `last_time`=VALUES(`last_time`), "
        "`price`=VALUES(`price`), `amount`=VALUES(`amount`), "
        "`bv1`=VALUES(`bv1`), `sv1`=VALUES(`sv1`), "
        "`bp1`=VALUES(`bp1`), `sp1`=VALUES(`sp1`), `cached_at`=VALUES(`cached_at`)"
    )
    stats.written = _write_rows(sql, payload_rows, conn)
    stats.elapsed = time.time() - t0
    return stats


def sync_emotion(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    own_conn = False
    client = client or _client()
    try:
        payload = client.get_json(
            "/doc/hot/emotion",
            {"type": 1, "tradeDate": trade_date},
            history=False,
        )
        rows = extract_rows(payload)
        stats.fetched = len(rows)
        if not rows:
            stats.skipped += 1
            stats.elapsed = time.time() - t0
            return stats
        r = rows[0]
        now = _now_naive()
        updated = _parse_ts(r.get("updateTime") or r.get("time")) or now
        own_conn = conn is None
        conn = conn or _open_mysql()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `market_auction_emotion_daily` ("
            "`trade_date`,`ztlbnum`,`ztnum`,`dtnum`,`zbnum`,`mhigh`,`jjl`,`zbl`,"
            "`jj1t2`,`jj2t3`,`jj3t4`,`jj4t5`,`jj5tn`,"
            "`zb1t2`,`zb2t3`,`zb3t4`,`zb4t5`,`zb5tn`,`updated_at`,`cached_at`"
            ") VALUES ("
            "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s"
            ") ON DUPLICATE KEY UPDATE "
            "`ztlbnum`=VALUES(`ztlbnum`), `ztnum`=VALUES(`ztnum`), "
            "`dtnum`=VALUES(`dtnum`), `zbnum`=VALUES(`zbnum`), "
            "`mhigh`=VALUES(`mhigh`), `jjl`=VALUES(`jjl`), `zbl`=VALUES(`zbl`), "
            "`jj1t2`=VALUES(`jj1t2`), `jj2t3`=VALUES(`jj2t3`), "
            "`jj3t4`=VALUES(`jj3t4`), `jj4t5`=VALUES(`jj4t5`), `jj5tn`=VALUES(`jj5tn`), "
            "`zb1t2`=VALUES(`zb1t2`), `zb2t3`=VALUES(`zb2t3`), "
            "`zb3t4`=VALUES(`zb3t4`), `zb4t5`=VALUES(`zb4t5`), `zb5tn`=VALUES(`zb5tn`), "
            "`updated_at`=VALUES(`updated_at`), `cached_at`=VALUES(`cached_at`)",
            (
                trade_date,
                _as_int(r.get("ztlbnum")),
                _as_int(r.get("ztnum")),
                _as_int(r.get("dtnum")),
                _as_int(r.get("zbnum")),
                _as_int(r.get("mhigh")),
                _as_float(r.get("jjl")),
                _as_float(r.get("zbl")),
                _as_float(r.get("jj1t2")),
                _as_float(r.get("jj2t3")),
                _as_float(r.get("jj3t4")),
                _as_float(r.get("jj4t5")),
                _as_float(r.get("jj5tn")),
                _as_float(r.get("zb1t2")),
                _as_float(r.get("zb2t3")),
                _as_float(r.get("zb3t4")),
                _as_float(r.get("zb4t5")),
                _as_float(r.get("zb5tn")),
                updated,
                now,
            ),
        )
        conn.commit()
        stats.written = 1
    finally:
        if own_conn and conn is not None:
            conn.close()
    stats.elapsed = time.time() - t0
    return stats


def sync_amount_stat(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    """全市场成交额统计（/doc/order/amount），单日单行，幂等 upsert。"""
    t0 = time.time()
    stats = SyncStats()
    own_conn = False
    client = client or _client()
    try:
        payload = client.get_json(
            "/doc/order/amount",
            {"tradeDate": trade_date},
            history=False,
        )
        rows = extract_rows(payload)
        stats.fetched = len(rows)
        if not rows:
            stats.skipped += 1
            stats.elapsed = time.time() - t0
            return stats
        r = rows[0]
        now = _now_naive()
        own_conn = conn is None
        conn = conn or _open_mysql()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `market_amount_stat` ("
            "`trade_date`,`szcje`,`shcje`,`bjcje`,`hscje`,`hsjcje`,"
            "`cybcje`,`kcbcje`,`up`,`down`,`fair`,`source`,`cached_at`"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE "
            "`szcje`=VALUES(`szcje`), `shcje`=VALUES(`shcje`), "
            "`bjcje`=VALUES(`bjcje`), `hscje`=VALUES(`hscje`), "
            "`hsjcje`=VALUES(`hsjcje`), `cybcje`=VALUES(`cybcje`), "
            "`kcbcje`=VALUES(`kcbcje`), `up`=VALUES(`up`), "
            "`down`=VALUES(`down`), `fair`=VALUES(`fair`), "
            "`source`=VALUES(`source`), `cached_at`=VALUES(`cached_at`)",
            (
                trade_date,
                _as_float(r.get("szcje")),
                _as_float(r.get("shcje")),
                _as_float(r.get("bjcje")),
                _as_float(r.get("hscje")),
                _as_float(r.get("hsjcje")),
                _as_float(r.get("cybcje")),
                _as_float(r.get("kcbcje")),
                _as_int(r.get("up")),
                _as_int(r.get("down")),
                _as_int(r.get("fair")),
                "xtick",
                now,
            ),
        )
        conn.commit()
        stats.written = 1
    finally:
        if own_conn and conn is not None:
            conn.close()
    stats.elapsed = time.time() - t0
    return stats


def _fundamental_fetch(
    client: XTickClient,
    stocks: list[dict[str, Any]],
    endpoint: str,
    start_date: str,
    end_date: str,
    stats: SyncStats,
) -> list[tuple[str, dict[str, Any]]]:
    """按个股循环抓取基本面接口，返回 (code, row) 列表（不落库）。"""
    out: list[tuple[str, dict[str, Any]]] = []
    for i, stock in enumerate(stocks, start=1):
        try:
            payload = client.get_json(
                endpoint,
                {"code": stock["code"], "startDate": start_date, "endDate": end_date},
                history=False,
                request_interval=0.35,
            )
        except Exception as exc:  # noqa: BLE001
            stats.skipped += 1
            logger.warning("fundamental %s fail %s: %s", endpoint, stock.get("symbol"), exc)
            continue
        data = extract_rows(payload)
        stats.fetched += len(data)
        for r in data:
            r.setdefault("code", stock["code"])
            out.append((stock["code"], r))
        if i % 200 == 0 or i == len(stocks):
            logger.info(
                "fundamental %s %s/%s fetched=%s",
                endpoint, i, len(stocks), stats.fetched,
            )
    return out


def _fundamental_stock_limit(cache: InstrumentCache, limit: int | None) -> list[dict[str, Any]]:
    stocks = cache.a_share_rows
    if limit:
        stocks = stocks[: int(limit)]
    return stocks


def sync_shareholder_count(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    start_date: str | None = None,
    stock_limit: int | None = None,
) -> SyncStats:
    """股东户数（/doc/holdernum），近 12 个月默认，幂等 upsert。"""
    return _sync_fundamental_impl(
        "shareholder_count", "/doc/holdernum", trade_date,
        client=client, conn=conn, cache=cache,
        start_date=start_date, stock_limit=stock_limit,
        map_fn=_map_holder_count, table="fundamental_shareholder_count",
        cols=("instrument_id", "report_date", "public_date", "holder", "holder_a",
              "holder_b", "holder_h", "holder_flow", "holder_other", "source", "cached_at"),
        key_pos=(0, 1),
    )


def sync_top_holder(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    start_date: str | None = None,
    stock_limit: int | None = None,
) -> SyncStats:
    """十大股东（/doc/topholder），幂等 upsert。"""
    return _sync_fundamental_impl(
        "top_holder", "/doc/topholder", trade_date,
        client=client, conn=conn, cache=cache,
        start_date=start_date, stock_limit=stock_limit,
        map_fn=_map_holder, table="fundamental_top_holder",
        cols=("instrument_id", "report_date", "public_date", "rank", "holder_name",
              "hold_num", "hold_ratio", "nature", "reason", "source", "cached_at"),
        key_pos=(0, 1, 3),
    )


def sync_top_flow_holder(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    start_date: str | None = None,
    stock_limit: int | None = None,
) -> SyncStats:
    """十大流通股东（/doc/topflowholder），幂等 upsert。"""
    return _sync_fundamental_impl(
        "top_flow_holder", "/doc/topflowholder", trade_date,
        client=client, conn=conn, cache=cache,
        start_date=start_date, stock_limit=stock_limit,
        map_fn=_map_holder, table="fundamental_top_flow_holder",
        cols=("instrument_id", "report_date", "public_date", "rank", "holder_name",
              "hold_num", "hold_ratio", "nature", "reason", "source", "cached_at"),
        key_pos=(0, 1, 3),
    )


def sync_share_capital(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    start_date: str | None = None,
    stock_limit: int | None = None,
) -> SyncStats:
    """股本表（/doc/capital），幂等 upsert。"""
    return _sync_fundamental_impl(
        "share_capital", "/doc/capital", trade_date,
        client=client, conn=conn, cache=cache,
        start_date=start_date, stock_limit=stock_limit,
        map_fn=_map_share_capital, table="fundamental_share_capital",
        cols=("instrument_id", "report_date", "public_date", "total_capital",
              "flow_capital", "restrict_capital", "source", "cached_at"),
        key_pos=(0, 1),
    )


def _map_holder_count(code: str, r: dict[str, Any], iid: int, now: datetime) -> tuple | None:
    rd = _as_str(r.get("reportDate"))
    if not rd:
        return None
    return (
        iid, rd, _as_str_or_none(r.get("publicDate")),
        _as_float(r.get("holder")), _as_float(r.get("holderA")),
        _as_float(r.get("holderB")), _as_float(r.get("holderH")),
        _as_float(r.get("holderFlow")), _as_float(r.get("holderOther")),
        "xtick", now,
    )


def _map_holder(code: str, r: dict[str, Any], iid: int, now: datetime) -> tuple | None:
    rd = _as_str(r.get("reportDate"))
    if not rd:
        return None
    return (
        iid, rd, _as_str_or_none(r.get("publicDate")),
        _as_int(r.get("rank")), str(r.get("name") or ""),
        _as_float(r.get("num")), _as_float(r.get("ratio")),
        _as_str_or_none(r.get("nature")), _as_str_or_none(r.get("reason")),
        "xtick", now,
    )


def _map_share_capital(code: str, r: dict[str, Any], iid: int, now: datetime) -> tuple | None:
    rd = _as_str(r.get("reportDate"))
    if not rd:
        return None
    return (
        iid, rd, _as_str_or_none(r.get("publicDate")),
        _as_float(r.get("totalCapital")), _as_float(r.get("flowCapital")),
        _as_float(r.get("restrictCapital")),
        "xtick", now,
    )


def _as_str(v: Any) -> str | None:
    s = str(v or "").strip()
    return s[:10] if s else None  # YYYY-MM-DD 截断


def _as_str_or_none(v: Any) -> str | None:
    s = str(v or "").strip()
    return s if s else None


def _sync_fundamental_impl(
    name: str,
    endpoint: str,
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    start_date: str | None = None,
    stock_limit: int | None = None,
    map_fn,
    table: str,
    cols: tuple[str, ...],
    key_pos: tuple[int, ...],
) -> SyncStats:
    """通用基本面同步器：per-stock 抓取 → 映射 → 幂等 upsert。"""
    t0 = time.time()
    stats = SyncStats()
    client = client or _client()
    cache = cache or _load_instrument_cache_short()
    # 默认回看窗口：近 365 天（披露型数据，季度更新）
    end_date = trade_date
    start_date = start_date or (date.fromisoformat(trade_date) - timedelta(days=365)).isoformat()
    stocks = _fundamental_stock_limit(cache, stock_limit)
    fetched_rows = _fundamental_fetch(client, stocks, endpoint, start_date, end_date, stats)
    now = _now_naive()
    payload_rows: list[tuple] = []
    seen: set[tuple] = set()
    for code, r in fetched_rows:
        iid = resolve_instrument_id(cache, r.get("code"), XTICK_A_SHARE)
        if not iid:
            stats.skipped += 1
            continue
        row = map_fn(code, r, iid, now)
        if row is None:
            stats.skipped += 1
            continue
        key = tuple(row[p] for p in key_pos)
        if key in seen:
            stats.skipped += 1
            continue
        seen.add(key)
        payload_rows.append(row)
    if payload_rows:
        col_str = "`" + "`,`".join(cols) + "`"
        placeholders = ",".join(["%s"] * len(cols))
        update_cols = [c for c in cols if c not in ("instrument_id", "report_date", "rank", "id")]
        sql = (
            f"INSERT INTO `{table}` ({col_str}) VALUES ({placeholders}) "
            "ON DUPLICATE KEY UPDATE "
            + ", ".join(f"`{c}`=VALUES(`{c}`)" for c in update_cols)
        )
        stats.written = _write_rows(sql, payload_rows, conn)
    stats.extra["mapped"] = len(payload_rows)
    stats.elapsed = time.time() - t0
    return stats


def _dayupdate_rows(
    client: XTickClient,
    data_type: str,
    symbols: Iterable[str],
    trade_date: str,
) -> tuple[list[dict[str, Any]], int]:
    all_rows: list[dict[str, Any]] = []
    fetched = 0
    for i, symbol in enumerate(symbols):
        logger.info("dayupdate dataType=%s symbol=%s", data_type, symbol)
        payload = client.get_json(
            "/doc/hot/dayupdate",
            {"dataType": data_type, "symbol": symbol, "tradeDate": trade_date},
            history=True,
            request_interval=DAYUPDATE_INTERVAL if i else 0.0,
        )
        if isinstance(payload, dict) and payload.get("data") is None and payload.get("message"):
            raise XTickRequestError(
                f"dayupdate {data_type}/{symbol}: {payload.get('message')}"
            )
        rows = extract_rows(payload)
        fetched += len(rows)
        kept = []
        for r in rows:
            rd = _row_trade_date(r, trade_date)
            if rd != trade_date:
                continue
            kept.append(r)
        logger.info("  raw=%s kept=%s date=%s", len(rows), len(kept), trade_date)
        all_rows.extend(kept)
    return all_rows, fetched


def sync_auction_detail(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    own_conn = False
    client = client or _client(DAYUPDATE_INTERVAL)
    try:
        cache = cache or _load_instrument_cache_short()
        rows: list[dict[str, Any]] = []
        fetched = 0
        try:
            probe = XTickClient(request_interval=DAYUPDATE_INTERVAL, max_retries=1)
            rows, fetched = _dayupdate_rows(probe, "bid", AUCTION_SYMBOLS, trade_date)
        except XTickRequestError as exc:
            logger.warning("dayupdate bid 失败，回退 /doc/hot/biddetail per-stock: %s", exc)
            stocks = cache.a_share_rows
            for i, stock in enumerate(stocks, start=1):
                try:
                    payload = client.get_json(
                        "/doc/hot/biddetail",
                        {"type": 1, "code": stock["code"], "tradeDate": trade_date},
                        history=True,
                        request_interval=0.35,
                    )
                except Exception as e2:  # noqa: BLE001
                    stats.skipped += 1
                    logger.warning("biddetail fail %s: %s", stock.get("symbol"), e2)
                    continue
                r2 = extract_rows(payload)
                fetched += len(r2)
                for r in r2:
                    r.setdefault("type", XTICK_A_SHARE)
                    r.setdefault("code", stock["code"])
                rows.extend(r2)
                if i % 200 == 0 or i == len(stocks):
                    logger.info(
                        "bid per-stock %s/%s fetched=%s",
                        i,
                        len(stocks),
                        fetched,
                    )
        stats.fetched = fetched
        now = _now_naive()
        payload_rows: list[tuple] = []
        seen: set[tuple[int, str, datetime]] = set()
        for r in rows:
            xtype = _as_int(r.get("type")) or XTICK_A_SHARE
            if xtype != XTICK_A_SHARE:
                stats.skipped += 1
                continue
            iid = resolve_instrument_id(cache, r.get("code"), xtype)
            ts = _parse_ts(r.get("time"), trade_date)
            if not iid or not ts:
                stats.skipped += 1
                continue
            key = (iid, trade_date, ts)
            if key in seen:
                stats.skipped += 1
                continue
            seen.add(key)
            payload_rows.append(
                (
                    iid,
                    trade_date,
                    ts,
                    _as_float(r.get("price")),
                    _as_int(r.get("jjl")),
                    _as_float(r.get("jje")),
                    _as_int(r.get("nol")),
                    _as_float(r.get("noe")),
                    _as_int(r.get("trend")),
                    now,
                )
            )
        sql = (
            "INSERT INTO `market_auction_detail` "
            "(`instrument_id`,`trade_date`,`ts`,`price`,`jjl`,`jje`,`nol`,`noe`,`trend`,`cached_at`) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE "
            "`price`=VALUES(`price`), `jjl`=VALUES(`jjl`), `jje`=VALUES(`jje`), "
            "`nol`=VALUES(`nol`), `noe`=VALUES(`noe`), `trend`=VALUES(`trend`), "
            "`cached_at`=VALUES(`cached_at`)"
        )
        stats.written = _write_rows(sql, payload_rows, conn)
        stats.extra["mapped"] = len(payload_rows)
    finally:
        if own_conn and conn is not None:
            conn.close()
    stats.elapsed = time.time() - t0
    return stats


_MINUTE_SQL = (
    "INSERT INTO `market_minute_kline` "
    "(`instrument_id`,`trade_date`,`ts`,`period`,`open`,`high`,`low`,`close`,"
    "`vol`,`amount`,`fq`,`cached_at`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`trade_date`=VALUES(`trade_date`), `open`=VALUES(`open`), "
    "`high`=VALUES(`high`), `low`=VALUES(`low`), `close`=VALUES(`close`), "
    "`vol`=VALUES(`vol`), `amount`=VALUES(`amount`), "
    "`cached_at`=VALUES(`cached_at`)"
)


def _minute_tuples(
    rows: list[dict[str, Any]],
    cache: InstrumentCache,
    trade_date: str,
    stats: SyncStats,
    seen: set[tuple[int, datetime]],
) -> list[tuple]:
    now = _now_naive()
    out: list[tuple] = []
    for r in rows:
        xtype = _as_int(r.get("type")) or XTICK_A_SHARE
        if xtype not in (XTICK_A_SHARE, XTICK_INDEX):
            stats.skipped += 1
            continue
        iid = resolve_instrument_id(cache, r.get("code"), xtype)
        ts = _parse_ts(r.get("time"), trade_date)
        if not iid or not ts:
            stats.skipped += 1
            continue
        key = (iid, ts)
        if key in seen:
            stats.skipped += 1
            continue
        seen.add(key)
        out.append(
            (
                iid,
                trade_date,
                ts,
                "1m",
                _as_float(r.get("open")),
                _as_float(r.get("high")),
                _as_float(r.get("low")),
                _as_float(r.get("close")),
                _as_float(r.get("volume") if r.get("volume") is not None else r.get("vol")),
                _as_float(r.get("amount")),
                1,
                now,
            )
        )
    return out


def sync_minute_kline_1m(
    trade_date: str,
    *,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
    stock_limit: int | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    own_conn = False
    client = client or _client(DAYUPDATE_INTERVAL)
    try:
        cache = cache or _load_instrument_cache_short()
        seen: set[tuple[int, datetime]] = set()
        used_fallback = False
        try:
            probe = XTickClient(request_interval=DAYUPDATE_INTERVAL, max_retries=1)
            rows, fetched = _dayupdate_rows(probe, "1m", MINUTE_SYMBOLS, trade_date)
            stats.fetched = fetched
            payload_rows = _minute_tuples(rows, cache, trade_date, stats, seen)
            stats.written += _write_rows(_MINUTE_SQL, payload_rows, conn)
        except XTickRequestError as exc:
            logger.warning("dayupdate 1m 失败，回退 /doc/kline/minute: %s", exc)
            used_fallback = True
        if used_fallback or stats.written == 0:
            used_fallback = True
            stocks = cache.a_share_rows
            if stock_limit:
                stocks = stocks[: int(stock_limit)]
            for i, stock in enumerate(stocks, start=1):
                try:
                    payload = client.get_json(
                        "/doc/kline/minute",
                        {
                            "type": 1,
                            "code": stock["code"],
                            "ktype": 1,
                            "fq": 1,
                            "startDate": trade_date,
                            "endDate": trade_date,
                        },
                        history=True,
                        request_interval=0.35,
                    )
                except Exception as exc:  # noqa: BLE001
                    stats.skipped += 1
                    logger.warning("1m kline fail %s: %s", stock.get("symbol"), exc)
                    continue
                rows = extract_rows(payload)
                stats.fetched += len(rows)
                for r in rows:
                    r.setdefault("type", XTICK_A_SHARE)
                    r.setdefault("code", stock["code"])
                payload_rows = _minute_tuples(rows, cache, trade_date, stats, seen)
                stats.written += _write_rows(_MINUTE_SQL, payload_rows, conn)
                if i % 50 == 0 or i == len(stocks):
                    logger.info(
                        "1m per-stock %s/%s fetched=%s written=%s",
                        i,
                        len(stocks),
                        stats.fetched,
                        stats.written,
                    )
        stats.extra["mapped"] = stats.written
        stats.extra["fallback"] = used_fallback
    finally:
        if own_conn and conn is not None:
            conn.close()
    stats.elapsed = time.time() - t0
    return stats


def sync_money_flow(
    trade_date: str,
    *,
    limit: int | None = None,
    client: XTickClient | None = None,
    conn=None,
    cache: InstrumentCache | None = None,
) -> SyncStats:
    t0 = time.time()
    stats = SyncStats()
    own_conn = False
    client = client or _client(MONEYFLOW_INTERVAL)
    try:
        cache = cache or _load_instrument_cache_short()
        stocks = cache.a_share_rows
        if limit is not None:
            stocks = stocks[: max(0, int(limit))]
        sql = (
            "INSERT INTO `flow_money_flow` "
            "(`instrument_id`,`trade_date`,`net_mf`,`main_net`,`super_net`,"
            "`large_net`,`mid_net`,`small_net`) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE "
            "`net_mf`=VALUES(`net_mf`), `main_net`=VALUES(`main_net`), "
            "`super_net`=VALUES(`super_net`), `large_net`=VALUES(`large_net`), "
            "`mid_net`=VALUES(`mid_net`), `small_net`=VALUES(`small_net`)"
        )
        payload_rows: list[tuple] = []
        for i, stock in enumerate(stocks, start=1):
            code = stock["code"]
            try:
                payload = client.get_json(
                    "/doc/hot/timemoney",
                    {
                        "type": 1,
                        "code": code,
                        "startDate": trade_date,
                        "endDate": trade_date,
                    },
                    history=True,
                    request_interval=MONEYFLOW_INTERVAL,
                )
            except XTickHistoryWindowError:
                raise
            except Exception as exc:  # noqa: BLE001
                stats.skipped += 1
                logger.warning("moneyflow fail %s %s: %s", stock.get("symbol"), code, exc)
                continue
            rows = extract_rows(payload)
            stats.fetched += len(rows)
            if not rows:
                stats.skipped += 1
                continue
            rows.sort(key=lambda x: x.get("time") or 0)
            r = rows[-1]
            buy_most = _as_float(r.get("buyMostAmount")) or 0.0
            buy_big = _as_float(r.get("buyBigAmount")) or 0.0
            buy_mid = _as_float(r.get("buyMediumAmount")) or 0.0
            buy_sml = _as_float(r.get("buySmallAmount")) or 0.0
            sell_most = _as_float(r.get("sellMostAmount")) or 0.0
            sell_big = _as_float(r.get("sellBigAmount")) or 0.0
            sell_mid = _as_float(r.get("sellMediumAmount")) or 0.0
            sell_sml = _as_float(r.get("sellSmallAmount")) or 0.0
            super_net = buy_most - sell_most
            large_net = buy_big - sell_big
            mid_net = buy_mid - sell_mid
            small_net = buy_sml - sell_sml
            main_net = super_net + large_net
            net_mf = (buy_most + buy_big + buy_mid + buy_sml) - (
                sell_most + sell_big + sell_mid + sell_sml
            )
            payload_rows.append(
                (
                    stock["id"],
                    trade_date,
                    net_mf,
                    main_net,
                    super_net,
                    large_net,
                    mid_net,
                    small_net,
                ),
            )
            if i % 20 == 0:
                logger.info("moneyflow %s/%s mapped=%s", i, len(stocks), len(payload_rows))
        stats.written = _write_rows(sql, payload_rows, conn)
        stats.extra["stocks"] = len(stocks)
    finally:
        if own_conn and conn is not None:
            conn.close()
    stats.elapsed = time.time() - t0
    return stats


TASKS = {
    "news": sync_news,
    "limitboard": sync_limit_board,
    "emotion": sync_emotion,
    "auction": sync_auction_detail,
    "minute1m": sync_minute_kline_1m,
    "moneyflow": sync_money_flow,
    "amount": sync_amount_stat,
    "shareholdercount": sync_shareholder_count,
    "topholder": sync_top_holder,
    "topflowholder": sync_top_flow_holder,
    "sharecapital": sync_share_capital,
}

_CRON_SOURCE_BY_TASK = {
    "news": "xtick_news",
    "limitboard": "xtick_limitboard",
    "emotion": "xtick_emotion",
    "auction": "xtick_auction",
    "minute1m": "xtick_minute1m",
    "moneyflow": "xtick_moneyflow",
    "amount": "xtick_amount",
    "shareholdercount": "xtick_fundamental",
    "topholder": "xtick_fundamental",
    "topflowholder": "xtick_fundamental",
    "sharecapital": "xtick_fundamental",
}


def _filter_enabled_tasks(cur, names: list[str]) -> tuple[list[str], list[str]]:
    """Honor cron_tasks as the XTick collection kill-switch.

    APScheduler caches jobs in memory, so a DB-only enabled=0 update cannot
    remove jobs already registered by the running service.  Every cron launch
    starts this script in a fresh process; checking the DB before constructing
    XTickClient prevents those stale in-memory jobs from reaching the upstream.
    Missing task rows fail closed.
    """
    source_ids = sorted({_CRON_SOURCE_BY_TASK[name] for name in names})
    placeholders = ",".join(["%s"] * len(source_ids))
    cur.execute(
        f"SELECT source_id, enabled FROM cron_tasks WHERE source_id IN ({placeholders})",
        tuple(source_ids),
    )
    enabled_by_source = {
        str(row["source_id"]): int(row.get("enabled") or 0) == 1
        for row in (cur.fetchall() or [])
    }
    enabled = [
        name
        for name in names
        if enabled_by_source.get(_CRON_SOURCE_BY_TASK[name], False)
    ]
    disabled = [name for name in names if name not in enabled]
    return enabled, disabled


def _print_stats(name: str, stats: SyncStats) -> None:
    d = stats.as_dict()
    logger.info(
        "task=%s fetched=%s written=%s skipped=%s elapsed=%.2fs extra=%s",
        name,
        d.get("fetched"),
        d.get("written"),
        d.get("skipped"),
        stats.elapsed,
        {k: v for k, v in d.items() if k not in {"fetched", "written", "skipped", "elapsed_sec"}},
    )
    print(
        f"[{name}] 拉取={stats.fetched} 写入={stats.written} "
        f"跳过={stats.skipped} 耗时={stats.elapsed:.2f}s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XTick 已停采兼容入口（不请求上游）")
    parser.add_argument(
        "--task",
        required=True,
        choices=["news", "limitboard", "emotion", "auction", "minute1m", "moneyflow", "amount",
                 "shareholdercount", "topholder", "topflowholder", "sharecapital", "all"],
    )
    parser.add_argument("--trade-date", default="", help="YYYY-MM-DD，默认最近交易日")
    parser.add_argument("--minutes", type=int, default=10, help="news 增量分钟数（未指定交易日时）")
    parser.add_argument("--moneyflow-limit", type=int, default=0, help="资金流抽样只数，0=全市场")
    parser.add_argument("--minute-limit", type=int, default=0, help="1m 回退逐只时的股票数，0=全市场")
    parser.add_argument("--fund-limit", type=int, default=0, help="基本面（股东/股本）抽样只数，0=全市场")
    parser.add_argument("--start-date", default="", help="基本面回看起始日 YYYY-MM-DD，默认近 365 天")
    args = parser.parse_args(argv)

    if not XTICK_COLLECTION_ENABLED:
        logger.info(
            "XTick collection hard-disabled; skip task=%s before DB/upstream init",
            args.task,
        )
        print(f"[{args.task}] XTick 采集已硬停，未请求上游")
        return 0

    requested_names = list(TASKS) if args.task == "all" else [args.task]
    with _open_mysql() as conn:
        cur = conn.cursor()
        names, disabled_names = _filter_enabled_tasks(cur, requested_names)
        for name in disabled_names:
            source_id = _CRON_SOURCE_BY_TASK[name]
            logger.info(
                "task=%s source_id=%s disabled; skip before XTick client init",
                name,
                source_id,
            )
            print(f"[{name}] 已停用（{source_id} enabled=0），未请求 XTick")
        if not names:
            return 0
        trade_date = (args.trade_date or "").strip() or _latest_trade_date(cur)
        cache = _load_instrument_cache(cur)
    client = _client()
    rc = 0
    for name in names:
        fn = TASKS[name]
        kwargs: dict[str, Any] = {"client": client, "cache": cache}
        try:
            if name == "news":
                stats = fn(
                    trade_date=trade_date if args.trade_date else None,
                    minutes=args.minutes,
                    **kwargs,
                )
            elif name == "moneyflow":
                limit = args.moneyflow_limit or None
                stats = fn(trade_date, limit=limit, **kwargs)
            elif name == "minute1m":
                stats = fn(
                    trade_date,
                    stock_limit=args.minute_limit or None,
                    **kwargs,
                )
            elif name in ("shareholdercount", "topholder", "topflowholder", "sharecapital"):
                stats = fn(
                    trade_date,
                    start_date=args.start_date or None,
                    stock_limit=args.fund_limit or None,
                    **kwargs,
                )
            else:
                stats = fn(trade_date, **kwargs)
            _print_stats(name, stats)
        except XTickHistoryWindowError as exc:
            logger.error("%s: %s", name, exc)
            print(f"[{name}] 跳过：{exc}")
            rc = 2
        except Exception:
            logger.exception("task %s failed", name)
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
