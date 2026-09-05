"""美股 15 只页面变体补数（雅虎源，恢复后自动执行）。

背景：Google Finance 对 WMT/CRM/QQQ/TLT 等 15 只返回不含历史数组的页面变体，
雅虎 v8 chart 对本机 IP 429 限流（数据中心 IP 段）。本脚本由 crontab 每 30 分钟
触发：雅虎仍 429 → 打一行日志退出；恢复 → 用 yfinance 拉 15 只最近 1 年日线，
upsert 到 mirror_us_daily，成功后写 marker 文件（避免重复拉取），退出。
运行要求：由 systemd/cron 显式导出 /etc/fin-data-prod.env；缺少生产 MySQL 配置时脚本拒绝运行。
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests

from core.db_config import require_mysql_production

# 15 只 Google 页面变体（NYSE/NASDAQ/ETF 混合；yfinance 自动处理交易所）
SYMBOLS = [
    "WMT",
    "CRM",
    "QQQ",
    "TLT",
    "ARKK",
    "SMH",
    "SOXX",
    "IEF",
    "TQQQ",
    "SQQQ",
    "MCHI",
    "PYPL",
    "HON",
    "MMC",
    "CMCSA",
]
DONE_MARKER = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".us_daily_yahoo_15_done"
)
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def yahoo_ok() -> bool:
    try:
        r = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/AAPL",
            params={"range": "5d", "interval": "1d"},
            headers={"User-Agent": UA},
            timeout=15,
        )
        return r.status_code == 200
    except Exception:  # noqa: BLE001 - connectivity probe treats any failure as unavailable
        return False


def main() -> int:
    require_mysql_production("retry_us_daily_yahoo.py")
    if os.path.exists(DONE_MARKER):
        print("[us-daily-yahoo] done marker exists, exit", flush=True)
        return 0
    if not yahoo_ok():
        print(
            f"[us-daily-yahoo] yahoo still rate-limited "
            f"({datetime.now(ZoneInfo('Asia/Shanghai')):%Y-%m-%d %H:%M}), retry later",
            flush=True,
        )
        return 1

    import yfinance as yf

    from data_mirror._cache import _upsert_mirror, ensure_mirror_tables_inner
    from data_mirror._schema import TABLE_COLS

    ensure_mirror_tables_inner()
    table, cols = TABLE_COLS["us_daily"]
    total = 0
    ok = 0
    failed: list[str] = []
    for sym in SYMBOLS:
        try:
            df = yf.download(
                sym, period="1y", interval="1d", progress=False, auto_adjust=False
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  [skip] {sym} download fail: {str(exc)[:90]}", flush=True)
            failed.append(f"{sym}: download fail")
            time.sleep(2)
            continue
        if df is None or df.empty:
            print(f"  [skip] {sym} empty df", flush=True)
            failed.append(f"{sym}: empty df")
            time.sleep(2)
            continue
        try:
            rows = []
            for ts, row in df.iterrows():
                d = str(ts.date()).replace("-", "")
                close = float(row["Close"])
                rows.append(
                    {
                        "ts_code": sym,
                        "trade_date": d,
                        "open": float(row["Open"]),
                        "close": close,
                        "high": float(row["High"]),
                        "low": float(row["Low"]),
                        "pre_close": None,
                        "pct_change": None,
                        "vol": float(row["Volume"]),
                        "amount": None,
                        "vwap": None,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            print(f"  [skip] {sym} invalid rows: {str(exc)[:90]}", flush=True)
            failed.append(f"{sym}: invalid rows")
            time.sleep(2)
            continue
        if not rows:
            print(f"  [skip] {sym} no rows after parsing", flush=True)
            failed.append(f"{sym}: no rows after parsing")
            time.sleep(2)
            continue
        rows.sort(key=lambda x: x["trade_date"])
        for i, r in enumerate(rows):
            if i > 0:
                prev = rows[i - 1]["close"]
                r["pre_close"] = prev
                r["pct_change"] = round((r["close"] - prev) / prev * 100.0, 4)
        wrote = _upsert_mirror(
            table,
            cols,
            rows,
            lineage_source="yahoo_finance",
        )
        if wrote <= 0:
            failed.append(f"{sym}: write returned 0")
            print(f"[us-daily-yahoo] {sym}: write returned 0", flush=True)
        else:
            total += wrote
            ok += 1
            print(
                f"[us-daily-yahoo] {sym}: {len(rows)} rows -> {rows[-1]['trade_date']} "
                f"close={rows[-1]['close']} (wrote {wrote})",
                flush=True,
            )
        time.sleep(2)
    if not failed and ok == len(SYMBOLS):
        with open(DONE_MARKER, "w") as f:
            f.write(f"done {datetime.now(ZoneInfo('Asia/Shanghai')):%Y-%m-%d %H:%M}\n")
    print(
        f"[us-daily-yahoo] done ok={ok}/{len(SYMBOLS)} "
        f"failed={len(failed)} rows={total}",
        flush=True,
    )
    return 1 if failed or ok != len(SYMBOLS) else 0


if __name__ == "__main__":
    sys.exit(main())
