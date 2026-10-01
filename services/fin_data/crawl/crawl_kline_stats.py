#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全 A 股红 K 线统计爬虫

架构：统计日强制为跑批当天北京日期 T（UTC+8），禁止用 MAX(trade_date) 回退到 T-1。
  1. 历史回看窗口读 market.daily_kline，缺口用 mirror_a_daily 补齐
  2. T 日 K 线优先用已入库日线；15:30 时尚无 T 日日线时，
     用东财 clist 收盘快照（腾讯 qt 校验日期 + 兜底）构造当日 K 线
  3. 标的只保留沪深京个股（a_share_listed_equity_sql），ETF / 基金 / 指数不入库
  4. 本地计算红K → 双写 kline_stats / market.kline_stats，date=T

调度：APScheduler cron_tasks（Asia/Shanghai，0=周一）工作日 15:30
  cron_expr = 30 15 * * 0-4

首次初始化用 scripts/init_kline_stats.py（获取30天历史日线入库）

用法:
    python3 crawl_kline_stats.py                # T 日增量（北京日期）
    python3 crawl_kline_stats.py --date 20260409  # 指定日期
    python3 crawl_kline_stats.py --dry-run        # 只计算不写库
"""

import argparse
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

BEIJING_TZ = timezone(timedelta(hours=8))

import _repo_root  # noqa: F401
import pandas as pd

from core.db_config import FIN_DATA_LEGACY_WRITE
from core.symbol_utils import a_share_listed_equity_sql

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_kline_stats")


_TS_CODE_SUFFIX_RE = re.compile(r"\.[A-Z]+$")


def _trade_date_key(value) -> str:
    """Normalize DB/user date values to Tushare YYYYMMDD keys."""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    s = str(value).strip()
    if not s:
        return ""
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        return s[:10].replace("-", "")
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else s


def _trade_date_to_date_str(value) -> str:
    key = _trade_date_key(value)
    if len(key) == 8 and key.isdigit():
        return f"{key[:4]}-{key[4:6]}-{key[6:8]}"
    return str(value)[:10]


def _strip_ts_suffix(value: str) -> str:
    return _TS_CODE_SUFFIX_RE.sub("", str(value or "").strip().upper())


def _beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


def _beijing_today_key() -> str:
    """跑批当天北京日期，YYYYMMDD。"""
    return _beijing_now().strftime("%Y%m%d")


def _resolve_stats_trade_date(trade_date: str | None) -> str:
    """统计日：显式 --date，否则强制北京今天。不接受 MAX(trade_date)。"""
    if trade_date:
        key = _trade_date_key(trade_date)
        if len(key) == 8 and key.isdigit():
            return key
        raise ValueError(f"非法交易日: {trade_date!r}")
    return _beijing_today_key()


def _em_to_ts_code(code, market) -> str:
    code = str(code or "").strip().zfill(6)
    try:
        mkt = int(market)
    except (TypeError, ValueError):
        mkt = 0
    if mkt == 1:
        return f"{code}.SH"
    if code.startswith(("4", "8", "9")):
        return f"{code}.BJ"
    return f"{code}.SZ"


def _tencent_symbol(code: str, market: str) -> str:
    raw = str(code or "").strip()
    mkt = str(market or "").strip().upper()
    if raw.lower().startswith(("sh", "sz", "bj")):
        return raw.lower()
    six = _strip_ts_suffix(raw).zfill(6)
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt)
    if prefix:
        return prefix + six
    if six.startswith(("6", "9")):
        return "sh" + six
    if six.startswith(("4", "8")):
        return "bj" + six
    return "sz" + six


def _finite_number(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s or s in {"-", "--", "None", "null"}:
            return None
        value = s
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:  # NaN
        return None
    return n


def _quote_to_daily_row(
    ts_code: str,
    name: str,
    open_: float,
    high: float,
    close: float,
    pct_chg: float,
    volume: float,
    date_key: str,
) -> dict:
    return {
        "ts_code": ts_code,
        "code": _strip_ts_suffix(ts_code),
        "name": name or "",
        "trade_date": date_key,
        "open": open_,
        "high": high,
        "close": close,
        "pct_chg": pct_chg,
        "volume": volume,
    }


def _rows_from_em_diff(diff_rows: list, date_key: str) -> list[dict]:
    """东财 clist diff → 与 daily_kline 同构的 T 日 K 线（vol 单位：手）。"""
    out: list[dict] = []
    for raw in diff_rows or []:
        close = _finite_number(raw.get("f2"))
        open_ = _finite_number(raw.get("f17"))
        high = _finite_number(raw.get("f15"))
        low = _finite_number(raw.get("f16"))
        if close is None or open_ is None or close <= 0 or open_ <= 0:
            continue
        if high is None:
            high = max(open_, close)
        if low is None:
            low = min(open_, close)
        pct = _finite_number(raw.get("f3"))
        if pct is None:
            prev = _finite_number(raw.get("f18"))
            pct = ((close / prev) - 1) * 100 if prev and prev > 0 else 0.0
        vol = _finite_number(raw.get("f5")) or 0.0
        ts_code = _em_to_ts_code(raw.get("f12"), raw.get("f13"))
        out.append(
            _quote_to_daily_row(
                ts_code,
                str(raw.get("f14") or ""),
                open_,
                high,
                close,
                round(pct, 2),
                vol,
                date_key,
            )
        )
    return out


def _rows_from_tencent_items(items: list, date_key: str) -> list[dict]:
    out: list[dict] = []
    for it in items or []:
        close = _finite_number(it.get("last"))
        open_ = _finite_number(it.get("open"))
        if close is None or open_ is None or close <= 0 or open_ <= 0:
            continue
        high = _finite_number(it.get("high")) or max(open_, close)
        pct = _finite_number(it.get("change_percent"))
        if pct is None:
            prev = _finite_number(it.get("prev_close"))
            pct = ((close / prev) - 1) * 100 if prev and prev > 0 else 0.0
        code = str(it.get("code") or "").zfill(6)
        symbol = str(it.get("symbol") or "")
        if symbol.startswith("sh"):
            ts_code = f"{code}.SH"
        elif symbol.startswith("bj"):
            ts_code = f"{code}.BJ"
        else:
            ts_code = f"{code}.SZ"
        out.append(
            _quote_to_daily_row(
                ts_code,
                str(it.get("name") or ""),
                open_,
                high,
                close,
                round(pct, 2),
                _finite_number(it.get("volume")) or 0.0,
                date_key,
            )
        )
    return out


def _tencent_item_is_tday(item: dict, date_key: str) -> bool:
    iso = _trade_date_to_date_str(date_key)
    time_str = str(item.get("time") or "")
    return time_str[:10] == iso


def _is_a_share_trade_day(conn, date_key: str) -> Optional[bool]:
    iso = _trade_date_to_date_str(date_key)
    try:
        row = conn.execute(
            "SELECT is_trade_day FROM `core_trade_calendar` "
            "WHERE market IN ('SH','SZ') AND trade_date = %s LIMIT 1",
            (iso,),
        ).fetchone()
        if row is not None:
            return int(row["is_trade_day"]) == 1
    except Exception as e:
        logger.warning("core.trade_calendar 查询失败: %s", e)
    try:
        row = conn.execute(
            "SELECT MAX(is_open) AS is_open FROM tushare_trade_cal WHERE cal_date = %s",
            (iso,),
        ).fetchone()
        if row is not None and row["is_open"] is not None:
            return int(row["is_open"]) == 1
    except Exception as e:
        logger.warning("tushare_trade_cal 查询失败: %s", e)
    return None


def _count_stored_day_rows(conn, date_key: str) -> dict:
    iso = _trade_date_to_date_str(date_key)
    n_new = n_mir = 0
    try:
        n_new = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM `market_daily_kline` WHERE trade_date = %s",
                (iso,),
            ).fetchone()["n"]
            or 0
        )
    except Exception as e:
        logger.warning("count market.daily_kline %s 失败: %s", date_key, e)
    try:
        from data_mirror import source_relation

        relation = source_relation("a_daily")
        n_mir = int(
            conn.execute(
                f"SELECT COUNT(*) AS n FROM {relation} WHERE trade_date = %s",
                (date_key,),
            ).fetchone()["n"]
            or 0
        )
    except Exception as e:
        logger.warning("count mirror_a_daily %s 失败: %s", date_key, e)
    return {"daily_kline": n_new, "mirror": n_mir, "max": max(n_new, n_mir)}


def _verify_realtime_is_tday(date_key: str) -> bool:
    """用腾讯指数/龙头股时间戳确认快照属于 T 日，避免节假日把 T-1 收盘当 T。"""
    try:
        from services.realtime_quotes import fetch_realtime_quotes

        payload = fetch_realtime_quotes(["sh000001", "sz399001", "sh600519"], timeout=5)
    except Exception as e:
        logger.warning("腾讯 T 日时间戳校验失败: %s", e)
        return False
    items = payload.get("items") or []
    matched = [it for it in items if _tencent_item_is_tday(it, date_key)]
    if matched:
        logger.info(
            "腾讯行情日期校验通过: T=%s sample=%s",
            date_key,
            matched[0].get("time"),
        )
        return True
    logger.error(
        "腾讯行情时间戳不是 T 日 %s（got=%s），拒绝用隔夜快照冒充 T",
        date_key,
        [it.get("time") for it in items],
    )
    return False


def _fetch_em_clist_rows(date_key: str, page_size: int = 100) -> list[dict]:
    """东财全 A 收盘快照（push2 clist）。pz 实际上限 100。"""
    from clients.aspd_em_client import em_get_json

    url = "https://push2.eastmoney.com/api/qt/clist/get"
    rows: list[dict] = []
    pn = 1
    total = None
    while True:
        data = em_get_json(
            url,
            params={
                "pn": pn,
                "pz": page_size,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f12",
                "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
                "fields": "f12,f13,f14,f2,f3,f5,f15,f16,f17,f18",
            },
            timeout=15,
        )
        block = data.get("data") or {}
        if total is None:
            total = int(block.get("total") or 0)
        page_rows = _rows_from_em_diff(block.get("diff") or [], date_key)
        rows.extend(page_rows)
        logger.info(
            "东财 clist T=%s page=%s got=%s accumulated=%s total=%s",
            date_key, pn, len(page_rows), len(rows), total,
        )
        if not page_rows or (total and len(rows) >= total) or pn * page_size >= (total or 0) + page_size:
            break
        pn += 1
        if pn > 120:
            logger.error("东财 clist 分页超过 120，中止")
            break
    return rows


def tencent_a_share_universe_sql() -> str:
    """腾讯 qt 兜底标的。只拉沪深京个股，不拉 ETF、基金、指数。"""
    return (
        "SELECT symbol, code, market FROM `core_instruments` "
        f"WHERE {a_share_listed_equity_sql()}"
    )


def _fetch_tencent_batch_rows(date_key: str) -> list[dict]:
    """腾讯 qt 按 instruments 批量拉全市场（东财失败时的兜底）。"""
    from services.realtime_quotes import fetch_realtime_quotes
    from core.db import get_connection

    conn = get_connection()
    try:
        inst = conn.execute(tencent_a_share_universe_sql()).fetchall()
    finally:
        conn.close()

    symbols: list[str] = []
    seen: set[str] = set()
    for row in inst:
        sym = _tencent_symbol(row.get("code") or row.get("symbol"), row.get("market"))
        if sym and sym not in seen:
            seen.add(sym)
            symbols.append(sym)

    items: list[dict] = []
    batch = 80
    for i in range(0, len(symbols), batch):
        chunk = symbols[i:i + batch]
        try:
            payload = fetch_realtime_quotes(chunk, timeout=8)
            items.extend(payload.get("items") or [])
        except Exception as e:
            logger.warning("腾讯 qt 批次 %s-%s 失败: %s", i, i + len(chunk), e)
    tday_items = [it for it in items if _tencent_item_is_tday(it, date_key)]
    logger.info(
        "腾讯 qt T=%s symbols=%s quotes=%s tday=%s",
        date_key, len(symbols), len(items), len(tday_items),
    )
    return _rows_from_tencent_items(tday_items, date_key)


def fetch_tday_snapshot_rows(date_key: str) -> list[dict]:
    """构造 T 日 K 线：东财 clist 优先，腾讯 qt 兜底。必须先通过 T 日时间戳校验。"""
    if not _verify_realtime_is_tday(date_key):
        return []
    try:
        rows = _fetch_em_clist_rows(date_key)
    except Exception as e:
        logger.warning("东财 clist 拉取失败，改腾讯 qt: %s", e)
        rows = []
    if len(rows) >= FULL_DAY_MIN_ROWS:
        logger.info("T 日快照采用东财 clist: %s 条 date=%s", len(rows), date_key)
        return rows
    logger.warning("东财 clist 仅 %s 条（<%s），改用腾讯 qt", len(rows), FULL_DAY_MIN_ROWS)
    try:
        tencent_rows = _fetch_tencent_batch_rows(date_key)
    except Exception as e:
        logger.error("腾讯 qt 全市场拉取失败: %s", e)
        tencent_rows = []
    if len(tencent_rows) >= FULL_DAY_MIN_ROWS:
        logger.info("T 日快照采用腾讯 qt: %s 条 date=%s", len(tencent_rows), date_key)
        return tencent_rows
    logger.error(
        "无法构造 T 日 K 线：eastmoney=%s tencent=%s（均 <%s）",
        len(rows), len(tencent_rows), FULL_DAY_MIN_ROWS,
    )
    return []


def _load_local_stock_names() -> dict[str, str]:
    """Prefer core.instruments; fall back to tushare_a_stock_basic."""
    try:
        from core.db import get_connection
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT symbol, name FROM `core_instruments` "
                f"WHERE {a_share_listed_equity_sql()} "
                "AND name IS NOT NULL AND name <> ''"
            ).fetchall()
            out = {str(r["symbol"]).upper(): r["name"] for r in rows}
            if out:
                return out
            rows = conn.execute(
                "SELECT ts_code, name FROM tushare_a_stock_basic "
                "WHERE name IS NOT NULL AND name <> ''"
            ).fetchall()
            return {str(r["ts_code"]).upper(): r["name"] for r in rows}
        finally:
            conn.close()
    except Exception as e:
        logger.warning("本地股票名称读取失败: %s", e)
        return {}


# 新表某日行数达到该阈值才视为「全市场增量日」，冲突时覆盖 mirror
FULL_DAY_MIN_ROWS = 3000


def merge_daily_rows(
    primary_rows: list[dict],
    fill_rows: list[dict],
    *,
    full_day_min: int = FULL_DAY_MIN_ROWS,
) -> tuple[list[dict], dict]:
    """合并日线：完整增量日优先用 primary，稀疏日只补 mirror 缺失的键。"""

    def _row_key(row: dict) -> tuple[str, str]:
        return (
            _trade_date_key(row.get("trade_date")),
            str(row.get("ts_code") or "").strip().upper(),
        )

    primary_counts: dict[str, int] = {}
    for row in primary_rows:
        day = _trade_date_key(row.get("trade_date"))
        if day:
            primary_counts[day] = primary_counts.get(day, 0) + 1

    merged: dict[tuple[str, str], dict] = {}
    for row in fill_rows:
        key = _row_key(row)
        if key[0] and key[1]:
            merged[key] = row

    overlay = 0
    sparse_fill = 0
    for row in primary_rows:
        key = _row_key(row)
        if not (key[0] and key[1]):
            continue
        if primary_counts.get(key[0], 0) >= full_day_min:
            merged[key] = row
            overlay += 1
        elif key not in merged:
            merged[key] = row
            sparse_fill += 1

    meta = {
        "primary": len(primary_rows),
        "fill": len(fill_rows),
        "merged": len(merged),
        "overlay": overlay,
        "primary_sparse_fill": sparse_fill,
        "full_dates": sorted(d for d, n in primary_counts.items() if n >= full_day_min),
    }
    return list(merged.values()), meta


def _collect_trade_date_keys(
    conn, lookback: int, trade_date: str | None
) -> list[str]:
    """从新表 + mirror 收集最近 lookback+10 个交易日（YYYYMMDD）。"""
    target_key = _trade_date_key(trade_date) if trade_date else ""
    limit = lookback + 10
    keys: set[str] = set()
    from data_mirror import source_relation

    relation = source_relation("a_daily")

    if target_key:
        target_iso = _trade_date_to_date_str(target_key)
        new_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM `market_daily_kline` "
            "WHERE trade_date <= %s ORDER BY trade_date DESC LIMIT %s",
            (target_iso, limit),
        ).fetchall()
        mir_rows = conn.execute(
            f"SELECT DISTINCT trade_date FROM {relation} "
            "WHERE trade_date <= %s ORDER BY trade_date DESC LIMIT %s",
            (target_key, limit),
        ).fetchall()
    else:
        new_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM `market_daily_kline` "
            "ORDER BY trade_date DESC LIMIT %s",
            (limit,),
        ).fetchall()
        mir_rows = conn.execute(
            f"SELECT DISTINCT trade_date FROM {relation} "
            "ORDER BY trade_date DESC LIMIT %s",
            (limit,),
        ).fetchall()

    for row in list(new_rows) + list(mir_rows):
        key = _trade_date_key(row["trade_date"] if hasattr(row, "__getitem__") else row[0])
        if key:
            keys.add(key)
    if target_key:
        keys = {k for k in keys if k <= target_key}
    return sorted(keys, reverse=True)[:limit]


def market_daily_listed_equity_sql(placeholders: str) -> str:
    """历史日线回看。``placeholders`` 是交易日占位符列表。"""
    return (
        "SELECT i.symbol AS ts_code, i.code, i.name, "
        "k.trade_date, k.open, k.high, k.close, k.pct_chg, k.vol AS volume "
        "FROM `market_daily_kline` k "
        "JOIN `core_instruments` i ON i.id = k.instrument_id "
        f"WHERE k.trade_date IN ({placeholders}) "
        f"AND {a_share_listed_equity_sql('i')}"
    )


def _fetch_market_daily(conn, date_keys: list[str]) -> list[dict]:
    if not date_keys:
        return []
    isos = [_trade_date_to_date_str(k) for k in date_keys]
    placeholders = ",".join(["%s"] * len(isos))
    rows = conn.execute(
        market_daily_listed_equity_sql(placeholders),
        isos,
    ).fetchall()
    return [dict(r) for r in rows]


def _fetch_mirror_daily(conn, date_keys: list[str]) -> list[dict]:
    """历史补洞仍走 ``read_local_rows``（默认 shadow/mirror）。

    ``FIN_DATA_A_SHARE_RED_K_FILL_READ`` 已留名，这里不读它。不要用进程级
    ``FIN_DATA_READ_SOURCE=canonical`` 来切这条补洞。15:30 东财快照不在这里。
    """
    if not date_keys:
        return []
    from data_mirror import read_local_rows

    rows = read_local_rows(
        "a_daily",
        path="crawl.kline_stats.history",
        dates=date_keys,
        descending=False,
    )
    return [
        {
            "ts_code": row.get("ts_code"),
            "trade_date": row.get("trade_date"),
            "open": row.get("open"),
            "high": row.get("high"),
            "close": row.get("close"),
            "pct_chg": row.get("pct_chg"),
            "volume": row.get("vol"),
        }
        for row in rows
    ]


def _load_listed_equity_symbols(conn) -> set[str]:
    """当前连接上的沪深京个股 symbol。查询失败应向上抛，禁止退回未过滤宇宙。"""
    rows = conn.execute(
        "SELECT symbol FROM `core_instruments` "
        f"WHERE {a_share_listed_equity_sql()}"
    ).fetchall()
    symbols: set[str] = set()
    for row in rows:
        if isinstance(row, dict) or hasattr(row, "keys"):
            raw = row["symbol"]
        else:
            raw = row[0]
        text = str(raw or "").strip().upper()
        if text:
            symbols.add(text)
    return symbols


def _keep_listed_equity_rows(rows: list[dict], symbols: set[str]) -> list[dict]:
    """只保留沪深京个股日线。宇宙为空时全部丢弃，避免把 ETF 写进统计表。"""
    if not symbols:
        return []
    kept: list[dict] = []
    for row in rows:
        ts_code = str(row.get("ts_code") or "").strip().upper()
        if ts_code in symbols:
            kept.append(row)
    return kept


# ================================================================
#  Tushare 数据获取（仅获取 1 天）
# ================================================================

def _get_pro():
    """通过 tushare_client_pool 拿 token —— 它会自动 fallback 读 fin-data/.env，
    与 systemd EnvironmentFile 同源，免去手动 export。"""
    try:
        import clients.tushare_client_pool as _pool
        token = _pool._read_env_token()
    except Exception:
        token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        logger.error("未设置 TUSHARE_TOKEN（env 与 fin-data/.env 都没找到）")
        return None
    import tushare as ts
    return ts.pro_api(token)


def fetch_and_store_daily(pro, trade_date: str = None, name_map: dict = None) -> str | None:
    """
    获取单日全市场日线并写入 daily_kline 表

    Args:
        trade_date: YYYYMMDD，默认自动找最近交易日

    Returns:
        实际获取到数据的交易日期，失败返回 None
    """
    from core.db import upsert_daily_kline, count_daily_kline_by_date

    if name_map is None:
        name_map = {}

    # 用本地 tushare_trade_cal 表精准定位"最近一个开市日"。比之前的"按
    # 日历日盲扫 N 天"鲁棒得多 —— 长假/双休/调休都能正确识别。
    if trade_date is None:
        from core.db import get_connection, init_db
        init_db()
        conn = get_connection()
        try:
            # 1. 找 ≤ 北京今天 的最近开市日（双交易所有重复，DISTINCT）
            beijing_today = _beijing_now().strftime("%Y-%m-%d")
            row = conn.execute(
                "SELECT MAX(cal_date) AS d FROM tushare_trade_cal "
                "WHERE is_open = 1 AND cal_date <= %s",
                (beijing_today,),
            ).fetchone()
            latest_open = row["d"] if row and row["d"] else None
            if latest_open:
                target = latest_open.strftime("%Y%m%d") if hasattr(latest_open, "strftime") else str(latest_open).replace("-", "")
                # 2. DB 已有就直接返回
                if count_daily_kline_by_date(target) > 0:
                    logger.info(f"{target} (最近开市日) 已在 DB，跳过获取")
                    return target
                trade_date = target  # 待 Tushare 抓取

            # 3. 抓 Tushare（如果 trade_date 已定）
            if trade_date:
                try:
                    df = pro.daily(trade_date=trade_date)
                    if df is None or len(df) == 0:
                        logger.warning(f"{trade_date} Tushare 返回空（盘中或上游延迟）")
                        trade_date = None
                except Exception as e:
                    logger.warning(f"Tushare 获取 {trade_date} 失败: {e}")
                    trade_date = None

            # 4. 抓失败 → 退到上一个开市日（trade_cal.pretrade_date）
            if trade_date is None and latest_open:
                row = conn.execute(
                    "SELECT pretrade_date AS p FROM tushare_trade_cal "
                    "WHERE cal_date = %s AND is_open = 1 LIMIT 1",
                    (latest_open,)
                ).fetchone()
                pretrade = row["p"] if row and row["p"] else None
                if pretrade:
                    pretrade_str = pretrade.strftime("%Y%m%d") if hasattr(pretrade, "strftime") else str(pretrade).replace("-", "")
                    if count_daily_kline_by_date(pretrade_str) > 0:
                        logger.warning(f"今日开市日 {target} 数据未到，回退到上一开市日 {pretrade_str} 用存量计算")
                        return pretrade_str

            # 5. 最终兜底：market_daily_kline（新表）最新交易日（trade_cal 异常时仍可用）
            # 但必须校验"陈旧度"：如果新表最新日距离今天 > 7 个自然日，
            # 说明增量任务停摆，继续用旧数据算 kline_stats 等于产出"贴新日期标签的脏数据"。
            # → 改为 fail-loud：返回 None 让上层 main() 退出。
            row = conn.execute(
                "SELECT MAX(trade_date) AS trade_date FROM market_daily_kline"
            ).fetchone()
            if row:
                latest = row["trade_date"] if hasattr(row, "__getitem__") else row[0]
                latest_str = str(latest)
                if len(latest_str) == 8 and latest_str.isdigit():
                    latest_norm = f"{latest_str[:4]}-{latest_str[4:6]}-{latest_str[6:]}"
                else:
                    latest_norm = latest_str[:10]
                # stale 检查
                try:
                    from datetime import datetime as _dt
                    latest_dt = _dt.strptime(latest_norm, "%Y-%m-%d")
                    stale_days = (_dt.now(BEIJING_TZ) - latest_dt).days
                except Exception:
                    stale_days = 0
                if stale_days > 7:
                    logger.error(
                        f"market_daily_kline 最新日 {latest_norm} 距今 {stale_days} 天，"
                        f"判定数据 stale；拒绝用旧数据算 kline_stats（避免产出脏统计）。"
                        f"请先排查增量任务是否成功写入新表。"
                    )
                    return None
                logger.warning(f"trade_cal/Tushare 均不可用，最终兜底到 DB 最新日 {latest} (stale {stale_days}d ≤7d 可接受)")
                return latest
        finally:
            conn.close()

    if trade_date is None:
        logger.error("无法找到最近交易日数据（trade_cal / Tushare / DB 全不可用）")
        return None

    # 检查是否已入库
    from core.db import count_daily_kline_by_date
    existing = count_daily_kline_by_date(trade_date)
    if existing > 0:
        logger.info(f"{trade_date} 已有 {existing} 条日线，跳过")
        return trade_date

    # 获取数据
    try:
        df = pro.daily(trade_date=trade_date)
        if df is None or len(df) == 0:
            logger.warning(f"{trade_date} 无数据（非交易日？）")
            return None
    except Exception as e:
        logger.error(f"获取日线失败: {e}")
        return None

    # 补充名称并写入 DB
    items = df.to_dict("records")
    for item in items:
        item["name"] = name_map.get(item.get("ts_code", ""), "")

    count = upsert_daily_kline(items, trade_date)
    logger.info(f"写入 daily_kline: {trade_date} → {count} 条")
    return trade_date


# ================================================================
#  基于 DB 本地计算红K统计
# ================================================================

def calc_stats_from_db(lookback: int = 30, trade_date: str | None = None) -> list[dict]:
    """
    统计日强制为 T（北京今天或 --date），禁止用库内 MAX(trade_date) 当 date。

    历史回看：market.daily_kline + mirror_a_daily。
    T 日：入库日线够用则用之；否则用东财/腾讯收盘快照构造当日 K 线。
    完整增量日（≥ FULL_DAY_MIN_ROWS）以 primary 为准，稀疏日不覆盖 mirror。
    落库前只保留沪深京个股；ETF、基金、指数即使出现在日线里也不计算。
    """
    from core.db import init_db, get_connection

    stats_key = _resolve_stats_trade_date(trade_date)
    init_db()
    conn = get_connection()
    snapshot_rows: list[dict] = []

    try:
        equity_symbols = _load_listed_equity_symbols(conn)
        if not equity_symbols:
            logger.error(
                "沪深京个股宇宙为空，拒绝计算红K，避免把 ETF/基金写进 market_kline_stats"
            )
            return []
        logger.info("红K个股宇宙 %s 只（沪深京 listed equity）", len(equity_symbols))

        open_flag = _is_a_share_trade_day(conn, stats_key)
        if open_flag is False:
            logger.error("%s 非 A 股交易日，拒绝用 T-1 冒充 T", stats_key)
            return []

        stored = _count_stored_day_rows(conn, stats_key)
        logger.info(
            "统计日 T=%s stored daily_kline=%s mirror=%s open=%s",
            stats_key, stored["daily_kline"], stored["mirror"], open_flag,
        )
        if stored["max"] < FULL_DAY_MIN_ROWS:
            logger.info(
                "T 日 %s 日线未齐，改用收盘快照构造当日 K 线", stats_key
            )
            snapshot_rows = fetch_tday_snapshot_rows(stats_key)
            if len(snapshot_rows) < FULL_DAY_MIN_ROWS:
                logger.error(
                    "无法获得 T 日 %s 全市场 K 线（snapshot=%s），"
                    "拒绝回退 T-1 / 拒绝把旧日线标成 T",
                    stats_key, len(snapshot_rows),
                )
                return []

        hist_dates = _collect_trade_date_keys(conn, lookback, stats_key)
        trade_dates = [stats_key] + [d for d in hist_dates if d != stats_key]
        trade_dates = sorted(set(trade_dates), reverse=True)
        if stats_key not in trade_dates:
            trade_dates.insert(0, stats_key)

        latest_trade_date = stats_key
        logger.info(
            "候选交易日 %d 个 (%s ~ %s) latest=T=%s",
            len(trade_dates), trade_dates[-1], trade_dates[0], latest_trade_date,
        )

        primary_rows = _fetch_market_daily(conn, trade_dates)
        fill_rows = _fetch_mirror_daily(conn, trade_dates)
        if snapshot_rows:
            primary_rows = list(primary_rows) + snapshot_rows
        rows, meta = merge_daily_rows(primary_rows, fill_rows)
        merged_n = len(rows)
        rows = _keep_listed_equity_rows(rows, equity_symbols)
        logger.info(
            "日线合并 primary=%s fill=%s snapshot=%s merged=%s kept=%s "
            "dropped_non_equity=%s overlay=%s sparse_fill=%s full_dates=%s",
            meta["primary"], meta["fill"], len(snapshot_rows), merged_n, len(rows),
            merged_n - len(rows), meta["overlay"], meta["primary_sparse_fill"],
            meta["full_dates"],
        )
    finally:
        conn.close()

    if not rows:
        return []

    # 转为 DataFrame 计算
    df = pd.DataFrame(rows)
    df["trade_date"] = df["trade_date"].map(_trade_date_key)
    df["ts_code"] = df["ts_code"].astype(str).str.upper()
    df["open"] = pd.to_numeric(df["open"], errors="coerce")
    df["high"] = pd.to_numeric(df["high"], errors="coerce")
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["pct_chg"] = pd.to_numeric(df["pct_chg"], errors="coerce").fillna(0)
    df["volume"] = pd.to_numeric(df.get("volume"), errors="coerce")
    df = df.dropna(subset=["open", "close"])
    df = df.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)

    prev_close = df.groupby("ts_code")["close"].shift(1)
    is_green = df["close"] > df["open"]
    is_up = df["close"] > prev_close
    not_limit = df["pct_chg"] < 9.8
    df["volume_ma5"] = df.groupby("ts_code")["volume"].transform(
        lambda s: s.rolling(5, min_periods=1).mean()
    )
    has_volume = (
        df["volume"].isna()
        | df["volume_ma5"].isna()
        | (df["volume"] > df["volume_ma5"] * 0.5)
    )
    df["is_red"] = (is_green & is_up & not_limit & has_volume).astype(int)
    df["is_limit_up"] = ((df["pct_chg"] >= 9.8) & (df["high"] == df["close"])).astype(int)
    df["is_pseudo_red"] = (is_green & ~is_up).astype(int)
    df["volume_ratio"] = df["volume"] / df["volume_ma5"]
    df.loc[~(df["volume_ma5"] > 0), "volume_ratio"] = pd.NA

    if "code" not in df.columns or df["code"].isna().all():
        df["code"] = df["ts_code"].str.replace(r"\.[A-Z]+$", "", regex=True)
    else:
        df["code"] = df["code"].fillna("").astype(str)
        missing_code = df["code"].str.strip() == ""
        if missing_code.any():
            df.loc[missing_code, "code"] = df.loc[missing_code, "ts_code"].str.replace(
                r"\.[A-Z]+$", "", regex=True
            )
    if "name" not in df.columns:
        df["name"] = ""
    else:
        df["name"] = df["name"].fillna("") 

    # 最近 lookback 个交易日（用于红K天数和涨跌幅）
    recent_dates = sorted(trade_dates)[-lookback:]

    results = []
    for ts_code, group in df.groupby("ts_code"):
        group = group.sort_values("trade_date").reset_index(drop=True)
        if len(group) < 2:
            continue
        if str(group.iloc[-1]["trade_date"]) != latest_trade_date:
            continue

        # 1. 连续红K（用全量数据，从最新往回数）
        consecutive = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]["is_red"] == 1:
                consecutive += 1
            else:
                break

        # 2. 最近 lookback 天的红K天数
        recent = group[group["trade_date"].isin(recent_dates)]
        red_days = int(recent["is_red"].sum()) if len(recent) > 0 else 0
        limit_up_days = int(recent["is_limit_up"].sum()) if len(recent) > 0 else 0
        pseudo_red_days = int(recent["is_pseudo_red"].sum()) if len(recent) > 0 else 0
        weighted_red_score = round(float(recent.loc[recent["is_red"] == 1, "pct_chg"].sum()), 2) if len(recent) > 0 else 0.0

        # 3. 区间涨跌幅
        if len(recent) >= 2:
            first_close = recent.iloc[0]["close"]
            last_close = recent.iloc[-1]["close"]
            chg = round((last_close / first_close - 1) * 100, 2) if first_close > 0 else 0
        else:
            chg = 0

        latest = group.iloc[-1]
        code = _strip_ts_suffix(latest.get("code") or ts_code)
        name = latest.get("name", "")

        def _finite_or_none(value):
            if pd.isna(value):
                return None
            return round(float(value), 4)

        results.append({
            "ts_code": ts_code,
            "code": code,
            "name": name,
            "latest_date": str(latest["trade_date"]),
            "latest_close": float(latest["close"]),
            "latest_pct_chg": round(float(latest.get("pct_chg", 0) or 0), 2),
            "consecutive_red_days": consecutive,
            "red_days_in_period": red_days,
            "period_days": len(recent),
            "period_change_pct": chg,
            "volume": _finite_or_none(latest.get("volume")),
            "volume_ma5": _finite_or_none(latest.get("volume_ma5")),
            "volume_ratio": _finite_or_none(latest.get("volume_ratio")),
            "natural_red_days": red_days,
            "limit_up_days": limit_up_days,
            "pseudo_red_days": pseudo_red_days,
            "weighted_red_score": weighted_red_score,
        })

    results.sort(key=lambda x: x["consecutive_red_days"], reverse=True)
    logger.info(f"统计完成: {len(results)} 只股票")

    if results:
        max_s = results[0]["consecutive_red_days"]
        avg_r = sum(r["red_days_in_period"] for r in results) / len(results)
        avg_c = sum(r["period_change_pct"] for r in results) / len(results)
        up = sum(1 for r in results if r["period_change_pct"] > 0)
        logger.info(f"  最长连红: {max_s}天 | 平均红K: {avg_r:.1f} | 平均涨幅: {avg_c:.2f}% | 涨/跌: {up}/{len(results)-up}")

    return results


# ================================================================
#  存储统计结果
# ================================================================

def save_stats_to_db(stats: list[dict], date_str: str = None):
    """保存统计结果到 kline_stats 表（chunked + ping，与 upsert_daily_kline 同模式）。"""
    if date_str is None:
        date_str = _trade_date_to_date_str(stats[0]["latest_date"]) if stats else datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    if not stats:
        return
    if FIN_DATA_LEGACY_WRITE:
        from core.db import get_connection, init_db

        init_db()
        conn = get_connection()
        try:
            # 同步抓取阶段也可能让连接死掉
            try:
                inner = getattr(conn, "_conn", None)
                if inner is not None:
                    inner.ping(reconnect=True)
            except Exception:
                pass

            created_at = datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
            rows = [
                (date_str, item["ts_code"], item["code"], item.get("name", ""),
                 item["latest_close"], item["latest_pct_chg"],
                 item["consecutive_red_days"], item["red_days_in_period"],
                 item["period_days"], item["period_change_pct"],
                 item.get("volume"), item.get("volume_ma5"), item.get("volume_ratio"),
                 item.get("natural_red_days", item["red_days_in_period"]),
                 item.get("limit_up_days", 0), item.get("pseudo_red_days", 0),
                 item.get("weighted_red_score", 0), created_at)
                for item in stats
            ]
            sql = """INSERT INTO kline_stats (
                date, ts_code, code, name, latest_close, latest_pct_chg,
                consecutive_red_days, red_days_in_period, period_days,
                period_change_pct, volume, volume_ma5, volume_ratio,
                natural_red_days, limit_up_days, pseudo_red_days, weighted_red_score,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
            _KS_CHUNK = 500
            try:
                conn.execute("DELETE FROM kline_stats WHERE date = ?", (date_str,))
                for i in range(0, len(rows), _KS_CHUNK):
                    conn.executemany(sql, rows[i:i + _KS_CHUNK])
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            logger.info(f"kline_stats 写入 {len(rows)} 条 (date={date_str})")
        finally:
            conn.close()
    from core.db import _dual
    _dual("kline_stats", "write_kline_stats", stats, date_str)


def save_stats_to_json(stats: list[dict], date_str: str = None):
    """保存到 JSON 归档"""
    if date_str is None:
        date_str = datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")
    out_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "kline_stats")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{date_str}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"date": date_str, "count": len(stats), "items": stats},
                  f, ensure_ascii=False, indent=2)
    logger.info(f"JSON: {out_path}")


