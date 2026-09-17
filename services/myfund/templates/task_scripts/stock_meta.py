#!/usr/bin/env python3
"""红K短波：连红K榜候选池 + 市值/上市日期核验 + 硬性剔除；stdout 单行 JSON。

与 fin-data 服务同机部署时默认 http://127.0.0.1:8000，可用 MYFUND_FIN_DATA_BASE /
FIN_DATA_BASE_URL 覆盖。
"""

from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlencode
from urllib.request import urlopen

from _common import add_common_args, emit, load_params

DEFAULT_MIN_MV_WAN = 200000.0  # 20 亿元 = 200000 万元
LIMIT_UP_PCT = 9.8


def _base_url() -> str:
    return (
        os.environ.get("MYFUND_FIN_DATA_BASE")
        or os.environ.get("FIN_DATA_BASE_URL")
        or "http://127.0.0.1:8000"
    ).rstrip("/")


def fetch_json(path: str, params: dict, timeout: float = 20.0) -> dict:
    query = urlencode({k: v for k, v in params.items() if v not in (None, "")})
    url = f"{_base_url()}{path}"
    if query:
        url += f"?{query}"
    with urlopen(url, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload if isinstance(payload, dict) else {}


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_st(name: str) -> bool:
    text = str(name or "")
    return "ST" in text.upper() or "退" in text


def _listing_days(list_date: str) -> int | None:
    try:
        listed = datetime.strptime(str(list_date), "%Y%m%d").date()
    except (TypeError, ValueError):
        return None
    return (date.today() - listed).days


def main() -> int:
    parser = argparse.ArgumentParser(description="red-K pool with market cap verification")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)

    min_consecutive = int(params.get("min_consecutive") or 2)
    limit = max(1, min(int(params.get("limit") or 30), 200))
    min_mv_wan = float(params.get("min_market_cap_wan") or DEFAULT_MIN_MV_WAN)
    min_list_days = int(params.get("min_list_days") or 60)

    try:
        top = fetch_json(
            "/api/v1/kline/top",
            {"by": "consecutive", "min_consecutive": min_consecutive, "limit": limit},
        )
    except Exception as exc:  # noqa: BLE001 - single-line script error protocol
        emit(False, error=f"kline/top 拉取失败: {exc}")
        return 1
    items = top.get("items") or []
    trade_date = str(top.get("date") or "")
    td_compact = trade_date.replace("-", "")

    def enrich(item: dict) -> dict:
        ts_code = str(item.get("ts_code") or "")
        row = {
            "code": str(item.get("code") or ""),
            "ts_code": ts_code,
            "name": str(item.get("name") or ""),
            "consecutive_red_days": item.get("consecutive_red_days"),
            "latest_close": item.get("latest_close"),
            "latest_pct_chg": item.get("latest_pct_chg"),
            "period_change_pct": item.get("period_change_pct"),
            "volume_ratio": item.get("volume_ratio"),
            "market_cap_yi": None,
            "listed_days": None,
            "list_date": "",
            "industry": "",
        }
        try:
            basic = fetch_json("/api/v1/tushare/stock/basic", {"ts_code": ts_code}, timeout=15)
            b = (basic.get("items") or [{}])[0]
            row["list_date"] = str(b.get("list_date") or "")
            row["industry"] = str(b.get("industry") or "")
            row["listed_days"] = _listing_days(row["list_date"])
        except Exception:  # noqa: BLE001 - degrade to unverified
            pass
        try:
            daily = fetch_json(
                "/api/v1/tushare/stock/daily-basic",
                {"ts_code": ts_code, "trade_date": td_compact},
                timeout=15,
            )
            d = (daily.get("items") or [{}])[0]
            mv = _num(d.get("total_mv"))
            if mv is not None:
                row["market_cap_yi"] = round(mv / 10000.0, 2)
        except Exception:  # noqa: BLE001 - degrade to unverified
            pass
        return row

    with ThreadPoolExecutor(max_workers=6) as pool:
        enriched = list(pool.map(enrich, items))

    keep, dropped = [], []
    for row in enriched:
        pct = _num(row["latest_pct_chg"])
        reason = ""
        if _is_st(row["name"]):
            reason = "风险股(ST/退)"
        elif pct is not None and pct >= LIMIT_UP_PCT:
            reason = f"今日涨停({pct}%)"
        elif pct is not None and pct <= 0:
            reason = f"今日绿盘({pct}%)"
        elif row["market_cap_yi"] is not None and row["market_cap_yi"] * 10000 < min_mv_wan:
            reason = f"市值不足20亿({row['market_cap_yi']}亿)"
        elif row["listed_days"] is not None and row["listed_days"] < min_list_days:
            reason = f"次新(上市{row['listed_days']}天)"
        if reason:
            dropped.append({**row, "drop_reason": reason})
        else:
            keep.append(row)

    emit(
        True,
        data={
            "trade_date": trade_date,
            "candidate_count": len(items),
            "pool_count": len(keep),
            "selected": keep[:8],
            "dropped": dropped,
            "coverage": {
                "market_cap_verified": sum(1 for r in enriched if r["market_cap_yi"] is not None),
                "list_date_verified": sum(1 for r in enriched if r["listed_days"] is not None),
                "total": len(enriched),
            },
            "rules": {
                "min_market_cap_wan": min_mv_wan,
                "min_list_days": min_list_days,
                "limit_up_pct": LIMIT_UP_PCT,
                "min_consecutive": min_consecutive,
            },
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
