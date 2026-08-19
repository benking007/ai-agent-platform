#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wednesday red-K short-wave picker and paper-trade buyer."""

from __future__ import annotations

import argparse
import os
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

try:
    from .common import (
        BASE_SLOT_AMOUNT,
        BENCHMARK_CODE,
        HALF_POSITION_PREFIXES,
        STRATEGY_NAME,
        STRATEGY_VERSION,
        TARGET_BUY_COUNT,
        api_failed,
        date_from_yyyymmdd,
        dispatch_markdown,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        items_from,
        list_open_positions,
        log,
        normalize_code,
        now_iso,
        parse_float,
        print_json,
        request_json,
        to_ts_code,
        today_str,
        yyyymmdd,
    )
except ImportError:
    from common import (
        BASE_SLOT_AMOUNT,
        BENCHMARK_CODE,
        HALF_POSITION_PREFIXES,
        STRATEGY_NAME,
        STRATEGY_VERSION,
        TARGET_BUY_COUNT,
        api_failed,
        date_from_yyyymmdd,
        dispatch_markdown,
        fail,
        fetch_realtime_quotes,
        is_dry_run,
        items_from,
        list_open_positions,
        log,
        normalize_code,
        now_iso,
        parse_float,
        print_json,
        request_json,
        to_ts_code,
        today_str,
        yyyymmdd,
    )


# /api/v1/kline/top is backed by completed daily bars. During Wednesday's
# intraday run, use the latest completed daily 2-red-day streak and count the
# current session only when its realtime quote is strictly positive. This is
# the explicit intraday substitute for the original completed-daily 3-red-day
# signal; the report records the signal date so stale data is visible.
DAILY_MIN_CONSECUTIVE = 2
KLINE_LIMIT = 20
MIN_MARKET_CAP_WAN = 200000.0  # Tushare total_mv unit is 10k CNY: 200000 = RMB 2bn.
MIN_LIST_DAYS = 60
LIMIT_UP_PCT = 9.8


def _candidate_code(item: dict[str, Any]) -> str:
    return normalize_code(item.get("code") or item.get("ts_code"))


def _name_is_st(name: str) -> bool:
    return "ST" in str(name or "").upper() or "退" in str(name or "")


def fetch_kline_candidates() -> tuple[str, list[dict[str, Any]]]:
    payload = request_json(
        "GET",
        "/api/v1/kline/top",
        params={
            "by": "consecutive",
            "min_consecutive": DAILY_MIN_CONSECUTIVE,
            "limit": KLINE_LIMIT,
        },
        timeout=30,
    )
    if api_failed(payload):
        return "", []
    return str(payload.get("date") or today_str()), items_from(payload)


def fetch_st_set(trade_date: str) -> set[str]:
    payload = request_json(
        "GET",
        "/api/v1/tushare/stock/st-list",
        params={"trade_date": yyyymmdd(trade_date), "limit": 2000},
        timeout=30,
    )
    if api_failed(payload):
        log(f"ST list unavailable for {trade_date}; falling back to name-based ST filter", "WARN")
        return set()
    return {normalize_code(row.get("ts_code") or row.get("code")) for row in items_from(payload)}


def fetch_stock_basic(ts_code: str) -> dict[str, Any] | None:
    payload = request_json(
        "GET",
        "/api/v1/tushare/stock/basic",
        params={"ts_code": ts_code, "list_status": "L", "limit": 1},
        timeout=30,
    )
    if api_failed(payload):
        return None
    rows = items_from(payload)
    return rows[0] if rows else None


def fetch_daily_basic(ts_code: str, trade_date: str) -> dict[str, Any] | None:
    params = {"ts_code": ts_code, "trade_date": yyyymmdd(trade_date), "limit": 1}
    payload = request_json("GET", "/api/v1/tushare/stock/daily-basic", params=params, timeout=30)
    rows = items_from(payload) if not api_failed(payload) else []
    if rows:
        return rows[0]

    dt = datetime.strptime(trade_date, "%Y-%m-%d")
    start_date = (dt - timedelta(days=20)).strftime("%Y%m%d")
    payload = request_json(
        "GET",
        "/api/v1/tushare/stock/daily-basic",
        params={
            "ts_code": ts_code,
            "start_date": start_date,
            "end_date": yyyymmdd(trade_date),
            "limit": 10,
        },
        timeout=30,
    )
    rows = items_from(payload) if not api_failed(payload) else []
    rows.sort(key=lambda x: str(x.get("trade_date") or ""), reverse=True)
    return rows[0] if rows else None


