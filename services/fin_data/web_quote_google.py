#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web_quote_google — Google Finance scrape（curl_cffi 模拟 Chrome120 TLS 指纹）。

作为 yfinance 的 secondary fallback。Google Finance 数据偏精简但更新及时（15min 延迟）、
**没有像 Yahoo 那么严格的非官方 API 限频**，适合做"yfinance 在熔断时的兜底"。

字段对比：

| 字段 | Google Finance | yfinance |
|---|---|---|
| 当前价 / 前收 | ✅ | ✅ |
| PE-TTM | ✅ | ✅ |
| EPS | ✅ | ✅ |
| 52 周高低 | ✅（Year range） | ✅ |
| 市值 | ✅ | ✅ |
| 平均成交量 | ✅ | - |
| 股息率 | ✅ | ✅ |
| Net income | ✅ | - |
| **目标价（target_mean）** | ❌ | ✅ |
| **分析师评级（buy/hold/sell）** | ❌ | ✅ |
| **前向 PE / EPS** | ❌ | ✅ |
| **beta** | ❌ | ✅ |

所以**长期价值分析（目标价+评级+前向 PE）依然首选 yfinance**，Google Finance 是兜底。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

try:
    from curl_cffi import requests as _curl_requests
    HAS_CURL_CFFI = True
except Exception:  # noqa: BLE001
    _curl_requests = None  # type: ignore[assignment]
    HAS_CURL_CFFI = False


GOOGLE_FINANCE_BASE = "https://www.google.com/finance/quote/{symbol}"

# Google 字段 label → 我们的统一字段名
LABEL_MAP = {
    "Previous close": "prev_close_raw",
    "Day range": "day_range_raw",
    "Year range": "year_range_raw",
    "Market cap": "market_cap_raw",
    "Avg Volume": "avg_volume_raw",
    "P/E ratio": "trailing_pe",
    "Dividend yield": "dividend_yield_raw",
    "Primary exchange": "primary_exchange",
    "Net income": "net_income_raw",
    "EPS": "trailing_eps_raw",
    "Revenue": "revenue_raw",
}


def to_google_symbol(symbol: str, market: str = "auto") -> str:
    """归一化到 Google Finance 格式：XXXX:HKG / AAPL:NASDAQ。

    HK: 1357 / 01357 / 1357.HK → 1357:HKG （Google 不要前导 0）
    US: AAPL → AAPL:NASDAQ（默认；NYSE 标的需 caller 显式传 market='US_NYSE' — 简化版只 default NASDAQ）
    """
    s = (symbol or "").strip().upper()
    if not s:
        raise ValueError("empty symbol")
    market_norm = (market or "auto").upper()
    if market_norm == "AUTO":
        if s.replace(".HK", "").isdigit():
            market_norm = "HK"
        else:
            market_norm = "US"
    if market_norm == "HK":
        # Google Finance HK 需要至少 4 位数字（腾讯=0700，不是 700）
        core = s.replace(".HK", "")
        # 去掉超出 4 位的前导 0（00700 → 0700），不足 4 位左侧补 0（700 → 0700）
        core = core.lstrip("0") or "0"
        if len(core) < 4:
            core = core.zfill(4)
        return f"{core}:HKG"
    if market_norm == "US" or market_norm == "US_NASDAQ":
        return f"{s.split('.', 1)[0]}:NASDAQ"
    if market_norm == "US_NYSE":
        return f"{s.split('.', 1)[0]}:NYSE"
    return s


def _parse_label_value(html: str, label: str) -> Optional[str]:
    """提取 Google Finance 页面上 label 对应的 value 文本。

    页面结构：<div>LABEL</div>...<div>VALUE</div>，中间隔多层 class。
    """
    # 在 label 出现处往后找下一个 ">非空字符<" pattern
    idx = html.find(label)
    if idx < 0:
        return None
    # 在 label 后 600 字内找下一个 > <内容> < 闭合标签
    tail = html[idx + len(label): idx + len(label) + 1000]
    m = re.search(r'>([\$HK A-Z0-9.,%\-/\s]{1,60})<', tail)
    if m:
        return m.group(1).strip()
    return None


