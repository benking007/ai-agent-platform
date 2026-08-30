#!/usr/bin/env python3
"""Capture chat send flicker: empty-state flash after send / follow-up.

Usage:
  python3 flicker_chat_send.py [--label before|after]
"""
from __future__ import annotations

import argparse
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
OUT = ROOT / "flicker-evidence"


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


def _install_probe(page) -> None:
    page.evaluate(
        """() => {
          window.__flicker = [];
          window.__chatStreamNode = null;
          window.__chatStreamRemounts = 0;
          const snap = (reason) => {
            const empty = document.querySelector('[data-testid="chat-empty-state"], .empty-state');
            const hero = document.querySelector('.home-hero');
            const stream = document.querySelector('[data-testid="chat-stream"], .chat-stream');
            const msgs = document.querySelectorAll('.msg');
            if (stream) {
              if (window.__chatStreamNode && window.__chatStreamNode !== stream) {
                window.__chatStreamRemounts += 1;
              }
              if (!window.__chatStreamNode) window.__chatStreamNode = stream;
            }
            window.__flicker.push({
              t: Math.round(performance.now()),
              reason,
              url: location.href,
              empty: !!empty,
              emptyText: empty ? String(empty.textContent || '').trim().slice(0, 80) : '',
              hero: !!hero,
              stream: !!stream,
              msgCount: msgs.length,
              remounts: window.__chatStreamRemounts,
            });
          };
          window.__flickerSnap = snap;
          snap('probe-start');
          const obs = new MutationObserver(() => snap('mutation'));
          obs.observe(document.body, { childList: true, subtree: true });
          window.__flickerObs = obs;
        }"""
    )


def _read_probe(page) -> dict:
    return page.evaluate(
        """() => ({
          frames: window.__flicker || [],
          remounts: window.__chatStreamRemounts || 0,
        })"""
    )


def _empty_after_send(frames, send_t, within_ms=None):
    out = []
    for f in frames:
        t = f.get("t", 0)
        if t < send_t or not f.get("empty"):
            continue
        if within_ms is not None and t > send_t + within_ms:
            continue
        out.append(f)
    return out


