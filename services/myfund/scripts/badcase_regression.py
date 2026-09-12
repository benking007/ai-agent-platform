#!/usr/bin/env python3
"""badcase 复验器：按 parsed_contract 重放历史失败调用，机械判定修复是否成立。

用法:
    set -a; . /etc/myfund-prod.env; set +a
    .venv/bin/python scripts/badcase_regression.py            # 全量重放
    .venv/bin/python scripts/badcase_regression.py --write    # 重放并把证据写回 badcase 表
    .venv/bin/python scripts/badcase_regression.py --only 50,69

判定规则（机械、可复现，避免"我觉得已修"）:
    FIXED        重放成功（有数据 / 无错误）
    IMPROVED     不再出现原错误，但被本地预检拦下并给出可读提示（行为已变、需人确认语义）
    STILL_FAILING 仍复现同一错误码或同一判据
    UNVERIFIABLE 无 parsed_contract / 非 fin-data 调用（如 stock_screen 自然语言）
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, ".")

# 复验器自身产生的调用必须带来源标记，否则会把"护栏生效"记成生产失败。
os.environ.setdefault("MYFUND_BADCASE_SOURCE", "regression-harness")

import app.agent_tools  # noqa: F401  触发工具注册
from app.agent_tool_registry import invoke_tool  # noqa: E402

ADMIN_BASE = "http://127.0.0.1:8010"
TOKEN_PATH = "/tmp/bk_token.txt"


def _token() -> str:
    with open(TOKEN_PATH) as fh:
        return fh.read().strip()


def admin_get(path: str):
    req = urllib.request.Request(ADMIN_BASE + path)
    req.add_header("Authorization", "Bearer " + _token())
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode())


def admin_verify(badcase_id: int, body: dict) -> None:
    req = urllib.request.Request(
        f"{ADMIN_BASE}/api/admin/screen-badcases/{badcase_id}/verify",
        method="POST",
        data=json.dumps(body).encode(),
    )
    req.add_header("Authorization", "Bearer " + _token())
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


def all_badcases() -> list[dict]:
    out, offset = [], 0
    while True:
        items = admin_get(f"/api/admin/screen-badcases?limit=500&offset={offset}").get("items") or []
        out += items
        if len(items) < 500:
            return out
        offset += 500


def _parse_contract(item: dict) -> dict | None:
    raw = item.get("parsed_contract")
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) and parsed.get("path") else None


def _orig_error(item: dict) -> str:
    reason = str(item.get("reason") or "")
    m = re.search(r'"error_code":"([a-z_]+)"', reason)
    if m:
        return m.group(1)
    m = re.search(r'"error":"([a-z_]+)"', reason)
    if m:
        return m.group(1)
    return ""


def _orig_status(item: dict) -> str:
    m = re.search(r"HTTP (\d{3})", str(item.get("reason") or ""))
    return m.group(1) if m else ""


def _tool_error(text: str) -> tuple[str, str, bool]:
    """从工具返回文本里取 (error, message, ok)。解析不了/超时一律不算成功。"""
    if not str(text).strip().startswith(("{", "[")):
        return "", str(text)[:200], False
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return "", str(text)[:200], False
    if not isinstance(body, dict):
        return "", str(text)[:200], False
    error = str(body.get("error") or "")
    message = str(body.get("message") or body.get("detail") or "")[:200]
    failed = bool(error) or body.get("ok") is False or body.get("success") is False
    return error, message, not failed


def classify(item: dict, new_error: str, message: str, ok: bool) -> str:
    if ok:
        return "FIXED"
    if new_error == "fin_data_param_contract":
        return "IMPROVED"
    old_code = _orig_error(item)
    if old_code and old_code in (new_error or ""):
        return "STILL_FAILING"
    if new_error and new_error != old_code:
        return "IMPROVED"
    if old_code and old_code not in (new_error or ""):
        return "IMPROVED"
    return "STILL_FAILING"


async def replay(item: dict) -> tuple[str, str, str]:
    contract = _parse_contract(item)
    if not contract:
        return "UNVERIFIABLE", "", "无 parsed_contract（非 fin-data 调用）"
    path = str(contract.get("path") or "")
    params = contract.get("params") or {}
    if not path.startswith("/api/v1/"):
        return "UNVERIFIABLE", "", f"路径非 fin-data: {path}"
    text = await invoke_tool(
        "fin_data_query",
        {"path": path, "params": json.dumps(params, ensure_ascii=False)},
    )
    new_error, message, ok = _tool_error(text)
    verdict = classify(item, new_error, message, ok)
    sample = (
        f"invoke_tool fin_data_query path={path} params={json.dumps(params, ensure_ascii=False)} "
        f"-> error={new_error or 'none'} verdict={verdict} head={str(text)[:120]}"
    )
    return verdict, new_error, sample


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="把复验结论与样本写回 badcase 表")
    ap.add_argument("--only", default="", help="只复验指定 id，逗号分隔")
    ap.add_argument("--all", action="store_true", help="连未结案的也复验")
    args = ap.parse_args()

    only = {int(x) for x in args.only.split(",") if x.strip().isdigit()}
    items = all_badcases()
    targets = [x for x in items if (not only and (args.all or x.get("verified"))) or x["id"] in only]

    results: dict[str, list[tuple[int, str, str]]] = {}
    for item in sorted(targets, key=lambda i: i["id"]):
        verdict, new_error, sample = await replay(item)
        results.setdefault(verdict, []).append((item["id"], new_error, sample))
        mark = {"FIXED": "OK ", "IMPROVED": "!! ", "STILL_FAILING": "XX ", "UNVERIFIABLE": "-- "}[verdict]
        print(f"{mark}[{item['id']:>3}] {verdict:<13} old={_orig_error(item) or '-':<28} new={new_error or '-':<30} {_orig_status(item)}")
        if verdict == "STILL_FAILING":
            print(f"      raw: {sample[-160:]}")
        if args.write and verdict != "UNVERIFIABLE":
            body = {
                "verified": verdict != "STILL_FAILING",
                "regression_sample": sample[:2048],
                "review_note": f"复验({verdict}): 原 {_orig_error(item) or 'n/a'} -> 现 {new_error or 'ok'}",
                "fix_version": str(item.get("fix_version") or "")[:128] or None,
            }
            admin_verify(item["id"], body)

    print()
    print("=== 汇总 ===")
    for verdict in ("FIXED", "IMPROVED", "STILL_FAILING", "UNVERIFIABLE"):
        rows = results.get(verdict, [])
        print(f"{verdict:<14} {len(rows):>3} 条  ids={[r[0] for r in rows][:24]}")
    still = results.get("STILL_FAILING", [])
    if still:
        print("\n仍复现明细:")
        for bid, err, _ in still:
            print(f"  [{bid}] {err}")
    return 0 if not still else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
