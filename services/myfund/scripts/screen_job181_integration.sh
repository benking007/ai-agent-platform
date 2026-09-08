#!/usr/bin/env bash
# job181 黑盒联调：myfund barrier -> HTTP -> fin-data C2（仅临时 SQLite/端口）。
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MYFUND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${MYFUND_DIR}/../.." && pwd)"
FIN_DATA_DIR="${REPO_ROOT}/services/fin_data"

FIN_DATA_PYTHON="${FIN_DATA_PYTHON:-${FIN_DATA_DIR}/.venv/bin/python}"
MYFUND_PYTHON="${MYFUND_PYTHON:-${MYFUND_DIR}/.venv/bin/python}"
KEEP_TMP="${JOB181_KEEP_TMP:-0}"

usage() {
  cat <<'EOF'
用法：services/myfund/scripts/screen_job181_integration.sh

用 job181 fixture 启动随机 loopback 端口的临时 fin-data C2，然后让 myfund
screen barrier 经 screen_client 发出真实 HTTP 请求并校验请求、回执和冻结快照。

可选环境变量：
  FIN_DATA_PYTHON   fin-data Python 路径（默认 services/fin_data/.venv/bin/python）
  MYFUND_PYTHON     myfund Python 路径（默认 services/myfund/.venv/bin/python）
  JOB181_KEEP_TMP=1 失败或成功后保留临时目录，便于检查 request/receipt/log
EOF
}

die() {
  printf 'FAIL job181 integration: %s\n' "$*" >&2
  exit 1
}

