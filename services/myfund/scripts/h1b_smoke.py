# -*- coding: utf-8 -*-
"""H1b 冒烟：记忆单测 + 跨会话蒸馏召回（第二条新会话）。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

Q1 = "我持有 5 万股贵州茅台，成本 1100，长期持有"
Q2 = "我的持仓成本是多少？"


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def run_unit() -> bool:
    print("===== 1) H1b unit =====", flush=True)
    py = ROOT / ".venv" / "bin" / "python"
    exe = str(py) if py.is_file() else sys.executable
    proc = subprocess.run(
        [exe, "-m", "unittest", "tests.test_memory", "-q"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=90,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2000:])
    tail = out.strip().splitlines()[-1] if out.strip() else ""
    return _ok("unit H1b", proc.returncode == 0, tail)


def _login(client: httpx.Client, base: str) -> tuple[dict, str]:
    user = os.environ.get("MYFUND_SMOKE_USER") or f"h1bsmoke_{int(time.time())}"
    password = os.environ.get("MYFUND_SMOKE_PASS") or "pass1234"
    res = client.post(f"{base}/api/auth/login", json={"username": user, "password": password})
    if res.status_code >= 400:
        res = client.post(
            f"{base}/api/auth/register",
            json={"username": user, "password": password},
        )
    res.raise_for_status()
    return {"Authorization": f"Bearer {res.json()['token']}"}, user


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
                        "text": (e.get("text") or "")[:160],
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


def _db_path() -> Path:
    return Path(os.environ.get("DB_PATH") or str(ROOT / "data" / "myfund.db"))


def _user_id(username: str) -> int | None:
    path = _db_path()
    if not path.is_file():
        return None
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("SELECT id FROM user WHERE username = ?", (username,)).fetchone()
        return int(row[0]) if row else None
    finally:
        conn.close()


def _memory_rows(user_id: int) -> list[dict]:
    path = _db_path()
    if not path.is_file():
        return []
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, what, detail, source, created_at, updated_at "
            "FROM user_memory WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _wait_memory(user_id: int, timeout: float = 45.0) -> list[dict]:
    deadline = time.time() + timeout
    last: list[dict] = []
    while time.time() < deadline:
        last = _memory_rows(user_id)
        blob = " ".join(f"{r.get('what','')} {r.get('detail','')}" for r in last)
        if "茅台" in blob or "1100" in blob:
            return last
        time.sleep(1.5)
    return last


def run_live() -> dict:
    print("===== 2) 跨会话真实 chat =====", flush=True)
    base = os.environ.get("MYFUND_SMOKE_BASE", "http://127.0.0.1:8010").rstrip("/")
    out = {
        "q1": Q1,
        "a1": "",
        "q2": Q2,
        "a2": "",
        "session1": None,
        "session2": None,
        "memory": [],
        "search_called": False,
        "ok": False,
    }
    with httpx.Client(timeout=httpx.Timeout(30.0)) as client:
        health = client.get(f"{base}/api/health")
        if not _ok("health", health.status_code == 200, health.text[:200]):
            return out
        headers, username = _login(client, base)
        uid = _user_id(username)
        _ok("resolve user_id", uid is not None, str(uid))

        created1 = client.post(f"{base}/api/chat", headers=headers, json={"message": Q1})
        if not _ok("POST q1", created1.status_code == 202, created1.text[:300]):
            return out
        job1 = created1.json()
        out["session1"] = job1.get("session_id")
        status1 = _poll(client, base, headers, job1["job_id"])
        out["a1"] = status1.get("answer") or ""
        _dump_turn("turn1", job1, status1)
        t1_ok = status1.get("status") == "done" and bool(out["a1"].strip())
        _ok("turn1 done+answer", t1_ok, out["a1"][:180])

        memory = _wait_memory(uid) if uid else []
        out["memory"] = memory
        blob = " ".join(f"{r.get('what','')} {r.get('detail','')}" for r in memory)
        mem_ok = ("茅台" in blob or "600519" in blob) and "1100" in blob
        _ok("distill user_memory", mem_ok, json.dumps(memory, ensure_ascii=False)[:400])

        created2 = client.post(f"{base}/api/chat", headers=headers, json={"message": Q2})
        if not _ok("POST q2 new session", created2.status_code == 202, created2.text[:300]):
            return out
        job2 = created2.json()
        out["session2"] = job2.get("session_id")
        if out["session2"] == out["session1"]:
            _ok("new session", False, str(out["session2"]))
            return out
        _ok("new session", True, f"{out['session1']} -> {out['session2']}")
        status2 = _poll(client, base, headers, job2["job_id"])
        out["a2"] = status2.get("answer") or ""
        _dump_turn("turn2", job2, status2)
        labels = [e.get("label") for e in (status2.get("events") or [])]
        out["search_called"] = "memory_search" in labels
        mentioned = "1100" in out["a2"] and ("茅台" in out["a2"] or "600519" in out["a2"])
        t2_ok = (
            status2.get("status") == "done"
            and bool(out["a2"].strip())
            and out["search_called"]
            and mentioned
        )
        _ok("turn2 memory_search", out["search_called"], str(labels))
        _ok("turn2 mentions 1100/茅台", mentioned, out["a2"][:240])

        out["ok"] = bool(t1_ok and mem_ok and t2_ok)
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
                "session1": live.get("session1"),
                "session2": live.get("session2"),
                "memory": live.get("memory"),
                "search_called": live.get("search_called"),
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
