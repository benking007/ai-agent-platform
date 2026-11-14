#!/usr/bin/env python3
"""Boot the self-hosted stack as real processes and drive one chat end to end.

Starts the mock-findata service and the API (SQLite unless
INVSTBOT_DATABASE_URL is set), registers a user, asks the demo model about an
instrument over SSE, approves a watchlist write, and checks the results.

With SMOKE_BASE_URL set (e.g. http://localhost:8000 from docker compose), it
skips starting processes and drives that running stack instead.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

API_PORT = int(os.environ.get("SMOKE_API_PORT", "18000"))
FINDATA_PORT = int(os.environ.get("SMOKE_FINDATA_PORT", "18100"))
BASE_URL = os.environ.get("SMOKE_BASE_URL", "").rstrip("/") or f"http://127.0.0.1:{API_PORT}"
API = f"{BASE_URL}/api/v1"


def wait_healthy(url: str, proc: subprocess.Popen, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"process exited early with {proc.returncode}: {url}")
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise SystemExit(f"timed out waiting for {url}")


def stream(client: httpx.Client, run_id: str) -> list[dict]:
    events = []
    with client.stream("GET", f"{API}/runs/{run_id}/events", timeout=60) as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def exercise() -> None:
    health = httpx.get(f"{API}/health").json()
    assert health["market"] == "http", health
    client = httpx.Client(timeout=30)
    email = f"smoke-{int(time.time() * 1000)}@example.com"
    session = client.post(f"{API}/auth/register", json={"email": email, "password": "smoke-password"})
    session.raise_for_status()
    client.headers["Authorization"] = f"Bearer {session.json()['token']}"
    bot = client.get(f"{API}/bots").json()["items"][0]

    run = client.post(f"{API}/bots/{bot['id']}/runs", json={"message": "NOVA.US 最近走势"}).json()
    events = stream(client, run["id"])
    final = client.get(f"{API}/runs/{run['id']}").json()
    assert final["status"] == "completed", final
    assert "Nova Semiconductor" in final["answer"], final["answer"]
    print(f"chat run ok: {len(events)} events, tools="
          f"{[e['data']['name'] for e in events if e['kind'] == 'tool_completed']}")

    run = client.post(f"{API}/bots/{bot['id']}/runs", json={"message": "add GOLD.ETF to my watchlist"}).json()
    deadline = time.time() + 10
    while time.time() < deadline:
        pending = client.get(f"{API}/runs/{run['id']}").json()["pending_approvals"]
        if pending:
            break
        time.sleep(0.1)
    else:
        raise SystemExit("approval was never requested")
    client.post(f"{API}/runs/{run['id']}/approvals/{pending[0]}", json={"approved": True}).raise_for_status()
    stream(client, run["id"])
    watch = [q["symbol"] for q in client.get(f"{API}/watchlist").json()["items"]]
    assert watch == ["GOLD.ETF"], watch
    assert client.get(f"{BASE_URL}/").status_code == 200
    print("approval flow ok: watchlist =", watch)
    print("self-host smoke test passed")


def main() -> int:
    if os.environ.get("SMOKE_BASE_URL"):
        exercise()
        return 0
    workdir = Path(tempfile.mkdtemp(prefix="invstbot-smoke-"))
    env = {
        **os.environ,
        "INVSTBOT_SECRET_KEY": os.environ.get("INVSTBOT_SECRET_KEY", "smoke-test-secret-0123456789"),
        "INVSTBOT_DATABASE_URL": os.environ.get("INVSTBOT_DATABASE_URL", f"sqlite:///{workdir / 'smoke.db'}"),
        "INVSTBOT_FINDATA_URL": f"http://127.0.0.1:{FINDATA_PORT}",
    }
    cmd = [sys.executable, "-m", "invstbot_selfhost"]
    findata = subprocess.Popen(cmd + ["mock-findata", "--port", str(FINDATA_PORT)], env=env)
    api = subprocess.Popen(cmd + ["serve", "--port", str(API_PORT)], env=env)
    try:
        wait_healthy(f"http://127.0.0.1:{FINDATA_PORT}/health", findata)
        wait_healthy(f"{API}/health", api)
        exercise()
        return 0
    finally:
        for proc in (api, findata):
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
