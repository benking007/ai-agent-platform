#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 真机验收 2：服务重启(模拟崩溃)后,孤儿 job 是否被收口且历史不重复/不串。"""
import json
import subprocess
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8010"
TOKEN = open("/tmp/bk_token.txt").read().strip()


def api(path, payload=None, method="GET", timeout=90):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            return r.status, (json.loads(body) if body.strip() else {})
    except Exception as exc:  # noqa: BLE001 - 服务正在重启
        return 0, {"_err": str(exc)[:120]}


def messages(sid):
    code, payload = api(f"/api/chat/sessions/{sid}")
    if code != 200:
        return code, []
    for key in ("messages", "items", "history"):
        if isinstance(payload.get(key), list):
            return code, payload[key]
    return code, payload if isinstance(payload, list) else []


code, started = api("/api/chat", {"message": "全面分析 600519 贵州茅台"}, "POST")
job, sid = started.get("job_id"), started.get("session_id")
print("提交:", code, job, "session:", sid)

time.sleep(40)
_, st = api(f"/api/chat/jobs/{job}")
print("重启前状态:", st.get("status"), "| 工具:", len(st.get("tool_calls") or []),
      "| 已有答案:", bool(st.get("answer")))

print("--- systemctl restart myfund ---")
print(subprocess.run(["systemctl", "restart", "myfund"], capture_output=True).returncode)
time.sleep(20)

t0 = time.time()
final = None
while time.time() - t0 < 240:
    code, st = api(f"/api/chat/jobs/{job}")
    if code == 200 and st.get("status") in ("stopped", "done", "failed"):
        final = st.get("status")
        print(f"恢复后 job 终态: {final} (HTTP {code}) | 答案长度: {len(st.get('answer') or '')}")
        break
    time.sleep(8)
if final is None:
    print("!! 重启后 job 未在 4 分钟内转终态")

time.sleep(3)
code, msgs = messages(sid)
roles = [m.get("role") for m in msgs if isinstance(m, dict)]
print("会话历史 HTTP:", code, "| 消息数:", len(msgs), "| 角色:", roles)
assistant = [m for m in msgs if isinstance(m, dict) and m.get("role") == "assistant"]
print("助理消息条数:", len(assistant), "(应为 0 或 1,不得 >1)")
if assistant:
    print("末条长度:", len(assistant[-1].get("content") or ""))
    print("末条前 160 字:", (assistant[-1].get("content") or "")[:160].replace("\n", " | "))
json.dump({"job": job, "session": sid, "final": final, "msgs": msgs},
          open("/tmp/p1_restart_acceptance.json", "w"), ensure_ascii=False, indent=2)
