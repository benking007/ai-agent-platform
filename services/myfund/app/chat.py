# -*- coding: utf-8 -*-
"""Chat 快速诊断：AGIM 诊断通道（bgjob 后台执行）+ 任务状态查询。

- POST /api/chat：MYFUND_AGIM_ENABLED=1 时经 bgjob wrapper 后台执行 agim 诊断，
  返回 {job_id, log_path}；未启用返回 501。
- GET /api/chat/jobs/{job_id}：查询 bgjob status（--json）与日志尾部。

agim 诊断入口（2026-08-26 切换为 standalone 脚本 scripts/agim_ask.mjs）：
  - 脚本直接 import agim 仓库已编译产物（dist/core/llm/registry.js 的
    loadFromConfig + dist/plugins/agents/agim-agent/factory.js 的
    nativeAgentAdapter），复用生产 AgentHarness 装配（provider 解析 +
    工具面 + system prompt），非交互单轮诊断，不依赖 TTY。
  - 用法：{AGIM_NODE} <scripts>/agim_ask.mjs --prompt '<文本>' --json [--timeout <秒>]
    stdout 输出单行 JSON：成功 {"ok":true,"answer":"...","tookMs":...}，
    失败 {"ok":false,"error":"...","stage":"load|run|tool"} 且退出码非 0；
    任何情况必有输出（stderr 兜底）。
  - 本模块内层命令已切换为它；bgjob 后台执行链路不变。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from . import config
from .auth import get_current_user
from .db import get_conn

router = APIRouter(tags=["chat"])


class ChatIn(BaseModel):
    # 长消息保护：PRD 未定义 message 长度上限（验收规范取 8000），超长返回 422
    # （Pydantic 自动校验），避免超长 prompt 打爆 harness / 拖垮 bgjob 日志。
    message: str = Field(min_length=1, max_length=8000)
    symbols: Optional[List[str]] = Field(
        default=None,
        max_length=32,
        description="关联标的，如 ['sh600519', '00700']",
    )


# ---------------------------------------------------------------------------
# M3-07 熔断器（进程内，线程安全）
# ---------------------------------------------------------------------------

class _CircuitBreaker:
    """连续失败计数熔断：失败数 ≥ threshold 后打开，冷却 cooldown 秒内拒绝新任务；
    冷却结束后自动半开（计数清零放行探测）；窗口内任一成功（record_success）立即重置计数并关闭。
    """

    def __init__(self, threshold: int, cooldown: float):
        self._threshold = max(1, int(threshold))
        self._cooldown = max(0.0, float(cooldown))
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0

    def is_open(self) -> bool:
        with self._lock:
            if self._open_until and time.time() >= self._open_until:
                # 冷却窗口结束：半开复位，计数清零，允许探测请求
                self._open_until = 0.0
                self._failures = 0
            return self._open_until > 0.0

    def record_success(self) -> None:
        """窗口内一次成功即重置计数（关闭熔断）。"""
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        """连续失败计数；达到阈值即打开熔断（进入冷却窗口）。"""
        with self._lock:
            self._failures += 1
            if self._failures >= self._threshold:
                self._open_until = time.time() + self._cooldown


_breaker = _CircuitBreaker(config.CHAT_BREAKER_THRESHOLD, config.CHAT_BREAKER_COOLDOWN)


# ---------------------------------------------------------------------------
# AGIM 诊断命令拼装与执行
# ---------------------------------------------------------------------------

def _build_agim_command(slug: str, message: str, symbols: Optional[List[str]]) -> str:
    """拼装 bgjob 后台执行命令。

    形如：<AGIM_HOME>/scripts/bgjob start <slug> -- <内层命令>

    内层命令（2026-08-26 起，standalone 脚本）：
        {AGIM_NODE} {AGIM_CLI_ENTRY} --prompt '<转义后的消息>' --json --timeout 300
    agim_ask.mjs 复用生产 AgentHarness（provider 解析 + 工具面 + system prompt），
    stdout 单行 JSON；bgjob 把 stdout/stderr 追加进任务日志，jobs/{id} 读取尾部。
    入口路径保留 AGIM_CLI_ENTRY 环境变量覆盖机制；解释器默认 bun（本机 snap node
    在 stdout 重定向到文件时静默失效），可经 MYFUND_AGIM_NODE 覆盖（见模块顶部）。
    """
    prompt = message
    if symbols:
        prompt += f"\n\n关联标的: {', '.join(symbols)}"
    bgjob = shlex.quote(config.BGJOB_SCRIPT)
    entry = shlex.quote(config.AGIM_CLI_ENTRY)
    runtime = shlex.quote(config.AGIM_NODE)
    prompt_sq = _shell_squote(prompt)
    # M3-06 崩溃自恢复重试：内层脚本对 agim 命令做 ≤ CHAT_RETRY_MAX 次（含首次）重投，
    # 指数退避 CHAT_RETRY_BASE_BACKOFF 秒（2s/4s/8s）；每次 attempt/backoff/失败原因
    # 都 echo 进 bgjob 任务日志；全部失败则最终退出码非 0，bgjob 将任务置为 failed。
    # 内层脚本整体作为单个 argv 传给 bash -c，避免 shell=True 下被外层 shell 拆断；
    # prompt 用 POSIX 单引号转义（_shell_squote），再经 shlex.quote 包进 bash -c，
    # 双层转义下任意字符（含单引号/反引号/美元符号 $）均安全。
    retry_script = """echo '[myfund] diagnosis queued'
