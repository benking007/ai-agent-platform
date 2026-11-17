#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F1/F2/F3 自选基金三卡真实冒烟（Lane C 收尾验证）。

流程：注册测试用户 → 加 3 只自选基金 → 创建 F1_FUND_PREVIEW / F2_EST_ALERT /
F3_LOOKTHROUGH 三个任务（enabled=false 避免调度器干扰）→ 等 active →
并行手动 run → 轮询 run 终态 → 验证产物非空壳 → 清理（删任务 + 删自选）。

用法：
    .venv/bin/python scripts/f123_smoke.py [--base http://127.0.0.1:8010] [--keep]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import string
import sys
import time

import httpx

BASE = os.environ.get("MYFUND_SMOKE_BASE", "http://127.0.0.1:8010")
FUNDS = ["000001", "002963", "018388"]  # 华夏成长 / 002963 / 018388（真实场外基金）
TASKS = [
    ("F1_FUND_PREVIEW", "F1冒烟_盘前解读", "daily", "08:40"),
    ("F2_EST_ALERT", "F2冒烟_估算预警", "interval", "30m"),
    ("F3_LOOKTHROUGH", "F3冒烟_穿仓分析", "daily", "08:00"),
]
WAIT_ACTIVE = 180
WAIT_RUN = 420  # 单任务最多等 7 分钟


def rand_suffix() -> str:
    return str(int(time.time())) + "".join(random.choices(string.digits, k=3))


def api(client: httpx.Client, method: str, path: str, **kw):
    r = client.request(method, BASE + path, **kw)
    try:
        body = r.json()
    except Exception:
        body = r.text[:300]
    return r.status_code, body


def wait_active(client, headers, task_id, timeout=WAIT_ACTIVE):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, body = api(client, "GET", f"/api/automations/{task_id}", headers=headers)
        if code == 200:
            st = body.get("status")
            if st == "active":
                return body
            if st == "failed":
                raise RuntimeError(f"任务 {task_id} 构建失败: {body.get('error') or body}")
        time.sleep(3)
    raise RuntimeError(f"任务 {task_id} 未在 {timeout}s 内 active")


def latest_manual_run(client, headers, task_id):
    code, body = api(
        client, "GET", f"/api/automations/runs?task_id={task_id}&limit=10", headers=headers
    )
    if code != 200:
        return None
    runs = body.get("runs") or []
    for run in runs:
        if run.get("trigger") == "manual":
            return run
    return runs[0] if runs else None


def wait_run(client, headers, task_id, timeout=WAIT_RUN):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        run = latest_manual_run(client, headers, task_id)
        if run:
            last = run
            if run.get("status") in ("success", "failed", "waiting_user", "waiting_proposal"):
                return run
        time.sleep(5)
    return last


def verify_output(run, allow_silent=False) -> tuple[bool, str]:
    if not run:
        return False, "无 run 记录"
    st = run.get("status")
    if st != "success":
        return False, f"status={st} error={run.get('error')}"
    path = run.get("output_path") or ""
    name = run.get("output_name") or ""
    if path and os.path.isfile(path):
        size = os.path.getsize(path)
        ok = size > 200
        return ok, f"output={name or path.split('/')[-1]} size={size}B {'✓' if ok else '✗ 疑似空壳'}"
    if allow_silent:
        # 预警/信号类任务未触发阈值时走静默分支：success 且不产产物，属预期
        return True, "未触发阈值，静默完成（预期分支）"
    return False, f"output_path 缺失或不存在: {path}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--keep", action="store_true", help="跑完不清理任务/自选")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    client = httpx.Client(timeout=30.0)
    user = f"smoke_f123_{rand_suffix()}@test.local"
    password = "Smoke!" + "".join(random.choices(string.ascii_letters + string.digits, k=10))

    print(f"[1/6] 建测试用户 {user}（SQL 直建，email=username）")
    # 登录仅认 email 字段；旧 username 注册流程 email 为空登不进，故直建。
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.auth import hash_password  # noqa: E402
    from app.db import get_conn  # noqa: E402

    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, email, password_hash, enabled, created_at) "
                "VALUES (?, ?, ?, 1, datetime('now'))",
                (user, user, hash_password(password)),
            )
            uid = cur.lastrowid
        print(f"  + user id={uid}")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL 建用户: {exc}")
        return 1
    code, body = api(client, "POST", "/api/auth/login",
                     json={"email": user, "password": password})
    if code != 200:
        print(f"FAIL 登录: {code} {body}")
        return 1
    token = body.get("token") or body.get("access_token")
    if not token:
        print(f"FAIL 无 token: {body}")
        return 1
    headers = {"Authorization": f"Bearer {token}"}

    print("[2/6] 添加自选基金", FUNDS)
    added_ids = []
    for code_ in FUNDS:
        c, b = api(client, "POST", "/api/watchlist",
                   json={"type": "fund", "symbol": code_}, headers=headers)
        if c in (200, 201):
            added_ids.append(b.get("id"))
            print(f"  + {code_} ok")
        else:
            print(f"  ! {code_} {c} {b}")

    print("[3/6] 创建 F1/F2/F3 任务（enabled=false）")
    task_ids = {}
    for task_type, name, sched, value in TASKS:
        c, b = api(client, "POST", "/api/automations",
                   json={"name": name, "task_type": task_type,
                         "schedule_type": sched, "schedule_value": value,
                         "enabled": False},
                   headers=headers)
        if c not in (200, 201):
            print(f"FAIL 创建 {task_type}: {c} {b}")
            return 1
        task_ids[task_type] = b.get("id")
        print(f"  + {task_type} id={b.get('id')} status={b.get('status')}")

    print("[4/6] 等待全部任务 active")
    for task_type, tid in task_ids.items():
        wait_active(client, headers, tid)
        print(f"  ✓ {task_type} active")

    print("[5/6] 并行手动 run 并轮询")
    for task_type, tid in task_ids.items():
        # 创建后 enabled 会被置 true，daily/interval 无历史 run 会被调度器立即补跑占住；
        # 手动 run 遇 409 等待重试（最长 90s），调度器 run 释放后再受理。
        c, b = 409, {}
        waited = 0
        while c == 409 and waited < 90:
            c, b = api(client, "POST", f"/api/automations/{tid}/run", headers=headers)
            if c == 409:
                time.sleep(10)
                waited += 10
        if c != 202:
            print(f"FAIL run {task_type}: {c} {b}")
            return 1
        print(f"  → {task_type} run 已受理")
    results = {}
    deadline = time.time() + WAIT_RUN
    pending = set(task_ids)
    while pending and time.time() < deadline:
        for task_type in list(pending):
            run = latest_manual_run(client, headers, task_ids[task_type])
            if run and run.get("status") in ("success", "failed", "waiting_user", "waiting_proposal"):
                results[task_type] = run
                pending.discard(task_type)
        time.sleep(5)
    for task_type in pending:
        results[task_type] = latest_manual_run(client, headers, task_ids[task_type])

    all_ok = True
    for task_type, run in results.items():
        ok, detail = verify_output(run, allow_silent=(task_type == "F2_EST_ALERT"))
        all_ok = all_ok and ok
        print(f"  {'✓' if ok else '✗'} {task_type}: {detail}")

    if not args.keep:
        print("[6/6] 清理任务与自选")
        for task_type, tid in task_ids.items():
            c, b = api(client, "DELETE", f"/api/automations/{tid}", headers=headers)
            print(f"  - 任务 {task_type} {c}")
        for wid in added_ids:
            if wid:
                c, b = api(client, "DELETE", f"/api/watchlist/{wid}", headers=headers)
                print(f"  - 自选 {wid} {c}")
    else:
        print("[6/6] --keep：未清理（任务与自选保留）")

    print(f"\nRESULT: {'PASS' if all_ok else 'FAIL'} user={user}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
