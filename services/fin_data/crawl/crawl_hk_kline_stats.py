#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
港股红 K 线统计（基于 mirror_hk_daily，不调 Tushare 行情）。

排名只保留港股 listed equity。ETF 日线可以写在同一张 mirror_hk_daily /
market_daily_kline 里，但不进入红 K。宇宙条件和 hk_daily 完整性一样：
粗类 equity（粗类为空时才看细类），排除隔离和指数。
计算用代码白名单；写入 market_hk_kline_stats 时 dual_write 再按
instrument_id 复核。排行查询是 new_read.list_hk_kline_stats_by_date，
同样只 JOIN 这个宇宙。健康检查的整表 MAX(trade_date) 不改。

统计日不是跑批当天的日历日。22:40 的任务在 APScheduler 里按周一至周五触发
（``40 22 * * 0-4``，0=周一）。落库日期取港股交易日历上不晚于北京今天的最近
开市日；北京今天本身不是开市日（周末、假期）则整次跳过，不把上一交易日再写一遍。

没有目标交易日 K 线的代码不入库。连续红 K 只用该代码在目标日及之前的真实
bar，不用更早的收盘价冒充当日。2026-10-06 有 784 行收盘价对不上当日
``mirror_hk_daily``，就是旧逻辑把缺 bar 的代码整表带过来造成的。

非交易日脏行（例如 2026-10-01 假期、2026-10-03 周六）不在本任务里删除。
清理见 ``scripts/cleanup_hk_kline_nontrade_days.py``（默认只打印，``--apply`` 才删）。

用法:
    python3 crawl_hk_kline_stats.py                 # 今天是港股交易日才写
    python3 crawl_hk_kline_stats.py --date 20261005 # 补指定开市日
    python3 crawl_hk_kline_stats.py --dry-run
