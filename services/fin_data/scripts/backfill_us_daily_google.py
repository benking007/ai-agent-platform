"""美股日线镜像补数（Google Finance 源，历史备用脚本）。

Tushare us_daily 已实测可用，按 trade_date + offset 分页，每页 8,000 行；
2026-09-28 数据共 3 页、17,913 只，约 4.5s。全市场日线同步采用
per_trade_date_paged，本脚本的 Google 常用池逐只取数不代表 Tushare 的能力限制。
（2026-09-30 实测更新）

策略：
  - 常用池（S&P100 核心 + 热门中概 + 常用 ETF，~130 只）逐只拉 Google Finance 页面
    （window=1Y 日线），解析 [open, close, high, low, datetime, volume]，upsert 到
    mirror_us_daily（ts_code 为纯代码，如 AAPL / BABA / SPY）。
  - 一次覆盖最近 1 年日线，天然补齐 07-29 至今缺口；之后每日盘后跑一次即可增量。
  - 限流保护：每只间隔 1.2~2s 随机，失败重试 2 次；单只失败跳过不中断。

依赖：requests；复用 data_mirror._cache._upsert_mirror 落库（PYTHONPATH 需含 fin_data 根）。
运行要求：由 systemd/cron 显式导出 /etc/fin-data-prod.env；缺少生产 MySQL 配置时脚本拒绝运行。
用法：.venv/bin/python3 scripts/backfill_us_daily_google.py [--limit 5] [--symbols AAPL,MSFT]
"""

from __future__ import annotations

import argparse
import os
import random
import re
import sys
import time

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.db_config import require_mysql_production
from data_mirror._cache import _upsert_mirror, ensure_mirror_tables_inner
from data_mirror._schema import TABLE_COLS

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
URL = "https://www.google.com/finance/quote/{sym}:{exch}?window=1Y"
# 收盘时间戳：日线行 = [open, close, high, low, "YYYY-MM-DDTHH:MM:SS-04:00", volume]
ROW_RE = re.compile(
    r"\[(\d+(?:\.\d+)?),(\d+(?:\.\d+)?),(\d+(?:\.\d+)?),(\d+(?:\.\d+)?),"
    r"\"(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}-04:00\",(\d+)\]"
)

# 交易所映射（Google Finance 需带交易所后缀；映射错误 → 解析 0 行自动跳过）
_EXCH_ETF = {
    "SPY",
    "QQQ",
    "DIA",
    "IWM",
    "EEM",
    "VTI",
    "VOO",
    "GLD",
    "SLV",
    "TLT",
    "IEF",
    "HYG",
    "LQD",
    "XLE",
    "XLF",
    "XLV",
    "XLI",
    "XLY",
    "XLP",
    "XLU",
    "XLK",
    "XLB",
    "XLRE",
    "SMH",
    "SOXX",
    "ARKK",
    "TQQQ",
    "SQQQ",
    "KWEB",
    "FXI",
    "MCHI",
}
_EXCH_NYSE = {
    "BRK.B",
    "BABA",
    "YUMC",
    "XOM",
    "JPM",
    "V",
    "WMT",
    "PG",
    "KO",
    "MCD",
    "DIS",
    "BA",
    "CAT",
    "GE",
    "GS",
    "MS",
    "BAC",
    "WFC",
    "CVX",
    "PFE",
    "MRK",
    "ABT",
    "T",
    "VZ",
    "UNH",
    "HD",
    "NEE",
    "DUK",
    "SO",
    "PM",
    "MO",
    "LOW",
    "AXP",
    "BLK",
    "MMC",
    "LMT",
    "COP",
    "CVS",
    "CMCSA",
    "ELV",
    "CI",
    "SCHW",
    "TJX",
    "PYPL",
    "HON",
    "LLY",
    "IBM",
    "RTX",
    "DE",
    "UNP",
    "MA",
    "ORCL",
    "ABBV",
    "TMO",
    "ACN",
    "SBUX",
    "NKE",
    "ADP",
    "CB",
    "MDLZ",
    "UPS",
    "GILD",
    "DHR",
    "SPGI",
    "BMY",
    "UBER",
    "MDT",
    "SYK",
    "TDG",
    "ZTS",
    "NIO",
    "XPEV",
    "BEKE",
    "TME",
    "NOW",
}


def exchange_of(sym: str) -> str:
    if sym in _EXCH_ETF:
        return "NYSEARCA"
    if sym in _EXCH_NYSE:
        return "NYSE"
    return "NASDAQ"


