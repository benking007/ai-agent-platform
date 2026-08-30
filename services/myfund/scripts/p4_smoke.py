# -*- coding: utf-8 -*-
"""P4 冒烟：4 模块角色/backend 单测 + judge 真实打分 + 凭据降级 + grep 说明。"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_prompts import (  # noqa: E402
    CREATOR_SYSTEM_PROMPT,
    EXECUTOR_SYSTEM_PROMPT,
    JUDGE_SYSTEM_PROMPT,
    SUMMARIZE_SYSTEM_PROMPT,
    canonicalize_role,
    resolve_system_prompt,
)
from app.automation_creator import generate_task_prompt  # noqa: E402
from app.automation_runner import invoke_agent  # noqa: E402
from app.build_planner import generate_prompt  # noqa: E402
from app.notify import resolve_wechat_bot_token  # noqa: E402
from app.scripts_runner import _parse_judge_hit  # noqa: E402


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


class _Fake:
    def __init__(self, answer: str, error=None):
        self.answer = answer
        self.error = error
        self.usage = {"input_tokens": 3, "output_tokens": 2}


def run_unit() -> bool:
    print("===== 1) mock run_agent_sync 角色/backend =====", flush=True)
    captured: list[dict] = []

    def fake_sync(backend_key, prompt, **kwargs):
        captured.append(
            {
                "backend": backend_key,
                "role": kwargs.get("role"),
                "prompt": prompt,
            }
        )
        return _Fake("## 目标\n测\n## 任务内容\n测\n## 自检方式\n测\n## 输出约束\n测")

    ok = True
    with patch("app.automation_runner.run_agent_sync", side_effect=fake_sync):
        out = invoke_agent("执行任务", backend="flash", role="executor")
        ok = ok and _ok(
            "executor flash",
            out["ok"] and captured[-1]["role"] == "executor" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )
        out = invoke_agent("请摘要", backend="flash", role="summarize")
        ok = ok and _ok(
            "summarize flash",
            out["ok"] and captured[-1]["role"] == "summarize" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )
        out = invoke_agent("打分", backend="flash", role="judge")
        ok = ok and _ok(
            "judge flash",
            out["ok"] and captured[-1]["role"] == "judge" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )
        generate_task_prompt(
            {
                "name": "监测茅台",
                "description": "异动",
                "task_type": "W1_WATCH_TIME",
                "symbols": ["600519"],
            }
        )
        ok = ok and _ok(
            "creator flash (automation_creator)",
            captured[-1]["role"] == "creator" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )
        invoke_agent("need", backend="auto", role="creator")
        ok = ok and _ok(
            "creator auto→flash",
            captured[-1]["role"] == "creator" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )
        generate_prompt(
            {
                "id": 1,
                "name": "规划",
                "description": "四段",
                "task_type": "W6_SCHEDULED_REPORT",
                "symbols": ["600519"],
                "notify_channel": "wechat",
            }
        )
        ok = ok and _ok(
            "build_planner creator flash",
            captured[-1]["role"] == "creator" and captured[-1]["backend"] == "flash",
            str(captured[-1]),
        )

    ok = ok and _ok("canonicalize judge", canonicalize_role("judge") == "judge")
    ok = ok and _ok("canonicalize unknown→invest", canonicalize_role("nope") == "invest")
    ok = ok and _ok("CREATOR prompt 非空", "目标" in CREATOR_SYSTEM_PROMPT)
    ok = ok and _ok("EXECUTOR 无任务构建者", "任务构建者" not in EXECUTOR_SYSTEM_PROMPT)
    ok = ok and _ok("SUMMARIZE 独立", resolve_system_prompt("summarize") == SUMMARIZE_SYSTEM_PROMPT)
    ok = ok and _ok("JUDGE 独立", resolve_system_prompt("judge") == JUDGE_SYSTEM_PROMPT)
    return ok


def run_real_judge() -> bool:
    print("===== 2) judge 真实打分 =====", flush=True)
    prompt = (
        "请根据数据快照判断条件是否命中。只输出一行 JSON："
        '{"hit": true/false, "reason": "..."}\n\n'
        "任务：价格低于 10 元则命中\n"
        "已提供数据快照(JSON)：{\"last\": 8.5, \"symbol\": \"000001.SZ\"}，请基于快照分析"
    )
    try:
        result = invoke_agent(prompt, backend="flash", role="judge")
    except Exception as exc:
        print(f"[SKIP] judge 真实调用异常: {exc}", flush=True)
        return True
    print(result, flush=True)
    if not result.get("ok"):
        print(f"[SKIP] judge 上游不可用: {result.get('error')}", flush=True)
        return True
    hit = _parse_judge_hit(str(result.get("answer") or ""))
    return _ok("judge 真实 JSON", hit is True, str(result.get("answer") or "")[:200])


def run_real_executor() -> bool:
    print("===== 2b) executor 真实短任务 =====", flush=True)
    prompt = (
        "## 目标\n用一句话说明 000001.SZ 现价是否低于 100 元。\n"
        "## 任务内容\n查实时行情，给出现价与结论。\n"
        "## 自检方式\n必须含数字。\n"
        "## 输出约束\n中文，不超过 80 字，禁止买卖建议。\n"
    )
    try:
        result = invoke_agent(prompt, backend="flash", role="executor")
    except Exception as exc:
        print(f"[SKIP] executor 真实调用异常: {exc}", flush=True)
        return True
    print(
        {
            "ok": result.get("ok"),
            "error": result.get("error"),
            "answer": (result.get("answer") or "")[:300],
        },
        flush=True,
    )
    if not result.get("ok"):
        print(f"[SKIP] executor 上游不可用: {result.get('error')}", flush=True)
        return True
    return _ok(
        "executor 真实产出",
        bool((result.get("answer") or "").strip()),
        (result.get("answer") or "")[:120],
    )


def run_wechat_degrade() -> bool:
    print("===== 4) 微信凭据缺失优雅降级 =====", flush=True)
    old_token = os.environ.pop("MYFUND_WECHAT_BOT_TOKEN", None)
    old_path = os.environ.pop("MYFUND_WECHAT_CREDENTIALS_PATH", None)
    try:
        missing = ROOT / "data" / "wechat-credentials.json"
        existed = missing.is_file()
        token = resolve_wechat_bot_token()
        if existed and token:
            return _ok("wechat 文件存在则读到 token", True, "file present")
        ok = token is None or isinstance(token, str)
        source = "legacy-or-env" if token else "none"
        return _ok("wechat 缺失不抛异常", ok, f"present={bool(token)} source={source} data_file={existed}")
    except Exception as exc:
        return _ok("wechat 缺失不抛异常", False, str(exc))
    finally:
        if old_token is not None:
            os.environ["MYFUND_WECHAT_BOT_TOKEN"] = old_token
        if old_path is not None:
            os.environ["MYFUND_WECHAT_CREDENTIALS_PATH"] = old_path


def main() -> int:
    ok = True
    ok = run_unit() and ok
    ok = run_real_judge() and ok
    ok = run_real_executor() and ok
    ok = run_wechat_degrade() and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
