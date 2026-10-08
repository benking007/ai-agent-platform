# -*- coding: utf-8 -*-
"""crawl 老表写入后的新库双写（text.* / flow.* / market.kline_stats）。

失败只打日志，不影响老表。开关：FIN_DATA_DUAL_WRITE（默认 1）。
SQLite / 显式 db_path（单测）下直接跳过。
列映射对齐 scripts/migrate_phase2.py + migrate_phase3.py，保证与已迁数据幂等。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from core.db_config import FIN_DATA_DUAL_WRITE, is_mysql
from core.symbol_utils import (
    SymbolError,
    canonical_instrument_type,
    infer_cn_market,
    instrument_in_expected_types,
    parse_ts_code,
)

logger = logging.getLogger("fin_data.dual_write")

BEIJING = timezone(timedelta(hours=8))
BJ_TZ = BEIJING
YP_MARKET_MAP = {0: "SZ", 1: "SH", 7: "BJ"}
_IID_CACHE: Optional[dict[str, int]] = None
_TYPE_CACHE: dict[str, Optional[str]] = {}
_IID_CACHE_TS = 0.0
_IID_TTL = 300.0


def _cell(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return None


def active_symbol_cache(
    rows: list[Any],
) -> tuple[dict[str, int], dict[str, Optional[str]]]:
    """丢掉 quarantine / 历史 QUARANTINE 哨兵。类型未知的行仍可按 symbol 命中。"""
    cache: dict[str, int] = {}
    types: dict[str, Optional[str]] = {}
    for row in rows:
        flag = str(_cell(row, "governance_flag") or "active").strip().lower()
        raw_type = _cell(row, "instrument_type")
        if flag == "quarantine" or str(raw_type or "").strip().upper() == "QUARANTINE":
            continue
        symbol = str(_cell(row, "symbol") or "")
        if not symbol:
            continue
        cache[symbol] = int(_cell(row, "id"))
        types[symbol] = canonical_instrument_type(None if raw_type is None else str(raw_type))
    return cache, types


def is_enabled(db_path: Optional[str] = None) -> bool:
    if db_path is not None:
        return False
    if not FIN_DATA_DUAL_WRITE:
        return False
    return bool(is_mysql())


def maybe(name: str, fn: Callable[..., Any], *args: Any, db_path: Optional[str] = None, **kwargs: Any) -> Any:
    """调用双写；任何异常只记日志。"""
    if not is_enabled(db_path=db_path):
        return 0
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.exception("dual_write %s failed (old table already written)", name)
        return 0


def _conn():
    from core.db_connection import get_connection

    return get_connection()


def as_json(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        s = json.dumps(val, ensure_ascii=False)
        return s if s not in ("", "null") else None
    s = str(val).strip()
    if not s:
        return None
    try:
        json.loads(s)
        return s
    except Exception:
        return None


def trunc(s: Any, n: int) -> Optional[str]:
    if s is None:
        return None
    t = str(s)
    if not t:
        return None
    return t[:n] if len(t) > n else t


def unix_to_dt(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date) and not isinstance(v, datetime):
        return f"{v.strftime('%Y-%m-%d')} 00:00:00"
    try:
        n = int(v)
    except (TypeError, ValueError):
        s = str(v).strip()
        if not s:
            return None
        if len(s) >= 19 and s[4] == "-" and s[10:11] in (" ", "T"):
            return s[:19].replace("T", " ")
        return None
    if n <= 0:
        return None
    if n > 10**12:
        n //= 1000
    return datetime.fromtimestamp(n, tz=BEIJING).strftime("%Y-%m-%d %H:%M:%S")


def _cn_market_for_code(code: str, default_market: Optional[str] = None) -> Optional[str]:
    if default_market:
        return default_market
    digits = "".join(ch for ch in str(code) if ch.isdigit())
    if digits.startswith("92") or (digits[:1] in ("8", "4") and len(digits) >= 6):
        return "BJ"
    return infer_cn_market(digits or code)


def _parse_or_none(ts_code: str, default_market: Optional[str] = None) -> Optional[dict]:
    try:
        return parse_ts_code(ts_code, default_market)
    except SymbolError:
        return None


def load_symbol_ids() -> dict[str, int]:
    global _IID_CACHE, _IID_CACHE_TS, _TYPE_CACHE
    now = time.time()
    if _IID_CACHE is not None and now - _IID_CACHE_TS < _IID_TTL:
        return _IID_CACHE
    conn = _conn()
    try:
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT id, symbol, instrument_type, governance_flag "
                "FROM `core_instruments`"
            )
            cache, types = active_symbol_cache(list(cur.fetchall()))
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            cur.execute("SELECT id, symbol FROM `core_instruments`")
            cache = {str(r["symbol"]): int(r["id"]) for r in cur.fetchall()}
            types = {}
        _IID_CACHE = cache
        _TYPE_CACHE = types
        _IID_CACHE_TS = now
        return cache
    finally:
        conn.close()


def lookup_iid(
    cache: dict[str, int],
    raw: Any,
    default_market: Optional[str] = None,
    *,
    instrument_type: Optional[str] = None,
) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if "." not in s:
        mkt = _cn_market_for_code(s, default_market)
        p = _parse_or_none(s, mkt)
    else:
        p = _parse_or_none(s, default_market)
        if p and p["symbol"] not in cache and p["symbol"].endswith(".SH"):
            code = p["code"]
            if code.startswith("92"):
                p = _parse_or_none(code, "BJ")
    if not p:
        return None
    symbol = p["symbol"]
    iid = cache.get(symbol)
    if iid is None or not instrument_type:
        return iid
    actual = _TYPE_CACHE.get(symbol)
    if actual is None:
        return iid
    if not instrument_in_expected_types(actual, None, (instrument_type,)):
        return None
    return iid


def _topic_market(stock_code: str, market: Any) -> Optional[str]:
    try:
        m = int(market) if market is not None and str(market).strip() != "" else None
    except (TypeError, ValueError):
        m = None
    if m in YP_MARKET_MAP:
        return YP_MARKET_MAP[m]
    code = str(stock_code or "")
    if code.startswith("92") or code.startswith("8") or code.startswith("4"):
        return "BJ"
    return infer_cn_market(code)


def _flush(conn, sql: str, rows: list[tuple], chunk: int = 200) -> int:
    if not rows:
        return 0
    n = 0
    try:
        inner = getattr(conn, "_conn", None)
        if inner is not None:
            inner.ping(reconnect=True)
    except Exception:
        pass
    for i in range(0, len(rows), chunk):
        conn.executemany(sql, rows[i : i + chunk])
        conn.commit()
        n += len(rows[i : i + chunk])
    return n


# ---------- text.news_flash ← ths_flash ----------


def write_news_flash(items: list[dict]) -> int:
    """source='ths_flash'；seq 对齐 Phase3（优先原 seq，缺则用 id）。"""
    payload: list[tuple] = []
    for it in items:
        seq = it.get("seq")
        if seq is None:
            seq = it.get("id")
        seq_s = trunc(seq, 64)
        if not seq_s:
            continue
        payload.append((
            "ths_flash",
            seq_s,
            trunc(it.get("title"), 256),
            it.get("summary") or None,
            unix_to_dt(it.get("createTime") if it.get("createTime") is not None else it.get("create_time")),
            as_json(it.get("stocks") if "stocks" in it else it.get("stocks_json")),
            as_json(it.get("tags") if "tags" in it else it.get("tags_json")),
        ))
    if not payload:
        return 0
    sql = """
        INSERT INTO `text_news_flash`
            (`source`,`seq`,`title`,`summary`,`create_time`,`stocks_json`,`tags_json`)
        VALUES (?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            title=VALUES(title),
            summary=VALUES(summary),
            create_time=VALUES(create_time),
            stocks_json=VALUES(stocks_json),
            tags_json=VALUES(tags_json)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write news_flash upserted=%s", n)
        return n
    finally:
        conn.close()


# ---------- flow.concept_topic ← yp_topic_daily ----------


def write_concept_topic(items: list[dict], date_str: str, source_id: str = "yp_topic") -> int:
    """新表无 market/theme_date/raw_json，这些列不写。"""
    source = (source_id or "yp_topic").strip() or "yp_topic"
    payload: list[tuple] = []
    for it in items:
        plate = str(it.get("sPlateCode") or it.get("plate_code") or "").strip()
        plate_name = it.get("sPlateName") or it.get("plate_name") or ""
        if not plate or not plate_name:
            continue
        level = it.get("iLevel") if "iLevel" in it else it.get("level")
        payload.append((
            source,
            date_str,
            trunc(plate, 24),
            trunc(plate_name, 64),
            trunc(it.get("parentName") or it.get("parent_name"), 64),
            it.get("driveLogic") or it.get("drive_logic") or None,
            None if level is None else str(level),
            it.get("iConsTotal") if "iConsTotal" in it else it.get("cons_total"),
            it.get("score"),
            as_json(it.get("factors_json")),
            as_json(it.get("tags_json")),
        ))
    if not payload:
        return 0
    sql = """
        INSERT INTO `flow_concept_topic`
            (`source`,`date`,`plate_code`,`plate_name`,`parent_name`,`drive_logic`,
             `level`,`cons_total`,`score`,`factors_json`,`tags_json`)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            plate_name=VALUES(plate_name),
            parent_name=VALUES(parent_name),
            drive_logic=VALUES(drive_logic),
            level=VALUES(level),
            cons_total=VALUES(cons_total),
            score=VALUES(score),
            factors_json=VALUES(factors_json),
            tags_json=VALUES(tags_json)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write concept_topic upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()


def _lookup_new_topic_id(source: str, date_str: str, plate_code: str) -> Optional[int]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT id FROM `flow_concept_topic` "
            "WHERE source=? AND date=? AND plate_code=? LIMIT 1",
            (source, date_str, plate_code),
        )
        row = cur.fetchone()
        return int(row["id"]) if row else None
    finally:
        conn.close()


def _old_topic_meta(topic_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT source_id, date, plate_code FROM yp_topic_daily WHERE id=? LIMIT 1",
            (topic_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ---------- flow.topic_stocks ← yp_topic_stocks ----------


def write_topic_stocks(topic_id: int, date_str: str, stocks: list[dict]) -> int:
    """新表无 stock_code/name/raw_json：用 instruments 回填 instrument_id；查不到则跳过。

    停旧写模式（FIN_DATA_LEGACY_WRITE=0）下，topic_id 直接是新表 flow.concept_topic.id
    （upsert_yp_topic_daily 已从新表反查返回），不再依赖旧表 yp_topic_daily。
    """
    if not topic_id:
        return 0
    meta = _old_topic_meta(topic_id)
    if meta:
        source = (meta.get("source_id") or "yp_topic").strip() or "yp_topic"
        plate = str(meta.get("plate_code") or "").strip()
        d = str(meta.get("date") or date_str)
        new_tid = _lookup_new_topic_id(source, d, plate)
    else:
        # 旧表无记录（停旧写）：topic_id 即新表 concept_topic.id
        logger.info(
            "dual_write topic_stocks new-mode: old topic_id=%s absent, treat as concept_topic id",
            topic_id,
        )
        new_tid = topic_id
        source, plate, d = "yp_topic", "", date_str
    if not new_tid:
        logger.warning(
            "dual_write topic_stocks skip: no concept_topic source=%s date=%s plate=%s",
            source, d, plate,
        )
        return 0
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for it in stocks:
        stock_code = str(it.get("code") or it.get("stock_code") or "").strip()
        if not stock_code:
            skipped += 1
            continue
        mkt = _topic_market(stock_code, it.get("market"))
        iid = lookup_iid(cache, stock_code, mkt)
        if not iid:
            skipped += 1
            continue
        reason = ""
        m2 = it.get("m2") or {}
        if isinstance(m2, dict):
            v49 = m2.get("49")
            if isinstance(v49, (list, tuple)) and len(v49) >= 2:
                reason = v49[1] or ""
        if not reason:
            reason = it.get("reason") or ""
        payload.append((new_tid, iid, d, d, trunc(reason, 128)))
    if skipped:
        logger.info(
            "dual_write topic_stocks skipped=%s (no instrument_id / empty code) topic_id=%s",
            skipped, topic_id,
        )
    if not payload:
        return 0
    sql = """
        INSERT INTO `flow_topic_stocks`
            (`topic_id`,`instrument_id`,`date`,`trade_date`,`reason`)
        VALUES (?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            trade_date=VALUES(trade_date),
            reason=VALUES(reason)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write topic_stocks upserted=%s date=%s", n, d)
        return n
    finally:
        conn.close()


# ---------- flow.stock_pool ← xuangubao_pool ----------


def _surge_reason(it: dict) -> Optional[str]:
    sr = it.get("surge_reason")
    if isinstance(sr, str):
        return trunc(sr, 128)
    if not isinstance(sr, dict):
        return None
    parts = [sr.get("stock_reason") or ""]
    plates = sr.get("related_plates") or []
    if isinstance(plates, list) and plates:
        first = plates[0]
        if isinstance(first, dict) and first.get("plate_reason"):
            parts.append(first["plate_reason"])
    text = " | ".join(p for p in parts if p).strip()
    return trunc(text, 128) if text else None


def write_stock_pool(date_str: str, pools: dict[str, list[dict]]) -> int:
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for pool_name, items in (pools or {}).items():
        pool = (pool_name or "").strip()
        if not pool or pool == "_empty" or not items:
            continue
        for it in items:
            symbol = (it.get("symbol") or "").strip()
            iid = lookup_iid(cache, symbol)
            if not iid:
                skipped += 1
                continue
            payload.append((
                "xuangubao",
                date_str,
                iid,
                trunc(pool, 24),
                _surge_reason(it),
            ))
    if skipped:
        logger.info("dual_write stock_pool skipped=%s (no instrument_id) date=%s", skipped, date_str)
    if not payload:
        return 0
    sql = """
        INSERT INTO `flow_stock_pool`
            (`source`,`date`,`instrument_id`,`pool_type`,`reason`)
        VALUES (?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            reason=VALUES(reason)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write stock_pool upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()


# ---------- flow.dragon_tiger ← eastmoney_org_trade ----------


def _seat_type(it: dict) -> str:
    text = " ".join(
        str(x) for x in (
            it.get("EXPLANATION") or it.get("explanation"),
            it.get("SECURITY_NAME_ABBR") or it.get("security_name_abbr"),
        ) if x
    )
    return "游资" if "游资" in text else "机构"


def write_dragon_tiger(date_str: str, items: list[dict]) -> int:
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for idx, it in enumerate(items):
        iid = lookup_iid(cache, it.get("SECUCODE") or it.get("secucode")) or lookup_iid(
            cache, it.get("SECURITY_CODE") or it.get("security_code")
        )
        if not iid:
            skipped += 1
            continue
        seq = it.get("rank")
        if seq is None:
            seq = idx
        try:
            seq = int(seq)
        except (TypeError, ValueError):
            seq = idx
        payload.append((
            iid,
            date_str,
            _seat_type(it),
            seq,
            trunc(it.get("EXPLANATION") or it.get("explanation"), 64),
            it.get("BUY_AMT") if "BUY_AMT" in it else it.get("buy_amt"),
            it.get("SELL_AMT") if "SELL_AMT" in it else it.get("sell_amt"),
            it.get("NET_BUY_AMT") if "NET_BUY_AMT" in it else it.get("net_buy_amt"),
        ))
    if skipped:
        logger.info("dual_write dragon_tiger skipped=%s (no instrument_id) date=%s", skipped, date_str)
    if not payload:
        return 0
    sql = """
        INSERT INTO `flow_dragon_tiger`
            (`instrument_id`,`trade_date`,`seat_type`,`seq`,`seat_name`,
             `buy_amt`,`sell_amt`,`net_buy`)
        VALUES (?,?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            seat_name=VALUES(seat_name),
            buy_amt=VALUES(buy_amt),
            sell_amt=VALUES(sell_amt),
            net_buy=VALUES(net_buy)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write dragon_tiger upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()


# ---------- text.opinion ← emo_mover_interpret ----------


def write_opinion(items: list[dict]) -> int:
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for it in items:
        ts = unix_to_dt(it.get("ts"))
        iid = lookup_iid(cache, it.get("symbol"))
        if not ts or not iid:
            skipped += 1
            continue
        tags = it.get("tags") if "tags" in it else it.get("tags_json")
        payload.append((
            "emo_mover",
            ts,
            iid,
            it.get("content"),
            None,
            trunc(it.get("mover_type"), 32),
            as_json(tags),
        ))
    if skipped:
        logger.info("dual_write opinion skipped=%s (no ts/instrument_id)", skipped)
    if not payload:
        return 0
    sql = """
        INSERT INTO `text_opinion`
            (`source`,`ts`,`instrument_id`,`content`,`sentiment_score`,`mover_type`,`tags_json`)
        VALUES (?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            content=VALUES(content),
            mover_type=VALUES(mover_type),
            tags_json=VALUES(tags_json)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write opinion upserted=%s", n)
        return n
    finally:
        conn.close()


# ---------- flow.popularity ← sentiment_popular ----------


def write_popularity(date_str: str, items: list[dict]) -> int:
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for it in items:
        iid = lookup_iid(cache, it.get("symbol_code"))
        if not iid:
            skipped += 1
            continue
        payload.append((
            iid,
            date_str,
            it.get("rank"),
            it.get("rank_diff"),
            it.get("last_pct"),
            it.get("circulation_value"),
        ))
    if skipped:
        logger.info("dual_write popularity skipped=%s (no instrument_id) date=%s", skipped, date_str)
    if not payload:
        return 0
    sql = """
        INSERT INTO `flow_popularity`
            (`instrument_id`,`date`,`rank`,`rank_diff`,`last_pct`,`circulation_value`)
        VALUES (?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            `rank`=VALUES(`rank`),
            rank_diff=VALUES(rank_diff),
            last_pct=VALUES(last_pct),
            circulation_value=VALUES(circulation_value)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write popularity upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()


# ---------- flow.sentiment ← sentiment_cache ----------


def write_sentiment(data: dict) -> int:
    created_at = data.get("created_at") or datetime.now(BJ_TZ).isoformat(timespec="seconds")
    try:
        created_dt = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        created_dt = datetime.now(BJ_TZ)
    date_str = created_dt.strftime("%Y-%m-%d")
    time_str = created_dt.strftime("%H:%M")
    advice = data.get("advice") if isinstance(data.get("advice"), dict) else {}
    payload = [(
        date_str,
        trunc(time_str, 16),
        data.get("composite_score"),
        trunc(data.get("level"), 16),
        trunc(advice.get("action") if advice else data.get("action"), 16),
        trunc(advice.get("direction") if advice else data.get("direction"), 16),
        as_json(data.get("factors") or data.get("factors_json") or {}),
        as_json(advice or data.get("advice_json") or {}),
        as_json(data.get("distribution") or data.get("distribution_json") or {}),
    )]
    sql = """
        INSERT INTO `flow_sentiment`
            (`date`,`time`,`composite_score`,`level`,`action`,`direction`,
             `factors_json`,`advice_json`,`distribution_json`)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            composite_score=VALUES(composite_score),
            level=VALUES(level),
            action=VALUES(action),
            direction=VALUES(direction),
            factors_json=VALUES(factors_json),
            advice_json=VALUES(advice_json),
            distribution_json=VALUES(distribution_json)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write sentiment upserted=%s date=%s time=%s", n, date_str, time_str)
        return n
    finally:
        conn.close()


# ---------- market.kline_stats ← kline_stats ----------


def write_kline_stats(stats: list[dict], date_str: str) -> int:
    if not stats or not date_str:
        return 0
    cache = load_symbol_ids()
    payload: list[tuple] = []
    skipped = 0
    for it in stats:
        iid = lookup_iid(cache, it.get("ts_code") or it.get("code"))
        if not iid:
            skipped += 1
            continue
        created = unix_to_dt(it.get("created_at")) or datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
        payload.append((
            iid,
            date_str,
            it.get("latest_close"),
            it.get("latest_pct_chg"),
            it.get("consecutive_red_days") or 0,
            it.get("red_days_in_period") or 0,
            it.get("period_days") or 30,
            it.get("period_change_pct") or 0,
            it.get("volume"),
            it.get("volume_ma5"),
            it.get("volume_ratio"),
            it.get("natural_red_days") if it.get("natural_red_days") is not None else (
                it.get("red_days_in_period") if it.get("red_days_in_period") is not None else 0
            ),
            it.get("limit_up_days") or 0,
            it.get("pseudo_red_days") or 0,
            it.get("weighted_red_score") or 0,
            created,
        ))
    if skipped:
        logger.info("dual_write kline_stats skipped=%s (no instrument_id) date=%s", skipped, date_str)
    if not payload:
        return 0
    sql = """
        INSERT INTO `market_kline_stats` (
            `instrument_id`,`trade_date`,`latest_close`,`latest_pct_chg`,
            `consecutive_red_days`,`red_days_in_period`,`period_days`,`period_change_pct`,
            `volume`,`volume_ma5`,`volume_ratio`,`natural_red_days`,
            `limit_up_days`,`pseudo_red_days`,`weighted_red_score`,`created_at`
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON DUPLICATE KEY UPDATE
            latest_close=VALUES(latest_close),
            latest_pct_chg=VALUES(latest_pct_chg),
            consecutive_red_days=VALUES(consecutive_red_days),
            red_days_in_period=VALUES(red_days_in_period),
            period_days=VALUES(period_days),
            period_change_pct=VALUES(period_change_pct),
            volume=VALUES(volume),
            volume_ma5=VALUES(volume_ma5),
            volume_ratio=VALUES(volume_ratio),
            natural_red_days=VALUES(natural_red_days),
            limit_up_days=VALUES(limit_up_days),
            pseudo_red_days=VALUES(pseudo_red_days),
            weighted_red_score=VALUES(weighted_red_score),
            created_at=VALUES(created_at)
    """
    conn = _conn()
    try:
        n = _flush(conn, sql, payload)
        logger.info("dual_write kline_stats upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()


def load_hk_listed_equity_ids(conn) -> set[int]:
    """港股红 K 允许写入的 instrument_id。口径与 listed_equity_sql 相同。

    空集表示产品档案里没有可排名的港股个股，调用方必须拒绝写入。
    """
    from core.symbol_utils import listed_equity_sql

    rows = conn.execute(
        "SELECT id FROM `core_instruments` "
        "WHERE UPPER(TRIM(COALESCE(market, ''))) = 'HK' "
        f"AND {listed_equity_sql()}"
    ).fetchall()
    found: set[int] = set()
    for row in rows:
        raw = _cell(row, "id")
        if raw is None:
            continue
        found.add(int(raw))
    return found


def hk_kline_stats_rows(
    stats: list[dict],
    date_str: str,
    cache: dict[str, int],
    equity_ids: set[int],
) -> tuple[list[tuple], int]:
    """只保留港股 listed equity。ETF、指数、隔离和对不上档案的代码不进 payload。"""
    payload: list[tuple] = []
    skipped = 0
    for it in stats:
        iid = lookup_iid(cache, it.get("ts_code") or it.get("code"), "HK")
        if not iid or iid not in equity_ids:
            skipped += 1
            continue
        created = unix_to_dt(it.get("created_at")) or datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
        payload.append((
            iid,
            date_str,
            it.get("latest_close"),
            it.get("latest_pct_chg"),
            it.get("consecutive_red_days") or 0,
            it.get("red_days_in_period") or 0,
            it.get("period_days") or 30,
            it.get("period_change_pct") or 0,
            created,
        ))
    return payload, skipped


def write_hk_kline_stats(stats: list[dict], date_str: str) -> int:
    """写入 market_hk_kline_stats。只含港股 listed equity，ETF 不进这张表。

    计算阶段的代码白名单只挡 mirror bar。这里再按 instrument_id 复核，
    避免 ETF 日线进了同一张 mirror 之后被 upsert 进红 K。
    个股宇宙为空时整批拒绝，不把未分类标的写进去。
    """
    if not stats or not date_str:
        return 0
    cache = load_symbol_ids()
    conn = _conn()
    try:
        equity_ids = load_hk_listed_equity_ids(conn)
        if not equity_ids:
            logger.error(
                "dual_write hk_kline_stats refused: empty HK listed equity universe date=%s",
                date_str,
            )
            return 0
        payload, skipped = hk_kline_stats_rows(stats, date_str, cache, equity_ids)
        if skipped:
            logger.info(
                "dual_write hk_kline_stats skipped=%s (not HK listed equity) date=%s",
                skipped,
                date_str,
            )
        if not payload:
            return 0
        sql = """
            INSERT INTO `market_hk_kline_stats` (
                `instrument_id`,`trade_date`,`latest_close`,`latest_pct_chg`,
                `consecutive_red_days`,`red_days_in_period`,`period_days`,
                `period_change_pct`,`created_at`
            ) VALUES (?,?,?,?,?,?,?,?,?)
            ON DUPLICATE KEY UPDATE
                latest_close=VALUES(latest_close),
                latest_pct_chg=VALUES(latest_pct_chg),
                consecutive_red_days=VALUES(consecutive_red_days),
                red_days_in_period=VALUES(red_days_in_period),
                period_days=VALUES(period_days),
                period_change_pct=VALUES(period_change_pct),
                created_at=VALUES(created_at)
        """
        n = _flush(conn, sql, payload)
        logger.info("dual_write hk_kline_stats upserted=%s date=%s", n, date_str)
        return n
    finally:
        conn.close()