"""

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

try:  # 直跑 crawl/*.py 时 sys.path[0] 是 crawl/；测试走包导入。
    import _repo_root  # type: ignore  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

from core._timeutil import BJ_TZ

from core.db_config import FIN_DATA_LEGACY_WRITE

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_hk_kline_stats")

_HK_EXCHANGES = ("HKEX", "HK", "XHKG", "SEHK")


def _date_key(value: Any) -> str:
    """把库里的日期收成 YYYYMMDD。认不出则返回空串。"""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y%m%d")
    text = str(value).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10].replace("-", "")
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _key_to_iso(key: str) -> str:
    return f"{key[:4]}-{key[4:6]}-{key[6:8]}"


def _cell(row: Any, key: str, index: int = 0) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[index]


def _beijing_today() -> date:
    return datetime.now(BJ_TZ).date()


@dataclass(frozen=True)
class HkStatsDate:
    """``action=write`` 时 ``trade_key`` 是要落库的港股交易日。"""

    action: str
    reason: str
    calendar: str
    trade_key: Optional[str] = None

    @property
    def trade_date(self) -> Optional[str]:
        if not self.trade_key:
            return None
        return _key_to_iso(self.trade_key)


def load_hk_open_days(conn: Any) -> tuple[set[str], str]:
    """读取港股开市日（YYYYMMDD）。

    先用 ``core_trade_calendar``（market='HK'）。没有港股行时再试
    ``tushare_trade_cal`` 里交易所是 HKEX/HK/XHKG/SEHK 的开市日。
    不使用不带交易所过滤的 ``tushare_trade_cal``，那张表的无过滤查询是 A 股日历。
    两边都没有时返回空集，调用方必须跳过，不能按工作日猜。
    """
    try:
        rows = conn.execute(
            "SELECT trade_date, is_trade_day FROM `core_trade_calendar` WHERE market=%s",
            ("HK",),
        ).fetchall()
    except Exception as exc:
        logger.warning("core_trade_calendar 查询失败: %s", exc)
        _rollback(conn)
        rows = []
    if rows:
        opened = {
            _date_key(_cell(row, "trade_date"))
            for row in rows
            if int(_cell(row, "is_trade_day") or 0) == 1
        }
        opened.discard("")
        return opened, "core_trade_calendar"
    try:
        placeholders = ",".join(["%s"] * len(_HK_EXCHANGES))
        rows = conn.execute(
            "SELECT cal_date FROM tushare_trade_cal "
            f"WHERE is_open=1 AND UPPER(COALESCE(exchange,'')) IN ({placeholders})",
            _HK_EXCHANGES,
        ).fetchall()
    except Exception as exc:
        logger.warning("tushare_trade_cal 港股日历不可用: %s", exc)
        _rollback(conn)
        return set(), "unavailable"
    opened = {_date_key(_cell(row, "cal_date", 0)) for row in rows}
    opened.discard("")
    if not opened:
        return set(), "unavailable"
    return opened, "tushare_trade_cal"


def _rollback(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:
        return


def resolve_hk_stats_date(
    conn: Any,
    *,
    explicit: Optional[str],
    today: date,
    force: bool = False,
) -> HkStatsDate:
    """决定本次要不要写，以及写成哪个交易日。

    不带 ``--date`` 时，北京今天必须本身是港股开市日，写入今天。
    周末和假期直接跳过，避免把上一交易日复制到非交易日。
    ``--date`` 只接受日历里的开市日；``--force`` 仅用于日历缺行时的手工补数。
    """
    opened, calendar = load_hk_open_days(conn)
    if explicit:
        key = _date_key(explicit)
        if len(key) != 8:
            return HkStatsDate("skip", "invalid_trade_date", calendar)
        if key in opened:
            return HkStatsDate("write", "explicit_open_day", calendar, key)
        if force and calendar != "unavailable":
            return HkStatsDate("write", "forced_explicit_date", calendar, key)
        if force and not opened:
            return HkStatsDate("write", "forced_without_calendar", "unavailable", key)
        if not opened:
            return HkStatsDate("skip", "calendar_unavailable", calendar)
        return HkStatsDate("skip", "not_hk_trade_day", calendar)
    if not opened:
        return HkStatsDate("skip", "calendar_unavailable", calendar)
    today_key = today.strftime("%Y%m%d")
    if today_key not in opened:
        return HkStatsDate("skip", "non_trading_day", calendar)
    return HkStatsDate("write", "today_is_hk_trade_day", calendar, today_key)


def build_hk_red_stats(
    rows: list[dict],
    *,
    target_key: str,
    lookback: int = 30,
) -> list[dict]:
    """只统计目标交易日有 bar 的代码。

    缺 bar 的代码不沿用更早收盘价。回看窗口和连红都停在目标日，
    补历史某一天时不会把之后的行情算进去。
    """
    if not rows or len(target_key) != 8:
        return []
    import pandas as pd

    frame = pd.DataFrame(rows)
    if "trade_date" not in frame.columns:
        return []
    frame["trade_key"] = frame["trade_date"].map(_date_key)
    frame = frame[frame["trade_key"] != ""]
    frame = frame[frame["trade_key"] <= target_key]
    if frame.empty:
        return []
    frame["open"] = pd.to_numeric(frame["open"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["pct_chg"] = pd.to_numeric(frame.get("pct_chg"), errors="coerce")
    frame = frame.dropna(subset=["open", "close"])
    if frame.empty:
        return []
    frame["is_red"] = (frame["close"] > frame["open"]).astype(int)
    trade_dates = sorted(set(frame["trade_key"]))
    recent_dates = set(trade_dates[-lookback:])
    results = []
    for ts_code, group in frame.groupby("ts_code"):
        group = group.sort_values("trade_key").reset_index(drop=True)
        if str(group.iloc[-1]["trade_key"]) != target_key:
            continue
        if len(group) < 2:
            continue
        consecutive = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]["is_red"] == 1:
                consecutive += 1
            else:
                break
        recent = group[group["trade_key"].isin(recent_dates)]
        red_days = int(recent["is_red"].sum()) if len(recent) > 0 else 0
        if len(recent) >= 2:
            first_close = recent.iloc[0]["close"]
            last_close = recent.iloc[-1]["close"]
            chg = round((last_close / first_close - 1) * 100, 2) if first_close > 0 else 0
        else:
            chg = 0
        latest = group.iloc[-1]
        code = str(ts_code).replace(".HK", "")
        results.append({
            "ts_code": ts_code,
            "code": code,
            "latest_date": target_key,
            "latest_close": float(latest["close"]),
            "latest_pct_chg": round(float(latest.get("pct_chg", 0) or 0), 2),
            "consecutive_red_days": consecutive,
            "red_days_in_period": red_days,
            "period_days": int(len(recent)),
            "period_change_pct": chg,
        })
    results.sort(key=lambda item: item["consecutive_red_days"], reverse=True)
    return results


def _hk_symbol_key(ts_code: Any) -> str:
    text = "" if ts_code is None else str(ts_code).strip()
    if not text:
        return ""
    try:
        from core.symbol_utils import SymbolError, parse_symbol

        return str(parse_symbol(text, "HK")["symbol"])
    except Exception:
        return text.upper()


def load_hk_listed_equity_symbols(conn: Any) -> set[str]:
    """港股个股代码。ETF / 指数 / 隔离不在集合里。"""
    from core.symbol_utils import listed_equity_sql

    rows = conn.execute(
        "SELECT symbol FROM core_instruments "
        f"WHERE UPPER(TRIM(COALESCE(market,'')))='HK' AND {listed_equity_sql()}"
    ).fetchall()
    found: set[str] = set()
    for row in rows:
        key = _hk_symbol_key(_cell(row, "symbol"))
        if key:
            found.add(key)
    return found


def keep_hk_listed_equity_bars(rows: list[dict], equity_symbols: set[str]) -> list[dict]:
    """丢掉不在个股宇宙里的 bar。空宇宙由调用方拒绝计算，这里不放行。"""
    if not rows or not equity_symbols:
        return []
    return [
        row
        for row in rows
        if _hk_symbol_key(row.get("ts_code")) in equity_symbols
    ]


# ─── 股票名称缓存 ──────────────────────────────────────────────────────────

def _get_hk_name_map() -> dict[str, str]:
    """从 tushare hk_basic 缓存拿港股名称（24h TTL，失败回退到 mirror 表拉 distinct）。"""
    try:
        from clients.tushare_client_pool import call as tscall
        df = tscall('hk_basic', list_status='L', fields='ts_code,name', ttl=86400)
        return dict(zip(df['ts_code'], df['name']))
    except Exception:
        pass

    # 兜底：从 mirror 表直接拿
    try:
        from core.db import get_connection
        from data_mirror import source_relation

        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT ts_code FROM {source_relation('hk_daily')}"
            ).fetchall()
        return {r['ts_code']: r['ts_code'] for r in rows}
    except Exception:
        return {}


# ─── 基于 mirror_hk_daily 本地计算 ─────────────────────────────────────────

def calc_stats_from_mirror(lookback: int = 30, target_key: str = "") -> list[dict]:
    """从 mirror_hk_daily 读取目标日及之前的行情，计算红 K。"""
    from core.db import init_db, get_connection

    if len(target_key) != 8:
        logger.error("缺少目标交易日，拒绝用跑批日期代替")
        return []

    init_db()
    conn = get_connection()
    equity_symbols: set[str] = set()

    try:
        equity_symbols = load_hk_listed_equity_symbols(conn)
        if not equity_symbols:
            logger.error("港股个股宇宙为空，拒绝计算红K，避免把 ETF 写进排名")
            return []
        logger.info("红K个股宇宙 %s 只（港股 listed equity）", len(equity_symbols))
        from data_mirror import read_local_rows, source_relation

        relation = source_relation("hk_daily")
        dates_rows = conn.execute(
            f"SELECT DISTINCT trade_date FROM {relation} "
            "ORDER BY trade_date DESC LIMIT %s",
            (lookback + 15,),
        ).fetchall()

        if not dates_rows:
            logger.error("mirror_hk_daily 表无数据")
            return []

        trade_keys = []
        for row in dates_rows:
            key = _date_key(_cell(row, "trade_date"))
            if key and key <= target_key:
                trade_keys.append(key)
        trade_keys = sorted(set(trade_keys))
        if target_key not in trade_keys:
            logger.warning("mirror_hk_daily 没有目标交易日 %s 的 bar", target_key)
            return []
        logger.info(
            "mirror_hk_daily 目标日 %s，回看 %d 个交易日 (%s ~ %s)",
            target_key,
            len(trade_keys),
            trade_keys[0],
            trade_keys[-1],
        )
        rows = read_local_rows(
            "hk_daily",
            path="crawl.hk_kline_stats.history",
            dates=[_key_to_iso(key) for key in trade_keys] + trade_keys,
            descending=False,
        )
        logger.info("读取 %d 条 HK 日线记录", len(rows))
    finally:
        conn.close()

    if not rows:
        return []
    before = len(rows)
    rows = keep_hk_listed_equity_bars(rows, equity_symbols)
    logger.info("红K过滤 ETF 等非个股: %s -> %s", before, len(rows))
    if not rows:
        return []
    results = build_hk_red_stats(rows, target_key=target_key, lookback=lookback)
    logger.info("HK 统计完成: %d 只（仅含 %s 有 bar 的代码）", len(results), target_key)
    if results:
        max_s = results[0]["consecutive_red_days"]
        avg_r = sum(item["red_days_in_period"] for item in results) / len(results)
        avg_c = sum(item["period_change_pct"] for item in results) / len(results)
        up = sum(1 for item in results if item["period_change_pct"] > 0)
        logger.info(
            "  最长连红: %d天 | 平均红K: %.1f | 平均涨幅: %.2f%% | 涨/跌: %d/%d",
            max_s, avg_r, avg_c, up, len(results) - up,
        )
    return results


# ─── 存储 ──────────────────────────────────────────────────────────────────

def filter_hk_listed_equity_stats(stats: list[dict], equity_symbols: set[str]) -> list[dict]:
    """落库前再丢一次非个股。空宇宙不放行。"""
    if not stats or not equity_symbols:
        return []
    return [
        item
        for item in stats
        if _hk_symbol_key(item.get("ts_code") or item.get("code")) in equity_symbols
    ]


def save_stats_to_db(stats: list[dict], date_str: str = None):
    """写入 hk_kline_stats / market_hk_kline_stats。

    旧表按「本次交易日」先删后插，只替换这一天，不清理其它日期。
    新旧表都只写港股 listed equity。个股宇宙为空则整批不写。
    非交易日脏数据由 scripts/cleanup_hk_kline_nontrade_days.py 在人工 --apply 时删除。
    已经进 market_hk_kline_stats 的 ETF 行由 scripts/cleanup_hk_etf_kline_stats.py 清理。
    """
    if date_str is None:
        raise ValueError("hk kline stats require an explicit trade date")
    if not stats:
        return
    from core.db import get_connection, init_db

    init_db()
    conn = get_connection()
    try:
        equity_symbols = load_hk_listed_equity_symbols(conn)
        if not equity_symbols:
            logger.error("港股个股宇宙为空，拒绝写入红K date=%s", date_str)
            return
        kept = filter_hk_listed_equity_stats(stats, equity_symbols)
        dropped = len(stats) - len(kept)
        if dropped:
            logger.info("红K写入丢掉非个股 %s 条 date=%s", dropped, date_str)
        if not kept:
            logger.info("过滤后没有港股个股红K，跳过写入 date=%s", date_str)
            return
        if FIN_DATA_LEGACY_WRITE:
            conn.execute("DELETE FROM hk_kline_stats WHERE date = %s", (date_str,))
            conn.commit()
            created_at = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")
            rows = [
                (date_str, item["ts_code"], item["code"],
                 item["latest_close"], item["latest_pct_chg"],
                 item["consecutive_red_days"], item["red_days_in_period"],
                 item["period_days"], item["period_change_pct"], created_at)
                for item in kept
            ]
            sql = (
                "INSERT INTO hk_kline_stats ("
                "date, ts_code, code, latest_close, latest_pct_chg, "
                "consecutive_red_days, red_days_in_period, period_days, "
                "period_change_pct, created_at"
                ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            )
            chunk = 500
            for i in range(0, len(rows), chunk):
                conn.executemany(sql, rows[i:i + chunk])
                conn.commit()
            logger.info("hk_kline_stats 写入 %d 条 (date=%s)", len(rows), date_str)
    finally:
        conn.close()
    from core.db import _dual
    _dual("hk_kline_stats", "write_hk_kline_stats", kept, date_str)


def save_stats_to_json(stats: list[dict], date_str: str = None):
    """JSON 归档。"""
    if date_str is None:
        raise ValueError("hk kline stats require an explicit trade date")
    out_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "hk_kline_stats")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{date_str}.json")
    # 补充股票名
    name_map = _get_hk_name_map()
    for item in stats:
        item["name"] = name_map.get(item["ts_code"], "")
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(
            {"date": date_str, "count": len(stats), "items": stats},
            handle, ensure_ascii=False, indent=2,
        )
    logger.info("JSON: %s", out_path)


# ─── 主入口 ────────────────────────────────────────────────────────────────

def run_hk_kline_crawl(
    lookback: int = 30,
    trade_date: Optional[str] = None,
    dry_run: bool = False,
    force: bool = False,
    today: Optional[date] = None,
) -> list[dict]:
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始港股红 K 线统计（基于 mirror_hk_daily）...")
    from core.db import get_connection, init_db

    init_db()
    conn = get_connection()
    try:
        decision = resolve_hk_stats_date(
            conn,
            explicit=trade_date,
            today=today or _beijing_today(),
            force=force,
        )
    finally:
        conn.close()
    logger.info(
        "交易日决策 action=%s reason=%s calendar=%s trade_date=%s",
        decision.action,
        decision.reason,
        decision.calendar,
        decision.trade_date,
    )
    if decision.action != "write" or not decision.trade_key or not decision.trade_date:
        logger.info("跳过落库: %s", decision.reason)
        return []

    stats = calc_stats_from_mirror(lookback=lookback, target_key=decision.trade_key)
    if not stats:
        logger.warning("目标交易日 %s 没有可统计的 bar，不落库", decision.trade_date)
        return []
    stale = [item["ts_code"] for item in stats if item["latest_date"] != decision.trade_key]
    if stale:
        logger.error("结果 latest_date 不是 %s，拒绝落库，样例 %s", decision.trade_key, stale[:5])
        return []

    if dry_run:
        logger.info("dry-run：不写库 date=%s count=%s", decision.trade_date, len(stats))
    else:
        save_stats_to_db(stats, decision.trade_date)
        save_stats_to_json(stats, decision.trade_date)

    elapsed = round(time.time() - start_time, 1)
    logger.info("港股红K全流程完成 date=%s (%.1fs)", decision.trade_date, elapsed)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="港股红 K 线统计（基于 mirror_hk_daily）")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    parser.add_argument("--date", default=None, help="补写指定港股交易日 YYYYMMDD 或 YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="只计算不写库")
    parser.add_argument(
        "--force",
        action="store_true",
        help="仅配合 --date：日历缺行或该日休市时仍写。定时任务不要加",
    )
    args = parser.parse_args()
    if args.force and not args.date:
        parser.error("--force 只能和 --date 一起用")

    stats = run_hk_kline_crawl(
        lookback=args.lookback,
        trade_date=args.date,
        dry_run=args.dry_run,
        force=args.force,
    )

    if not stats:
        print("跳过或无结果：非港股交易日，或目标日没有 bar。未写入。")
        sys.exit(0)

    name_map = _get_hk_name_map()
    print(f"\n✅ HK 统计完成: {len(stats)} 只")
    print(f"\n{'股票名称':<16s} {'代码':<8s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
    print("-" * 64)
    for item in stats[:20]:
        name = name_map.get(item['ts_code'], item['code'])
        chg = item['period_change_pct']
        chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
        fire = " 🔥" if item['consecutive_red_days'] >= 8 else ""
        rocket = " 🚀" if chg > 40 else ""
        print(
            f"  {name:<16s} {item['code']:<8s} "
            f"{item['consecutive_red_days']:>2d} 天{fire:<4s} "
            f"{item['red_days_in_period']:>2d} 天   {chg_str:>8s}{rocket}"
        )
