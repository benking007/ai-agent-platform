#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预取行情并落盘为快照（外卖模式：拉全、写文件，提示词只传路径）。

独立可跑：
  .venv/bin/python3 scripts/fetch_snapshot.py --symbol 002155
  .venv/bin/python3 scripts/fetch_snapshot.py --config snapshot.json

优先 GET /api/v1/xtick/kline-local（limit=1000，接口上限）；
本地空则兜底 GET /api/v1/tushare/stock/quote/daily（limit=6000）。
写入 write_snapshot(kind="kline_daily")。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.snapshot import prepare_kline_payload, write_snapshot  # noqa: E402

FIN_DATA_BASE_URL = os.getenv("FIN_DATA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

KLINE_LOCAL_PATH = "/api/v1/xtick/kline-local"
KLINE_MARKET_PATH = "/api/v1/xtick/kline-market"
TUSHARE_DAILY_PATH = "/api/v1/tushare/stock/quote/daily"
KLINE_LOCAL_LIMIT = 1000
TUSHARE_DAILY_LIMIT = 6000
HTTP_TIMEOUT = 10.0
_DIGITS6 = re.compile(r"(\d{6})")
_XTICK_PERIODS = {"1m", "5m", "15m", "30m", "1h", "1d", "1w", "1mon", "1q", "1y"}


def _a_ts_code(raw: str) -> str:
    s = (raw or "").strip().upper()
    if s.endswith((".SH", ".SZ", ".BJ")):
        return s
    match = _DIGITS6.search(s)
    if not match:
        return ""
    digits = match.group(1)
    if digits[0] in "569":
        return f"{digits}.SH"
    if digits[0] in "48":
        return f"{digits}.BJ"
    return f"{digits}.SZ"


def _to_ymd(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    return text.replace("-", "")[:8]


def _http_get(path: str, params: dict[str, Any], timeout: float = HTTP_TIMEOUT) -> dict:
    cleaned = {k: v for k, v in params.items() if v is not None and v != ""}
    url = f"{FIN_DATA_BASE_URL}{path}"
    with httpx.Client(timeout=timeout) as client:
        resp = client.get(url, params=cleaned)
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code == 404:
        return {}
    if resp.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else data
        raise RuntimeError(f"{path} HTTP {resp.status_code}: {detail}")
    return data if isinstance(data, dict) else {}


def _rows_of(data: dict | None) -> list:
    if not isinstance(data, dict):
        return []
    for key in ("rows", "items", "data"):
        val = data.get(key)
        if isinstance(val, list) and val:
            return val
        if isinstance(val, dict):
            inner = val.get("rows") or val.get("items")
            if isinstance(inner, list) and inner:
                return inner
    return []


def fetch_kline_payload(
    *,
    symbol: str,
    market: str = "a",
    period: str = "1d",
    fq: int = 1,
    start_date: str = "",
    end_date: str = "",
) -> dict[str, Any]:
    """拉全日线：kline-local →（可选短窗 kline-market）→ tushare daily。"""
    symbol = (symbol or "").strip()
    if not symbol:
        raise ValueError("缺少 symbol")
    market = (market or "a").strip().lower()
    period = (period or "1d").strip()
    if period not in _XTICK_PERIODS:
        raise ValueError("period 仅支持 1m/5m/15m/30m/1h/1d/1w/1mon/1q/1y")
    end_date = (end_date or "").strip() or date.today().isoformat()
    start_date = (start_date or "").strip()
    if not start_date:
        try:
            start_date = (date.fromisoformat(end_date) - timedelta(days=400)).isoformat()
        except ValueError:
            start_date = (date.today() - timedelta(days=400)).isoformat()

    errors: list[str] = []
    local = None
    try:
        local = _http_get(
            KLINE_LOCAL_PATH,
            {
                "symbol": symbol,
                "period": period if period in {"1d", "1w", "1mon"} else "1d",
                "fq": fq,
                "start_date": start_date,
                "end_date": end_date,
                "limit": KLINE_LOCAL_LIMIT,
            },
        )
    except Exception as exc:  # noqa: BLE001 - 本地失败必须能落到兜底
        errors.append(f"kline-local: {exc}")
        local = {}
    local_rows = _rows_of(local)
    if local_rows:
        payload = {
            "source": KLINE_LOCAL_PATH,
            "market": market,
            "symbol": symbol,
            "period": period,
            "fq": fq,
            "start_date": start_date,
            "end_date": end_date,
            "count": len(local_rows),
            "complete": bool(local.get("complete")) if isinstance(local, dict) else True,
            "rows": local_rows,
        }
        if isinstance(local, dict):
            payload = {**local, **payload}
        return payload

    if period == "1d":
        ts_code = _a_ts_code(symbol) if market == "a" else symbol
        if ts_code:
            try:
                daily = _http_get(
                    TUSHARE_DAILY_PATH if market == "a" else "/api/v1/tushare/hk/quote/daily",
                    {
                        "ts_code": ts_code,
                        "start_date": _to_ymd(start_date),
                        "end_date": _to_ymd(end_date),
                        "limit": TUSHARE_DAILY_LIMIT,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"tushare: {exc}")
                daily = {}
            daily_rows = _rows_of(daily)
            if daily_rows:
                return {
                    "source": TUSHARE_DAILY_PATH if market == "a" else "/api/v1/tushare/hk/quote/daily",
                    "fallback": True,
                    "market": market,
                    "symbol": symbol,
                    "ts_code": ts_code,
                    "period": period,
                    "fq": fq,
                    "start_date": start_date,
                    "end_date": end_date,
                    "count": len(daily_rows),
                    "rows": daily_rows,
                    "errors": errors,
                }

    try:
        market_data = _http_get(
            KLINE_MARKET_PATH,
            {
                "symbol": symbol,
                "period": period,
                "fq": fq,
                "start_date": start_date,
                "end_date": end_date,
            },
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"kline-market: {exc}")
        market_data = {}
    market_rows = _rows_of(market_data)
    if market_rows:
        return {
            "source": KLINE_MARKET_PATH,
            "fallback": True,
            "market": market,
            "symbol": symbol,
            "period": period,
            "fq": fq,
            "start_date": start_date,
            "end_date": end_date,
            "count": len(market_rows),
            "rows": market_rows,
            "errors": errors,
        }

    raise RuntimeError(
        f"拉数失败 symbol={symbol} period={period}: " + ("; ".join(errors) or "无数据")
    )


def run_fetch(
    *,
    symbol: str,
    task_id: str = "adhoc",
    run_id: str = "",
    market: str = "a",
    period: str = "1d",
    fq: int = 1,
    start_date: str = "",
    end_date: str = "",
    kind: str = "kline_daily",
    requested_rows: int = 0,
    moving_average_periods: tuple[int, ...] | list[int] = (),
) -> Path:
    """拉数并写入 kline_daily 快照，返回路径。"""
    if not run_id:
        run_id = datetime_stamp()
    payload = fetch_kline_payload(
        symbol=symbol,
        market=market,
        period=period,
        fq=fq,
        start_date=start_date,
        end_date=end_date,
    )
    payload = prepare_kline_payload(
        payload,
        requested_rows=requested_rows,
        moving_average_periods=moving_average_periods,
    )
    return write_snapshot(task_id, run_id, kind, payload)


def datetime_stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _load_config(path: str) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("配置文件必须是 JSON 对象")
    return data


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="预取 K 线并写入 data/snapshots/")
    parser.add_argument("--symbol", help="标的，如 002155 / 600519.SH")
    parser.add_argument("--market", default="", help="a / hk，默认 a")
    parser.add_argument("--period", default="", help="默认 1d")
    parser.add_argument("--fq", type=int, default=0, help="复权 1-5，默认 1")
    parser.add_argument("--start_date", default="", help="YYYY-MM-DD")
    parser.add_argument("--end_date", default="", help="YYYY-MM-DD")
    parser.add_argument("--task_id", default="", help="任务 id，默认 adhoc")
    parser.add_argument("--run_id", default="", help="运行 id，默认 UTC 时间戳")
    parser.add_argument("--kind", default="kline_daily")
    parser.add_argument("--config", default="", help="JSON 配置文件，CLI 覆盖其中字段")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = _load_config(args.config) if args.config else {}
    symbol = args.symbol or str(cfg.get("symbol") or "")
    if not symbol:
        print("缺少 --symbol 或配置 symbol", file=sys.stderr)
        return 2
    path = run_fetch(
        symbol=symbol,
        task_id=args.task_id or str(cfg.get("task_id") or "adhoc"),
        run_id=args.run_id or str(cfg.get("run_id") or ""),
        market=args.market or str(cfg.get("market") or "a"),
        period=args.period or str(cfg.get("period") or "1d"),
        fq=args.fq or int(cfg.get("fq") or 1),
        start_date=args.start_date or str(cfg.get("start_date") or ""),
        end_date=args.end_date or str(cfg.get("end_date") or ""),
        kind=args.kind or str(cfg.get("kind") or "kline_daily"),
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    payload = data.get("payload") if isinstance(data, dict) else {}
    count = payload.get("count") if isinstance(payload, dict) else None
    source = payload.get("source") if isinstance(payload, dict) else None
    print(
        json.dumps(
            {
                "ok": True,
                "path": str(path),
                "count": count,
                "source": source,
                "task_id": data.get("task_id"),
                "run_id": data.get("run_id"),
                "kind": data.get("kind"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
