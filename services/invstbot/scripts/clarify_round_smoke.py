#!/usr/bin/env python3
"""多轮澄清：第 1 卡点选后 todo 不全勾，第 2 卡可点。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
BASE = "https://myfund.work"
from _jwt_secret import require_jwt_secret

JWT_SECRET = require_jwt_secret()
SHOT_CARD2 = ROOT / "clarify_card2_todo.png"
SHOT_CLICK = ROOT / "clarify_card2_clicked.png"
PROMPT = (
    "盯住 恒生电子，一直盯到 目标事件 发生。"
    "期间只在这三种情况下告诉我：出现影响该事件结果走向的信息、"
    "市场对该事件的预期发生了变化、或者出现了和我持有理由相关的变化。"
    "每次都说：变了什么、这对 目标事件 意味着什么、哪些尚未确认。"
    "请逐项澄清，每次只输出一个带 choices 的 ask_user JSON，先问目标事件。"
)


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


def _last_plan_states(page) -> list[dict]:
    return page.evaluate(
        """() => {
          const plans = document.querySelectorAll('[data-testid="todo-plan"]');
          if (!plans.length) return [];
          const last = plans[plans.length - 1];
          return Array.from(last.querySelectorAll('[data-todo-step]')).map((el) => ({
            step: el.getAttribute('data-todo-step'),
            state: el.getAttribute('data-todo-state'),
          }));
        }"""
    )


def _enabled_choices(card):
    return card.locator("button.ask-card-choice:not([disabled])")


def _composer_idle_js() -> str:
    return """() => {
      const el = document.querySelector('[data-editable="1"]');
      if (el) return el.getAttribute('contenteditable') === 'true';
      const input = document.querySelector('.command-bar-input');
      return !!(input && !input.disabled);
    }"""


def main() -> int:
    token = _token()
    results: dict[str, bool] = {}
    page_errors: list[str] = []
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
            "sessionStorage.removeItem('myfund_chat_session');"
            "localStorage.setItem('myfund_token', %s);"
            "localStorage.setItem('myfund_user', %s);"
            % (json.dumps(token), json.dumps(json.dumps(user, ensure_ascii=False)))
        )
        page.goto(f"{BASE}/chat", wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_selector(".command-bar-input, [data-editable='1']", timeout=20000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "clarify_debug.png"), full_page=True)
            print(f"debug url={page.url} shot={ROOT / 'clarify_debug.png'}", flush=True)
            raise

        page.fill(".command-bar-input", PROMPT)
        page.click(".command-send")

        cards = page.locator('[data-testid="ask-user-card"]')
        try:
            cards.first.wait_for(state="visible", timeout=180000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "clarify_debug.png"), full_page=True)
            results["a_first_card"] = _ok("a 第 1 张澄清卡出现", False, "timeout")
            results["b_todo_not_all_done"] = _ok("b 第 2 轮 todo 不全勾", False, "skipped")
            results["c_second_card_enabled"] = _ok("c 第 2 张卡可点", False, "skipped")
            results["d_second_click"] = _ok("d 第 2 张卡点击成功", False, "skipped")
            browser.close()
            print("===== summary =====", flush=True)
            print(json.dumps({"results": results, "page_errors": page_errors}, ensure_ascii=False, indent=2))
            return 1

        results["a_first_card"] = _ok("a 第 1 张澄清卡出现", True, f"n={cards.count()}")
        first = cards.first
        choice = _enabled_choices(first).first
        try:
            choice.wait_for(state="visible", timeout=10000)
            label = (choice.inner_text() or "").strip()
            choice.click(timeout=10000)
        except PlaywrightTimeout:
            results["b_todo_not_all_done"] = _ok("b 第 2 轮 todo 不全勾", False, "第 1 卡选项不可点")
            results["c_second_card_enabled"] = _ok("c 第 2 张卡可点", False, "skipped")
            results["d_second_click"] = _ok("d 第 2 张卡点击成功", False, "skipped")
            page.screenshot(path=str(ROOT / "clarify_debug.png"), full_page=True)
            browser.close()
            print("===== summary =====", flush=True)
            print(json.dumps({"results": results, "page_errors": page_errors}, ensure_ascii=False, indent=2))
            return 1

        try:
            page.wait_for_function(_composer_idle_js(), timeout=180000)
        except PlaywrightTimeout:
            page.screenshot(path=str(ROOT / "clarify_debug.png"), full_page=True)
            results["b_todo_not_all_done"] = _ok("b 第 2 轮 todo 不全勾", False, "首轮点选后任务未结束")
            results["c_second_card_enabled"] = _ok("c 第 2 张卡可点", False, "skipped")
            results["d_second_click"] = _ok("d 第 2 张卡点击成功", False, "skipped")
            browser.close()
            print("===== summary =====", flush=True)
            print(json.dumps({"results": results, "page_errors": page_errors}, ensure_ascii=False, indent=2))
            return 1

        page.wait_for_timeout(400)
        if cards.count() < 2:
            page.fill(
                ".command-bar-input",
                "请继续用 ask_user JSON 问我持有理由，必须带 choices 选项按钮，不要纯文本提问。",
            )
            page.click(".command-send")
            try:
                page.wait_for_function(
                    """() => {
                      const cards = document.querySelectorAll('[data-testid="ask-user-card"]');
                      const el = document.querySelector('[data-editable="1"]');
                      const idle = el
                        ? el.getAttribute('contenteditable') === 'true'
                        : !!(document.querySelector('.command-bar-input') && !document.querySelector('.command-bar-input').disabled);
                      return cards.length >= 2 && idle;
                    }""",
                    timeout=180000,
                )
            except PlaywrightTimeout:
                page.screenshot(path=str(ROOT / "clarify_debug.png"), full_page=True)
                todo_states = _last_plan_states(page)
                all_done = bool(todo_states) and all(row.get("state") == "done" for row in todo_states)
                results["b_todo_not_all_done"] = _ok(
                    "b 第 2 轮 todo 不全勾/灰态",
                    (not todo_states) or (not all_done),
                    f"states={todo_states} no-second-card",
                )
                results["c_second_card_enabled"] = _ok("c 第 2 张卡可点", False, "第 2 卡未出现")
                results["d_second_click"] = _ok("d 第 2 张卡点击成功", False, "skipped")
                browser.close()
                print("===== summary =====", flush=True)
                print(json.dumps({"results": results, "page_errors": page_errors}, ensure_ascii=False, indent=2))
                return 1

        page.wait_for_timeout(400)
        second = cards.nth(cards.count() - 1)
        second.scroll_into_view_if_needed()
        todo_states = _last_plan_states(page)
        all_done = bool(todo_states) and all(row.get("state") == "done" for row in todo_states)
        todo_ok = (not todo_states) or (not all_done)
        page.screenshot(path=str(SHOT_CARD2), full_page=True)
        results["b_todo_not_all_done"] = _ok(
            "b 第 2 轮 todo 不全勾/灰态",
            todo_ok,
            f"states={todo_states} shot={SHOT_CARD2}",
        )

        enabled = _enabled_choices(second)
        enabled_n = enabled.count()
        results["c_second_card_enabled"] = _ok(
            "c 第 2 张卡按钮可点",
            enabled_n > 0,
            f"enabled={enabled_n}",
        )

        click_ok = False
        clicked_label = ""
        if enabled_n > 0:
            btn = enabled.first
            clicked_label = (btn.inner_text() or "").strip()
            try:
                btn.click(timeout=8000)
                page.wait_for_timeout(600)
                click_ok = True
            except Exception as exc:
                click_ok = False
                clicked_label = f"{clicked_label} err={exc}"
        page.screenshot(path=str(SHOT_CLICK), full_page=True)
        if click_ok:
            user_hit = page.locator(".msg-user").filter(has_text=clicked_label).count() > 0
            still_enabled = _enabled_choices(second).count()
            click_ok = user_hit or still_enabled == 0
        results["d_second_click"] = _ok(
            "d 第 2 张卡点击成功",
            click_ok,
            f"label={clicked_label!r} shot={SHOT_CLICK}",
        )
        results["e_no_pageerror"] = _ok(
            "e 无未捕获异常",
            len(page_errors) == 0,
            json.dumps(page_errors, ensure_ascii=False) if page_errors else "none",
        )
        browser.close()

    summary = {
        "results": results,
        "shots": [str(SHOT_CARD2), str(SHOT_CLICK)],
        "page_errors": page_errors,
        "first_choice": label,
        "prompt": PROMPT,
    }
    print("===== summary =====", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
