#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""组合行业/个股暴露 + 加权估算。定时早报写 hit=true。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot


def _weights(params: dict, n: int):
    raw = params.get("weights")
    if isinstance(raw, dict):
        return None
    if isinstance(raw, list) and len(raw) == n:
        try:
            return [float(x) for x in raw]
        except (TypeError, ValueError):
            return None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="compute fund exposure map")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    funds = [f for f in (snapshot.get("funds") or []) if isinstance(f, dict)]
    print(f"compute_exposure task={args.task_id} date={args.date} n={len(funds)}", file=sys.stderr)
    try:
        from app.fund_lookthrough import (
            industry_exposure,
            port_weighted_estimate,
            stock_exposure,
        )
    except ImportError:
        from fund_lookthrough import (  # type: ignore
            industry_exposure,
            port_weighted_estimate,
            stock_exposure,
        )

    weights = _weights(params, len(funds))
    industries = industry_exposure(funds, weights)
    stocks = stock_exposure(funds, weights)
    port = port_weighted_estimate(funds, weights)
    quotes = {str(q.get("symbol")): q for q in (snapshot.get("quotes") or []) if isinstance(q, dict)}
    industry_daily = {
        str(x.get("industry")): x
        for x in (snapshot.get("industry_daily") or [])
        if isinstance(x, dict)
    }
    for item in industries:
        daily = industry_daily.get(item["industry"])
        if daily:
            item["change_pct"] = daily.get("change_pct")
        proxy = item.get("proxy")
        if proxy and proxy in quotes and item.get("change_pct") is None:
            item["change_pct"] = quotes[proxy].get("change_percent") or quotes[proxy].get("pct")
    for item in stocks:
        sym = item.get("symbol")
        if sym and sym in quotes:
            item["change_pct"] = quotes[sym].get("change_percent") or quotes[sym].get("pct")

    risks = []
    top_ind = industries[0] if industries else None
    if top_ind and float(top_ind.get("weight") or 0) >= 0.35:
        risks.append(
            {
                "level": "high",
                "kind": "industry_concentration",
                "detail": f"{top_ind['industry']} 组合权重 {top_ind.get('weight_pct')}%",
            }
        )
    stale = [f for f in funds if not f.get("holdings_asof")]
    if stale:
        risks.append(
            {
                "level": "info",
                "kind": "holdings_lag",
                "detail": f"{len(stale)} 只基金持仓披露时点缺失，按前十大估算",
            }
        )
    qdii = [f for f in funds if str(f.get("strategy") or "") == "qdii"]
    if qdii:
        risks.append(
            {
                "level": "info",
                "kind": "qdii_lag",
                "detail": f"{len(qdii)} 只 QDII，隔夜海外已收盘、A 股盘前仅昨收",
            }
        )
    emit(
        True,
        data={
            "hit": True,
            "industry_exposure": industries,
            "stock_exposure": stocks[:30],
            "port_est_pct": port.get("port_est_pct"),
            "port_estimate": port,
            "risks": risks,
            "weight_mode": port.get("weight_mode") or "equal",
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
