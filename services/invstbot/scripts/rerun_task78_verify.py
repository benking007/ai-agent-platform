#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手动重跑 task 78（中际旭创·均线躺平监控）验证 MAX_ITER/emergency 修复。
等价于 scheduler/manual 的触发路径：run_automation_task_async(task_id, trigger, user_id)。
"""
import asyncio
import json
import os
import sys
import time

# 生产环境变量（systemd 注入 /etc/myfund-prod.env；此处由调用方 source 后传入）
os.environ.setdefault("MYFUND_ENV", "prod")

sys.path.insert(0, "/root/workspace/ai-agent-platform/services/invstbot")


async def main() -> None:
    from app.automation_runner import is_task_running, run_automation_task_async
    from app.db import get_conn

    task_id = 78
    conn = get_conn()
    row = conn.execute(
        "SELECT id, name FROM automation_task WHERE id=? AND user_id=15",
        (task_id,),
    ).fetchone()
    if row is None:
        print(json.dumps({"ok": False, "error": "task not found"}, ensure_ascii=False))
        return
    name = row["name"]
    if is_task_running(task_id):
        print(json.dumps({"ok": False, "error": "task already running"}, ensure_ascii=False))
        return

    # 记录重跑前的最大 run_id，便于识别本次新 run
    before = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM automation_run WHERE task_id=?", (task_id,)
    ).fetchone()[0]
    print(json.dumps({"phase": "start", "task_id": task_id, "name": name,
                      "max_run_id_before": int(before)}, ensure_ascii=False), flush=True)

    started = time.time()
    result = await run_automation_task_async(task_id, "manual", user_id=15)
    elapsed = round(time.time() - started, 1)
    print(json.dumps({"phase": "done", "elapsed_s": elapsed, "result": result},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), flush=True)
        sys.exit(1)
