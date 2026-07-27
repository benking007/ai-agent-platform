#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fin-data paper_trade 桥接 —— stock-tracker 决策建仓 / 平仓时调用，
把持仓同步到 fin-data 后台的模拟交易表，让两边数据一致。

用法：
    # 一次性回填当前 context.md 里的所有 open 持仓
    python3 findata_paper_sync.py backfill --from data/holdings.json

    # 单笔建仓
    python3 findata_paper_sync.py buy --symbol 300552 --name 万集科技 \\
            --price 27.32 --quantity 1000 --trade-date 2026-05-06

    # 平仓
    python3 findata_paper_sync.py sell --position-id 7 --price 30.05 \\
            --reason "止盈触发"

    # 看 stock-tracker 在 paper_trade 里的当前持仓
    python3 findata_paper_sync.py status

依赖：
    - 环境变量 FIN_DATA_ADMIN_PASSWORD（写操作）
    - 环境变量 FIN_DATA_BASE_URL（默认 http://localhost:8000）
    - urllib（标准库）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib import request as _req
from urllib.error import HTTPError, URLError


STRATEGY_NAME = "stock-tracker"
STRATEGY_VERSION = "red-k-pick-v1.0"
# v2 reversal 切换（2026-06-17）：可通过 --strategy / --version 在命令行覆盖。
# DEFAULT_VIRTUAL_CAPITAL 同样可被 --capital 覆盖；reversal v2 设计本金 ¥100,000、
# 单票上限 5%（即 position_ratio=0.5 → 5,000）。
DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_VIRTUAL_CAPITAL = 1_000_000  # 100 万虚拟本金，仓位 × 本金 ÷ 价 = 股数
BEIJING_TZ = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _base_url() -> str:
    return os.environ.get("FIN_DATA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _admin_password() -> str:
    pw = os.environ.get("FIN_DATA_ADMIN_PASSWORD", "")
    if not pw:
        raise SystemExit(
            "FIN_DATA_ADMIN_PASSWORD env var is not set; needed for "
            "/paper-trade/positions/import + /close + /runs/import"
        )
    return pw


def _request(method: str, path: str, body: dict | None = None, *, auth: bool = False) -> dict:
    """Thin wrapper around urllib for JSON POST/GET against fin-data API."""
    url = f"{_base_url()}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if auth:
        headers["X-Admin-Password"] = _admin_password()

    req = _req.Request(url, data=data, method=method, headers=headers)
    try:
        with _req.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return json.loads(raw)
    except HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            payload = {"detail": str(e)}
        return {"ok": False, "http_status": e.code, **payload}
    except URLError as e:
        return {"ok": False, "error": f"network: {e.reason}"}


def shares_for_position(buy_price: float, position_ratio: float,
                        capital: int = DEFAULT_VIRTUAL_CAPITAL) -> int:
    """Translate `仓位（成）× 本金 ÷ 价` → 股数, rounded to 100s (A 股 1 手)。"""
    if buy_price <= 0:
        return 0
    raw = (position_ratio / 10.0) * capital / buy_price
    # 1 手 = 100 股，向下取整到整 100 股
    return max(int(raw // 100) * 100, 100)


def cmd_buy(args) -> int:
    """单笔建仓：POST /paper-trade/positions/import."""
    qty = args.quantity if args.quantity else shares_for_position(
        args.price, args.position_ratio, args.capital
    )
    payload = {
        "strategy_name": args.strategy or STRATEGY_NAME,
        "strategy_version": args.version or STRATEGY_VERSION,
        "trade_date": args.trade_date,
        "symbol": args.symbol,
        "stock_name": args.name,
        "buy_price": args.price,
        "quantity": qty,
        "pool_type": args.pool_type,
        "planned_hold_days": args.hold_days,
        "buy_time": args.buy_time or _now_iso(),
        "benchmark_code": args.benchmark,
    }
    if args.tier or args.theme:
        payload["signal"] = {
            "tier": args.tier,
            "theme": args.theme,
            "position_ratio": args.position_ratio,
            "stop_loss": args.stop_loss,
            "stop_profit": args.stop_profit,
        }
    print(f"→ POST /paper-trade/positions/import  qty={qty}")
    result = _request("POST", "/api/v1/paper-trade/positions/import", payload, auth=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_sell(args) -> int:
    """平仓一笔已 open 的 position：POST /paper-trade/positions/{id}/close."""
    payload = {
        "sell_price": args.price,
        "sell_time": args.sell_time or _now_iso(),
        "close_reason": args.reason,
    }
    print(f"→ POST /paper-trade/positions/{args.position_id}/close")
    result = _request(
        "POST",
        f"/api/v1/paper-trade/positions/{args.position_id}/close",
        payload,
        auth=True,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_status(args) -> int:
    """读 stock-tracker 当前在 paper_trade 中的持仓。"""
    # 列 open 持仓，符合指定 strategy_name（默认 stock-tracker）
    strategy = args.strategy or STRATEGY_NAME
    result = _request(
        "GET",
        "/api/v1/paper-trade/positions?status=open&limit=200",
    )
    items = result.get("items") or []
    mine = [it for it in items if it.get("strategy_name") == strategy]
    if not mine:
        print(f"{strategy} 当前 paper_trade 无 open 持仓（API 返回 {len(items)} 条全部 open）")
        return 0
    print(f"{strategy} open 持仓 {len(mine)} 笔：")
    for r in mine:
        print(
            f"  #{r['id']:>3}  {r['symbol']:<8} {r.get('stock_name','')!s:<10}  "
            f"buy={r.get('buy_price')}  qty={r.get('quantity')}  "
            f"latest={r.get('latest_price')}  return={r.get('latest_return_rate')}%"
        )
    return 0


def cmd_backfill(args) -> int:
    """从 holdings JSON 一次性回填多笔。

    JSON 格式：
        {
          "trade_date": "2026-05-06",
          "holdings": [
            {"symbol": "300552", "name": "万集科技", "price": 27.32,
             "position_ratio": 1.0, "tier": 1, "theme": "鸿蒙智行",
             "stop_loss": 25.95, "stop_profit": 30.05, "pool_type": "core"},
            ...
          ]
        }
    """
    src = Path(args.from_file)
    if not src.is_file():
        print(f"holdings file not found: {src}", file=sys.stderr)
        return 2
    data = json.loads(src.read_text(encoding="utf-8"))
    holdings = data.get("holdings") or []
    trade_date = args.trade_date or data.get("trade_date") or datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")

    # 先创一个 strategy_run 把这一批挂上
    run_resp = _request(
        "POST",
        "/api/v1/paper-trade/runs/import",
        {
            "strategy_name": STRATEGY_NAME,
            "strategy_version": STRATEGY_VERSION,
            "trade_date": trade_date,
            "summary": {
                "core": [{"code": h["symbol"], "name": h.get("name")} for h in holdings],
                "watch": [],
                "report_path": str(src),
                "imported": True,
                "source": "stock-tracker backfill",
            },
        },
        auth=True,
    )
    if not run_resp.get("ok"):
        print(f"run import failed: {run_resp}", file=sys.stderr)
        return 1
    run_id = run_resp["run_id"]
    print(f"created strategy_run id={run_id}")

    ok_count = 0
    skip_count = 0
    fail_count = 0
    for h in holdings:
        qty = h.get("quantity") or shares_for_position(
            float(h["price"]), float(h.get("position_ratio", 1.0)), args.capital
        )
        payload = {
            "strategy_name": STRATEGY_NAME,
            "strategy_version": STRATEGY_VERSION,
            "trade_date": trade_date,
            "symbol": h["symbol"],
            "stock_name": h.get("name") or "",
            "buy_price": float(h["price"]),
            "quantity": qty,
            "pool_type": h.get("pool_type", "core"),
            "buy_time": h.get("buy_time") or f"{trade_date}T15:00:00+08:00",
            "benchmark_code": h.get("benchmark_code", "sh000300"),
            "planned_hold_days": int(h.get("planned_hold_days", 30)),
            "run_id": run_id,
            "signal": {k: h.get(k) for k in ("tier", "theme", "position_ratio", "stop_loss", "stop_profit") if h.get(k) is not None},
        }
        resp = _request("POST", "/api/v1/paper-trade/positions/import", payload, auth=True)
        if resp.get("ok") and resp.get("created"):
            ok_count += 1
            print(f"  ✅ {h['symbol']:<8} {h.get('name','')!s:<10}  position_id={resp['position_id']}  qty={qty}")
        elif resp.get("ok") and not resp.get("created"):
            skip_count += 1
            print(f"  ⏭  {h['symbol']:<8} {h.get('name','')!s:<10}  already open (id={resp.get('position_id')})")
        else:
            fail_count += 1
            print(f"  ❌ {h['symbol']:<8} {h.get('name','')!s:<10}  {resp}")
    print(f"\nbackfill done: created={ok_count} skipped={skip_count} failed={fail_count}")
    return 0 if fail_count == 0 else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="stock-tracker → fin-data paper_trade bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # buy
    p_buy = sub.add_parser("buy", help="同步一笔建仓到 paper_trade")
    p_buy.add_argument("--strategy", default="", help=f"策略名（默认 {STRATEGY_NAME}），如 reversal")
    p_buy.add_argument("--version", default="", help=f"策略版本（默认 {STRATEGY_VERSION}），如 v2.0")
    p_buy.add_argument("--symbol", required=True, help="股票代码（300552 / 300552.SZ）")
    p_buy.add_argument("--name", required=True, help="股票名称")
    p_buy.add_argument("--price", type=float, required=True, help="买入价")
    p_buy.add_argument("--quantity", type=int, default=0, help="股数（不传则按 position-ratio + capital 折算）")
    p_buy.add_argument("--position-ratio", type=float, default=1.0, help="仓位（成），默认 1.0 成")
    p_buy.add_argument("--capital", type=int, default=DEFAULT_VIRTUAL_CAPITAL, help=f"虚拟本金，默认 {DEFAULT_VIRTUAL_CAPITAL}")
    p_buy.add_argument("--trade-date", default=datetime.now(BEIJING_TZ).strftime("%Y-%m-%d"))
    p_buy.add_argument("--buy-time", default="", help="ISO8601；不传用 now")
    p_buy.add_argument("--pool-type", default="core")
    p_buy.add_argument("--hold-days", type=int, default=30)
    p_buy.add_argument("--benchmark", default="sh000300")
    p_buy.add_argument("--tier", type=int, default=0)
    p_buy.add_argument("--theme", default="")
    p_buy.add_argument("--stop-loss", type=float, default=0.0)
    p_buy.add_argument("--stop-profit", type=float, default=0.0)
    p_buy.set_defaults(func=cmd_buy)

    # sell
    p_sell = sub.add_parser("sell", help="平仓一笔（按 position_id）")
    p_sell.add_argument("--position-id", type=int, required=True)
    p_sell.add_argument("--price", type=float, required=True, help="卖出价")
    p_sell.add_argument("--sell-time", default="")
    p_sell.add_argument("--reason", default="external close")
    p_sell.set_defaults(func=cmd_sell)

    # status
    p_status = sub.add_parser("status", help="查 stock-tracker 在 paper_trade 的 open 持仓")
    p_status.add_argument("--strategy", default="", help=f"策略名（默认 {STRATEGY_NAME}），如 reversal")
    p_status.set_defaults(func=cmd_status)

    # backfill
    p_bf = sub.add_parser("backfill", help="从 holdings JSON 一次性回填多笔")
    p_bf.add_argument("--from", dest="from_file", required=True, help="holdings JSON 路径")
    p_bf.add_argument("--trade-date", default="", help="覆盖 JSON 里的 trade_date")
    p_bf.add_argument("--capital", type=int, default=DEFAULT_VIRTUAL_CAPITAL)
    p_bf.set_defaults(func=cmd_backfill)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
