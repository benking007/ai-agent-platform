#!/usr/bin/env python3
"""补 mirror_hk_daily 日线缺口（Tushare hk_daily 直连，不走 fin-data HTTP 实时链路）。

背景：
  hk_daily 以 0.3s 间隔连续调用 6 次全部成功，不存在旧假设所称的
  “1 次/分钟～1 次/小时硬限频”；按 trade_date 一次拉当天全市场，正常每日 cron
  无该限频瓶颈。（2026-09-30 实测更新）
  历史背景：失败只在 APScheduler 内存，2026-07-28 起镜像停更。
  本脚本按港股交易日历逐日补洞，写入 mirror_hk_daily。

用法：
  # 干跑：列缺口，不调上游
  python3 scripts/backfill_hk_daily.py --dry-run

  # 分批实跑（脚本仍默认间隔 3600s、最少 60s，属于本地节流，非上游硬限频；2026-09-30 实测更新）
  python3 scripts/backfill_hk_daily.py --start 20260728 --limit 2 --sleep 3600

注意：
  - 必须在 fin-data 工作目录 + .venv 下跑（读 .env 的 TUSHARE_TOKEN / DB_*）
  - 不打 localhost:8003，避免抢实时看板链路
  - 若 token 无 hk_daily 权限或持续限频：脚本会记 fail 日志，可继续 --limit 排队
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)


def _load_env_file() -> int:
    env_path = os.path.join(_FINDATA_ROOT, ".env")
    if not os.path.exists(env_path):
        return 0
    n = 0
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'").strip('"')
                if k and k not in os.environ:
                    os.environ[k] = v
                    n += 1
    except Exception as exc:  # noqa: BLE001
        print(f"[backfill_hk_daily] warn: load .env failed: {exc!r}", file=sys.stderr)
    return n


_load_env_file()

DEFAULT_START = "20260728"
MIN_SLEEP = 60.0
DEFAULT_SLEEP = 3600.0


def _yesterday_yyyymmdd() -> str:
    return (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")


def _weekdays(start: str, end: str) -> list[str]:
    s = datetime.strptime(start, "%Y%m%d")
    e = datetime.strptime(end, "%Y%m%d")
    out: list[str] = []
    d = s
    while d <= e:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


def _fetch_open_dates(start: str, end: str) -> tuple[list[str], str]:
    """返回 (开市日 YYYYMMDD, 来源说明)。失败则回落工作日。"""
    try:
        from routes.tushare.routes_util import call as tushare_call, df_to_records
        df = tushare_call("hk_tradecal", start_date=start, end_date=end, is_open="1")
        rows = df_to_records(df)
        dates = []
        for r in rows:
            raw = str(r.get("cal_date") or r.get("trade_date") or "")
            if len(raw) >= 8 and raw[:8].isdigit():
                dates.append(raw[:8])
        dates = sorted(set(dates))
        if dates:
            return dates, "hk_tradecal"
    except Exception as exc:  # noqa: BLE001
        print(f"[backfill_hk_daily] tradecal fail: {exc!r} → 回落工作日", file=sys.stderr)
    return _weekdays(start, end), "weekdays_fallback"


def _existing_mirror_dates(start: str, end: str) -> tuple[set[str], str]:
    try:
        from core.db_connection import get_connection
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT DISTINCT trade_date FROM mirror_hk_daily "
                "WHERE trade_date >= %s AND trade_date <= %s",
                (start, end),
            )
            rows = cur.fetchall()
            out: set[str] = set()
            for r in rows:
                if isinstance(r, dict):
                    raw = str(r.get("trade_date") or "")
                else:
                    raw = str(r[0] if r else "")
                if len(raw) >= 8:
                    out.add(raw.replace("-", "")[:8])
            return out, "mirror_hk_daily"
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"[backfill_hk_daily] mirror query fail: {exc!r}", file=sys.stderr)
        return set(), "unavailable"


def _count_rows(trade_date: str) -> int:
    try:
        from core.db_connection import get_connection
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM mirror_hk_daily WHERE trade_date = %s",
                (trade_date,),
            )
            row = cur.fetchone()
            if isinstance(row, dict):
                return int(list(row.values())[0] or 0)
            return int(row[0] if row else 0)
        finally:
            conn.close()
    except Exception:
        return -1


def main() -> int:
    parser = argparse.ArgumentParser(description="补 mirror_hk_daily（hk_daily 直连，不抢实时链路）")
    parser.add_argument("--start", default=DEFAULT_START, help="起始 YYYYMMDD，默认 20260728")
    parser.add_argument("--end", default="", help="结束 YYYYMMDD，默认昨天")
    parser.add_argument("--limit", type=int, default=0, help="本轮最多补几天（0=全部）")
    parser.add_argument("--sleep", type=float, default=DEFAULT_SLEEP,
                        help=f"每次 hk_daily 调用间隔秒，默认 {DEFAULT_SLEEP:.0f}，最小 {MIN_SLEEP:.0f}")
    parser.add_argument("--dry-run", action="store_true", help="只列缺口，不调 hk_daily")
    args = parser.parse_args()

    start = args.start
    end = args.end or _yesterday_yyyymmdd()
    sleep_s = max(MIN_SLEEP, float(args.sleep))
    if args.sleep < MIN_SLEEP:
        print(f"[backfill_hk_daily] sleep {args.sleep} < {MIN_SLEEP}，抬到 {MIN_SLEEP}", file=sys.stderr)

    open_dates, cal_src = _fetch_open_dates(start, end)
    existing, exist_src = _existing_mirror_dates(start, end)
    missing = [d for d in open_dates if d not in existing]
    if args.limit and args.limit > 0:
        planned = missing[: args.limit]
    else:
        planned = list(missing)

    print(f"[backfill_hk_daily] window={start} → {end}", file=sys.stderr)
    print(f"[backfill_hk_daily] calendar={cal_src} open_days={len(open_dates)}", file=sys.stderr)
    print(f"[backfill_hk_daily] existing={exist_src} have={len(existing)} missing={len(missing)}", file=sys.stderr)
    print(f"[backfill_hk_daily] planned={len(planned)} sleep={sleep_s:.0f}s dry_run={args.dry_run}", file=sys.stderr)
    for d in planned:
        print(d)

    if args.dry_run:
        eta_h = len(planned) * sleep_s / 3600.0
        print(
            f"[backfill_hk_daily] DRY-RUN done. 实跑约 {eta_h:.1f}h "
            f"（{len(planned)} 日 × {sleep_s:.0f}s）。"
            "权限/限频失败时看 stderr fail 行，可用 --limit 继续排队。",
            file=sys.stderr,
        )
        return 0

    if not planned:
        print("[backfill_hk_daily] nothing to do", file=sys.stderr)
        return 0

    from data_mirror import ensure_mirror_tables
    from data_mirror._cron import _pull_one_day

    ensure_mirror_tables()
    ok = fail = 0
    rows_total = 0
    t0 = time.time()
    for i, d in enumerate(planned):
        wrote, status = _pull_one_day("hk_daily", d)
        if status == "ok":
            ok += 1
            rows_total += wrote
        else:
            fail += 1
        have = _count_rows(d)
        print(
            f"  {d} rows={wrote:>5} status={status} mirror_count={have}",
            file=sys.stderr,
        )
        if i + 1 < len(planned):
            time.sleep(sleep_s)
    elapsed = time.time() - t0
    print(
        f"[backfill_hk_daily] DONE ok={ok} fail={fail} rows={rows_total} elapsed={elapsed:.0f}s",
        file=sys.stderr,
    )
    return 0 if fail == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