echo 'job: {slug}'
echo 'prompt: ' {prompt_sq}
attempt=1; max_attempts={max_attempts}; backoff={base_backoff}
while true; do
  echo "[myfund] attempt ${attempt}/$max_attempts starting"
  {runtime} {entry} --prompt {prompt_sq} --json --timeout 300
  rc=$?
  if [ $rc -eq 0 ]; then
    echo "[myfund] attempt ${attempt}/$max_attempts ok"
    break
  fi
  echo "[myfund] attempt ${attempt}/$max_attempts failed, reason: exit_code=${rc}"
  if [ $attempt -ge $max_attempts ]; then
    echo '[myfund] all attempts exhausted, final status: failed'
    exit $rc
  fi
  echo "[myfund] retry attempt $((attempt+1)) in ${backoff}s (exponential backoff)"
  sleep $backoff
  attempt=$((attempt+1)); backoff=$((backoff*2))
done
echo '[myfund] agim ask done'
""".replace("{slug}", slug).replace("{prompt_sq}", prompt_sq).replace(
        "{max_attempts}", str(config.CHAT_RETRY_MAX)
    ).replace("{base_backoff}", str(config.CHAT_RETRY_BASE_BACKOFF)).replace(
        "{runtime}", runtime
    ).replace("{entry}", entry)
    return (
        f"{bgjob} start {shlex.quote(slug)} -- "
        f"bash -c {shlex.quote(retry_script)}"
    )
def _shell_squote(s: str) -> str:
    """POSIX 单引号转义：任意字符串可安全嵌入 shell 单引号上下文。"""
    return "'" + s.replace("'", "'\\''") + "'"


_JOB_ID_RE = re.compile(r"Started job ([A-Za-z0-9_.\-]{8,})")


def _extract_job_id(output: str) -> Optional[str]:
    """从 bgjob start 输出提取真实 job id（形如 20260825-...-<name>-<rand>）。"""
    for line in output.splitlines():
        m = _JOB_ID_RE.search(line)
        if m:
            return m.group(1)
    return None


def _resolve_log_path(job_id: str) -> str:
    """bgjob 日志路径（按优先级探测）：<root>/<job_id>/log.txt → 目录形态 → 旧式文件。"""
    candidates = [
        os.path.join(config.BGJOB_DATA_DIR, job_id, "log.txt"),
        os.path.join(config.BGJOB_DATA_DIR, f"{job_id}.log"),
        os.path.join(config.BGJOB_DATA_DIR, job_id, "job.log"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


def run_agim_diagnosis(message: str, symbols: Optional[List[str]] = None) -> dict:
    """构造 bgjob 命令并后台执行，返回 {job_id, log_path, ...}。

    MYFUND_AGIM_ENABLED != 1 时抛 501；bgjob wrapper 缺失时抛 503；
    熔断打开（M3-07）时抛 503「服务暂不可用，请稍后再试」且不创建 job。
    """
    # M3-07 熔断闸门：连续失败 ≥ 阈值且处于冷却窗口内 → 拒绝新任务（不创建 job）
    if _breaker.is_open():
        raise HTTPException(status_code=503, detail="服务暂不可用，请稍后再试")
    if not config.MYFUND_AGIM_ENABLED:
        raise HTTPException(
            status_code=501,
            detail=(
                "AGIM 诊断通道未启用：请设置 MYFUND_AGIM_ENABLED=1"
                "（并确认 AGIM_HOME 下已安装 bgjob wrapper，即先执行 agim start）后重试。"
            ),
        )
    if not os.path.isfile(config.BGJOB_SCRIPT):
        raise HTTPException(
            status_code=503,
            detail=f"bgjob wrapper 不存在: {config.BGJOB_SCRIPT}（请先执行 agim start 安装）",
        )

    slug = f"myfund-dx-{uuid.uuid4().hex}"
    command = _build_agim_command(slug, message, symbols)
    try:
        proc = subprocess.run(
            command, shell=True, capture_output=True, text=True, timeout=15
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=502, detail="bgjob 启动超时（15s）")
    except OSError as exc:
        raise HTTPException(status_code=502, detail=f"bgjob 启动失败: {exc}")

    output = (proc.stdout or "") + (proc.stderr or "")
    job_id = _extract_job_id(output) or slug
    return {
        "job_id": job_id,
        "slug": slug,
        "log_path": _resolve_log_path(job_id),
        # command / raw_output 含完整 prompt 与 shell 命令，不回给客户端
        "_command": command,
        "_raw_output": output,
    }


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

@router.post("/api/chat", status_code=202)
def chat(body: ChatIn, user: dict = Depends(get_current_user)):
    """发起 AGIM 快速诊断（后台执行，立即返回 job id 与日志路径）。"""
    result = run_agim_diagnosis(body.message, body.symbols)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO chat_session (user_id, job_id, message, symbols, status) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                user["id"],
                result["job_id"],
                body.message,
                ",".join(body.symbols) if body.symbols else None,
                "running",
            ),
        )
    return {
        "job_id": result["job_id"],
        "log_path": result["log_path"],
    }


_STATUS_MAP = {
    "running": "running",
    "paused": "paused",
    "completed": "done",
    "failed": "failed",
    "killed": "failed",
}


def _parse_status(text: str, returncode: int) -> str:
    """解析 bgjob status --json 输出；失败回退文本启发式。"""
    if returncode != 0:
        return "not_found"
    try:
        meta = json.loads(text)
        return _STATUS_MAP.get(meta.get("status", ""), "ok")
    except (ValueError, TypeError):
        pass
    low = text.lower()
    if "running" in low or "active" in low:
        return "running"
    if "completed" in low or "done" in low or "finished" in low:
        return "done"
    if "failed" in low or "killed" in low:
        return "failed"
    if "not found" in low or "no such" in low or "unknown" in low:
        return "not_found"
    return "ok"


@router.get("/api/chat/jobs/{job_id}")
def chat_job_status(
    job_id: str = Path(..., min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.\-]+$"),
    user: dict = Depends(get_current_user),
):
    """查询 bgjob 后台任务状态（bgjob status --json + 日志尾部）。

    验收轮 C 修正：任务归属校验前置——按 chat_session.user_id 与当前登录用户比对，
    非本人一律 404（与「任务不存在」同文案，不泄露存在性）。此后才查询 bgjob 状态。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM chat_session WHERE job_id = ? AND user_id = ?",
            (job_id, user["id"]),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="诊断任务不存在")
    try:
        proc = subprocess.run(
            f"{shlex.quote(config.BGJOB_SCRIPT)} status {shlex.quote(job_id)} --json",
            shell=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=502, detail=f"bgjob status 查询失败: {exc}")

    text = (proc.stdout or "") + (proc.stderr or "")
    status = _parse_status(text, proc.returncode)

    # 验收轮 A 修正：未知 job_id 直接 404（此前返回 200 + status=not_found）
    if status == "not_found":
        raise HTTPException(status_code=404, detail="诊断任务不存在")

    # 验收轮 B（M3-06/M3-07）：job 进入终态时回写 chat_session.status（done/failed），
    # 不再停留在创建时快照；同时把终态计入熔断计数（failed +1 / done 重置）。
    if status in ("done", "failed"):
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, status FROM chat_session WHERE job_id = ? AND user_id = ?",
                (job_id, user["id"]),
            ).fetchone()
            if row is not None and row["status"] != status:
                conn.execute(
                    "UPDATE chat_session SET status = ? WHERE id = ?",
                    (status, row["id"]),
                )
                if status == "failed":
                    _breaker.record_failure()
                else:
                    _breaker.record_success()

    log_path = _resolve_log_path(job_id)
    log_tail = None
    answer = None
    if os.path.isfile(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                full_log = f.read()
            lines = full_log.splitlines(keepends=True)
            log_tail = "".join(lines[-20:])
            answer = _extract_answer_from_log(full_log)
        except OSError:
            log_tail = None

    return {
        "job_id": job_id,
        "status": status,
        "log_path": log_path,
        "log_tail": log_tail,
        "answer": answer,
        "raw_output": text,
    }


def _extract_answer_from_log(log_text: str) -> Optional[str]:
    """从 bgjob 日志中提取最后一次 {"ok":true,"answer":...} 的 answer 文本。

    agim_ask.mjs 成功时在 stdout 输出单行 JSON（ok/answer/tookMs），
    由 bgjob 追加进任务日志；此处扫描整份日志取最后一次成功应答，
    找不到（running / failed / 非 JSON 行）返回 None（序列化为 null）。
    """
    answer = None
    for line in (log_text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(obj, dict)
            and obj.get("ok") is True
            and isinstance(obj.get("answer"), str)
        ):
            answer = obj["answer"]
    return answer
