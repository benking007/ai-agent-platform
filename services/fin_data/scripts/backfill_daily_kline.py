#!/usr/bin/env python3
"""回填 legacy daily_kline（myfund kline-local 真源）并同步处理 kline_stats。

现行红 K 统计真源是 market_daily_kline / mirror_a_daily；ops incremental
只写新表。本脚本按交易日拉 Tushare pro.daily，幂等写入 daily_kline。

用法：
  python3 scripts/backfill_daily_kline.py --start 20250901 --end 20260901
  python3 scripts/backfill_daily_kline.py                  # 默认 20260501–20260604
  python3 scripts/backfill_daily_kline.py --lookback 5 --skip-stats
  python3 scripts/backfill_daily_kline.py --start 20260608 --end 20260610 --dry-run

策略：
  1. 日期列表从 tushare_trade_cal（is_open=1）取
  2. 已有 daily_kline 的交易日跳过（只查老表，不看 market_daily_kline）
  3. 逐日 pro.daily(trade_date=...) → upsert_daily_kline（chunked）
  4. DELETE kline_stats 指定区间后 calc_stats_from_db + save（可用 --skip-stats 跳过）

Tushare：项目 .env 的 TUSHARE_TOKEN（与 crawl_kline_stats._get_pro 同源）。
DB：优先已有环境变量；否则加载 .env，再加载 /etc/fin-data-prod.env（生产闸 FIN_DATA_ALLOW_PROD_DB_NAME）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "crawl"))  # crawl/crawl_kline_stats.py import _repo_root 需要

DEFAULT_START = "20260501"
DEFAULT_END = "20260604"


def _load_env_file(path: Path, *, overwrite: bool = False) -> int:
    if not path.is_file():
        return 0
    n = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip("'").strip('"')
        if not k:
            continue
        if overwrite or k not in os.environ:
            os.environ[k] = v
            n += 1
    return n


def _load_env() -> None:
    """先 .env（token），再 prod.env（DB_* / 生产闸），不覆盖已 export 的变量。"""
    _load_env_file(ROOT / ".env", overwrite=False)
    prod = Path("/etc/fin-data-prod.env")
    if prod.is_file():
        # 生产键以 prod.env 为准，但已在环境里的（父进程 set -a）优先
        _load_env_file(prod, overwrite=False)


def _norm_ymd(raw: str) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) < 8:
        raise ValueError(f"日期格式无效: {raw!r}（需要 YYYYMMDD 或 YYYY-MM-DD）")
    return digits[:8]


def _to_iso(ymd: str) -> str:
    ymd = _norm_ymd(ymd)
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="回填 legacy daily_kline（按交易日 pro.daily + 幂等 upsert）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 scripts/backfill_daily_kline.py --start 20250901 --end 20260901\n"
            "  python3 scripts/backfill_daily_kline.py --lookback 5 --skip-stats\n"
            "  python3 scripts/backfill_daily_kline.py --start 20260608 --end 20260610 --dry-run\n"
            "无 --start/--end/--lookback 时默认窗口 20260501–20260604（兼容旧一次性修复）。"
        ),
    )
    parser.add_argument("--start", default="", help=f"起始 YYYYMMDD，默认 {DEFAULT_START}")
    parser.add_argument("--end", default="", help=f"结束 YYYYMMDD，默认 {DEFAULT_END}")
    parser.add_argument(
        "--lookback",
        type=int,
        default=0,
        help="从今天往回 N 个交易日（覆盖 --start/--end），用于日常增量",
    )
    parser.add_argument("--limit", type=int, default=0, help="本轮最多写入几天（0=全部缺口）")
    parser.add_argument("--sleep", type=float, default=0.3, help="每次 Tushare 调用后 sleep 秒")
    parser.add_argument("--dry-run", action="store_true", help="只打印交易日/缺口，不拉数不写库")
    parser.add_argument("--skip-stats", action="store_true", help="不 DELETE/重算 kline_stats")
    args = parser.parse_args(argv)
    if not argv and len(sys.argv) == 1:
        print(
            f"[backfill] 无参数，使用默认窗口 {DEFAULT_START} → {DEFAULT_END}。"
            " 指定区间: --start YYYYMMDD --end YYYYMMDD ；用法见 --help",
            file=sys.stderr,
        )
    return args


def _list_open_dates(start_ymd: str, end_ymd: str) -> list[str]:
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT cal_date FROM tushare_trade_cal
            WHERE is_open=1 AND cal_date >= %s AND cal_date <= %s
            ORDER BY cal_date ASC
            """,
            (_to_iso(start_ymd), _to_iso(end_ymd)),
        )
        out: list[str] = []
        seen: set[str] = set()
        for r in cur.fetchall():
            ymd = _norm_ymd(r["cal_date"])
            if ymd not in seen:
                seen.add(ymd)
                out.append(ymd)
        return out
    finally:
        conn.close()