# ================================================================
#  主流程
# ================================================================

def run_kline_crawl(
    trade_date: str = None,
    lookback: int = 30,
    dry_run: bool = False,
) -> list[dict]:
    """
    日常定时任务入口：
    1. 统计日 = 北京 T 日（或 --date），不接受库内最新日
    2. T 日 K 线：入库日线优先，否则东财/腾讯收盘快照
    3. 结果存入 kline_stats（双写 market.kline_stats），date=T
    """
    start_time = time.time()
    stats_key = _resolve_stats_trade_date(trade_date)
    date_str = _trade_date_to_date_str(stats_key)
    logger.info("=" * 50)
    logger.info(
        "开始红 K 线统计 T=%s tz=UTC+8 dry_run=%s（日线 + 必要时收盘快照）...",
        date_str, dry_run,
    )

    stats = calc_stats_from_db(lookback=lookback, trade_date=stats_key)
    if not stats:
        logger.warning("无统计结果（T 日数据不可用或非交易日）")
        return []

    wrong = [s["ts_code"] for s in stats if str(s.get("latest_date")) != stats_key]
    if wrong:
        logger.error(
            "统计结果 latest_date 不是 T=%s（样例 %s），拒绝落库，禁止把 T-1 标成 T",
            stats_key, wrong[:5],
        )
        return []

    # 补充股票名
    name_map = _load_local_stock_names()
    if not name_map:
        try:
            from clients.tushare_client_pool import call as tscall
            df_names = tscall('stock_basic', exchange='', list_status='L', fields='ts_code,name', ttl=86400)
            name_map = dict(zip(df_names['ts_code'], df_names['name']))
        except Exception as e:
            logger.warning("名称获取失败: %s", e)
    for s in stats:
        s["name"] = name_map.get(s["ts_code"], "") or s["code"]
    logger.info("股票名称: %d 只", len(name_map))

    if dry_run:
        logger.info("dry-run：跳过写库/JSON date=%s count=%s", date_str, len(stats))
    else:
        save_stats_to_db(stats, date_str)
        save_stats_to_json(stats, date_str)

    elapsed = round(time.time() - start_time, 1)
    logger.info("全流程完成 date=%s created_tz=+08:00 (%.1fs)", date_str, elapsed)
    return stats


# ================================================================
#  CLI
# ================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="全 A 股红 K 线统计（T 日 / UTC+8）")
    parser.add_argument("--date", type=str, default=None, help="指定交易日期 YYYYMMDD（默认北京今天，不用库内最新日）")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    parser.add_argument("--dry-run", action="store_true", help="只计算不写库")
    args = parser.parse_args()

    stats = run_kline_crawl(
        trade_date=args.date, lookback=args.lookback, dry_run=args.dry_run
    )

    if stats:
        print(f"\n✅ 统计完成: {len(stats)} 只")
        print(f"\n{'股票名称':<10s} {'代码':<10s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
        print("-" * 58)
        for s in stats[:20]:
            name = s.get('name', '') or s['code']
            chg = s['period_change_pct']
            chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
            fire = " 🔥" if s['consecutive_red_days'] >= 8 else ""
            rocket = " 🚀" if chg > 40 else ""
            print(f"  {name:<10s} {s['code']:<10s} {s['consecutive_red_days']:>2d} 天{fire:<4s} {s['red_days_in_period']:>2d} 天   {chg_str:>8s}{rocket}")
