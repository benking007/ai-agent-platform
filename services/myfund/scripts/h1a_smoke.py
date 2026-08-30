# -*- coding: utf-8 -*-
"""H1a 冒烟：history 单测 + 同 session 两轮追问（第二条无需重复标的）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

Q1 = "恒生电子600570市盈率多少"
Q2 = "那它的市净率呢"


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def run_unit() -> bool:
    print("===== 1) H1a unit =====", flush=True)
    py = ROOT / ".venv" / "bin" / "python"
    exe = str(py) if py.is_file() else sys.executable
    proc = subprocess.run(
        [
            exe,
            "-m",
            "unittest",
            "tests.test_agent_runtime.TestHistoryInjection",
            "tests.test_chat_sessions.ChatSessionApiTests.test_load_session_history_recent_user_assistant_only",
            "tests.test_chat_p3.ChatP3ApiTest.test_reuse_session_passes_prior_history_to_agent",
            "-q",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=90,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2000:])
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("unit H1a", proc.returncode == 0, tail)


def _login(client: httpx.Client, base: str) -> dict:
    user = os.environ.get("MYFUND_SMOKE_USER") or f"h1asmoke_{int(time.time())}"
    password = os.environ.get("MYFUND_SMOKE_PASS") or "pass1234"
    res = client.post(f"{base}/api/auth/login", json={"username": user, "password": password})
    if res.status_code >= 400:
        res = client.post(
            f"{base}/api/auth/register",
            json={"username": user, "password": password},
        )
    res.raise_for_status()
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _poll(client: httpx.Client, base: str, headers: dict, job_id: str, timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        res = client.get(f"{base}/api/chat/jobs/{job_id}", headers=headers)
        if res.status_code == 200:
            last = res.json()
            if last.get("status") in {"done", "failed"}:
                return last
        time.sleep(2)
    raise TimeoutError(f"job {job_id} timeout last={last}")


def _dump_turn(title: str, created: dict, status: dict) -> None:
    print(f"----- {title} -----", flush=True)
    print(
        json.dumps(
            {
                "created": created,
                "status": status.get("status"),
                "answer": status.get("answer"),
                "events": [
                    {
                        "kind": e.get("kind"),
                        "label": e.get("label"),
                        "text": (e.get("text") or "")[:120],
                    }
                    for e in (status.get("events") or [])
                ],
                "model": status.get("model"),
                "log_path": status.get("log_path"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


def run_live() -> dict:
    print("===== 2) 同 session 两轮真实 chat =====", flush=True)
    base = os.environ.get("MYFUND_SMOKE_BASE", "http://127.0.0.1:8010").rstrip("/")
    out = {"q1": "", "a1": "", "q2": "", "a2": "", "session_id": None, "ok": False}
    with httpx.Client(timeout=httpx.Timeout(30.0)) as client:
        health = client.get(f"{base}/api/health")
        if not _ok("health", health.status_code == 200, health.text[:200]):
            return out
        headers = _login(client, base)

        created1 = client.post(f"{base}/api/chat", headers=headers, json={"message": Q1})
        if not _ok("POST q1", created1.status_code == 202, created1.text[:300]):
            return out
        job1 = created1.json()
        out["session_id"] = job1.get("session_id")
        status1 = _poll(client, base, headers, job1["job_id"])
        out["q1"] = Q1
        out["a1"] = status1.get("answer") or ""
        _dump_turn("turn1", job1, status1)
        t1_ok = status1.get("status") == "done" and bool(out["a1"].strip())
        _ok("turn1 done+answer", t1_ok, out["a1"][:180])

        created2 = client.post(
            f"{base}/api/chat",
            headers=headers,
            json={"message": Q2, "session_id": out["session_id"]},
        )
        if not _ok("POST q2", created2.status_code == 202, created2.text[:300]):
            return out
        job2 = created2.json()
        if job2.get("session_id") != out["session_id"]:
            _ok("same session", False, str(job2.get("session_id")))
            return out
        status2 = _poll(client, base, headers, job2["job_id"])
        out["q2"] = Q2
        out["a2"] = status2.get("answer") or ""
        _dump_turn("turn2", job2, status2)
        mentioned = "恒生电子" in out["a2"] or "600570" in out["a2"]
        t2_ok = status2.get("status") == "done" and bool(out["a2"].strip()) and mentioned
        _ok("turn2 mentions 恒生电子/600570", t2_ok, out["a2"][:240])

        log_ok = True
        for st in (status1, status2):
            log_path = st.get("log_path") or ""
            if log_path and Path(log_path).is_file():
                log = Path(log_path).read_text(encoding="utf-8", errors="replace")
                log_ok = log_ok and "[event] " in log
        _ok("event logs", log_ok)

        out["ok"] = bool(t1_ok and t2_ok and log_ok)
        return out


def main() -> int:
    unit_ok = run_unit()
    live = run_live()
    print("===== summary =====")
    print(
        json.dumps(
            {
                "unit": unit_ok,
                "live_ok": live.get("ok"),
                "session_id": live.get("session_id"),
                "q1": live.get("q1"),
                "a1": live.get("a1"),
                "q2": live.get("q2"),
                "a2": live.get("a2"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if unit_ok and live.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
