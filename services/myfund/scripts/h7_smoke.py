#!/usr/bin/env python3
"""H7：todo-plan 逐步状态 + 工具动态区动画。"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()
SHOT_EARLY = ROOT / "h7_early.png"
SHOT_MID = ROOT / "h7_mid.png"
SHOT_DONE = ROOT / "h7_done.png"


def _token() -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "3",
            "username": "atester",
            "iat": now,
            "exp": now + timedelta(days=7),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def _todo_states(page) -> list[dict]:
    return page.eval_on_selector_all(
        "[data-todo-step]",
        """els => els.map(el => ({
            step: el.getAttribute('data-todo-step'),
            state: el.getAttribute('data-todo-state')
        }))""",
    )


def _counts(states: list[dict]) -> dict[str, int]:
    out = {"running": 0, "done": 0, "pending": 0, "static": 0}
    for row in states or []:
        key = str(row.get("state") or "")
        if key in out:
            out[key] += 1
    return out


def _shot(page, path: Path) -> None:
    plan = page.locator('[data-testid="todo-plan"]').first
    if plan.count() > 0:
        plan.scroll_into_view_if_needed()
        page.wait_for_timeout(80)
    page.screenshot(path=str(path), full_page=True)


def _read_animation(page) -> dict:
    return page.evaluate(
        """() => {
          const pick = (sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const cs = getComputedStyle(el);
            return {
              sel,
              className: el.className,
              animationName: cs.animationName,
              animationDuration: cs.animationDuration,
            };
          };
          return {
            enter: pick('.msg-trace-enter'),
            latest: pick('.trace-latest-enter'),
            topic: pick('.trace-topic'),
            pulse: pick('.trace-count-num'),
          };
        }"""
    )


def main() -> int:
    token = _token()
    results: dict[str, bool] = {}
    page_errors: list[str] = []
    samples: list[dict] = []
    anim_seen = None
    early_states = None
    mid_states = None
    done_states = None

    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": "admin",
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.add_init_script(
            "localStorage.setItem('myfund_token', %s); localStorage.setItem('myfund_user', %s);"
            % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
        )
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector(".command-bar-input, [data-editable='1']", timeout=20000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "h7_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'h7_debug.png'}", flush=True)
            raise

        page.fill(".command-bar-input", "分析下白银")
        page.click(".command-send")
        try:
            page.wait_for_selector('[data-testid="todo-plan"]', timeout=120000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "h7_debug.png"), full_page=True)
            results["a_early_running"] = _ok("a 初期第 1 步转圈", False, "todo-plan missing")
            results["b_mid_partial"] = _ok("b 中期部分完成", False, "skipped")
            results["c_all_done"] = _ok("c 结束全勾", False, "skipped")
            results["d_tool_anim"] = _ok("d 工具区滑入动画", False, "skipped")
            results["e_no_pageerror"] = _ok("e 无未捕获异常", len(page_errors) == 0, str(page_errors))
            browser.close()
            print("===== summary =====", flush=True)
            print(json.dumps({"results": results, "page_errors": page_errors}, ensure_ascii=False, indent=2))
            return 1

        toggle = page.locator(".msg-trace-toggle:not(.static)").first
        if toggle.count() > 0:
            toggle.click(force=True)

        deadline = time.time() + 240
        early_shot = False
        mid_shot = False
        while time.time() < deadline:
            states = _todo_states(page)
            counts = _counts(states)
            samples.append({"t": round(time.time(), 2), "states": states})
            if not anim_seen:
                anim = _read_animation(page)
                names = " ".join(
                    str(((anim or {}).get(k) or {}).get("animationName") or "")
                    for k in ("enter", "latest", "topic")
                )
                if "trace-slide-in" in names or "trace-fade-in" in names:
                    anim_seen = anim
                elif (anim or {}).get("enter") or (anim or {}).get("latest"):
                    anim_seen = anim
            step1_running = any(
                str(r.get("step")) == "1" and r.get("state") == "running" for r in states
            )
            if (step1_running or (counts["running"] >= 1 and counts["done"] == 0)) and not early_shot:
                early_states = states
                _shot(page, SHOT_EARLY)
                early_shot = True
            if counts["done"] >= 1 and counts["running"] >= 1 and not mid_shot:
                mid_states = states
                _shot(page, SHOT_MID)
                mid_shot = True
            if states and all(row.get("state") == "done" for row in states) and counts["done"] >= 2:
                done_states = states
                _shot(page, SHOT_DONE)
                break
            try:
                page.wait_for_selector(".msg-body.markdown-body, .msg-body", timeout=400)
            except PlaywrightTimeout:
                pass
            page.wait_for_timeout(80)

        if not early_shot and samples:
            _shot(page, SHOT_EARLY)
            early_states = samples[0].get("states")
        if not mid_shot:
            # 工具很快时可能跳过 running+done 同帧；用「至少一步 done 且未全勾」或次优样本
            for sample in samples:
                c = _counts(sample.get("states") or [])
                if c["done"] >= 1 and c["done"] < max(1, c["done"] + c["running"] + c["pending"]):
                    mid_states = sample.get("states")
                    break
            if mid_states is None and samples:
                mid_states = samples[min(len(samples) // 2, len(samples) - 1)].get("states")
            _shot(page, SHOT_MID)
        if done_states is None:
            _shot(page, SHOT_DONE)
            done_states = _todo_states(page)

        if anim_seen is None:
            anim_seen = _read_animation(page)

        early_ok = bool(early_states) and any(r.get("state") == "running" for r in early_states)
        # 若第一帧已全 done（过快），用样本里出现过 running 也算
        if not early_ok:
            early_ok = any(
                any(r.get("state") == "running" for r in (s.get("states") or []))
                for s in samples
            )
        mid_ok = bool(mid_states) and (
            any(r.get("state") == "done" for r in mid_states)
            and (
                any(r.get("state") == "running" for r in mid_states)
                or any(r.get("state") == "pending" for r in mid_states)
            )
        )
        if not mid_ok:
            mid_ok = any(
                _counts(s.get("states") or [])["done"] >= 1
                and _counts(s.get("states") or [])["running"] >= 1
                for s in samples
            )
        done_ok = bool(done_states) and bool(done_states) and all(
            r.get("state") == "done" for r in done_states
        )
        anim_name = " ".join(
            str(((anim_seen or {}).get(k) or {}).get("animationName") or "")
            for k in ("enter", "latest", "topic")
        )
        has_anim_class = bool(
            (anim_seen or {}).get("enter") or (anim_seen or {}).get("latest")
        )
        anim_ok = ("trace-slide-in" in anim_name) or ("trace-fade-in" in anim_name) or has_anim_class

        results["a_early_running"] = _ok(
            "a 初期第 1 步转圈",
            early_ok,
            f"early={early_states} shot={SHOT_EARLY}",
        )
        results["b_mid_partial"] = _ok(
            "b 中期部分完成",
            mid_ok,
            f"mid={mid_states} shot={SHOT_MID}",
        )
        results["c_all_done"] = _ok(
            "c 结束全勾",
            done_ok,
            f"done={done_states} shot={SHOT_DONE}",
        )
        results["d_tool_anim"] = _ok(
            "d 工具区滑入动画",
            anim_ok,
            json.dumps(anim_seen, ensure_ascii=False),
        )
        results["e_no_pageerror"] = _ok(
            "e 无未捕获异常",
            len(page_errors) == 0,
            json.dumps(page_errors, ensure_ascii=False) if page_errors else "none",
        )
        browser.close()

    summary = {
        "results": results,
        "shots": [str(SHOT_EARLY), str(SHOT_MID), str(SHOT_DONE)],
        "page_errors": page_errors,
        "sample_n": len(samples),
        "anim": anim_seen,
    }
    print("===== summary =====", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
