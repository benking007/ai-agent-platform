#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 snapshot.funds 补穿透档案（iFund + tushare）。stdout 单行 JSON。"""
from __future__ import annotations

import argparse
import sys

from _common import add_common_args, emit, load_params, load_snapshot


def _codes(params: dict, snapshot: dict) -> list[dict]:
    funds = snapshot.get("funds")
    if isinstance(funds, list) and funds:
        out = []
        for item in funds:
            if isinstance(item, dict) and item.get("code"):
                out.append({"code": str(item["code"]), "name": str(item.get("name") or "")})
            elif isinstance(item, str) and item.strip():
                out.append({"code": item.strip(), "name": ""})
        if out:
            return out
    raw = params.get("codes") or params.get("symbols") or []
    if isinstance(raw, str):
        raw = [p.strip() for p in raw.split(",") if p.strip()]
    return [{"code": str(c), "name": ""} for c in raw if str(c).strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch fund lookthrough profiles")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    funds = _codes(params, snapshot)
    full = bool(params.get("full_holdings"))
    print(
        f"fetch_fund_profiles task={args.task_id} date={args.date} n={len(funds)} full={full}",
        file=sys.stderr,
    )
    if args.dry_run:
        emit(True, data={"funds": funds, "dry_run": True})
        return 0
    try:
        from app.fund_lookthrough import load_profile
    except ImportError:
        from fund_lookthrough import load_profile  # type: ignore

    profiles = []
    errors = []
    for item in funds:
        code = item["code"]
        try:
            profile = load_profile(code, full_holdings=full, with_estimate=True)
            if item.get("name") and not profile.get("name"):
                profile["name"] = item["name"]
            profiles.append(profile)
        except Exception as exc:  # noqa: BLE001
            errors.append({"code": code, "error": str(exc)})
            print(f"profile skip {code}: {exc}", file=sys.stderr)
    emit(True, data={"funds": profiles, "errors": errors, "count": len(profiles)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
