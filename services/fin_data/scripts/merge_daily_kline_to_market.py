#!/usr/bin/env python3
"""一次性合并：legacy daily_kline（老表）→ market_daily_kline（新表，单表终态）。

背景：老表回填后 A 股 2025-09~2026-09 完整；新表 A 股 6-8 月有断档。
合并取并集：按 (instrument_id, trade_date) ON DUPLICATE KEY UPDATE id=id
（新表已有行不覆盖；老表多出的日期补入）。

用法:
  .venv/bin/python3 scripts/merge_daily_kline_to_market.py --dry-run
  .venv/bin/python3 scripts/merge_daily_kline_to_market.py
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "crawl"))

BATCH = 500


def _load_env() -> None:
    for path in (ROOT / ".env", Path("/etc/fin-data-prod.env")):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip("'").strip('"')
            if k and k not in os.environ:
                os.environ[k] = v


def _parse_ts_code(ts_code: str) -> tuple[str, str] | None:
    """'600570.SH' -> ('600570', 'SH')；无法解析返回 None。"""
    s = (ts_code or "").strip()
    if "." not in s:
        return None
    code, market = s.rsplit(".", 1)
    if not code or market not in {"SH", "SZ", "BJ"}:
        return None
    return code, market


def _to_date(ymd: str) -> str | None:
    digits = "".join(ch for ch in str(ymd or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="legacy daily_kline → market_daily_kline 并集合并")
    parser.add_argument("--dry-run", action="store_true", help="只统计不写库")
    args = parser.parse_args(argv)

    _load_env()
    import pymysql
    from core.db_connection import get_connection

    # 独立连接 + 放宽超时：合并扫描 130 万+ 行，避免 RDS 默认读超时掐断
    conn = get_connection(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", ""),
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ.get("DB_NAME", ""),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        read_timeout=300,
        write_timeout=300,
        connect_timeout=15,
    )
    cur = conn.cursor()
    wcur = conn.cursor()  # 独立写 cursor：executemany 会清掉同 cursor 的 SELECT 结果集
    try:
        cur.execute("SELECT id, code, market FROM core_instruments WHERE market IN ('SH','SZ','BJ')")
        inst_map: dict[tuple[str, str], int] = {}
        for r in cur.fetchall():
            inst_map[(str(r["code"]), r["market"])] = int(r["id"])
        print(f"[merge] core_instruments A股映射 {len(inst_map)} 条", file=sys.stderr)

        cur.execute(
            "SELECT ts_code, trade_date, open, close, high, low, pct_chg, vol, amount "
            "FROM daily_kline"
        )
        total = skipped = inserted = 0
        t0 = time.time()
        buf: list[tuple] = []
        last_date = ""
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            for r in rows:
                total += 1
                key = _parse_ts_code(r["ts_code"])
                if key is None or key not in inst_map:
                    skipped += 1
                    continue
                d = _to_date(r["trade_date"])
                if d is None:
                    skipped += 1
                    continue
                buf.append(
                    (
                        inst_map[key],
                        d,
                        r["open"],
                        r["close"],
                        r["high"],
                        r["low"],
                        r["pct_chg"],
                        r["vol"],
                        r["amount"],
                    )
                )
                last_date = d
            if not args.dry_run and buf:
                sql = (
                    "INSERT INTO market_daily_kline "
                    "(instrument_id, trade_date, open, close, high, low, pct_chg, vol, amount) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE id=id"
                )
                wcur.executemany(sql, buf)
                conn.commit()
                inserted += len(buf)
                buf.clear()
            elif buf:
                inserted += len(buf)
                buf.clear()
            if total % 100_000 < BATCH:
                print(
                    f"[merge] 已处理 {total} 行 补入 {inserted} 跳过 {skipped} "
                    f"({time.time()-t0:.0f}s elapsed) 当前 {last_date}",
                    file=sys.stderr,
                )
    finally:
        conn.close()

    print(
        f"[merge] DONE total={total} inserted={inserted} skipped={skipped} "
        f"({time.time()-t0:.0f}s) dry_run={args.dry_run}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
