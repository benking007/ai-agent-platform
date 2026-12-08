#!/usr/bin/env python3
"""任务脚本共用：stdout 单行 JSON、参数合并、tasksdk 加载。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any


def normalize_security(symbol: str, market: str | None = None) -> tuple[str, str]:
    """Return a Tushare code and A/HK/US market; explicit market takes priority.

    A: six digits, optional SH/SZ/BJ prefix or suffix. HK: 1–5 digits,
    optional HK prefix/suffix, padded to five digits. US: upper-case ticker,
    optional .US suffix (removed); share classes such as BRK.B stay intact.
    """
    text = str(symbol if symbol is not None else "").strip().upper()
    if not text:
        raise ValueError("symbol is required")
    match = re.fullmatch(r"(?:(SH|SZ|BJ|HK))?(\d{1,6})(?:\.(SH|SZ|BJ|HK))?", text)
    suffix = ""
    if match:
        prefix, body, suffix = match.groups()
        if prefix and suffix and prefix != suffix:
            raise ValueError("conflicting symbol exchange")
        suffix = suffix or prefix or ""
        inferred = "HK" if suffix == "HK" or (not suffix and len(body) <= 5) else "A"
    else:
        body = text.removesuffix(".US")
        inferred = "US"
    selected = str(market or inferred).strip().upper()
    if selected not in {"A", "HK", "US"}:
        raise ValueError("market must be A/HK/US")
    if selected == "A":
        if not body.isascii() or not body.isdigit() or len(body) > 6:
            raise ValueError("invalid A symbol")
        body = body.zfill(6)
        exchange = (
            suffix
            if suffix in {"SH", "SZ", "BJ"}
            else (
                "BJ"
                if body.startswith(("4", "8", "92"))
                else "SH"
                if body.startswith(("5", "6", "9"))
                else "SZ"
            )
        )
        return f"{body}.{exchange}", selected
    if selected == "HK":
        if not body.isascii() or not body.isdigit() or len(body) > 5:
            raise ValueError("invalid HK symbol")
        return f"{body.zfill(5)}.HK", selected
    if not re.fullmatch(r"[A-Z][A-Z0-9]*(?:[.\-][A-Z0-9]+)*", body):
        raise ValueError("invalid US symbol")
    return body, selected


def is_listed_fund(symbol: str, market: str | None = None) -> bool:
    """场内 ETF/LOF：对齐 asset_identity etf_sh_bare / etf_sz_bare。

    沪市 ``5xxxxx``、深市 ``1xxxxx``。脚本仅用标准库，不读 identity JSON。
    """
    try:
        code, selected = normalize_security(symbol, market)
    except ValueError:
        return False
    if selected != "A":
        return False
    body, _, exchange = code.partition(".")
    return (exchange == "SH" and body.startswith("5")) or (
        exchange == "SZ" and body.startswith("1")
    )


def emit(ok: bool, data=None, error: str | None = None) -> None:
    payload = {"ok": ok}
    if ok:
        payload["data"] = data if data is not None else {}
    else:
        payload["error"] = error or "failed"
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _load_json(raw: str) -> dict:
    try:
        obj = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _coerce(value: str) -> Any:
    text = value.strip()
    if text.lower() in {"true", "false"}:
        return text.lower() == "true"
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text


def apply_cli_params(params: dict, raw_list) -> dict:
    for item in raw_list or []:
        text = str(item).strip()
        if not text:
            continue
        if text.startswith("{"):
            extra = _load_json(text)
            params.update(extra)
            continue
        if "=" in text:
            key, val = text.split("=", 1)
            key = key.strip()
            params[key] = val.strip() if key in {"symbol", "symbols"} else _coerce(val)
    return params


def load_params(cli_params=None) -> dict:
    params = _load_json(os.environ.get("MYFUND_TASK_PARAMS") or "{}")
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
        apply_cli_params(params, cli_params)
    return params


def _read_json_file(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.loads(fh.read())
    except (ValueError, TypeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def load_snapshot() -> dict:
    """前序 stage 累积的 snapshot。

    runner 在 snapshot 小于阈值时经 ``MYFUND_TASK_SNAPSHOT`` 传入；超过环境
    变量上限时只落盘并以 ``MYFUND_TASK_SNAPSHOT_FILE`` 指向文件。三者按
    ``.last_output.json`` < 快照文件 < 环境变量 的优先级合并。
    """
    snap = _load_json(os.environ.get("MYFUND_TASK_SNAPSHOT") or "{}")
    task_dir = os.environ.get("MYFUND_TASK_DIR") or ""
    merged: dict = {}
    if task_dir:
        merged.update(_read_json_file(os.path.join(task_dir, ".last_output.json")))
    merged.update(_read_json_file(os.environ.get("MYFUND_TASK_SNAPSHOT_FILE") or ""))
    merged.update(snap)
    return merged


def add_common_args(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--date", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--param", "--params", action="append", default=[])
    return parser


def load_tasksdk():
    # 测试注入的 tasksdk 没有包路径，原样交回。
    # 真实脚本按 app.tasksdk 导入，开放库适配里的相对导入才找得到 app.*。
    # app 目录也在 PYTHONPATH 上，顶层 import tasksdk 会把包截断。
    injected = sys.modules.get("tasksdk")
    if injected is not None and not hasattr(injected, "__path__"):
        return injected
    try:
        from app import tasksdk  # type: ignore

        return tasksdk
    except ImportError:
        pass
    try:
        import tasksdk  # type: ignore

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
            return [{"date": "2026-01-01", "close": 10.0, "vol": 0}]

        @staticmethod
        def money_flow(symbol, market="A"):
            return {"symbol": symbol, "net": 0, "records": []}

        @staticmethod
        def news(page_size=20):
            return {"count": 0, "records": []}

        @staticmethod
        def gold():
            return {"price": None}

        @staticmethod
        def bond(yield_="CN10Y"):
            return {"yield": yield_, "value": None}

        @staticmethod
        def fund(nav="000001"):
            return {"nav": nav, "value": None}

        @staticmethod
        def fundamentals(symbol, market="A"):
            return {"symbol": symbol, "market": market}

    return _Mock()