if (( $# > 0 )); then
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      die "不接受位置参数：$1"
      ;;
  esac
fi

[[ -x "$FIN_DATA_PYTHON" ]] || die "fin-data Python 不可执行：${FIN_DATA_PYTHON}"
[[ -x "$MYFUND_PYTHON" ]] || die "myfund Python 不可执行：${MYFUND_PYTHON}"
[[ -f "${FIN_DATA_DIR}/tests/fixtures/screen/job181_breakout_20d.sql" ]] \
  || die "缺少 fin-data job181 SQL fixture"
[[ -f "${MYFUND_DIR}/tests/fixtures/screen/job181/template.json" ]] \
  || die "缺少 myfund job181 fixture"

"$FIN_DATA_PYTHON" -c 'import fastapi, pydantic, uvicorn' \
  || die "fin-data 环境缺少 fastapi/pydantic/uvicorn；请安装 services/fin_data/requirements.txt"
"$MYFUND_PYTHON" -c 'import httpx, pydantic' \
  || die "myfund 环境缺少 httpx/pydantic；请安装 services/myfund/requirements.txt"

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/job181-integration.XXXXXX")"
FIN_DATA_DB="${TMP_ROOT}/fin-data-job181.db"
MYFUND_DB="${TMP_ROOT}/myfund-job181.db"
PORT_FILE="${TMP_ROOT}/fin-data.port"
REQUEST_FILE="${TMP_ROOT}/request.json"
RECEIPT_FILE="${TMP_ROOT}/receipt.json"
SERVER_LOG="${TMP_ROOT}/fin-data.log"
SERVER_PID=""

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  if (( status != 0 )) && [[ -s "$SERVER_LOG" ]]; then
    printf '%s\n' '--- fin-data 临时服务日志 ---' >&2
    sed -n '1,200p' "$SERVER_LOG" >&2
  fi
  if [[ "$KEEP_TMP" == "1" ]]; then
    printf 'INFO 临时目录已保留：%s\n' "$TMP_ROOT" >&2
  else
    rm -rf -- "$TMP_ROOT"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

printf 'INFO 加载 fixture 到临时 SQLite：%s\n' "$FIN_DATA_DB"
(
  cd "$FIN_DATA_DIR"
  env \
    PYTHONUNBUFFERED=1 \
    DB_TYPE=sqlite \
    DB_SQLITE_PATH="$FIN_DATA_DB" \
    DB_HOST=127.0.0.1 \
    DB_PORT=3306 \
    DB_NAME=job181_integration_test \
    DB_USER=job181_integration \
    DB_PASSWORD= \
    FIN_DATA_ALLOW_PROD_DB_NAME=0 \
    "$FIN_DATA_PYTHON" - \
      "$FIN_DATA_DB" "$PORT_FILE" "$REQUEST_FILE" "$RECEIPT_FILE" <<'PY'
from __future__ import annotations

import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from routes import screen_routes
from services.screen_executor import ScreenDataStore, ScreenExecutor
from tests.fixtures.screen import JOB181_FIXTURE_NAME, load_screen_fixture

db_path, port_path, request_path, receipt_path = map(Path, sys.argv[1:5])
load_screen_fixture(db_path, JOB181_FIXTURE_NAME)

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", 0))
listener.listen(128)
port = int(listener.getsockname()[1])
if port in {8000, 8010}:
    raise RuntimeError(f"随机端口意外命中生产保留端口：{port}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    port_path.write_text(f"{port}\n", encoding="ascii")
    yield


api = FastAPI(lifespan=lifespan)
screen_routes._executor = ScreenExecutor(ScreenDataStore(str(db_path)))
api.include_router(screen_routes.router)


class CaptureScreenExchange:
    """抓取真实 ASGI HTTP 字节，不替换 fin-data route 或执行器。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != "/api/v1/screen/execute":
            await self.app(scope, receive, send)
            return

        request_chunks: list[bytes] = []
        response_chunks: list[bytes] = []

        async def captured_receive():
            message = await receive()
            if message["type"] == "http.request":
                request_chunks.append(message.get("body", b""))
            return message

        async def captured_send(message):
            if message["type"] == "http.response.body":
                response_chunks.append(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, captured_receive, captured_send)
        finally:
            request_path.write_bytes(b"".join(request_chunks))
            receipt_path.write_bytes(b"".join(response_chunks))


server = uvicorn.Server(
    uvicorn.Config(
        CaptureScreenExchange(api),
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
)
server.run(sockets=[listener])
PY
) >"$SERVER_LOG" 2>&1 &
SERVER_PID=$!

for (( _attempt = 0; _attempt < 100; _attempt++ )); do
  [[ -s "$PORT_FILE" ]] && break
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    wait "$SERVER_PID" || true
    die "fin-data 临时服务在就绪前退出"
  fi
  sleep 0.1
done
[[ -s "$PORT_FILE" ]] || die "fin-data 临时服务 10 秒内未就绪"

IFS= read -r PORT < "$PORT_FILE" || [[ -n "$PORT" ]]
[[ "$PORT" =~ ^[0-9]+$ ]] || die "fin-data 返回了非法端口：${PORT}"
[[ "$PORT" != "8000" && "$PORT" != "8010" ]] \
  || die "拒绝使用生产保留端口：${PORT}"
FIN_DATA_BASE_URL="http://127.0.0.1:${PORT}"
printf 'INFO fin-data 临时 C2 已就绪：%s\n' "$FIN_DATA_BASE_URL"

(
  cd "$MYFUND_DIR"
  env \
    PYTHONUNBUFFERED=1 \
    MYFUND_DISABLE_DOTENV=1 \
    DB_ENGINE=sqlite \
    DB_PATH="$MYFUND_DB" \
    MYFUND_DB_HOST=127.0.0.1 \
    MYFUND_DB_PORT=3306 \
    MYFUND_DB_USER=job181_integration \
    MYFUND_DB_PASSWORD= \
    MYFUND_DB_NAME=job181_integration_test \
    FIN_DATA_BASE_URL="$FIN_DATA_BASE_URL" \
    MYFUND_SCREEN_BARRIER_ENABLED=1 \
    MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d \
    MYFUND_SCREEN_KIND_ALLOWLIST=screen_only \
    "$MYFUND_PYTHON" - \
      "$REPO_ROOT" "$TMP_ROOT" "$REQUEST_FILE" "$RECEIPT_FILE" <<'PY'
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.automation_config import AutomationEngineConfig
from app.automation_orchestrator import orchestrate_async
from app.candidate_snapshot import read_snapshot

repo_root, tmp_root, request_path, receipt_path = map(Path, sys.argv[1:5])
fixture_root = repo_root / "services/myfund/tests/fixtures/screen/job181"
run_root = tmp_root / "myfund-run"
for part in ("derived", "inputs", "final"):
    (run_root / part).mkdir(parents=True, exist_ok=True)
(run_root / "manifest.json").write_text(
    json.dumps(
        {
            "schema_version": 2,
            "run_id": "job181-integration",
            "task_id": "181",
            "files": {"inputs": [], "derived": [], "final": []},
        }
    ),
    encoding="utf-8",
)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((fixture_root / name).read_text(encoding="utf-8"))


def require_equal(label: str, actual: Any, expected: Any) -> None:
    if actual != expected:
        raise AssertionError(
            f"{label} 不匹配\nactual={json.dumps(actual, ensure_ascii=False, sort_keys=True)}"
            f"\nexpected={json.dumps(expected, ensure_ascii=False, sort_keys=True)}"
        )


def load_captured_json(path: Path, label: str) -> dict[str, Any]:
    deadline = time.monotonic() + 2
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise TypeError(f"{label} 顶层不是 JSON 对象")
            return payload
        except (OSError, TypeError, ValueError) as exc:
            last_error = exc
            time.sleep(0.01)
    raise AssertionError(f"未能读取 {label}：{last_error}")


async def forbidden_parent(*_args, **_kwargs):
    raise AssertionError("job181 screen_only 不得调用 LLM/parent agent")


async def forbidden_child(*_args, **_kwargs):
    raise AssertionError("job181 screen_only 不得派发 child agent")


async def run_barrier(template: dict[str, Any]) -> dict[str, Any]:
    package = {
        key: template[key]
        for key in (
            "execution_profile",
            "universe",
            "conditions",
            "sort",
            "limit",
            "as_of",
            "run_context",
        )
    }
    config = replace(
        AutomationEngineConfig.defaults(),
        wall_timeout_sec=30,
        orchestrator_rounds=1,
        child_count=1,
        child_timeout_soft=1,
        child_timeout_hard=2,
        final_reserve_sec=0.1,
    )
    return await orchestrate_async(
        template["task"],
        package,
        run_root,
        "job181 20 日平台突破跨服务联调",
        1,
        {
            "run_id": "job181-integration",
            "task_id": "181",
            "_automation_deadline_monotonic": time.monotonic() + 20,
            "_cancel_event": threading.Event(),
        },
        config=config,
        invoke=forbidden_parent,
        child_runner=forbidden_child,
    )


def main() -> None:
    template = load_fixture("template.json")
    expected_spec = load_fixture("expected_screen_spec.json")
    expected_receipt = load_fixture("expected_receipt.json")
    expected_result = load_fixture("expected_result.json")

    result = asyncio.run(run_barrier(template))
    require_equal("barrier ok", result.get("ok"), True)
    require_equal(
        "orchestration state",
        result.get("orchestration", {}).get("state"),
        expected_result["orchestration_state"],
    )
    require_equal("terminal model", result.get("model"), expected_result["model"])
    require_equal("LLM rounds", result.get("llm_round_ms"), [])
    require_equal("child runs", result.get("orchestration", {}).get("subagent_runs"), [])
    if (run_root / "children").exists():
        raise AssertionError("screen_only 意外创建了 child workspace")

    actual_request = load_captured_json(request_path, "HTTP ScreenSpec")
    actual_receipt = load_captured_json(receipt_path, "HTTP C2 receipt")
    require_equal("HTTP ScreenSpec", actual_request, expected_spec)
    require_equal("HTTP C2 receipt", actual_receipt, expected_receipt)

    coverage = actual_receipt["coverage"]
    require_equal("coverage.scanned", coverage["scanned"], 3)
    require_equal("coverage.matched", coverage["matched"], 1)
    require_equal("coverage.returned", coverage["returned"], 1)
    require_equal("coverage.data_as_of", coverage["data_as_of"], "2026-09-04")
    require_equal("resolved_as_of", actual_receipt["resolved_as_of"], "2026-09-04")
    require_equal(
        "matched symbols",
        [item["symbol"] for item in actual_receipt["results"]],
        ["600010.SH"],
    )

    snapshot = read_snapshot(run_root)
    if snapshot is None:
        raise AssertionError("myfund 未生成可读取的 CandidateSnapshot")
    require_equal("snapshot.as_of", snapshot.as_of, expected_result["snapshot_as_of"])
    require_equal(
        "snapshot candidates",
        [item.subject_key for item in snapshot.candidates],
        expected_result["candidate_symbols"],
    )
    require_equal(
        "frozen ScreenSpec",
        json.loads(
            (run_root / "derived/orchestration/screen_spec.json").read_text(
                encoding="utf-8"
            )
        ),
        expected_spec,
    )
    finalization = json.loads(
        (run_root / "derived/orchestration/finalization.json").read_text(
            encoding="utf-8"
        )
    )
    require_equal(
        "finalization method",
        finalization["method"],
        expected_result["finalization_method"],
    )
    if not set(expected_result["excluded_symbols"]).isdisjoint(result["answer"]):
        raise AssertionError("排除样本泄漏到最终报告")

    summary = {
        "status": "PASS",
        "fin_data_base_url": os.environ["FIN_DATA_BASE_URL"],
        "requested_as_of": actual_request["as_of"],
        "resolved_as_of": actual_receipt["resolved_as_of"],
        "data_as_of": coverage["data_as_of"],
        "scanned": coverage["scanned"],
        "matched": coverage["matched"],
        "returned": coverage["returned"],
        "symbols": [item["symbol"] for item in actual_receipt["results"]],
        "orchestration_state": result["orchestration"]["state"],
        "finalization_method": finalization["method"],
    }
    print("PASS job181 integration: myfund barrier -> HTTP -> fin-data C2")
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))


try:
    main()
except Exception as exc:
    print(f"FAIL job181 integration: {type(exc).__name__}: {exc}", file=sys.stderr)
    raise
PY
)
