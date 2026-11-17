#!/usr/bin/env python3
"""Fetch all data selected by schema-v2 data_plan; stdout stays one-line JSON."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from _common import add_common_args, emit, load_params, load_tasksdk, normalize_security


def _symbols(params: dict) -> list[str]:
    raw = params.get("symbols")
    out: list[str] = []
    if isinstance(raw, list):
        out = [str(symbol).strip() for symbol in raw if str(symbol).strip()]
    elif isinstance(raw, str) and raw.strip():
        out = [part.strip() for part in raw.split(",") if part.strip()]
    symbol = str(params.get("symbol") or "").strip()
    if symbol and symbol not in out:
        out.insert(0, symbol)
    return out


def _watchlist_items(user_id: int) -> list[dict]:
    """Read only the current user's assets from the service database."""
    from app.db import get_conn

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT symbol, name, type, market, exchange, group_id "
            "FROM watchlist_item WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _asset_kind(item: dict) -> str:
    type_ = str(item.get("type") or "").strip().lower()
    market = str(item.get("market") or "").strip().upper()
    exchange = str(item.get("exchange") or "").strip().upper()
    if type_ == "fund":
        return "fund"
    if type_ in {"hk", "us"}:
        return type_
    if market == "HK" or exchange in {"HK", "XHKG", "SEHK"}:
        return "hk"
    if market == "US" or exchange in {"US", "NASDAQ", "NYSE", "XNAS", "XNYS"}:
        return "us"
    return "stock"


def _quote_market(item: dict, markets: dict | None = None) -> str:
    symbol = str(item.get("symbol") or "").strip()
    explicit = str((markets or {}).get(symbol) or "").strip().upper()
    if explicit in {"A", "HK", "US", "FUND"}:
        return explicit
    kind = _asset_kind(item)
    return {"hk": "HK", "us": "US", "fund": "FUND"}.get(kind, "A")


def _enrich(item, asset: dict, market: str) -> dict:
    symbol = str(asset.get("symbol") or "").strip()
    if not isinstance(item, dict):
        item = {"value": item}
    item.setdefault("symbol", symbol)
    if not item.get("name") and asset.get("name"):
        item["name"] = asset["name"]
    item.setdefault("type", str(asset.get("type") or "stock").lower())
    item.setdefault("market", market)
    if asset.get("group_id") is not None:
        item.setdefault("group_id", asset["group_id"])
    return item


def _load_task_definition() -> dict:
    task_dir = os.environ.get("MYFUND_TASK_DIR") or ""
    path = Path(task_dir) / "task.json" if task_dir else None
    if path is None or not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _data_plan(params: dict) -> dict:
    task = _load_task_definition()
    raw = os.environ.get("MYFUND_DATA_PLAN") or ""
    try:
        env_plan = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        env_plan = None
    if not isinstance(env_plan, dict) or not env_plan:
        env_plan = (
            task.get("data_plan") if isinstance(task.get("data_plan"), dict) else None
        )
    try:
        from app.data_plan import normalize_data_plan

        plan = normalize_data_plan(env_plan, task=task, params=params)
        raw_quotes = (env_plan or {}).get("quotes") or {}
        explicit_markets = raw_quotes.get("markets") or {}
        for symbol in plan["quotes"]["symbols"]:
            explicit = explicit_markets.get(symbol) or params.get("market")
            if explicit == "FUND":
                continue
            _, market = normalize_security(symbol, explicit)
            plan["quotes"]["markets"][symbol] = market
        return plan
    except ImportError:
        symbols = _symbols(params)
        return {
            "quotes": {"symbols": symbols, "markets": {}},
            "financials": False,
            "research": False,
            "news": False,
            "moneyflow": False,
            "kline": {"enabled": False, "window": "60d"},
        }