def listing_age_days(list_date: Any, trade_date: str) -> int | None:
    listed = date_from_yyyymmdd(list_date)
    if listed is None:
        return None
    target = datetime.strptime(trade_date, "%Y-%m-%d")
    return (target.date() - listed.date()).days


def enrich_and_filter(
    item: dict[str, Any],
    *,
    trade_date: str,
    st_set: set[str],
    open_symbols: set[str],
    stats: Counter,
) -> dict[str, Any] | None:
    code = _candidate_code(item)
    if not code:
        stats["bad_code"] += 1
        return None
    if code in open_symbols:
        stats["already_open"] += 1
        log(f"skip {code}: already has open paper position")
        return None

    if code.startswith(("300", "688")):
        stats["创业板/科创板排除"] += 1
        log(f"skip {code}: 创业板/科创板排除")
        return None

    kline_name = str(item.get("name") or "")
    if code in st_set or _name_is_st(kline_name):
        stats["st"] += 1
        log(f"skip {code}: ST filter")
        return None

    latest_pct = parse_float(item.get("latest_pct_chg"), 0.0) or 0.0
    if latest_pct >= LIMIT_UP_PCT:
        stats["limit_up"] += 1
        log(f"skip {code}: latest_pct_chg={latest_pct:.2f}% >= {LIMIT_UP_PCT}%")
        return None

    ts_code = str(item.get("ts_code") or to_ts_code(code))
    basic = fetch_stock_basic(ts_code)
    if not basic:
        stats["missing_basic"] += 1
        log(f"skip {code}: stock basic unavailable", "WARN")
        return None

    name = str(basic.get("name") or kline_name or code)
    if _name_is_st(name):
        stats["st"] += 1
        log(f"skip {code}: ST name={name}")
        return None

    age = listing_age_days(basic.get("list_date"), trade_date)
    if age is None:
        stats["missing_list_date"] += 1
        log(f"skip {code}: missing list_date", "WARN")
        return None
    if age < MIN_LIST_DAYS:
        stats["new_stock"] += 1
        log(f"skip {code}: listed {age} days < {MIN_LIST_DAYS}")
        return None

    daily = fetch_daily_basic(ts_code, trade_date)
    total_mv = parse_float((daily or {}).get("total_mv"))
    if total_mv is None:
        stats["missing_market_cap"] += 1
        log(f"skip {code}: missing total_mv", "WARN")
        return None
    if total_mv < MIN_MARKET_CAP_WAN:
        stats["small_market_cap"] += 1
        log(f"skip {code}: total_mv={total_mv:.0f}万 < {MIN_MARKET_CAP_WAN:.0f}万")
        return None

    # 300/688 已在选股过滤阶段排除，半仓逻辑为历史兼容保留。
    half_position = code.startswith(HALF_POSITION_PREFIXES)
    budget = BASE_SLOT_AMOUNT / 2 if half_position else BASE_SLOT_AMOUNT
    return {
        "code": code,
        "ts_code": ts_code,
        "name": name,
        "industry": basic.get("industry") or "",
        "market": basic.get("market") or "",
        "list_date": basic.get("list_date"),
        "listed_days": age,
        "market_cap_wan": total_mv,
        "market_cap_yi": round(total_mv / 10000.0, 2),
        "latest_close": parse_float(item.get("latest_close")),
        "latest_pct_chg": latest_pct,
        "consecutive_red_days": item.get("consecutive_red_days"),
        "red_days_in_period": item.get("red_days_in_period"),
        "period_change_pct": item.get("period_change_pct"),
        "half_position": half_position,
        "budget": round(budget, 2),
        "raw_kline": item,
    }


