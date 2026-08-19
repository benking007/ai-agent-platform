#!/usr/bin/env python3
"""daily_reminder_check — 每日提醒触发器

每天 09:00 cron 跑一次。读 data/reminders.yaml，找到 remind_on == 今天 且尚未触发的
提醒，推钉钉 + 发邮件，触发后写到 data/reminder_state.json（同一 id 只推一次）。

字段约定见 reminders.yaml 顶部注释。

CLI：
  python3 scripts/daily_reminder_check.py                # 正常跑当日
  python3 scripts/daily_reminder_check.py --date YYYY-MM-DD  # 指定日期（会真推并写 state）
  python3 scripts/daily_reminder_check.py --test-id <id>     # 强制推单条（不写 state）
  python3 scripts/daily_reminder_check.py --list             # 列出全部 reminders 与已触发状态
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import (  # noqa: E402
    push_dingtalk,
    send_mail,
    yyyy_mm_dd,
)

import yaml  # type: ignore

DATA_DIR = SCRIPT_DIR.parent / "data"
REMINDERS_FILE = DATA_DIR / "reminders.yaml"
STATE_FILE = DATA_DIR / "reminder_state.json"

MAIL_TO = "ben.wangzj@gmail.com"


def _load_reminders() -> list[dict]:
    if not REMINDERS_FILE.exists():
        return []
    try:
        doc = yaml.safe_load(REMINDERS_FILE.read_text(encoding="utf-8")) or {}
        items = doc.get("reminders") or []
        return [r for r in items if isinstance(r, dict) and r.get("id") and r.get("remind_on")]
    except Exception as exc:  # noqa: BLE001
        print(f"[reminder] load reminders.yaml failed: {exc}", flush=True)
        return []


def _load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_state(s: dict) -> None:
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def _push_one(reminder: dict, *, write_state: bool = True) -> dict:
    """推一条提醒 = 钉钉 + 邮件，返回结果汇总。"""
    rid = reminder["id"]
    title = reminder.get("title") or rid
    body_md = reminder.get("body") or ""

    # 钉钉
    dt_body = f"# ⏰ 投资简报｜提醒触发\n\n**{title}**\n\n{body_md}\n\n---\n_reminder id: `{rid}`_"
    dt = push_dingtalk(title=f"投资简报｜{title[:60]}", body_md=dt_body)

    # 邮件
    mail_subject = f"[portfolio reminder] {title}"
    mail_body = (
        f"提醒触发：{title}\n\n"
        f"提醒 id: {rid}\n"
        f"提醒日期: {reminder.get('remind_on')}\n\n"
        f"--- 正文 ---\n\n{body_md}\n\n"
        f"--- 元信息 ---\n来自 portfolio-tracker / daily_reminder_check.py\n"
    )
    try:
        mail = send_mail(MAIL_TO, mail_subject, mail_body)
    except Exception as exc:  # noqa: BLE001
        mail = {"ok": False, "error": str(exc)}

    result = {
        "id": rid,
        "dingtalk": dt,
        "mail": mail,
        "fired_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    delivered = bool(dt.get("ok")) or bool(mail.get("ok"))
    if write_state and delivered:
        state = _load_state()
        fired = state.setdefault("fired", {})
        fired[rid] = {"fired_at": result["fired_at"], "title": title}
        _save_state(state)

    return result


def run_for_date(today: str) -> dict:
    """跑当日检查。返回汇总 dict。"""
    reminders = _load_reminders()
    state = _load_state()
    fired_ids = set((state.get("fired") or {}).keys())

    due = [r for r in reminders if r.get("remind_on") == today]
    pending = [r for r in due if r["id"] not in fired_ids]
    already_fired = [r for r in due if r["id"] in fired_ids]

    print(f"[reminder] date={today} total_loaded={len(reminders)} due_today={len(due)} "
          f"pending={len(pending)} already_fired={len(already_fired)}", flush=True)

    results = []
    for r in pending:
        print(f"[reminder] firing: {r['id']} - {r.get('title')}", flush=True)
        res = _push_one(r, write_state=True)
        print(f"            dingtalk={res['dingtalk'].get('ok')} mail={res['mail'].get('ok')}", flush=True)
        results.append(res)

    return {
        "date": today,
        "loaded": len(reminders),
        "due": len(due),
        "pending": len(pending),
        "fired_now": results,
        "already_fired_ids": [r["id"] for r in already_fired],
    }


def cmd_list() -> int:
    reminders = _load_reminders()
    state = _load_state()
    fired = (state.get("fired") or {})
    print(f"Loaded {len(reminders)} reminder(s):")
    for r in reminders:
        rid = r["id"]
        mark = "[FIRED]" if rid in fired else "[ARMED]"
        print(f"  {mark} {rid}  remind_on={r.get('remind_on')}  title={r.get('title')}")
        if rid in fired:
            print(f"           fired_at={fired[rid].get('fired_at')}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="daily reminder dispatcher")
    parser.add_argument("--date", help="run for specific date (YYYY-MM-DD), default = today")
    parser.add_argument("--test-id", help="force-push a single reminder by id, no state write")
    parser.add_argument("--list", action="store_true", help="list reminders + state and exit")
    args = parser.parse_args()

    if args.list:
        return cmd_list()

    if args.test_id:
        reminders = _load_reminders()
        match = next((r for r in reminders if r["id"] == args.test_id), None)
        if not match:
            print(f"[reminder] --test-id {args.test_id!r} not found", flush=True)
            return 2
        print(f"[reminder] TEST push (no state write): {match['id']}", flush=True)
        res = _push_one(match, write_state=False)
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 0 if res["dingtalk"].get("ok") or res["dingtalk"].get("skipped") else 1

    today = args.date or yyyy_mm_dd()
    summary = run_for_date(today)
    print(f"[reminder] summary: {json.dumps({k: v for k, v in summary.items() if k != 'fired_now'}, ensure_ascii=False)}",
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
