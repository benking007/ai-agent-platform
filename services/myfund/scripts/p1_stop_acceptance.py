#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 真机验收 1：用户点停止后,回答是否落库(修复前会丢)。"""
import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8010"
TOKEN = open("/tmp/bk_token.txt").read().strip()


def api(path, payload=None, method="GET", timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            return r.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def messages(sid):
    code, payload = api(f"/api/chat/sessions/{sid}")
    if code != 200:
        return code, []
    for key in ("messages", "items", "history"):
        if isinstance(payload.get(key), list):
            return code, payload[key]
    return code, payload if isinstance(payload, list) else []


code, started = api("/api/chat", {"message": "全面分析 600519 贵州茅台"}, "POST")
print("提交:", code, started.get("job_id"), "session:", started.get("session_id"))
job, sid = started.get("job_id"), started.get("session_id")

# 等到确实在跑且已有工具调用,再停
t0 = time.time()
while time.time() - t0 < 180:
    time.sleep(6)
    _, st = api(f"/api/chat/jobs/{job}")
    tools = st.get("tool_calls") or []
    if st.get("status") in ("done", "failed", "stopped"):
        print("任务已自行终态:", st.get("status"))
        break
    if len(tools) >= 2 or time.time() - t0 > 45:
        print(f"运行中 {int(time.time()-t0)}s, 工具 {len(tools)} 次 -> 触发停止")
        break

code, res = api(f"/api/chat/sessions/{sid}/stop", {}, "POST")
print("停止请求:", code, str(res)[:120])

# 等终态
t0 = time.time()
final = None
while time.time() - t0 < 180:
    time.sleep(5)
    _, st = api(f"/api/chat/jobs/{job}")
    if st.get("status") in ("stopped", "done", "failed"):
        final = st.get("status")
        break
print("终态:", final)

time.sleep(3)
code, msgs = messages(sid)
print("会话历史 HTTP:", code, "消息数:", len(msgs))
roles = [m.get("role") for m in msgs if isinstance(m, dict)]
print("角色序列:", roles)
assistant = [m for m in msgs if isinstance(m, dict) and m.get("role") == "assistant"]
print("助理消息条数:", len(assistant))
if assistant:
    last = assistant[-1]
    content = last.get("content") or ""
    print("末条助理长度:", len(content))
    print("末条前 200 字:", content[:200].replace("\n", " | "))
else:
    print("!! 没有助理消息 —— 回答可能已丢失")
json.dump({"job": job, "session": sid, "final": final, "msgs": msgs},
          open("/tmp/p1_stop_acceptance.json", "w"), ensure_ascii=False, indent=2)