def _norm_number(s: Optional[str]) -> Optional[float]:
    """从 '4.68' / 'HK$4.68' / '$295.63' 等抽数字。"""
    if s is None:
        return None
    m = re.search(r'-?[0-9]+(?:\.[0-9]+)?', s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _norm_mcap(s: Optional[str]) -> Optional[int]:
    """'21.11B HKD' → 21110000000 (int) ; '4.34T USD' → 4340000000000。"""
    if not s:
        return None
    m = re.search(r'([0-9.]+)([TMBK])', s.upper())
    if not m:
        return None
    base = float(m.group(1))
    mult = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[m.group(2)]
    return int(base * mult)


def _norm_pct(s: Optional[str]) -> Optional[float]:
    """'2.05%' → 0.0205。"""
    if not s:
        return None
    m = re.search(r'([0-9.]+)', s)
    if not m:
        return None
    return round(float(m.group(1)) / 100.0, 6)


def _norm_range(s: Optional[str]) -> tuple[Optional[float], Optional[float]]:
    """'$4.10 - $12.56' / 'HK$4.45 - HK$4.81' → (low, high)。"""
    if not s:
        return None, None
    nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", s)
    if len(nums) >= 2:
        try:
            return float(nums[0]), float(nums[1])
        except ValueError:
            return None, None
    return None, None


def fetch_from_google_finance(symbol: str, market: str = "auto", timeout: float = 12.0) -> Dict[str, Any]:
    """从 Google Finance 抓取股票综合数据。

    返回 success / price / prev_close / pe / eps / week52_high/low / market_cap / dividend_yield 等。
    不需缓存（caller 应在 web_quote_yf 层做缓存）。
    """
    if not HAS_CURL_CFFI:
        return {
            "success": False,
            "error": "curl_cffi_not_installed",
            "_hint": "pip install curl_cffi",
        }

    try:
        g_sym = to_google_symbol(symbol, market)
    except Exception as exc:
        return {"success": False, "error": f"bad_symbol: {exc}"}

    url = GOOGLE_FINANCE_BASE.format(symbol=g_sym)
    try:
        r = _curl_requests.get(url, impersonate="chrome120", timeout=timeout)
    except Exception as exc:
        return {"success": False, "error": f"upstream: {type(exc).__name__}: {str(exc)[:200]}"}

    if r.status_code != 200:
        return {
            "success": False,
            "symbol": g_sym,
            "error": f"http_{r.status_code}",
        }

    html = r.text

    # data-last-price + currency 在 HTML 顶部
    out: Dict[str, Any] = {
        "success": True,
        "symbol": g_sym,
        "source": "google_finance",
    }

    # 当前价：anchor 在独有 class N6SYTe（避免抓到指数对比值）
    m = re.search(
        r'class="N6SYTe"[^>]*>\s*<span\s+jsname="Pdsbrc"[^>]*>\s*<span>([^<]+)</span>',
        html,
    )
    if m:
        out["price"] = _norm_number(m.group(1))
        out["price_raw"] = m.group(1).strip()
        # 货币从 price prefix 推
        prefix_map = {"HK$": "HKD", "$": "USD", "€": "EUR", "￥": "CNY", "£": "GBP"}
        for pfx, ccy in prefix_map.items():
            if m.group(1).strip().startswith(pfx):
                out["currency"] = ccy
                break

    # 从 AF_initDataCallback JSON 抽 prev_close / change_pct（更精确，不依赖 div label）
    af = re.search(r'\["' + re.escape(g_sym.split(":")[0]) + r'","[^"]+"\][^\]]*\[([0-9.\-]+),([0-9.\-]+),([0-9.\-]+),[0-9,]+\],null,([0-9.\-]+)', html)
    if af:
        try:
            out["price_json"] = float(af.group(1))
            out["change_abs"] = round(float(af.group(2)), 4)
            # AF JSON 的 change ratio 已是 % 数字（如 1.3889 = 1.39%），不再 ×100
            out["change_pct"] = round(float(af.group(3)), 4)
            out["prev_close"] = round(float(af.group(4)), 4)
        except ValueError:
            pass

    # name / longname：<title>
    m = re.search(r"<title>([^|<]+?)\s*Stock Price", html)
    if m:
        out["longname"] = m.group(1).strip().replace("&amp;", "&")

    # 逐字段提取
    raw_fields: Dict[str, Optional[str]] = {}
    for label, our_key in LABEL_MAP.items():
        raw_fields[our_key] = _parse_label_value(html, label)

    # 规整化
    out["prev_close"] = _norm_number(raw_fields.get("prev_close_raw"))
    out["trailing_pe"] = _norm_number(raw_fields.get("trailing_pe"))
    out["trailing_eps"] = _norm_number(raw_fields.get("trailing_eps_raw"))
    out["dividend_yield"] = _norm_pct(raw_fields.get("dividend_yield_raw"))
    out["market_cap"] = _norm_mcap(raw_fields.get("market_cap_raw"))
    out["avg_volume"] = _norm_mcap(raw_fields.get("avg_volume_raw"))  # 也是 M/B 缩写
    out["net_income"] = _norm_mcap(raw_fields.get("net_income_raw"))
    out["revenue"] = _norm_mcap(raw_fields.get("revenue_raw"))
    out["primary_exchange"] = raw_fields.get("primary_exchange")

    # 范围
    day_low, day_high = _norm_range(raw_fields.get("day_range_raw"))
    out["day_low"] = day_low
    out["day_high"] = day_high
    week52_low, week52_high = _norm_range(raw_fields.get("year_range_raw"))
    out["week52_low"] = week52_low
    out["week52_high"] = week52_high

    # change_pct 自算
    if out.get("price") and out.get("prev_close"):
        try:
            out["change_pct"] = round(
                (out["price"] - out["prev_close"]) / out["prev_close"] * 100, 4
            )
        except Exception:
            out["change_pct"] = None

    # 标记 Google Finance 没有的字段（提醒 caller fallback 到 yfinance 拿）
    out["_missing_fields"] = [
        "forward_pe",
        "eps_forward",
        "target_mean",
        "target_low",
        "target_high",
        "n_analysts",
        "recommendation",
        "beta",
    ]

    return out


__all__ = ["fetch_from_google_finance", "to_google_symbol", "HAS_CURL_CFFI"]