# 常用池：S&P100 核心权重 + 热门中概 + 常用 ETF（ts_code 纯代码）
US_POOL = [
    # S&P100 权重核心
    "AAPL",
    "MSFT",
    "NVDA",
    "GOOGL",
    "GOOG",
    "AMZN",
    "META",
    "AVGO",
    "TSLA",
    "BRK.B",
    "LLY",
    "JPM",
    "V",
    "UNH",
    "XOM",
    "MA",
    "COST",
    "WMT",
    "PG",
    "HD",
    "NFLX",
    "CRM",
    "ORCL",
    "BAC",
    "ABBV",
    "CVX",
    "MRK",
    "KO",
    "PEP",
    "ADBE",
    "TMO",
    "AMD",
    "WFC",
    "LIN",
    "ACN",
    "CSCO",
    "MCD",
    "ABT",
    "GE",
    "QCOM",
    "DHR",
    "TXN",
    "IBM",
    "AMGN",
    "NEE",
    "CAT",
    "PM",
    "INTU",
    "RTX",
    "VZ",
    "DIS",
    "AXP",
    "ISRG",
    "SPGI",
    "PFE",
    "GS",
    "LOW",
    "NOW",
    "BMY",
    "MS",
    "UNP",
    "T",
    "UBER",
    "BLK",
    "PLTR",
    "HON",
    "AMAT",
    "MDT",
    "SYK",
    "NKE",
    "SBUX",
    "DE",
    "MMC",
    "LMT",
    "GILD",
    "ADP",
    "MU",
    "ADI",
    "CMCSA",
    "CB",
    "ELV",
    "CI",
    "BA",
    "COP",
    "CVS",
    "MDLZ",
    "SCHW",
    "INTC",
    "MO",
    "SO",
    "DUK",
    "PYPL",
    "BKNG",
    "REGN",
    "VRTX",
    "ZTS",
    "TDG",
    "TJX",
    "KLAC",
    "LRCX",
    # 热门中概 / 亚太
    "BABA",
    "PDD",
    "JD",
    "BIDU",
    "NIO",
    "LI",
    "XPEV",
    "TME",
    "BILI",
    "BEKE",
    "YUMC",
    "KWEB",
    "FXI",
    "MCHI",
    # 常用 ETF
    "SPY",
    "QQQ",
    "DIA",
    "IWM",
    "EEM",
    "VTI",
    "VOO",
    "GLD",
    "SLV",
    "TLT",
    "IEF",
    "HYG",
    "LQD",
    "XLE",
    "XLF",
    "XLV",
    "XLI",
    "XLY",
    "XLP",
    "XLU",
    "XLK",
    "XLB",
    "XLRE",
    "SMH",
    "SOXX",
    "ARKK",
    "TQQQ",
    "SQQQ",
]


_TICKER_ALIASES: dict[str, tuple[str, ...]] = {
    "MMC": ("MRSH",),
}


def _fetch_tushare_or_eastmoney(sym: str, session: requests.Session) -> list[dict]:
    """Fallback when Google Finance returns HTTP 403 on datacenter IPs."""
    from datetime import date, timedelta
    end_d = date.today().strftime("%Y%m%d")
    start_d = (date.today() - timedelta(days=370)).strftime("%Y%m%d")
    candidates = (sym, *_TICKER_ALIASES.get(sym, ()))
    # 1. Try Tushare us_daily
    for qsym in candidates:
        try:
            from routes.tushare.routes_util import call as _tushare_call, df_to_records
            df = _tushare_call("us_daily", ts_code=qsym, start_date=start_d, end_date=end_d)
            recs = df_to_records(df)
            if recs:
                ordered = sorted(recs, key=lambda x: str(x.get("trade_date") or ""))
                return [
                    {
                        "ts_code": sym,
                        "trade_date": str(r["trade_date"]).replace("-", ""),
                        "open": r.get("open"),
                        "close": r.get("close"),
                        "high": r.get("high"),
                        "low": r.get("low"),
                        "pre_close": r.get("pre_close"),
                        "pct_change": r.get("pct_change") if r.get("pct_change") is not None else r.get("pct_chg"),
                        "vol": r.get("vol"),
                        "amount": r.get("amount"),
                        "vwap": r.get("vwap"),
                    }
                    for r in ordered
                    if r.get("close") is not None
                ]
        except Exception:  # noqa: BLE001
            pass
    # 2. Try EastMoney US K-line (105=NASDAQ, 106=NYSE, 107=AMEX/NYSEARCA)
    exch = exchange_of(sym)
    mkt_order = (107, 105, 106) if exch == "NYSEARCA" else (106, 105, 107) if exch == "NYSE" else (105, 106, 107)
    for qsym in candidates:
        for mkt in mkt_order:
            try:
                r = session.get(
                    "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                    params={
                        "secid": f"{mkt}.{qsym}",
                        "fields1": "f1,f2,f3,f4,f5,f6",
                        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                        "klt": "101",
                        "fqt": "0",
                        "end": "20500101",
                        "lmt": "260",
                    },
                    timeout=15,
                )
                data = (r.json() or {}).get("data") or {}
                klines = data.get("klines") or []
                if not klines:
                    continue
                rows = []
                for line in klines:
                    parts = str(line).split(",")
                    if len(parts) < 9:
                        continue
                    rows.append(
                        {
                            "ts_code": sym,
                            "trade_date": parts[0].replace("-", ""),
                            "open": float(parts[1]),
                            "close": float(parts[2]),
                            "high": float(parts[3]),
                            "low": float(parts[4]),
                            "pre_close": None,
                            "pct_change": float(parts[8]),
                            "vol": float(parts[5]),
                            "amount": float(parts[6]),
                            "vwap": None,
                        }
                    )
                for idx in range(1, len(rows)):
                    rows[idx]["pre_close"] = rows[idx - 1]["close"]
                if rows:
                    return rows
            except Exception:  # noqa: BLE001
                continue
    return []