def _write_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _send(page, text: str) -> None:
    box = page.locator(".command-bar-input").first
    box.click()
    box.fill(text)
    page.click(".command-send")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="before", choices=("before", "after"))
    args = parser.parse_args()
    label = args.label
    out = OUT / label
    out.mkdir(parents=True, exist_ok=True)

    token = _token()
    user = {
        "id": 3,
        "username": "atester",
        "display_name": "atester",
        "role": "admin",
        "balance": 0,
        "preferences": {"theme": "light", "language": "zh", "agent_persona": ""},
    }
    results = {}
    page_errors = []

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
            page.screenshot(path=str(out / "debug_load.png"), full_page=True)
            print(f"load failed url={page.url} shot={out / 'debug_load.png'}", flush=True)
            browser.close()
            return 1

        _install_probe(page)
        page.screenshot(path=str(out / "00_idle.png"), full_page=True)

        stamp = int(time.time())
        _send(page, f"闪烁复现新会话 {stamp}")
        t0 = page.evaluate("() => Math.round(performance.now())")
        deadline = time.time() + 4
        empty_shot = False
        while time.time() < deadline:
            snap = page.evaluate(
                """() => {
                  const empty = document.querySelector('[data-testid="chat-empty-state"], .empty-state');
                  return {
                    empty: !!empty,
                    msgCount: document.querySelectorAll('.msg').length,
                    url: location.href,
                  };
                }"""
            )
            if snap.get("empty") and not empty_shot:
                page.screenshot(path=str(out / "01_new_empty_flash.png"), full_page=True)
                empty_shot = True
            page.wait_for_timeout(16)
        page.screenshot(path=str(out / "02_new_after_4s.png"), full_page=True)

        probe1 = _read_probe(page)
        empty_frames_new = _empty_after_send(probe1["frames"], t0)
        empty_100_new = _empty_after_send(probe1["frames"], t0, 100)
        results["new_session"] = {
            "empty_frames": len(empty_frames_new),
            "empty_within_100ms": len(empty_100_new),
            "empty_sample": empty_frames_new[:8],
            "remounts": probe1["remounts"],
            "url": page.url,
            "msg_count": page.locator(".msg").count(),
        }
        _write_json(out / "new_session_frames.json", probe1)

        # Follow-up on the same (now URL-bound) session
        try:
            page.wait_for_url("**/chat?session=*", timeout=15000)
        except PlaywrightTimeout:
            pass
        _install_probe(page)
        _send(page, f"闪烁复现补充 {stamp}")
        t1 = page.evaluate("() => Math.round(performance.now())")
        deadline = time.time() + 3
        empty_shot2 = False
        while time.time() < deadline:
            empty = page.locator('[data-testid="chat-empty-state"], .empty-state')
            if empty.count() > 0 and not empty_shot2:
                page.screenshot(path=str(out / "03_followup_empty_flash.png"), full_page=True)
                empty_shot2 = True
            page.wait_for_timeout(16)
        page.screenshot(path=str(out / "04_followup_after_3s.png"), full_page=True)
        probe2 = _read_probe(page)
        empty_frames_fu = _empty_after_send(probe2["frames"], t1)
        empty_100_fu = _empty_after_send(probe2["frames"], t1, 100)
        results["followup"] = {
            "empty_frames": len(empty_frames_fu),
            "empty_within_100ms": len(empty_100_fu),
            "empty_sample": empty_frames_fu[:8],
            "remounts": probe2["remounts"],
            "url": page.url,
            "msg_count": page.locator(".msg").count(),
        }
        _write_json(out / "followup_frames.json", probe2)

        # Second follow-up
        _install_probe(page)
        _send(page, f"闪烁复现再补 {stamp}")
        t2 = page.evaluate("() => Math.round(performance.now())")
        deadline = time.time() + 3
        empty_shot3 = False
        while time.time() < deadline:
            empty = page.locator('[data-testid="chat-empty-state"], .empty-state')
            if empty.count() > 0 and not empty_shot3:
                page.screenshot(path=str(out / "05_followup2_empty_flash.png"), full_page=True)
                empty_shot3 = True
            page.wait_for_timeout(16)
        page.screenshot(path=str(out / "06_followup2_after_3s.png"), full_page=True)
        probe3 = _read_probe(page)
        empty_frames_fu2 = _empty_after_send(probe3["frames"], t2)
        empty_100_fu2 = _empty_after_send(probe3["frames"], t2, 100)
        results["followup2"] = {
            "empty_frames": len(empty_frames_fu2),
            "empty_within_100ms": len(empty_100_fu2),
            "empty_sample": empty_frames_fu2[:8],
            "remounts": probe3["remounts"],
            "url": page.url,
            "msg_count": page.locator(".msg").count(),
        }
        _write_json(out / "followup2_frames.json", probe3)

        # Assertions used for --label after
        fail = False
        if label == "after":
            for key in ("new_session", "followup", "followup2"):
                if results[key]["empty_within_100ms"] > 0 or results[key]["empty_frames"] > 0:
                    print(
                        f"[FAIL] {key} empty_frames={results[key]['empty_frames']} "
                        f"within_100ms={results[key]['empty_within_100ms']}",
                        flush=True,
                    )
                    fail = True
                elif results[key]["remounts"] > 0:
                    print(f"[FAIL] {key} remounts={results[key]['remounts']}", flush=True)
                    fail = True
                else:
                    print(f"[PASS] {key} no empty-state / remount", flush=True)
        else:
            for key in ("new_session", "followup", "followup2"):
                print(
                    f"[{label}] {key} empty_frames={results[key]['empty_frames']} "
                    f"within_100ms={results[key].get('empty_within_100ms')} "
                    f"remounts={results[key]['remounts']} msgs={results[key]['msg_count']}",
                    flush=True,
                )

        results["page_errors"] = page_errors
        _write_json(out / "summary.json", results)
        browser.close()

    print(json.dumps(results, ensure_ascii=False, indent=2), flush=True)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
