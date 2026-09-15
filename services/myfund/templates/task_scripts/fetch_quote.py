#!/usr/bin/env python3
"""拉取行情：调用 tasksdk.quote，stdout 仅一行 JSON。日志写 stderr。"""

from __future__ import annotations

import argparse
import json
import os
import sys


def _emit(ok: bool, data=None, error: str | None = None) -> None:
    payload = {"ok": ok}
    if ok:
        payload["data"] = data if data is not None else {}
    else:
        payload["error"] = error or "failed"
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _load_tasksdk():
    try:
        import tasksdk  # type: ignore

        return tasksdk
    except ImportError:
        pass
    try:
        from app import tasksdk  # type: ignore

        return tasksdk
    except ImportError:
        pass

    class _Mock:
        @staticmethod
        def quote(symbol, market="A"):
            print("tasksdk missing; using mock quote", file=sys.stderr)
            return {
                "symbol": symbol,
                "market": market,
                "last": 10.0,
                "pct": 0.0,
                "pe": None,
                "mcap": None,
            }

        @staticmethod
        def kline(symbol, market="A", days=250):
            return []

        @staticmethod
        def gold():
            return {"price": None}

        @staticmethod
        def bond(yield_="CN10Y"):
            return {"yield": yield_, "value": None}

        @staticmethod
        def fund(nav="000001"):
            return {"nav": nav, "value": None}

    return _Mock()


def _coerce(value: str):
    text = value.strip()
    if text.lower() in {"true", "false"}:
        return text.lower() == "true"
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text


def _apply_cli_params(params: dict, raw_list) -> dict:
    for item in raw_list or []:
        text = str(item).strip()
        if not text:
            continue
        if text.startswith("{"):
            try:
                extra = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(extra, dict):
                params.update(extra)
            continue
        if "=" in text:
            key, val = text.split("=", 1)
            params[key.strip()] = _coerce(val)
    return params


def _params(cli_params=None) -> dict:
    raw = os.environ.get("MYFUND_TASK_PARAMS") or "{}"
    try:
        params = json.loads(raw)
    except (ValueError, TypeError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    task_dir = os.environ.get("MYFUND_TASK_DIR") or ""
    path = os.path.join(task_dir, "task.json") if task_dir else ""
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                pkg = json.loads(fh.read())
            file_params = pkg.get("params") if isinstance(pkg, dict) else {}
            if isinstance(file_params, dict):
                merged = dict(file_params)
                merged.update(params)
                params = merged
        except (ValueError, TypeError, OSError):
            pass
    if cli_params:
        _apply_cli_params(params, cli_params)
    return params


def main() -> int:
    parser = argparse.ArgumentParser(description="fetch quote via tasksdk")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--date", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--param", "--params", action="append", default=[])
    args = parser.parse_args()
    params = _params(args.param)
    symbol = str(params.get("symbol") or "000426.SZ")
    market = str(params.get("market") or "A")
    print(
        f"fetch_quote task={args.task_id} date={args.date} symbol={symbol} dry={args.dry_run}",
        file=sys.stderr,
    )
    sdk = _load_tasksdk()
    try:
        data = sdk.quote(symbol, market=market)
        if not isinstance(data, dict):
            data = {"value": data, "symbol": symbol, "market": market}
        elif "pct" not in data and "change_percent" in data:
            data = dict(data)
            data["pct"] = data.get("change_percent")
        _emit(True, data=data)
        return 0
    except Exception as exc:  # noqa: BLE001 - single-line script protocol
        _emit(False, error=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
