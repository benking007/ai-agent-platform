#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""硬条件阈值：输入快照 + 阈值参数，输出 {hit: bool, detail}。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any


def _emit(ok: bool, data=None, error: str | None = None) -> None:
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
        _apply_cli_params(params, cli_params)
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


def _snapshot() -> dict:
    # 优先级：.last_output.json < MYFUND_TASK_SNAPSHOT_FILE（超限时 runner 落盘）
    # < MYFUND_TASK_SNAPSHOT 环境变量。
    snap = _load_json(os.environ.get("MYFUND_TASK_SNAPSHOT") or "{}")
    task_dir = os.environ.get("MYFUND_TASK_DIR") or ""
    merged: dict = {}
    if task_dir:
        merged.update(_read_json_file(os.path.join(task_dir, ".last_output.json")))
    merged.update(_read_json_file(os.environ.get("MYFUND_TASK_SNAPSHOT_FILE") or ""))
    merged.update(snap)
    return merged


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _compare(op: str, left: float, right: float) -> bool:
    op = (op or "below").strip().lower()
    if op in ("above", "gt", ">"):
        return left > right
    if op in ("below", "lt", "<"):
        return left < right
    if op in ("gte", "ge", ">="):
        return left >= right
    if op in ("lte", "le", "<="):
        return left <= right
    if op in ("eq", "equal", "=="):
        return left == right
    return left < right


def _eval_one(snapshot: dict, cond: dict) -> tuple[bool, str]:
    field = str(cond.get("field") or "last")
    op = str(cond.get("operator") or cond.get("op") or "below")
    threshold = _to_float(cond.get("threshold"))
    value = _to_float(snapshot.get(field))
    if value is None and isinstance(snapshot.get("quote"), dict):
        value = _to_float(snapshot["quote"].get(field))
    if value is None or threshold is None:
        return False, f"{field}={value} 无法与 threshold={threshold} 比较"
    hit = _compare(op, value, threshold)
    return hit, f"{field}={value} {op} {threshold} → {'命中' if hit else '未命中'}"


def main() -> int:
    parser = argparse.ArgumentParser(description="compute hard-condition threshold")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--param", action="append", default=[])
    args = parser.parse_args()
    params = _params(args.param)
    snapshot = _snapshot()
    snapshot.update({k: v for k, v in params.items() if k not in snapshot})
    print(f"compute_threshold task={args.task_id} date={args.date}", file=sys.stderr)

    combiner = str(params.get("combiner") or params.get("logic") or "").lower()
    conditions = params.get("conditions")
    if isinstance(conditions, list) and conditions:
        details = []
        hits = []
        for cond in conditions:
            if not isinstance(cond, dict):
                continue
            hit, detail = _eval_one(snapshot, cond)
            hits.append(hit)
            details.append(detail)
        if combiner == "or":
            overall = any(hits)
        else:
            overall = all(hits) if hits else False
        _emit(True, data={"hit": overall, "detail": "；".join(details)})
        return 0

    hit, detail = _eval_one(snapshot, params)
    _emit(True, data={"hit": hit, "detail": detail})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