def _assets(params: dict, plan: dict) -> tuple[list[dict], bool, list[str]]:
    quote_plan = plan.get("quotes") if isinstance(plan.get("quotes"), dict) else {}
    symbols = quote_plan.get("symbols")
    if not isinstance(symbols, list):
        symbols = _symbols(params)
    symbols = [str(symbol).strip() for symbol in symbols if str(symbol).strip()]
    if symbols:
        markets = (
            quote_plan.get("markets")
            if isinstance(quote_plan.get("markets"), dict)
            else {}
        )
        return (
            [
                {
                    "symbol": symbol,
                    "type": "stock",
                    "market": normalize_security(
                        symbol, markets.get(symbol) or params.get("market")
                    )[1],
                }
                for symbol in symbols
            ],
            False,
            symbols,
        )
    try:
        user_id = int(params.get("user_id"))
    except (TypeError, ValueError) as exc:
        raise ValueError("缺少 user_id，无法读取自选股") from exc
    if user_id <= 0:
        raise ValueError("缺少 user_id，无法读取自选股")
    assets = _watchlist_items(user_id)
    if not assets:
        raise ValueError("自选股为空，未取到数据")
    return assets, True, symbols


def _window_days(plan: dict) -> int:
    kline = plan.get("kline") if isinstance(plan.get("kline"), dict) else {}
    text = str(kline.get("window") or "60d").strip().lower()
    try:
        return max(1, min(3650, int(text.removesuffix("d"))))
    except (TypeError, ValueError):
        return 60


