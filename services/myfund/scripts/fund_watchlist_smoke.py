#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实基金净值估算 + 收益率冒烟。对 iFund :8003 / fin-data :8000 只读。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.fund_estimate import estimate, load_nav_history  # noqa: E402

FUNDS = [
    ("000001", "华夏成长", "equity"),
    ("000051", "华夏沪深300ETF联接A", "passive"),
    ("161725", "招商中证白酒指数(LOF)A", "sector"),
    ("000015", "华夏纯债债券A", "bond"),
    ("000198", "天弘余额宝货币", "money"),
    ("000041", "华夏全球股票(QDII)", "qdii"),
    ("000216", "华安黄金ETF联接A", "gold"),
    ("002076", "浙商中证500增强A", "enhanced"),
]


async def run_one(code: str, label: str, expect: str) -> dict:
    nav = await load_nav_history(code)
    est = await estimate(code)
    row = {
        "code": code,
        "label": label,
        "expect": expect,
        "strategy": est.get("strategy"),
        "name": est.get("name") or nav.get("name") or label,
        "nav": nav.get("nav"),
        "nav_date": nav.get("nav_date"),
        "change_pct": nav.get("change_pct"),
        "est_nav": est.get("est_nav"),
        "est_change_pct": est.get("est_change_pct"),
        "est_time": est.get("est_time"),
        "ret_3m": nav.get("ret_3m"),
        "ret_6m": nav.get("ret_6m"),
        "ret_12m": nav.get("ret_12m"),
        "confidence": est.get("confidence"),
        "error": est.get("error"),
        "breakdown": est.get("breakdown"),
    }
    return row


def _fmt(v, digits=4):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


async def main() -> int:
    rows = []
    for code, label, expect in FUNDS:
        try:
            row = await run_one(code, label, expect)
        except Exception as exc:  # noqa: BLE001
            row = {
                "code": code,
                "label": label,
                "expect": expect,
                "strategy": None,
                "est_change_pct": None,
                "error": str(exc),
            }
        rows.append(row)
        print(
            f"{code} {row.get('name') or label}  "
            f"strategy={row.get('strategy')} (expect {expect})  "
            f"est_change_pct={_fmt(row.get('est_change_pct'))}  "
            f"nav={_fmt(row.get('nav'))}@{row.get('nav_date') or '—'}  "
            f"ret3m={_fmt(row.get('ret_3m'))} ret6m={_fmt(row.get('ret_6m'))} "
            f"ret12m={_fmt(row.get('ret_12m'))}  "
            f"err={row.get('error') or '—'}"
        )
        if row.get("breakdown"):
            print("  breakdown", json.dumps(row["breakdown"], ensure_ascii=False))

    ok = sum(1 for r in rows if r.get("est_change_pct") is not None)
    print("----")
    print(f"funds: {len(rows)}, with_estimate: {ok}")
    return 0 if ok >= 5 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
