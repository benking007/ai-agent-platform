"""qdii_us_research — QDII 重仓美股的评级 / 目标价 / 财报日（Finnhub）

QDII 整体表现高度依赖 5-10 只美股龙头。
集成进 fundamental_review 周报。

需要 FINNHUB_API_KEY 环境变量。未配置时 skip 不报错。

数据：
  - /quote                  当前股价
  - /stock/recommendation   分析师推荐
  - /stock/price-target     12 月目标价
  - /calendar/earnings      下次财报日
"""
from __future__ import annotations
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

# QDII top10 美股股票（取自 016665 / 021277 / 022184 的交集 / 高权重）
US_HOLDINGS = [
    "NVDA",   # 016665, 021277 重仓
    "AVGO",   # 016665, 021277 重仓
    "GOOGL",  # 021277, 022184 重仓
    "TSM",    # 016665, 022184 重仓
    "AAPL",   # 021277 重仓
    "MSFT",   # 021277 重仓
    "AMD",    # 022184
    "INTC",   # 022184
    "ASML",   # 022184
]


def _api_key() -> Optional[str]:
    return os.environ.get("FINNHUB_API_KEY", "").strip() or None


def _finnhub_get(path: str, params: dict, timeout: float = 8.0) -> dict:
    key = _api_key()
    if not key:
        return {"error": "FINNHUB_API_KEY not set"}
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"https://finnhub.io/api/v1{path}?{qs}&token={key}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, (dict, list)) else {"raw": str(data)[:200]}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


def get_us_summary(symbol: str) -> dict:
    """单只美股的核心信号汇总。"""
    out = {"symbol": symbol}
    if not _api_key():
        return {"symbol": symbol, "skipped": True, "reason": "FINNHUB_API_KEY not set"}

    # 当前股价
    quote = _finnhub_get("/quote", {"symbol": symbol})
    if isinstance(quote, dict) and "error" not in quote:
        out["current_price"] = quote.get("c")
        out["change_pct"] = quote.get("dp")

    time.sleep(0.5)  # Finnhub 自由层有限速

    # 分析师推荐（最新 1 期）
    rec = _finnhub_get("/stock/recommendation", {"symbol": symbol})
    if isinstance(rec, list) and rec:
        latest = rec[0]
        out["rec_strong_buy"] = latest.get("strongBuy")
        out["rec_buy"] = latest.get("buy")
        out["rec_hold"] = latest.get("hold")
        out["rec_sell"] = latest.get("sell")
        out["rec_strong_sell"] = latest.get("strongSell")
        out["rec_period"] = latest.get("period")

    time.sleep(0.5)

    # 12 个月目标价
    pt = _finnhub_get("/stock/price-target", {"symbol": symbol})
    if isinstance(pt, dict) and "error" not in pt:
        out["target_high"] = pt.get("targetHigh")
        out["target_low"] = pt.get("targetLow")
        out["target_mean"] = pt.get("targetMean")
        out["target_n_analysts"] = pt.get("numberOfAnalysts")

    time.sleep(0.5)

    # 下次财报日（近 30 天）
    from datetime import datetime, timedelta
    today = datetime.utcnow().date()
    end = today + timedelta(days=30)
    ec = _finnhub_get(
        "/calendar/earnings",
        {"symbol": symbol, "from": today.isoformat(), "to": end.isoformat()},
    )
    if isinstance(ec, dict) and ec.get("earningsCalendar"):
        ev = ec["earningsCalendar"][0]
        out["next_earnings_date"] = ev.get("date")
        out["next_earnings_hour"] = ev.get("hour")  # bmo / amc
        out["eps_estimate"] = ev.get("epsEstimate")
        out["revenue_estimate"] = ev.get("revenueEstimate")

    return out


def fetch_qdii_us_signals() -> list[dict]:
    """所有 QDII 重仓美股的信号汇总。"""
    if not _api_key():
        return [{"skipped": True, "reason": "FINNHUB_API_KEY not set; export to /root/.agim/env"}]
    out = []
    for sym in US_HOLDINGS:
        try:
            out.append(get_us_summary(sym))
        except Exception as exc:  # noqa: BLE001
            out.append({"symbol": sym, "error": str(exc)})
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        r = fetch_qdii_us_signals()
    else:
        r = get_us_summary(sys.argv[1])
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str)[:3500])