def _existing_daily_kline_dates(start_ymd: str, end_ymd: str) -> set[str]:
    """只查 legacy daily_kline，避免 count_daily_kline_by_date 被新表短路。"""
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT DISTINCT trade_date FROM daily_kline
             WHERE trade_date BETWEEN %s AND %s
                OR trade_date BETWEEN %s AND %s
            """,
            (start_ymd, end_ymd, _to_iso(start_ymd), _to_iso(end_ymd)),
        )
        return {_norm_ymd(r["trade_date"]) for r in cur.fetchall() if r and r["trade_date"]}
    finally:
        conn.close()


def _lookback_window(n: int) -> tuple[str, str]:
    today = date.today()
    end = today.strftime("%Y%m%d")
    # 交易日密度按 ~2/3，多取自然日以免截断
    start_d = today - timedelta(days=max(14, n * 3))
    start = start_d.strftime("%Y%m%d")
    dates = _list_open_dates(start, end)
    if not dates:
        raise ValueError(f"lookback={n} 窗口 {start}–{end} 无交易日")
    picked = dates[-n:] if n < len(dates) else dates
    return picked[0], picked[-1]


def _refresh_kline_stats(start_ymd: str, end_ymd: str) -> None:
    from crawl.crawl_kline_stats import calc_stats_from_db, save_stats_to_db, save_stats_to_json
    from core.db_connection import get_connection

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "DELETE FROM kline_stats WHERE date BETWEEN %s AND %s",
            (_to_iso(start_ymd), _to_iso(end_ymd)),
        )
        deleted = cur.rowcount
        conn.commit()
        print(f"[backfill] 清掉 kline_stats {start_ymd}–{end_ymd} {deleted} 行", file=sys.stderr)
    finally:
        conn.close()

    print("[backfill] 开始重算红 K 统计...", file=sys.stderr)
    stats = calc_stats_from_db(lookback=30)
    if stats:
        date_str = stats[0]["latest_date"]
        if len(date_str) == 8 and date_str.isdigit():
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
        save_stats_to_db(stats, date_str)
        save_stats_to_json(stats, date_str)
        print(f"[backfill] kline_stats {date_str} 重算完成 {len(stats)} 条", file=sys.stderr)
    else:
        print("[backfill] 重算返回空 stats", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _load_env()

    try:
        if args.lookback and args.lookback > 0:
            start_ymd, end_ymd = _lookback_window(args.lookback)
        else:
            start_ymd = _norm_ymd(args.start or DEFAULT_START)
            end_ymd = _norm_ymd(args.end or DEFAULT_END)
        if start_ymd > end_ymd:
            raise ValueError(f"start {start_ymd} > end {end_ymd}")
    except ValueError as e:
        print(f"[fatal] {e}", file=sys.stderr)
        return 2

    dates = _list_open_dates(start_ymd, end_ymd)
    existing = _existing_daily_kline_dates(start_ymd, end_ymd) if dates else set()
    missing = [d for d in dates if d not in existing]
    planned = missing[: args.limit] if args.limit and args.limit > 0 else list(missing)

    print(
        f"[backfill] window={start_ymd} → {end_ymd} open={len(dates)} "
        f"have={len(existing)} missing={len(missing)} planned={len(planned)} "
        f"dry_run={args.dry_run} skip_stats={args.skip_stats}",
        file=sys.stderr,
    )
    if dates:
        print(f"[backfill] open_range={dates[0]} → {dates[-1]}", file=sys.stderr)
    for d in planned:
        print(d)

    if args.dry_run:
        eta = len(planned) * max(args.sleep, 0.3) + len(planned) * 8
        print(
            f"[backfill] DRY-RUN 缺口 {len(planned)} 日，实跑约 {eta / 60:.1f} min "
            f"（含 Tushare daily + upsert，未含 kline_stats 重算）",
            file=sys.stderr,
        )
        return 0

    if not planned:
        print("[backfill] 无需写入 daily_kline（区间已齐）", file=sys.stderr)
        if not args.skip_stats:
            _refresh_kline_stats(start_ymd, end_ymd)
        return 0

    from crawl.crawl_kline_stats import _get_pro
    from core.db import upsert_daily_kline

    pro = _get_pro()
    if pro is None:
        print("[fatal] TUSHARE_TOKEN 未配置（.env / 环境变量）", file=sys.stderr)
        return 1

    name_map: dict[str, str] = {}
    try:
        df_names = pro.stock_basic(exchange="", list_status="L", fields="ts_code,name")
        name_map = dict(zip(df_names["ts_code"], df_names["name"]))
        print(f"[backfill] stock names: {len(name_map)}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"[backfill] warn: stock_basic 失败: {e}", file=sys.stderr)
    time.sleep(max(args.sleep, 0))

    t0 = time.time()
    ok = fail = 0
    for i, td in enumerate(planned, 1):
        try:
            df = pro.daily(trade_date=td)
            if df is None or len(df) == 0:
                print(f"  [{i}/{len(planned)}] {td} Tushare 返回空，跳过", file=sys.stderr)
                fail += 1
                continue
            items = df.to_dict("records")
            for item in items:
                item["name"] = name_map.get(item.get("ts_code", ""), "")
            count = upsert_daily_kline(items, td)
            print(
                f"  [{i}/{len(planned)}] {td} → {count} 条 ({time.time() - t0:.0f}s elapsed)",
                file=sys.stderr,
            )
            ok += 1
            time.sleep(max(args.sleep, 0))
        except Exception as e:  # noqa: BLE001
            print(f"  [{i}/{len(planned)}] {td} 失败: {e}", file=sys.stderr)
            fail += 1

    print(f"[backfill] daily_kline 完成 ok={ok} fail={fail} ({time.time() - t0:.0f}s)", file=sys.stderr)

    if not args.skip_stats:
        _refresh_kline_stats(start_ymd, end_ymd)

    print(f"[backfill] DONE total {time.time() - t0:.0f}s", file=sys.stderr)
    return 0 if fail == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
