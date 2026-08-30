# -*- coding: utf-8 -*-
"""P3 冒烟：单测 + 真实 chat 链路 + 可选图片 + 全量回归入口说明。

真实链路默认打本机 myfund（MYFUND_SMOKE_BASE，默认 http://127.0.0.1:8010）。
凭据：MYFUND_SMOKE_USER / MYFUND_SMOKE_PASS；缺省则现场注册一次性账号。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROMPT = "帮我查一下贵州茅台最新价格，一句话回答"
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _ok(name: str, ok: bool, evidence: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {evidence}", flush=True)
    return ok


def run_unit() -> bool:
    print("===== 1) tests/test_chat_p3.py =====", flush=True)
    py = ROOT / ".venv" / "bin" / "python"
    exe = str(py) if py.is_file() else sys.executable
    proc = subprocess.run(
        [exe, "-m", "unittest", "tests.test_chat_p3", "-q"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print(out[-2000:])
    return _ok("unit test_chat_p3", proc.returncode == 0, out.strip().splitlines()[-1] if out.strip() else "")


_SMOKE_AUTH: tuple[dict, dict] | None = None


def _login(client: httpx.Client, base: str) -> tuple[dict, dict]:
    global _SMOKE_AUTH
    if _SMOKE_AUTH is not None:
        return _SMOKE_AUTH
    user = os.environ.get("MYFUND_SMOKE_USER") or f"p3smoke_{int(time.time())}"
    password = os.environ.get("MYFUND_SMOKE_PASS") or "pass1234"
    res = client.post(f"{base}/api/auth/login", json={"username": user, "password": password})
    if res.status_code >= 400:
        res = client.post(
            f"{base}/api/auth/register",
            json={"username": user, "password": password},
        )
    res.raise_for_status()
    body = res.json()
    _SMOKE_AUTH = ({"Authorization": f"Bearer {body['token']}"}, body)
    return _SMOKE_AUTH


def _poll(client: httpx.Client, base: str, headers: dict, job_id: str, timeout: float = 120.0) -> dict:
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


def run_live() -> dict:
    print("===== 2) 真实 POST /api/chat =====", flush=True)
    base = os.environ.get("MYFUND_SMOKE_BASE", "http://127.0.0.1:8010").rstrip("/")
    timeout = httpx.Timeout(30.0)
    out = {"answer": "", "events": [], "job_id": "", "charge": None, "ok": False}
    with httpx.Client(timeout=timeout) as client:
        health = client.get(f"{base}/api/health")
        if not _ok("health", health.status_code == 200, health.text[:200]):
            return out
        headers, me = _login(client, base)
        created = client.post(f"{base}/api/chat", headers=headers, json={"message": PROMPT})
        if not _ok("POST /api/chat", created.status_code == 202, created.text[:300]):
            return out
        job = created.json()
        out["job_id"] = job["job_id"]
        print(json.dumps({"created": job}, ensure_ascii=False), flush=True)
        status = _poll(client, base, headers, job["job_id"])
        out["answer"] = status.get("answer") or ""
        out["events"] = status.get("events") or []
        print(json.dumps(
            {
                "status": status.get("status"),
                "answer": out["answer"],
                "events": out["events"],
                "model": status.get("model"),
                "log_path": status.get("log_path"),
            },
            ensure_ascii=False,
            indent=2,
        ), flush=True)
        ok = (
            status.get("status") == "done"
            and any(ch.isdigit() for ch in out["answer"])
            and any((e.get("kind") == "tool") for e in out["events"])
        )
        log_path = status.get("log_path") or ""
        if log_path and Path(log_path).is_file():
            log = Path(log_path).read_text(encoding="utf-8", errors="replace")
            ok = ok and "[event] " in log and "agim_ask.mjs" not in log and "bgjob" not in log.lower()
            print("----- log excerpt -----")
            print("\n".join(log.splitlines()[:40]))
        db_path = os.environ.get("DB_PATH") or str(ROOT / "data" / "myfund.db")
        charge = None
        if Path(db_path).is_file():
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM user_point_transaction "
                "WHERE type='consume' AND ref_id=? ORDER BY id DESC LIMIT 1",
                (job["job_id"],),
            ).fetchone()
            conn.close()
            charge = dict(row) if row is not None else None
        out["charge"] = charge
        ok = ok and charge is not None
        _ok("live answer+tool", bool(out["answer"]) and any(ch.isdigit() for ch in out["answer"]), out["answer"][:180])
        _ok("live tool event", any((e.get("kind") == "tool") for e in out["events"]), str([e.get("kind") for e in out["events"]]))
        _ok("live charge row", charge is not None, json.dumps(charge, ensure_ascii=False)[:300] if charge else "missing")
        out["ok"] = ok
        return out


def run_vision_optional() -> bool:
    print("===== 3) 图片链路（可选） =====", flush=True)
    base = os.environ.get("MYFUND_SMOKE_BASE", "http://127.0.0.1:8010").rstrip("/")
    tmp = Path(tempfile.mkdtemp()) / "p3.png"
    tmp.write_bytes(PNG_1X1)
    try:
        with httpx.Client(timeout=httpx.Timeout(30.0)) as client:
            headers, _ = _login(client, base)
            created = client.post(
                f"{base}/api/chat",
                headers=headers,
                json={"message": f"这张图是什么 [图片附件：{tmp}]"},
            )
            if created.status_code != 202:
                return _ok("vision POST", False, created.text[:200])
            if created.json().get("model") != "vision":
                return _ok("vision model", False, str(created.json()))
            status = _poll(client, base, headers, created.json()["job_id"], timeout=90)
            ok = status.get("status") in {"done", "failed"} and status.get("status") != "failed"
            return _ok("vision job", ok, f"status={status.get('status')} answer={(status.get('answer') or '')[:80]}")
    except Exception as exc:
        return _ok("vision job", False, f"skip/error: {exc}")


def main() -> int:
    unit_ok = run_unit()
    live = run_live()
    vision_ok = run_vision_optional()
    print("===== summary =====")
    print(json.dumps(
        {
            "unit": unit_ok,
            "live_ok": live.get("ok"),
            "answer": live.get("answer"),
            "job_id": live.get("job_id"),
            "charge": live.get("charge"),
            "vision": vision_ok,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0 if unit_ok and live.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