def _write_input_files(payloads: dict[str, object], *, dry_run: bool) -> dict[str, str]:
    run_root = os.environ.get("MYFUND_RUN_WORKSPACE") or ""
    if dry_run or not run_root:
        return {}
    root = Path(run_root).expanduser().resolve()
    inputs = (root / "inputs").resolve()
    try:
        inputs.relative_to(root)
    except ValueError as exc:
        raise ValueError("运行 inputs 目录越界") from exc
    inputs.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    for category, payload in payloads.items():
        path = inputs / f"{category}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        paths[category] = str(path)
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch data_plan via tasksdk")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    plan = _data_plan(params)
    try:
        assets, watchlist_mode, symbols = _assets(params, plan)
        quote_plan = plan.get("quotes") if isinstance(plan.get("quotes"), dict) else {}
        markets = (
            quote_plan.get("markets")
            if isinstance(quote_plan.get("markets"), dict)
            else {}
        )
        print(
            f"fetch_multi task={args.task_id} date={args.date} n={len(assets)} "
            f"mode={'watchlist' if watchlist_mode else 'symbols'} dry={args.dry_run}",
            file=sys.stderr,
        )
        sdk = load_tasksdk()
        quotes: list[dict] = []
        quote_errors: list[dict] = []
        skipped: list[dict] = []
        financials: list[dict] = []
        research: list[dict] = []
        moneyflow: list[dict] = []
        klines: list[dict] = []
        data_errors: dict[str, list[dict]] = {
            "financials": [],
            "research": [],
            "moneyflow": [],
            "kline": [],
            "news": [],
        }

        for asset in assets:
            symbol = str(asset.get("symbol") or "").strip()
            if not symbol:
                skipped.append({"symbol": None, "reason": "missing_symbol"})
                continue
            kind = _asset_kind(asset)
            market = _quote_market(asset, markets)
            if kind == "fund":
                fund_fn = getattr(sdk, "fund", None)
                if not callable(fund_fn):
                    skipped.append(
                        {
                            "symbol": symbol,
                            "type": "fund",
                            "reason": "fund_api_unavailable",
                        }
                    )
                    continue
                try:
                    item = _enrich(fund_fn(nav=symbol), asset, "FUND")
                    if item.get("last") is None and item.get("nav") is not None:
                        item["last"] = item["nav"]
                    quotes.append(item)
                except Exception as exc:  # noqa: BLE001 - partial batch failure
                    quote_errors.append(
                        {
                            "symbol": symbol,
                            "type": "fund",
                            "market": "FUND",
                            "error": str(exc),
                        }
                    )
                    skipped.append(
                        {
                            "symbol": symbol,
                            "type": "fund",
                            "reason": "fund_fetch_failed",
                            "error": str(exc),
                        }
                    )
                continue

            try:
                if not watchlist_mode:
                    symbol, market = normalize_security(symbol, market)
                    kind = {"A": "stock", "HK": "hk", "US": "us"}[market]
                    asset = {**asset, "symbol": symbol, "type": kind}
                quotes.append(_enrich(sdk.quote(symbol, market=market), asset, market))
            except Exception as exc:  # noqa: BLE001 - partial batch failure
                quote_errors.append(
                    {
                        "symbol": symbol,
                        "type": kind,
                        "market": market,
                        "error": str(exc),
                    }
                )

            calls = (
                (
                    "financials",
                    bool(plan.get("financials")),
                    "fundamentals",
                    financials,
                ),
                (
                    "research",
                    bool(plan.get("research")) and market == "A",
                    "research",
                    research,
                ),
                (
                    "moneyflow",
                    bool(plan.get("moneyflow")) and market == "A",
                    "money_flow",
                    moneyflow,
                ),
            )
            for category, enabled, function_name, output in calls:
                if not enabled:
                    continue
                function = getattr(sdk, function_name, None)
                if not callable(function):
                    data_errors[category].append(
                        {
                            "symbol": symbol,
                            "market": market,
                            "error": f"tasksdk.{function_name} 不可用",
                        }
                    )
                    continue
                try:
                    if category == "financials":
                        value = function(symbol, market=market)
                    else:
                        value = function(symbol)
                    output.append({"symbol": symbol, "market": market, "data": value})
                except Exception as exc:  # noqa: BLE001 - optional category failure
                    data_errors[category].append(
                        {"symbol": symbol, "market": market, "error": str(exc)}
                    )

            kline_plan = (
                plan.get("kline") if isinstance(plan.get("kline"), dict) else {}
            )
            if bool(kline_plan.get("enabled")):
                kline_fn = getattr(sdk, "kline", None)
                if not callable(kline_fn):
                    data_errors["kline"].append(
                        {
                            "symbol": symbol,
                            "market": market,
                            "error": "tasksdk.kline 不可用",
                        }
                    )
                else:
                    try:
                        rows = kline_fn(symbol, market=market, days=_window_days(plan))
                        klines.append(
                            {
                                "symbol": symbol,
                                "market": market,
                                "window": kline_plan.get("window") or "60d",
                                "records": rows,
                            }
                        )
                    except Exception as exc:  # noqa: BLE001 - optional category failure
                        data_errors["kline"].append(
                            {"symbol": symbol, "market": market, "error": str(exc)}
                        )

        news: dict = {}
        if bool(plan.get("news")):
            news_fn = getattr(sdk, "news", None)
            if callable(news_fn):
                try:
                    news = news_fn(page_size=20)
                except Exception as exc:  # noqa: BLE001 - optional category failure
                    data_errors["news"].append({"error": str(exc)})
            else:
                data_errors["news"].append({"error": "tasksdk.news 不可用"})

        fatal_errors = [error for error in quote_errors if error.get("type") != "fund"]
        if not quotes and fatal_errors:
            emit(False, error=str(fatal_errors[0].get("error") or "fetch_multi 失败"))
            return 1

        payloads: dict[str, object] = {
            "quotes": {"quotes": quotes, "errors": quote_errors, "skipped": skipped},
        }
        if plan.get("financials"):
            payloads["financials"] = {
                "items": financials,
                "errors": data_errors["financials"],
            }
        if plan.get("research"):
            payloads["research"] = {
                "items": research,
                "errors": data_errors["research"],
            }
        if plan.get("news"):
            payloads["news"] = {"data": news, "errors": data_errors["news"]}
        if plan.get("moneyflow"):
            payloads["moneyflow"] = {
                "items": moneyflow,
                "errors": data_errors["moneyflow"],
            }
        if isinstance(plan.get("kline"), dict) and plan["kline"].get("enabled"):
            payloads["kline"] = {"items": klines, "errors": data_errors["kline"]}
        files = _write_input_files(payloads, dry_run=args.dry_run)

        first = quotes[0] if quotes else {}
        data = {
            "data_plan": plan,
            "files": files,
            "quotes": quotes,
            "financials": financials,
            "research": research,
            "news": news,
            "moneyflow": moneyflow,
            "kline": klines,
            "errors": quote_errors,
            "data_errors": data_errors,
            "skipped": skipped,
            "mode": "watchlist" if watchlist_mode else "symbols",
            "symbol": first.get("symbol") or (symbols[0] if symbols else None),
            "last": first.get("last"),
        }
        emit(True, data=data)
        return 0
    except Exception as exc:  # noqa: BLE001 - stdout contract requires one JSON error
        emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
