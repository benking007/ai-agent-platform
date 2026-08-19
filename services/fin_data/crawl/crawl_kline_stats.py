#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全 A 股红 K 线统计爬虫

架构：原始日线存 DB (daily_kline 表) → 基于 DB 本地计算统计 → 结果存 kline_stats 表

日常模式（默认）：
  1. 从 Tushare 获取今日全市场日线（1 次 API，~5000 条）
  2. 写入 daily_kline 表
  3. 从 daily_kline 表读取最近 30 天数据，本地计算红K统计
  4. 结果写入 kline_stats 表

首次初始化用 scripts/init_kline_stats.py（获取30天历史日线入库）

用法:
    python3 crawl_kline_stats.py                # 日常增量（1次API + 本地计算）
    python3 crawl_kline_stats.py --date 20260409  # 指定日期
"""

import argparse
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
BEIJING_TZ = timezone(timedelta(hours=8))
from typing import Optional

import _repo_root  # noqa: F401
import pandas as pd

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


def _load_local_stock_names() -> dict[str, str]:
    """Prefer the local mirror table; Tushare token is only a fallback."""
    try:
        from core.db import get_connection
        conn = get_connection()
        try:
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
        from core.db import init_db, get_connection
        init_db()
        conn = get_connection()
        try:
            # 1. 找 ≤ today 的最近开市日（双交易所有重复，DISTINCT）
            row = conn.execute(
                "SELECT MAX(cal_date) AS d FROM tushare_trade_cal "
                "WHERE is_open = 1 AND cal_date <= CURDATE()"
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

            # 5. 最终兜底：daily_kline 最新交易日（trade_cal 异常时仍可用）
            # 但必须校验"陈旧度"：如果 daily_kline 最新日距离今天 > 7 个自然日，
            # 说明 daily_kline 自己也病了（如 2026-05~06 的 upsert timeout 长期回滚问题），
            # 这时候继续用旧数据算 kline_stats 等于产出"贴新日期标签的脏数据"。
            # → 改为 fail-loud：返回 None 让上层 main() 退出。
            row = conn.execute(
                "SELECT trade_date FROM daily_kline ORDER BY trade_date DESC LIMIT 1"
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
                        f"daily_kline 最新日 {latest_norm} 距今 {stale_days} 天，"
                        f"判定数据 stale；拒绝用旧数据算 kline_stats（避免产出脏统计）。"
                        f"请先排查 upsert_daily_kline 是否成功写入。"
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
    从 mirror_a_daily 表读取最近 N 天数据，计算红K统计。
    
    2026-07-21 改为读 mirror_a_daily（data_mirror 每日同步，数据新鲜），
    不再依赖 daily_kline（Tushare token 问题导致停更 46 天）。
    """
    from core.db import init_db, get_connection

    init_db()
    conn = get_connection()

    try:
        target_key = _trade_date_key(trade_date) if trade_date else ""
        if target_key:
            dates_rows = conn.execute(
                "SELECT DISTINCT trade_date FROM mirror_a_daily "
                "WHERE trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (target_key, lookback + 10),
            ).fetchall()
        else:
            dates_rows = conn.execute(
                "SELECT DISTINCT trade_date FROM mirror_a_daily "
                "ORDER BY trade_date DESC LIMIT %s",
                (lookback + 10,)
            ).fetchall()

        if not dates_rows:
            logger.error("mirror_a_daily 表无数据")
            return []

        trade_dates = [_trade_date_key(r["trade_date"]) for r in dates_rows]
        latest_trade_date = trade_dates[0]
        logger.info(
            "mirror_a_daily 中有 %d 个交易日 (%s ~ %s)",
            len(trade_dates), trade_dates[-1], trade_dates[0],
        )

        placeholders = ",".join(["%s"] * len(trade_dates))
        rows = conn.execute(
            f"SELECT ts_code, trade_date, open, high, close, pct_chg, vol AS volume "
            f"FROM mirror_a_daily "
            f"WHERE trade_date IN ({placeholders}) "
            f"ORDER BY ts_code, trade_date ASC",
            trade_dates,
        ).fetchall()

        logger.info("读取 %d 条日线记录", len(rows))

    finally:
        conn.close()

    if not rows:
        return []

    # 转为 DataFrame 计算
    df = pd.DataFrame([dict(r) for r in rows])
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

    # mirror 表没有 code/name 列，从 ts_code 推导
    if "code" not in df.columns:
        df["code"] = df["ts_code"].str.replace(r"\.[A-Z]+$", "", regex=True)
    if "name" not in df.columns:
        df["name"] = ""  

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
    from core.db import init_db, get_connection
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
        from core.db import _dual
        _dual("kline_stats", "write_kline_stats", stats, date_str)
    finally:
        conn.close()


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

def run_kline_crawl(trade_date: str = None, lookback: int = 30) -> list[dict]:
    """
    日常定时任务入口（2026-07-21 重构）：
    1. 从 mirror_a_daily 读最近30天 → 本地计算红K统计（不再调 Tushare）
    2. 结果存入 kline_stats
    """
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始红 K 线统计（数据源: mirror_a_daily）...")

    # 直接计算（mirror 表由 data_mirror cron 每天同步）
    stats = calc_stats_from_db(lookback=lookback, trade_date=trade_date)
    if not stats:
        logger.warning("无统计结果（mirror_a_daily 可能为空）")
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

    date_str = _trade_date_to_date_str(stats[0]["latest_date"])
    save_stats_to_db(stats, date_str)
    save_stats_to_json(stats, date_str)

    elapsed = round(time.time() - start_time, 1)
    logger.info("全流程完成 (%.1fs)", elapsed)
    return stats


# ================================================================
#  CLI
# ================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="全 A 股红 K 线统计（增量模式）")
    parser.add_argument("--date", type=str, default=None, help="指定交易日期 YYYYMMDD（默认自动找最近交易日）")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    args = parser.parse_args()

    stats = run_kline_crawl(trade_date=args.date, lookback=args.lookback)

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