def fetch_daily(sym: str, session: requests.Session) -> list[dict]:
    url = URL.format(sym=sym, exch=exchange_of(sym))
    last_err = None
    for attempt in range(2):
        try:
            r = session.get(url, timeout=15)
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                if r.status_code == 403:
                    break
                time.sleep(1 + random.uniform(0, 1))
                continue
            rows = []
            for m in ROW_RE.findall(r.text):
                o, c, h, l, d, v = (
                    float(m[0]),
                    float(m[1]),
                    float(m[2]),
                    float(m[3]),
                    m[4],
                    int(m[5]),
                )
                rows.append(
                    {
                        "ts_code": sym,
                        "trade_date": d.replace("-", ""),
                        "open": o,
                        "close": c,
                        "high": h,
                        "low": l,
                        "pre_close": None,
                        "pct_change": None,
                        "vol": float(v),
                        "amount": None,
                        "vwap": None,
                    }
                )
            seen: dict[str, dict] = {}
            for row in rows:
                seen[row["trade_date"]] = row
            ordered = sorted(seen.values(), key=lambda x: x["trade_date"])
            for i, row in enumerate(ordered):
                if i > 0:
                    prev = ordered[i - 1]["close"]
                    row["pre_close"] = prev
                    row["pct_change"] = round((row["close"] - prev) / prev * 100.0, 4)
            if not ordered:
                last_err = "no rows parsed"
                break
            return ordered
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {str(exc)[:80]}"
            time.sleep(1 + random.uniform(0, 1))
    fallback = _fetch_tushare_or_eastmoney(sym, session)
    if fallback:
        return fallback
    print(f"  [skip] {sym} failed: {last_err}", flush=True)
    return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="", help="逗号分隔，覆盖默认池")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 只（调试）")
    args = ap.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()] or US_POOL
    if args.limit:
        symbols = symbols[: args.limit]

    from core.db_config import is_mysql
    if is_mysql():
        require_mysql_production("backfill_us_daily_google.py")
    ensure_mirror_tables_inner()
    table, cols = TABLE_COLS["us_daily"]
    session = requests.Session()
    session.headers.update({"User-Agent": UA})

    total_rows = 0
    ok = 0
    failed: list[str] = []
    t0 = time.time()
    print(f"[us-daily-google] pool={len(symbols)} table={table}", flush=True)
    for i, sym in enumerate(symbols, 1):
        rows = fetch_daily(sym, session)
        if rows:
            wrote = _upsert_mirror(
                table,
                cols,
                rows,
                lineage_source="google_finance",
            )
            if wrote <= 0:
                failed.append(f"{sym}: write returned 0")
                print(f"[{i}/{len(symbols)}] {sym}: write returned 0", flush=True)
            else:
                total_rows += wrote
                ok += 1
                last = rows[-1]
                print(
                    f"[{i}/{len(symbols)}] {sym}: {len(rows)} rows -> {last['trade_date']} "
                    f"close={last['close']} (wrote {wrote})",
                    flush=True,
                )
        else:
            failed.append(f"{sym}: no rows")
        time.sleep(1.0 + random.uniform(0.2, 1.0))
    print(
        f"[us-daily-google] done ok={ok}/{len(symbols)} failed={len(failed)} "
        f"rows={total_rows} "
        f"elapsed={time.time() - t0:.0f}s",
        flush=True,
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
