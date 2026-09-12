#!/usr/bin/env python3
"""badcase 复验器：按 parsed_contract 重放历史失败调用，机械判定修复是否成立。

用法:
    set -a; . /etc/myfund-prod.env; set +a
    .venv/bin/python scripts/badcase_regression.py            # 全量重放（默认不写遥测）
    .venv/bin/python scripts/badcase_regression.py --write    # 重放并把证据写回 badcase 表
    .venv/bin/python scripts/badcase_regression.py --only 50,69
    .venv/bin/python scripts/badcase_regression.py --allow-telemetry  # 允许重放记 badcase

判定规则（机械、可复现，避免"我觉得已修"）:
    FIXED         可解析 JSON，且语义错误码与 HTTP 状态都表明成功
    IMPROVED      不再出现原错误，但被本地预检拦下（需人确认，不得自动结案）
    STILL_FAILING 仍复现同一错误码或同一 HTTP 状态，或仍是结构化上游失败
    INCONCLUSIVE  解析失败 / 超时 / 非 JSON：不得算 FIXED 也不得算 IMPROVED
    UNVERIFIABLE  无 parsed_contract / 非 fin-data 调用（如 stock_screen 自然语言）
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

# 来源标记在 import 期就写上，避免重放路径被记成 prod。
# 写入开关只在 main() 里默认关闭，避免 import 本脚本污染同进程测试。
os.environ.setdefault("MYFUND_BADCASE_SOURCE", "regression")

import app.agent_tools  # noqa: F401  触发工具注册
from app.agent_tool_registry import invoke_tool  # noqa: E402

ADMIN_BASE = "http://127.0.0.1:8010"
TOKEN_PATH = "/tmp/bk_token.txt"

_TIMEOUT_MARKERS = (
    "工具执行超时",
    "read timed out",
    "readtimeout",
    "timed out",
    "timeout",
    "超时",
)

_VERDICT_MARK = {
    "FIXED": "OK ",
    "IMPROVED": "!! ",
    "STILL_FAILING": "XX ",
    "INCONCLUSIVE": "?? ",
    "UNVERIFIABLE": "-- ",
}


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
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("reason", "upstream_response", "regression_sample")
    )
    m = re.search(r"HTTP (\d{3})", blob)
    if m:
        return m.group(1)
    m = re.search(r'"upstream_status"\s*:\s*(\d{3})', blob)
    if m:
        return m.group(1)
    m = re.search(r'"status"\s*:\s*(\d{3})', blob)
    return m.group(1) if m else ""


def _http_status_token(value: object) -> str:
    if value is None or value == "":
        return ""
    try:
        return str(int(value))
    except (TypeError, ValueError):
        m = re.search(r"(\d{3})", str(value))
        return m.group(1) if m else ""


def _looks_like_timeout(text: str) -> bool:
    lowered = str(text).casefold()
    return any(marker in lowered for marker in _TIMEOUT_MARKERS)


def parse_replay_text(text: str) -> dict:
    """把工具返回文本收成可判定的观察结果。解析失败/超时/非 JSON 标 inconclusive。"""
    raw = str(text or "")
    stripped = raw.strip()
    base = {
        "ok": False,
        "parseable": False,
        "error": "",
        "error_code": "",
        "status": "",
        "message": raw[:200],
        "inconclusive_reason": "",
    }
    if not stripped.startswith(("{", "[")):
        if _looks_like_timeout(raw):
            base["inconclusive_reason"] = "timeout"
        else:
            base["inconclusive_reason"] = "non_json"
        return base
    try:
        body = json.loads(stripped)
    except (TypeError, ValueError):
        base["inconclusive_reason"] = "parse_error"
        return base
    if not isinstance(body, dict):
        base["inconclusive_reason"] = "non_object"
        return base

    error = str(body.get("error") or "")
    error_code = str(body.get("error_code") or "")
    status = _http_status_token(
        body.get("upstream_status")
        if body.get("upstream_status") not in (None, "")
        else body.get("status")
    )
    if not status:
        status = _http_status_token(_orig_status({"reason": raw}))
    message = str(body.get("message") or body.get("detail") or "")[:200]
    semantic_fail = (
        bool(error)
        or bool(error_code)
        or body.get("ok") is False
        or body.get("success") is False
    )
    http_fail = bool(status) and int(status) >= 400
    return {
        "ok": (not semantic_fail) and (not http_fail),
        "parseable": True,
        "error": error,
        "error_code": error_code,
        "status": status,
        "message": message,
        "inconclusive_reason": "",
    }


def classify(item: dict, parsed: dict) -> str:
    """同时看语义错误码与 HTTP 状态；不可靠响应一律 INCONCLUSIVE。"""
    if parsed.get("inconclusive_reason") or not parsed.get("parseable"):
        return "INCONCLUSIVE"
    new_codes = {code for code in (parsed.get("error"), parsed.get("error_code")) if code}
    new_status = str(parsed.get("status") or "")
    old_code = _orig_error(item)
    old_status = _orig_status(item)
    if parsed.get("ok"):
        return "FIXED"
    if "fin_data_param_contract" in new_codes:
        return "IMPROVED"
    same_code = bool(old_code) and old_code in new_codes
    same_status = bool(old_status) and bool(new_status) and old_status == new_status
    if old_code and old_status:
        if same_code and same_status:
            return "STILL_FAILING"
        return "STILL_FAILING"
    if same_code or same_status:
        return "STILL_FAILING"
    return "STILL_FAILING"


def verify_body(
    item: dict, verdict: str, parsed: dict, sample: str
) -> dict | None:
    """--write 时的结案体：只有 FIXED 能盖章；IMPROVED 必须待人工核验。"""
    if verdict == "UNVERIFIABLE":
        return None
    old = _orig_error(item) or "n/a"
    new = parsed.get("error") or parsed.get("error_code") or parsed.get("inconclusive_reason") or "n/a"
    old_status = _orig_status(item) or "-"
    new_status = parsed.get("status") or "-"
    detail = f"原 {old} HTTP {old_status} -> 现 {new} HTTP {new_status}"
    if verdict == "FIXED":
        note = f"复验(FIXED): {detail}"
        verified = True
    elif verdict == "IMPROVED":
        note = f"待人工核验(IMPROVED): {detail}"
        verified = False
    elif verdict == "INCONCLUSIVE":
        note = f"复验不确定(INCONCLUSIVE): {detail}"
        verified = False
    else:
        note = f"复验(STILL_FAILING): {detail}"
        verified = False
    return {
        "verified": verified,
        "regression_sample": sample[:2048],
        "review_note": note[:1024],
        "fix_version": str(item.get("fix_version") or "")[:128] or None,
    }


async def replay(item: dict) -> tuple[str, dict, str]:
    contract = _parse_contract(item)
    if not contract:
        parsed = parse_replay_text("")
        parsed["inconclusive_reason"] = "no_contract"
        return "UNVERIFIABLE", parsed, "无 parsed_contract（非 fin-data 调用）"
    path = str(contract.get("path") or "")
    params = contract.get("params") or {}
    if not path.startswith("/api/v1/"):
        parsed = parse_replay_text("")
        parsed["inconclusive_reason"] = "non_fin_data"
        return "UNVERIFIABLE", parsed, f"路径非 fin-data: {path}"
    text = await invoke_tool(
        "fin_data_query",
        {"path": path, "params": json.dumps(params, ensure_ascii=False)},
    )
    parsed = parse_replay_text(text)
    verdict = classify(item, parsed)
    new_error = parsed.get("error") or parsed.get("error_code") or parsed.get("inconclusive_reason") or "none"
    sample = (
        f"invoke_tool fin_data_query path={path} params={json.dumps(params, ensure_ascii=False)} "
        f"-> error={new_error} status={parsed.get('status') or '-'} "
        f"verdict={verdict} head={str(text)[:120]}"
    )
    return verdict, parsed, sample


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="把复验结论与样本写回 badcase 表")
    ap.add_argument("--only", default="", help="只复验指定 id，逗号分隔")
    ap.add_argument("--all", action="store_true", help="连未结案的也复验")
    ap.add_argument(
        "--allow-telemetry",
        action="store_true",
        help="允许重放路径写入 badcase（默认关闭；开启后仍标 record_source=regression）",
    )
    args = ap.parse_args()

    os.environ["MYFUND_BADCASE_SOURCE"] = "regression"
    if args.allow_telemetry:
        os.environ["MYFUND_BADCASE_DISABLE_WRITE"] = "0"
    else:
        os.environ["MYFUND_BADCASE_DISABLE_WRITE"] = "1"

    only = {int(x) for x in args.only.split(",") if x.strip().isdigit()}
    items = all_badcases()
    targets = [x for x in items if (not only and (args.all or x.get("verified"))) or x["id"] in only]

    results: dict[str, list[tuple[int, str, str]]] = {}
    for item in sorted(targets, key=lambda i: i["id"]):
        verdict, parsed, sample = await replay(item)
        new_error = parsed.get("error") or parsed.get("error_code") or parsed.get("inconclusive_reason") or ""
        results.setdefault(verdict, []).append((item["id"], new_error, sample))
        mark = _VERDICT_MARK.get(verdict, "   ")
        print(
            f"{mark}[{item['id']:>3}] {verdict:<13} "
            f"old={_orig_error(item) or '-':<28} new={new_error or '-':<30} "
            f"http {_orig_status(item) or '-'}->{_parsed_status(parsed)}"
        )
        if verdict in {"STILL_FAILING", "INCONCLUSIVE"}:
            print(f"      raw: {sample[-160:]}")
        if args.write:
            body = verify_body(item, verdict, parsed, sample)
            if body is not None:
                admin_verify(item["id"], body)

    print()
    print("=== 汇总 ===")
    for verdict in ("FIXED", "IMPROVED", "STILL_FAILING", "INCONCLUSIVE", "UNVERIFIABLE"):
        rows = results.get(verdict, [])
        print(f"{verdict:<14} {len(rows):>3} 条  ids={[r[0] for r in rows][:24]}")
    still = results.get("STILL_FAILING", [])
    if still:
        print("\n仍复现明细:")
        for bid, err, _ in still:
            print(f"  [{bid}] {err}")
    return 0 if not still else 2


def _parsed_status(parsed: dict) -> str:
    return str(parsed.get("status") or "-")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
