#!/usr/bin/env python3
"""Read-only upstream probe; reuse fin-data credentials. No database access."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clients.tushare_client_pool import TushareSkillUnavailable, call


def probe(api: str, **params) -> dict:
    result = {"api": api, "params": params}
    try:
        frame = call(api, ttl=0, **params)
        rows = json.loads(frame.to_json(orient="records", force_ascii=False))
        result.update(
            status="available" if rows else "no_data", count=len(rows), rows=rows
        )
    except (TushareSkillUnavailable, ValueError, TypeError) as exc:
        message = str(exc)
        status = (
            "no_permission" if any(x in message for x in ("权限", "积分")) else "error"
        )
        result.update(status=status, count=0, error=message)
    print(
        json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False)
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="20260901")
    parser.add_argument("--end", default="20260910")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--fx-only",
        action="store_true",
        help="Probe FXCM metal prices and CNY/CNH instead",
    )
    args = parser.parse_args()
    queries = []
    if args.fx_only:
        for code in ("XAGUSD.FXCM", "XAUUSD.FXCM", "USDCNY.FXCM", "USDCNH.FXCM"):
            queries.append(
                probe(
                    "fx_daily", ts_code=code, start_date=args.start, end_date=args.end
                )
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(queries, ensure_ascii=False, indent=2) + "\n")
        return
    for metal in ("AG", "CU", "AU"):
        for api in ("fut_mapping", "fut_daily"):
            queries.append(
                probe(
                    api,
                    ts_code=f"{metal}.SHF",
                    start_date=args.start,
                    end_date=args.end,
                )
            )
    for metal in ("AG", "AU"):
        queries.append(
            probe("fut_holding", symbol=metal, trade_date=args.end, exchange="SHFE")
        )
        mapping = next(
            q
            for q in queries
            if q["api"] == "fut_mapping" and q["params"]["ts_code"] == f"{metal}.SHF"
        )
        if mapping.get("rows"):
            latest = max(mapping["rows"], key=lambda row: row["trade_date"])
            queries.append(
                probe(
                    "fut_holding",
                    symbol=latest["mapping_ts_code"].split(".")[0],
                    trade_date=latest["trade_date"],
                    exchange="SHFE",
                )
            )
        queries.append(
            probe(
                "fut_wsr",
                symbol=metal,
                start_date=args.start,
                end_date=args.end,
                exchange="SHFE",
            )
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {"fetched_at": datetime.now(timezone.utc).isoformat(), "queries": queries},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
