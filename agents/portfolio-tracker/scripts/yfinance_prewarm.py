#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""yfinance_prewarm — 每日凌晨预热 yfinance 缓存。

目的：morning_brief / 用户问目标价 / 评级 时，不会撞 Yahoo 限频，
都从本地 SQLite cache（24h TTL）命中。

逻辑：
1. 读持仓 + 观察池 symbol 列表（hardcode 在下方，与 portfolio-tracker 配置同源）
2. 依次调 /api/v1/web/quote?source=yahoo&symbol=X&market=HK|US
3. 每次间隔 6 秒（远超 5s 节流阈值）
4. 若返回 success=false 不重试 — 等下次 cron 跑
5. 输出 summary: 成功数 / 失败数 / 缓存命中数

部署：每日 04:00 北京时间通过 systemd timer 跑。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import query_fin_data  # noqa: E402

# 港股持仓 + 观察池
HK_SYMBOLS = [
    ("0700", "腾讯"),
    ("0285", "比亚迪电子"),
    ("2722", "重庆机电"),
    ("1357", "美图"),
    ("3396", "联想"),
    ("1907", "中国旭阳"),
    ("1347", "华虹"),
    ("0981", "中芯"),
]

# 美股观察（如有持仓可扩展）
US_SYMBOLS: list[tuple[str, str]] = [
    # ("AAPL", "苹果"),  # 当前无美股持仓，仅示例
]

INTERVAL_SEC = 6.0  # 远超 web_quote_yf 5s 节流，保险


def warm_one(symbol: str, name: str, market: str) -> dict:
    """单只预热，返回 {symbol, ok, source, cached, error}。"""
    try:
        r = query_fin_data(
            "/api/v1/web/quote",
            {"symbol": symbol, "market": market, "source": "yahoo"},
        )
    except Exception as exc:  # noqa: BLE001
        return {"symbol": symbol, "name": name, "ok": False, "error": f"http: {exc}"}
    if not isinstance(r, dict):
        return {"symbol": symbol, "name": name, "ok": False, "error": "bad_response"}
    return {
        "symbol": symbol,
        "name": name,
        "ok": bool(r.get("success") or r.get("trailing_pe") or r.get("price")),
        "cached": r.get("_cached"),
        "stale": r.get("_stale"),
        "price": r.get("price") or r.get("currentPrice"),
        "pe": r.get("trailing_pe"),
        "target_mean": r.get("target_mean"),
        "rating": r.get("recommendation"),
        "error": r.get("error"),
    }


def main() -> int:
    print(f"=== yfinance_prewarm @ {time.strftime('%Y-%m-%d %H:%M:%S')} ===", flush=True)
    print(f"  warmup HK={len(HK_SYMBOLS)} US={len(US_SYMBOLS)} interval={INTERVAL_SEC}s", flush=True)
    print(f"  total estimated: {(len(HK_SYMBOLS) + len(US_SYMBOLS)) * INTERVAL_SEC:.0f}s", flush=True)
    print(flush=True)

    results = []
    for sym, name in HK_SYMBOLS:
        r = warm_one(sym, name, "HK")
        results.append(r)
        flag = "✓" if r["ok"] else "✗"
        cached = "cache" if r.get("cached") else "fresh"
        extras = []
        if r.get("price"): extras.append(f"price={r['price']}")
        if r.get("pe"): extras.append(f"pe={r['pe']:.2f}")
        if r.get("target_mean"): extras.append(f"target={r['target_mean']}")
        if r.get("rating"): extras.append(f"rating={r['rating']}")
        if r.get("error"): extras.append(f"ERR={r['error'][:60]}")
        print(f"  [{flag}] {sym} {name:8s} [{cached}] {' / '.join(extras)}", flush=True)
        time.sleep(INTERVAL_SEC)

    for sym, name in US_SYMBOLS:
        r = warm_one(sym, name, "US")
        results.append(r)
        flag = "✓" if r["ok"] else "✗"
        cached = "cache" if r.get("cached") else "fresh"
        extras = []
        if r.get("price"): extras.append(f"price={r['price']}")
        if r.get("pe"): extras.append(f"pe={r['pe']:.2f}")
        if r.get("target_mean"): extras.append(f"target={r['target_mean']}")
        if r.get("error"): extras.append(f"ERR={r['error'][:60]}")
        print(f"  [{flag}] {sym} {name:8s} [{cached}] {' / '.join(extras)}", flush=True)
        time.sleep(INTERVAL_SEC)

    n_ok = sum(1 for r in results if r["ok"])
    n_cached = sum(1 for r in results if r.get("cached"))
    print(flush=True)
    print(
        f"=== summary: ok={n_ok}/{len(results)} cached={n_cached} ===",
        flush=True,
    )
    return 0 if n_ok > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
