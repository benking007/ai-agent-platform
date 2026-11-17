#!/usr/bin/env bash
# myfund 端到端冒烟（本地 8010，不重启服务）。
# 凭据只读环境变量，缺失即退出。
#
#   MYFUND_SMOKE_USER / MYFUND_SMOKE_PASS   必填
#   MYFUND_SMOKE_BASE                       默认 http://127.0.0.1:8010
#
# 路径从本脚本解析。基于 python httpx（myfund/.venv 或仓库 .venv）。
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MYFUND_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$MYFUND_ROOT/../.." && pwd)"

if [ -z "${MYFUND_SMOKE_USER:-}" ] || [ -z "${MYFUND_SMOKE_PASS:-}" ]; then
  echo "ERROR: 需要环境变量 MYFUND_SMOKE_USER 与 MYFUND_SMOKE_PASS（不要写进脚本）。" >&2
  echo "示例: MYFUND_SMOKE_USER=... MYFUND_SMOKE_PASS=... bash scripts/smoke_e2e.sh" >&2
  exit 2
fi

find_py() {
  local c
  for c in \
    "$MYFUND_ROOT/.venv/bin/python" \
    "$REPO_ROOT/.venv/bin/python" \
    "${PYTHON:-}" \
    python3
  do
    [ -n "$c" ] || continue
    if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then
      if "$c" -c "import httpx" >/dev/null 2>&1; then
        echo "$c"
        return 0
      fi
    fi
  done
  return 1
}

if ! PY="$(find_py)"; then
  echo "ERROR: 找不到带 httpx 的 Python（已试 myfund/.venv 与仓库 .venv）。" >&2
  exit 2
fi

export MYFUND_SMOKE_BASE="${MYFUND_SMOKE_BASE:-http://127.0.0.1:8010}"
export MYFUND_ROOT
echo "smoke_e2e  python=$PY  base=$MYFUND_SMOKE_BASE"

exec "$PY" - "$@" <<'PY'
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import sys
import time
from datetime import datetime

import httpx

BASE = os.environ["MYFUND_SMOKE_BASE"].rstrip("/")
USER = os.environ["MYFUND_SMOKE_USER"]
PASS = os.environ["MYFUND_SMOKE_PASS"]
TIMEOUT = 20.0
POLL_SEC = 90.0
INTERVAL = 2.0


class Runner:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def check(self, step: str, ok: bool, evidence: str = "") -> bool:
        status = "PASS" if ok else "FAIL"
        self.rows.append((step, status, evidence))
        print(f"[{status}] {step}  {evidence}", flush=True)
        return ok

    def summary(self) -> int:
        passed = sum(1 for _, s, _ in self.rows if s == "PASS")
        failed = sum(1 for _, s, _ in self.rows if s == "FAIL")
        print("----")
        print(f"steps: {len(self.rows)}, PASS: {passed}, FAIL: {failed}")
        for step, status, evidence in self.rows:
            print(f"  {status}\t{step}\t{evidence}")
        overall = "PASS" if failed == 0 else "FAIL"
        print(f"overall: {overall}")
        return 0 if failed == 0 else 1


def snippet(payload: object, n: int = 180) -> str:
    text = str(payload)
    return text if len(text) <= n else text[: n - 1] + "…"


def main() -> int:
    r = Runner()
    token = ""
    task_id = None
    task_name = f"smoke-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    with httpx.Client(base_url=BASE, timeout=TIMEOUT) as client:
        # 1. health
        try:
            resp = client.get("/api/health")
            body = resp.json() if resp.content else {}
            r.check(
                "GET /api/health",
                resp.status_code == 200
                and isinstance(body, dict)
                and body.get("status") in ("ok", "OK"),
                f"HTTP {resp.status_code} {snippet(body)}",
            )
        except httpx.HTTPError as exc:
            r.check("GET /api/health", False, str(exc))
            return r.summary()

        # 2. login
        try:
            resp = client.post(
                "/api/auth/login",
                json={"username": USER, "password": PASS},
            )
            body = resp.json() if resp.content else {}
            token = body.get("token") if isinstance(body, dict) else None
            r.check(
                "POST /api/auth/login",
                resp.status_code == 200 and bool(token),
                f"HTTP {resp.status_code} token_len={len(token or '')}",
            )
        except httpx.HTTPError as exc:
            r.check("POST /api/auth/login", False, str(exc))
            token = None
        if not token:
            return r.summary()
        headers = {"Authorization": f"Bearer {token}"}

        # 3. create → building
        try:
            resp = client.post(
                "/api/automations",
                headers=headers,
                json={
                    "name": task_name,
                    "description": "dev-harness smoke (auto-delete)",
                    "task_type": "W6_SCHEDULED_REPORT",
                    "schedule_type": "daily",
                    "schedule_value": "08:30",
                    "symbols": ["600519"],
                    "enabled": True,
                },
            )
            body = resp.json() if resp.content else {}
            task_id = body.get("id") if isinstance(body, dict) else None
            status = body.get("status") if isinstance(body, dict) else None
            r.check(
                "POST /api/automations 立即 status=building",
                resp.status_code == 201 and status == "building" and task_id is not None,
                f"HTTP {resp.status_code} id={task_id} status={status} name={task_name}",
            )
        except httpx.HTTPError as exc:
            r.check("POST /api/automations 立即 status=building", False, str(exc))
            task_id = None
        if task_id is None:
            return r.summary()

        # 4. poll list（GET /{id} 在 building 时 409）
        deadline = time.time() + POLL_SEC
        last_status = "building"
        last_prompt = ""
        last_err = ""
        became_active = False
        while time.time() < deadline:
            try:
                listed = client.get("/api/automations", headers=headers)
                rows = listed.json() if listed.status_code == 200 else []
                found = next(
                    (x for x in rows if isinstance(x, dict) and x.get("id") == task_id),
                    None,
                )
                if found is None:
                    last_err = f"list HTTP {listed.status_code} 未找到 id={task_id}"
                else:
                    last_status = str(found.get("status") or "")
                    last_prompt = found.get("prompt") or ""
                    last_err = f"status={last_status} prompt_len={len(last_prompt)}"
                    if last_status == "active":
                        became_active = True
                        break
                    if last_status == "failed":
                        last_err += f" reason={found.get('rejected_reason')}"
                        break
            except httpx.HTTPError as exc:
                last_err = str(exc)
            time.sleep(INTERVAL)

        r.check(
            f"轮询至 active (≤{int(POLL_SEC)}s)",
            became_active and last_status == "active",
            last_err,
        )

        prompt_ok = became_active and bool(str(last_prompt).strip())
        if became_active:
            try:
                detail = client.get(f"/api/automations/{task_id}", headers=headers)
                dbody = detail.json() if detail.content else {}
                if isinstance(dbody, dict) and dbody.get("prompt"):
                    last_prompt = dbody["prompt"]
                    prompt_ok = bool(str(last_prompt).strip())
            except httpx.HTTPError:
                pass
        r.check(
            "prompt 非空",
            prompt_ok,
            f"prompt_len={len(str(last_prompt))}",
        )

        # 5. DELETE（building 会 409，仍尝试）
        try:
            deleted = client.delete(f"/api/automations/{task_id}", headers=headers)
            r.check(
                "DELETE /api/automations/{id} 清理",
                deleted.status_code == 204,
                f"HTTP {deleted.status_code} id={task_id}",
            )
        except httpx.HTTPError as exc:
            r.check("DELETE /api/automations/{id} 清理", False, str(exc))

    return r.summary()


if __name__ == "__main__":
    sys.exit(main())
PY
