#!/usr/bin/env python3
"""Offline import-cost examples from saved Tushare/FX/readonly CNY probes.

Calendar-date join is illustrative, NOT a synchronous executable arbitrage.
Uses real USD/CNY observations; never substitutes CNH or current FX into history.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

OZ_GRAMS = 31.1034768


def import_cost(metal: str, usd_oz: float, usdcny: float) -> float:
    if min(usd_oz, usdcny) <= 0:
        raise ValueError("prices and FX must be positive")
    if metal == "AG":
        return usd_oz * usdcny * 1000 / OZ_GRAMS * 1.13 + 300
    if metal == "AU":
        return usd_oz * usdcny / OZ_GRAMS + 2
    raise ValueError("metal must be AG or AU")


def calculate(futures: list, fx: list, cny: list, count: int = 5) -> list:
    by_cny = {str(r["obs_date"]).replace("-", ""): r for r in cny}
    output = []
    for metal, code in (("AG", "XAGUSD.FXCM"), ("AU", "XAUUSD.FXCM")):
        domestic = next(
            q["rows"]
            for q in futures
            if q["api"] == "fut_daily" and q["params"]["ts_code"] == f"{metal}.SHF"
        )
        foreign = {
            r["trade_date"]: r
            for q in fx
            if q["params"]["ts_code"] == code
            for r in q.get("rows", [])
        }
        eligible = [
            r
            for r in domestic
            if r["trade_date"] in by_cny and r["trade_date"] in foreign
        ]
        for row in sorted(eligible, key=lambda r: r["trade_date"], reverse=True)[
            :count
        ]:
            date = row["trade_date"]
            spot, rate = foreign[date], by_cny[date]
            cny_value = float(rate["value"])
            cost = import_cost(metal, spot["bid_close"], cny_value)
            output.append(
                {
                    "date": date,
                    "metal": metal,
                    "unit": "CNY/kg" if metal == "AG" else "CNY/g",
                    "domestic_close": row["close"],
                    "foreign_bid_close_usd_oz": spot["bid_close"],
                    "foreign_ask_close_usd_oz": spot["ask_close"],
                    "usdcny": cny_value,
                    "fx_collected_at": rate["collected_at"],
                    "cost_bid_basis": round(cost, 4),
                    "profit_bid_basis": round(row["close"] - cost, 4),
                    "profit_pct_bid_basis": round((row["close"] / cost - 1) * 100, 4),
                    "cost_ask_basis": round(
                        import_cost(metal, spot["ask_close"], cny_value), 4
                    ),
                    "sources": [
                        f"tushare:fut_daily:{metal}.SHF",
                        f"tushare:fx_daily:{code}:GMT",
                        f"db:cn_macro_monthly:usdcny:{rate['source']}",
                    ],
                    "alignment": "same nominal date; SHFE close / GMT FX daily / morning CNY observation are asynchronous",
                }
            )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    def read(name):
        return json.loads((args.input_dir / name).read_text())

    db = read("db_spot.json")
    rows = calculate(
        read("tushare.json")["queries"],
        read("fx_probe.json"),
        db["queries"]["cny"]["rows"],
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps({"rows": rows, "count": len(rows)}, ensure_ascii=False, indent=2)
        + "\n"
    )
    for r in rows:
        print(
            r["date"],
            r["metal"],
            r["domestic_close"],
            r["foreign_bid_close_usd_oz"],
            r["usdcny"],
            r["cost_bid_basis"],
            r["profit_bid_basis"],
        )


if __name__ == "__main__":
    main()