def build_buy_plan(candidates: list[dict[str, Any]], quotes: dict[str, dict[str, Any]], stats: Counter) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    for rank, item in enumerate(candidates, 1):
        code = item["code"]
        quote = quotes.get(code)
        if not quote:
            stats["missing_quote"] += 1
            log(f"skip {code}: realtime quote unavailable", "WARN")
            continue
        pct = quote.get("pct_chg")
        if pct is None or pct <= 0:
            stats["not_positive_intraday"] += 1
            log(f"skip {code}: intraday pct_chg={pct!r} is not > 0")
            continue
        if pct >= LIMIT_UP_PCT:
            stats["limit_up_at_buy"] += 1
            log(f"skip {code}: realtime pct_chg={pct:.2f}% >= {LIMIT_UP_PCT}%")
            continue
        price = float(quote["price"])
        quantity = int(float(item["budget"]) // price)
        if quantity <= 0:
            stats["budget_too_small"] += 1
            log(f"skip {code}: budget={item['budget']:.2f} price={price:.2f} -> qty=0")
            continue
        buy = dict(item)
        buy.update(
            {
                "pick_rank": rank,
                "buy_price": round(price, 4),
                "quantity": quantity,
                "buy_amount": round(quantity * price, 2),
                "quote_pct_chg": pct,
                "quote_time": quote.get("trade_time"),
            }
        )
        plan.append(buy)
        if len(plan) >= TARGET_BUY_COUNT:
            break
    return plan


def render_buy_markdown(
    *,
    trade_date: str,
    signal_date: str,
    buy_plan: list[dict[str, Any]],
) -> str:
    total_budget = sum(float(item.get("budget") or 0) for item in buy_plan)
    total_amount = sum(float(item.get("buy_amount") or 0) for item in buy_plan)
    lines = [
        "# 红K短波策略：周三盘中选股建仓",
        "",
        f"- 交易日：{trade_date}",
        f"- 日线红K信号日期：{signal_date}",
        "- 盘中口径：最新日线连续红K≥2，且当前实时涨跌幅>0，作为盘中第3根红K的确认",
        f"- 建仓数量：{len(buy_plan)} 只；预算合计：{total_budget:.2f} 元；预计买入金额：{total_amount:.2f} 元",
        "",
        "|代码|名称|行业|买入价|数量|预算|买入金额|仓位|",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for item in buy_plan:
        position_label = "板块半仓" if item.get("half_position") else "标准仓"
        lines.append(
            "| {code} | {name} | {industry} | {price:.4f} | {quantity} | {budget:.2f} | {amount:.2f} | {position} |".format(
                code=item.get("code") or "",
                name=item.get("name") or "",
                industry=item.get("industry") or "—",
                price=float(item.get("buy_price") or 0),
                quantity=int(item.get("quantity") or 0),
                budget=float(item.get("budget") or 0),
                amount=float(item.get("buy_amount") or 0),
                position=position_label,
            )
        )
    return "\n".join(lines) + "\n"


def import_run(
    trade_date: str,
    signal_date: str,
    selected: list[dict[str, Any]],
    stats: Counter,
    dry_run: bool,
) -> int | None:
    summary = {
        "core": selected,
        "watch": [],
        "report_path": None,
        "imported": True,
        "source": "strategies/redk/weekly_pick_and_buy.py",
        "filters": {
            "daily_min_consecutive": DAILY_MIN_CONSECUTIVE,
            "intraday_confirmation": "realtime pct_chg > 0",
            "exclude_limit_up_pct": LIMIT_UP_PCT,
            "min_market_cap_wan": MIN_MARKET_CAP_WAN,
            "min_list_days": MIN_LIST_DAYS,
        },
        "skip_stats": dict(stats),
        "kline_signal_date": signal_date,
    }
    if dry_run:
        log(f"DRY-RUN would import strategy run for {trade_date} with {len(selected)} buys")
        return None
    payload = {
        "strategy_name": STRATEGY_NAME,
        "strategy_version": STRATEGY_VERSION,
        "trade_date": trade_date,
        "summary": summary,
    }
    resp = request_json("POST", "/api/v1/paper-trade/runs/import", body=payload, admin=True, timeout=30)
    if api_failed(resp) or not resp.get("ok"):
        log(f"import run failed: {resp}", "ERROR")
        return None
    return int(resp["run_id"])


def import_positions(trade_date: str, run_id: int | None, selected: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    created = 0
    skipped = 0
    failed = 0
    results: list[dict[str, Any]] = []

    for item in selected:
        payload = {
            "strategy_name": STRATEGY_NAME,
            "strategy_version": STRATEGY_VERSION,
            "trade_date": trade_date,
            "symbol": item["code"],
            "stock_name": item["name"],
            "buy_price": item["buy_price"],
            "quantity": item["quantity"],
            "pool_type": "redk_top",
            "buy_time": item.get("quote_time") or now_iso(),
            "benchmark_code": BENCHMARK_CODE,
            "planned_hold_days": 3,
            "signal": {
                "strategy": STRATEGY_NAME,
                "pick_rank": item["pick_rank"],
                "consecutive_red_days": item.get("consecutive_red_days"),
                "daily_kline_date": item.get("kline_date"),
                "red_days_in_period": item.get("red_days_in_period"),
                "period_change_pct": item.get("period_change_pct"),
                "latest_pct_chg": item.get("latest_pct_chg"),
                "market_cap_yi": item.get("market_cap_yi"),
                "industry": item.get("industry"),
                "half_position": item.get("half_position"),
                "tp1_done": False,
            },
            "run_id": run_id,
        }
        if dry_run:
            log(
                "DRY-RUN would buy "
                f"{item['code']} {item['name']} qty={item['quantity']} "
                f"price={item['buy_price']:.4f} amount={item['buy_amount']:.2f}"
            )
            results.append({"dry_run": True, "payload": payload})
            continue

        resp = request_json("POST", "/api/v1/paper-trade/positions/import", body=payload, admin=True, timeout=30)
        results.append({"code": item["code"], "response": resp})
        if resp.get("ok") and resp.get("created"):
            created += 1
            log(f"bought {item['code']} {item['name']} position_id={resp.get('position_id')}")
        elif resp.get("ok"):
            skipped += 1
            log(f"skip import {item['code']}: {resp}")
        else:
            failed += 1
            log(f"failed import {item['code']}: {resp}", "ERROR")
    return {"created": created, "skipped": skipped, "failed": failed, "results": results}


def run(args: argparse.Namespace) -> int:
    if args.base_url:
        os.environ["FIN_DATA_BASE_URL"] = args.base_url
    dry_run = is_dry_run(args.dry_run)
    log(f"weekly pick start dry_run={dry_run}")

    signal_date, kline_items = fetch_kline_candidates()
    if args.date:
        trade_date = args.date
    else:
        trade_date = today_str()
    if not kline_items:
        return fail("no kline candidates returned")
    if signal_date != trade_date:
        log(
            f"daily kline signal date={signal_date} differs from intraday trade date={trade_date}; "
            "using latest completed daily data plus realtime confirmation",
            "WARN",
        )

    open_symbols = {normalize_code(p.get("symbol")) for p in list_open_positions()}
    st_set = fetch_st_set(trade_date)
    stats: Counter = Counter()
    filtered: list[dict[str, Any]] = []
    for item in kline_items:
        enriched = enrich_and_filter(
            item,
            trade_date=trade_date,
            st_set=st_set,
            open_symbols=open_symbols,
            stats=stats,
        )
        if enriched:
            enriched["kline_date"] = signal_date
            filtered.append(enriched)

    quotes = fetch_realtime_quotes([x["code"] for x in filtered])
    buy_plan = build_buy_plan(filtered, quotes, stats)
    run_id = import_run(trade_date, signal_date, buy_plan, stats, dry_run) if buy_plan else None
    if buy_plan and not dry_run and run_id is None:
        summary = {
            "ok": False,
            "dry_run": dry_run,
            "trade_date": trade_date,
            "buy_count": len(buy_plan),
            "error": "import_run_failed",
            "skip_stats": dict(stats),
        }
        print_json(summary)
        return 1
    import_result = import_positions(trade_date, run_id, buy_plan, dry_run) if buy_plan else {
        "created": 0,
        "skipped": 0,
        "failed": 0,
        "results": [],
    }

    notification: dict[str, Any] = {"ok": True, "skipped": True, "reason": "no_buy_plan"}
    if buy_plan and import_result.get("failed", 0) == 0:
        notification = dispatch_markdown(
            title=f"红K短波策略周三盘中建仓 {trade_date}",
            content=render_buy_markdown(
                trade_date=trade_date,
                signal_date=signal_date,
                buy_plan=buy_plan,
            ),
            event_key=f"selection:{trade_date}",
            report_name=f"redk-buy-{trade_date}.md",
            dry_run=dry_run,
        )

    failed = import_result.get("failed", 0) > 0 or (buy_plan and not notification.get("ok"))
    summary = {
        "ok": not failed,
        "dry_run": dry_run,
        "trade_date": trade_date,
        "kline_signal_date": signal_date,
        "kline_count": len(kline_items),
        "filtered_count": len(filtered),
        "buy_count": len(buy_plan),
        "run_id": run_id,
        "skip_stats": dict(stats),
        "buy_plan": [
            {
                "code": x["code"],
                "name": x["name"],
                "price": x["buy_price"],
                "quantity": x["quantity"],
                "amount": x["buy_amount"],
                "half_position": x["half_position"],
                "consecutive": x.get("consecutive_red_days"),
                "market_cap_yi": x.get("market_cap_yi"),
            }
            for x in buy_plan
        ],
        "import_result": import_result,
        "notification": notification,
    }
    print_json(summary)
    log(f"weekly pick done buy_count={len(buy_plan)} created={import_result.get('created')}")
    return 0 if not failed else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="红K短波策略：周三选股 + 建仓")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不创建 run / position")
    parser.add_argument("--date", help="覆盖交易日 YYYY-MM-DD；默认使用北京时间今天，红K信号日期单独记录")
    parser.add_argument("--base-url", default="", help="fin-data API base URL")
    return parser.parse_args()


def main() -> int:
    try:
        return run(parse_args())
    except Exception as exc:  # noqa: BLE001
        log(f"weekly pick crashed safely: {exc}", "ERROR")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
