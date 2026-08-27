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
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Path, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator

from . import config
from .auth import get_current_user
from .automation import _row_to_dict, insert_automation, list_automations_summary
from .db import get_conn
from .uploads import (
    apply_attachments,
    attachments_have_image,
    message_has_image_marker,
    resolve_upload_path,
    save_bytes,
)

router = APIRouter(tags=["chat"])


class AttachmentIn(BaseModel):
    id: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$")
    kind: Literal["image", "file"] = "file"
    name: Optional[str] = Field(default=None, max_length=256)


class ChatIn(BaseModel):
    # 长消息保护：PRD 未定义 message 长度上限（验收规范取 8000），超长返回 422
    # （Pydantic 自动校验），避免超长 prompt 打爆 harness / 拖垮 bgjob 日志。
    # 仅附件、无正文时允许空 message（由 attachments 补齐标记）。
    message: str = Field(default="", max_length=8000)
    model: Literal["pro", "flash", "auto"] = Field(
        default="auto",
        description="分层模型：pro=deepseek-v4-pro / flash=deepseek-v4-flash / auto=有图片标记则 vision 否则 flash",
    )
    symbols: Optional[List[str]] = Field(
        default=None,
        max_length=32,
        description="关联标的，如 ['sh600519', '00700']",
    )
    session_id: Optional[int] = Field(
        default=None,
        description="复用 chat_session.id 续聊；缺省则新建会话",
    )
    attachments: Optional[List[AttachmentIn]] = Field(
        default=None,
        max_length=8,
        description="已上传附件引用（id=uploads 目录 uuid，服务端映射绝对路径）",
    )

    @model_validator(mode="after")
    def _require_message_or_attachments(self):
        if not (self.message or "").strip() and not self.attachments:
            raise ValueError("消息或附件至少提供一项")
        return self


CHAT_MODELS = frozenset({"pro", "flash", "auto"})
CHAT_BACKENDS = frozenset({"pro", "flash", "auto", "vision"})


def normalize_chat_model(model: Optional[str]) -> str:
    """前端/API 分层：仅 pro|flash|auto；非法或缺省回退 auto。"""
    raw = str(model or "auto").strip().lower()
    return raw if raw in CHAT_MODELS else "auto"


def normalize_backend(model: Optional[str]) -> str:
    """已解析后端别名：允许 vision（含图强制路由后）。"""
    raw = str(model or "auto").strip().lower()
    return raw if raw in CHAT_BACKENDS else "auto"


def resolve_effective_model(
    model: Optional[str],
    message: str = "",
    attachments=None,
) -> str:
    """消息含图片附件（id 或 [图片附件：] 标记）时强制 vision，覆盖显式 pro/flash。"""
    if attachments_have_image(attachments) or message_has_image_marker(message):
        return "vision"
    return normalize_chat_model(model)


class ChatSessionPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=128)
    is_pinned: Optional[bool] = None
    is_archived: Optional[bool] = None


_GATE_STRICT = re.compile(config.CHAT_GATE_STRICT_RE, re.IGNORECASE)
_GATE_FILE = re.compile(config.CHAT_GATE_FILE_RE, re.IGNORECASE)


def check_input_gate(message: str) -> Optional[str]:
    """命中高风险关键词返回拦截文案，否则 None。密码/密钥/验证码与删掉/rm 从严。"""
    text = message or ""
    if _GATE_STRICT.search(text) or _GATE_FILE.search(text):
        return config.CHAT_GATE_DENIED
    return None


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

def _build_agim_command(
    slug: str,
    message: str,
    symbols: Optional[List[str]],
    session_key: Optional[str] = None,
    model: str = "auto",
) -> str:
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
    model_norm = normalize_backend(model)
    bgjob = shlex.quote(config.BGJOB_SCRIPT)
    entry = shlex.quote(config.AGIM_CLI_ENTRY)
    runtime = shlex.quote(config.AGIM_NODE)
    prompt_sq = _shell_squote(prompt)
    backend_flag = f" --backend {shlex.quote(model_norm)}"
    # M3-06 崩溃自恢复重试：内层脚本对 agim 命令做 ≤ CHAT_RETRY_MAX 次（含首次）重投，
    # 指数退避 CHAT_RETRY_BASE_BACKOFF 秒（2s/4s/8s）；每次 attempt/backoff/失败原因
    # 都 echo 进 bgjob 任务日志；全部失败则最终退出码非 0，bgjob 将任务置为 failed。
    # 内层脚本整体作为单个 argv 传给 bash -c，避免 shell=True 下被外层 shell 拆断；
    # prompt 用 POSIX 单引号转义（_shell_squote），再经 shlex.quote 包进 bash -c，
    # 双层转义下任意字符（含单引号/反引号/美元符号 $）均安全。
    retry_script = """echo '[myfund] diagnosis queued'
echo 'job: {slug}'
echo '[myfund] model: {model}'
echo 'prompt: ' {prompt_sq}
attempt=1; max_attempts={max_attempts}; backoff={base_backoff}
while true; do
  echo "[myfund] attempt ${attempt}/$max_attempts starting"
  {runtime} {entry} --prompt {prompt_sq} --json --timeout 300{session_flag}{backend_flag}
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
    ).replace("{entry}", entry).replace(
        "{session_flag}",
        f" --session {shlex.quote(session_key)}" if session_key else "",
    ).replace("{backend_flag}", backend_flag).replace("{model}", model_norm)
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


def run_agim_diagnosis(
    message: str,
    symbols: Optional[List[str]] = None,
    session_key: Optional[str] = None,
    model: str = "auto",
) -> dict:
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
    model_norm = normalize_backend(model)
    command = _build_agim_command(
        slug, message, symbols, session_key=session_key, model=model_norm
    )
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
        "model": model_norm,
        # command / raw_output 含完整 prompt 与 shell 命令，不回给客户端
        "_command": command,
        "_raw_output": output,
    }


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

_NAME_MAX = 24
_AUTOMATION_HINTS = ("盯住", "监控")
_AUTOMATION_ACTIVE = frozenset({"pending_approval", "active", "pending"})


def _clip_text(text: Optional[str], n: int = _NAME_MAX) -> str:
    s = " ".join((text or "").split())
    return s[:n] if s else ""


def _default_session_name(message: str) -> str:
    return _clip_text(message) or "新会话"


def _ensure_chat_session_columns(conn) -> None:
    """运行时兜底：会话管理列用 ALTER 补齐（有 chat_message 外键，不 DROP）。"""
    from .db import _migrate_chat_session_columns

    _migrate_chat_session_columns(conn)


def _ensure_chat_message_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_message ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "session_id INTEGER NOT NULL REFERENCES chat_session(id) ON DELETE CASCADE,"
        "role TEXT NOT NULL,"
        "content TEXT NOT NULL,"
        "events TEXT,"
        "created_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )


def _insert_chat_message(conn, session_id: int, role: str, content: str, events=None) -> None:
    _ensure_chat_message_table(conn)
    conn.execute(
        "INSERT INTO chat_message (session_id, role, content, events) VALUES (?, ?, ?, ?)",
        (
            session_id,
            role,
            content,
            json.dumps(events, ensure_ascii=False) if events else None,
        ),
    )


@router.post("/api/chat/upload", status_code=200)
async def chat_upload(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    """multipart 上传对话附件：校验类型/大小后以 uuid 文件名落盘。"""
    _ = user
    chunks: list[bytes] = []
    total = 0
    limit = int(config.UPLOAD_MAX_BYTES)
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > limit:
            raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
        chunks.append(piece)
    return save_bytes(b"".join(chunks), file.filename, file.content_type)


@router.get("/api/chat/uploads/{file_id}")
def chat_upload_file(
    file_id: str = Path(..., min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$"),
    user: dict = Depends(get_current_user),
):
    """按 uuid 取回已上传文件（鉴权；id 不可猜测）。"""
    _ = user
    path = resolve_upload_path(file_id)
    if path is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    return FileResponse(path, filename=path.name)


@router.post("/api/chat", status_code=202)
def chat(body: ChatIn, user: dict = Depends(get_current_user)):
    """发起 AGIM 快速诊断（后台执行，立即返回 job id / 日志路径 / session_id）。"""
    denied = check_input_gate(body.message)
    if denied:
        raise HTTPException(status_code=400, detail=denied)

    att_payload = [a.model_dump() for a in (body.attachments or [])]
    stored_message, has_image = apply_attachments(body.message, att_payload)
    if not has_image:
        has_image = attachments_have_image(att_payload)
    symbols_s = ",".join(body.symbols) if body.symbols else None
    session_id: Optional[int] = None
    with get_conn() as conn:
        if body.session_id is not None:
            _ensure_chat_session_columns(conn)
            row = conn.execute(
                "SELECT id FROM chat_session WHERE id = ? AND user_id = ?",
                (body.session_id, user["id"]),
            ).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="会话不存在")
            session_id = int(row["id"])
        else:
            _ensure_chat_session_columns(conn)
            cur = conn.execute(
                "INSERT INTO chat_session "
                "(user_id, job_id, message, symbols, status, name, is_pinned, is_archived, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, 0, datetime('now'))",
                (
                    user["id"],
                    None,
                    stored_message,
                    symbols_s,
                    "running",
                    _default_session_name(stored_message or body.message),
                ),
            )
            session_id = int(cur.lastrowid)

    session_key = f"myfund-{session_id}"
    prompt_message = _with_automations_context(user["id"], stored_message)
    chat_model = resolve_effective_model(body.model, stored_message, att_payload)
    result = run_agim_diagnosis(
        prompt_message, body.symbols, session_key=session_key, model=chat_model
    )
    with get_conn() as conn:
        conn.execute(
            "UPDATE chat_session SET job_id = ?, message = ?, symbols = ?, "
            "status = ?, updated_at = datetime('now') WHERE id = ?",
            (result["job_id"], stored_message, symbols_s, "running", session_id),
        )
        _insert_chat_message(conn, session_id, "user", stored_message)
    return {
        "job_id": result["job_id"],
        "log_path": result["log_path"],
        "session_id": session_id,
        "model": result.get("model") or chat_model,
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
    session_id = int(row["id"])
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
    events = []
    job_model = None
    if os.path.isfile(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                full_log = f.read()
            lines = full_log.splitlines(keepends=True)
            log_tail = "".join(lines[-20:])
            parsed = _extract_payload_from_log(full_log)
            answer = parsed.get("answer")
            events = parsed.get("events") or []
            job_model = parsed.get("model") or _extract_model_from_log(full_log)
        except OSError:
            log_tail = None

    proposal_id = None
    proposal = None
    if status == "done" and answer and config.PROPOSAL_ENABLED:
        persisted = persist_proposal_from_answer(user["id"], answer, session_id=session_id)
        if persisted:
            proposal_id = persisted.get("id")
            proposal = persisted
            events = list(events or [])
            events.append(
                {
                    "kind": "proposal",
                    "proposal_id": proposal_id,
                    "status": persisted.get("status") or "pending_approval",
                    "proposal": _proposal_view(persisted),
                    "text": f"提案已生成：{persisted.get('name') or ''}（待批准）",
                }
            )

    clarification = None
    if status == "done" and answer:
        clarification = extract_ask_user(answer)
        if clarification:
            events = list(events or [])
            if not any(
                isinstance(ev, dict) and ev.get("kind") == "clarification" for ev in events
            ):
                events.append(
                    {
                        "kind": "clarification",
                        "question": clarification["question"],
                        "choices": clarification["choices"],
                        "allow_custom": clarification["allow_custom"],
                        "text": clarification["question"],
                    }
                )

    display_answer = strip_display_json(answer) if answer else answer

    persist_content = display_answer or ""
    if status == "failed" and not persist_content:
        persist_content = "诊断失败：任务未成功完成。"
    if status in ("done", "failed") and (persist_content or events or clarification):
        _persist_assistant_if_needed(
            session_id,
            persist_content or ((clarification or {}).get("question") or ""),
            events,
        )

    payload = {
        "job_id": job_id,
        "session_id": session_id,
        "status": status,
        "log_path": log_path,
        "log_tail": log_tail,
        "answer": display_answer,
        "events": events,
        "raw_output": text,
    }
    if job_model:
        payload["model"] = job_model
    if clarification:
        payload["clarification"] = clarification
    if proposal_id is not None:
        payload["proposal_id"] = proposal_id
        payload["proposal"] = proposal
        payload["proposal_status"] = (proposal or {}).get("status") or "pending_approval"
    else:
        existing = _session_proposal_event(session_id)
        if existing:
            payload["proposal_id"] = existing.get("proposal_id")
            payload["proposal"] = existing.get("proposal")
            payload["proposal_status"] = existing.get("status")
    return payload


def _is_automation_session(row, conn=None) -> bool:
    """是否「盯住」类自动化会话。

    优先看 automation_id 是否指向 pending/active 任务；
    暂无关联时按 name/message 含「盯住」/「监控」启发式（见需求注释）。
    """
    keys = row.keys() if hasattr(row, "keys") else []
    aid = row["automation_id"] if "automation_id" in keys else None
    if aid and conn is not None:
        task = conn.execute(
            "SELECT status FROM automation_task WHERE id = ?",
            (int(aid),),
        ).fetchone()
        if task is not None and (task["status"] or "") in _AUTOMATION_ACTIVE:
            return True
        if task is not None:
            return True
    name = (row["name"] if "name" in keys else "") or ""
    message = (row["message"] if "message" in keys else "") or ""
    blob = f"{name} {message}"
    return any(hint in blob for hint in _AUTOMATION_HINTS)


def _session_list_item(row, preview: Optional[str], conn=None) -> dict:
    name = (row["name"] if "name" in row.keys() else None) or None
    message = row["message"] or ""
    title = (name or "").strip() or _clip_text(message) or "新会话"
    pinned = int(row["is_pinned"] or 0) if "is_pinned" in row.keys() else 0
    archived = int(row["is_archived"] or 0) if "is_archived" in row.keys() else 0
    updated = None
    if "updated_at" in row.keys():
        updated = row["updated_at"]
    updated = updated or row["created_at"]
    return {
        "id": int(row["id"]),
        "name": name,
        "title": title,
        "updated_at": updated,
        "is_pinned": bool(pinned),
        "is_archived": bool(archived),
        "last_message_preview": _clip_text(preview or message),
        "is_automation": _is_automation_session(row, conn),
    }


def _get_owned_session(conn, session_id: int, user_id: int):
    _ensure_chat_session_columns(conn)
    row = conn.execute(
        "SELECT * FROM chat_session WHERE id = ? AND user_id = ?",
        (session_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return row


@router.get("/api/chat/sessions")
def chat_sessions_list(user: dict = Depends(get_current_user)):
    """当前用户会话列表：默认排除已归档，置顶优先、再按更新时间倒序。"""
    with get_conn() as conn:
        _ensure_chat_session_columns(conn)
        _ensure_chat_message_table(conn)
        rows = conn.execute(
            "SELECT * FROM chat_session WHERE user_id = ? AND COALESCE(is_archived, 0) = 0 "
            "ORDER BY COALESCE(is_pinned, 0) DESC, "
            "COALESCE(updated_at, created_at) DESC, id DESC",
            (user["id"],),
        ).fetchall()
        items = []
        for row in rows:
            last = conn.execute(
                "SELECT content FROM chat_message "
                "WHERE session_id = ? AND role IN ('user', 'assistant') "
                "ORDER BY id DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            preview = last["content"] if last is not None else None
            items.append(_session_list_item(row, preview, conn))
    return items


@router.patch("/api/chat/sessions/{session_id}")
def chat_session_patch(
    body: ChatSessionPatch,
    session_id: int = Path(..., ge=1),
    user: dict = Depends(get_current_user),
):
    """部分更新会话：name / is_pinned / is_archived。"""
    patch = body.model_dump(exclude_unset=True)
    if not patch:
        raise HTTPException(status_code=400, detail="没有可更新的字段")
    sets = ["updated_at = datetime('now')"]
    args: list = []
    if "name" in patch:
        name = (patch["name"] or "").strip()
        sets.append("name = ?")
        args.append(name[:128] if name else None)
    if "is_pinned" in patch:
        sets.append("is_pinned = ?")
        args.append(1 if patch["is_pinned"] else 0)
    if "is_archived" in patch:
        sets.append("is_archived = ?")
        args.append(1 if patch["is_archived"] else 0)
    with get_conn() as conn:
        _get_owned_session(conn, session_id, user["id"])
        args.append(session_id)
        conn.execute(
            f"UPDATE chat_session SET {', '.join(sets)} WHERE id = ?",
            args,
        )
        row = conn.execute(
            "SELECT * FROM chat_session WHERE id = ?", (session_id,)
        ).fetchone()
        last = conn.execute(
            "SELECT content FROM chat_message "
            "WHERE session_id = ? AND role IN ('user', 'assistant') "
            "ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        preview = last["content"] if last is not None else None
        return _session_list_item(row, preview, conn)


@router.delete("/api/chat/sessions/{session_id}", status_code=204)
def chat_session_delete(
    session_id: int = Path(..., ge=1),
    user: dict = Depends(get_current_user),
):
    """硬删除会话（chat_message ON DELETE CASCADE）。归档请用 PATCH is_archived。"""
    with get_conn() as conn:
        _get_owned_session(conn, session_id, user["id"])
        conn.execute("DELETE FROM chat_session WHERE id = ?", (session_id,))
    return None


@router.get("/api/chat/sessions/{session_id}")
def chat_session_history(
    session_id: int = Path(..., ge=1),
    user: dict = Depends(get_current_user),
):
    """按 chat_session.id 返回多轮消息（仅本人）。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, status, job_id FROM chat_session WHERE id = ? AND user_id = ?",
            (session_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        _ensure_chat_message_table(conn)
        rows = conn.execute(
            "SELECT role, content, events, created_at FROM chat_message "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
    messages = []
    for m in rows:
        ev = None
        if m["events"]:
            try:
                ev = json.loads(m["events"])
            except (ValueError, TypeError):
                ev = None
        messages.append(
            {
                "role": m["role"],
                "content": m["content"],
                "events": ev or [],
                "created_at": m["created_at"],
            }
        )
    return {
        "session_id": session_id,
        "status": row["status"],
        "job_id": row["job_id"],
        "messages": messages,
    }


def _extract_answer_from_log(log_text: str) -> Optional[str]:
    """兼容旧调用：只取 answer 文本。"""
    return _extract_payload_from_log(log_text).get("answer")


_PLACEHOLDER_REASON_RE = re.compile(
    r"^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$"
)
_TRACE_PREFIX_RE = re.compile(r"^(?:推理|操作)\s*[·•.\-—]?\s*")
_TRACE_ICON_RE = re.compile(r"^[💭🔍📚🌐🔄📰📈]\s*")
_MEANINGFUL_CHAR_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _reason_core_text(text: str) -> str:
    s = str(text or "").strip()
    s = _TRACE_PREFIX_RE.sub("", s)
    s = _TRACE_ICON_RE.sub("", s)
    return s.strip()


def _is_meaningful_reason_text(text: str) -> bool:
    core = _reason_core_text(text)
    if not core or _PLACEHOLDER_REASON_RE.match(core):
        return False
    chars = _MEANINGFUL_CHAR_RE.sub("", core)
    return len(chars) >= 6


def _reason_texts_related(a: str, b: str) -> bool:
    x = _reason_core_text(a)
    y = _reason_core_text(b)
    if not x or not y:
        return False
    return x == y or x.startswith(y) or y.startswith(x)


def _is_reason_event(ev: dict) -> bool:
    kind = str((ev or {}).get("kind") or (ev or {}).get("type") or "")
    if kind in ("op", "tool", "skill", "agent", "proposal", "clarification", "denied"):
        return False
    if kind in ("reason", "reflect", "status", "think"):
        return True
    text = str((ev or {}).get("text") or "")
    return bool(text) and not (
        text.startswith("操作")
        or "查询行情" in text
        or "检索资讯" in text
        or "查询基金" in text
    )


def _is_placeholder_event(ev: dict) -> bool:
    if not isinstance(ev, dict):
        return True
    if not _is_reason_event(ev):
        return False
    blob = ev.get("text") or ev.get("detail") or ev.get("label") or ""
    return not _is_meaningful_reason_text(str(blob))


def _merge_reason_event(prev: dict, ev: dict) -> dict:
    prev_text = str(prev.get("text") or "")
    ev_text = str(ev.get("text") or "")
    keep = ev if len(ev_text) >= len(prev_text) else prev
    other = prev if keep is ev else ev
    if keep is not prev:
        prev.clear()
        prev.update(keep)
    other_detail = str(other.get("detail") or "")
    if len(other_detail) > len(str(prev.get("detail") or "")):
        prev["detail"] = other_detail
    return prev


def _upsert_activity_event(events: list, ev: dict) -> None:
    if not isinstance(ev, dict) or _is_placeholder_event(ev):
        return
    last = events[-1] if events else None
    if (
        isinstance(last, dict)
        and _is_reason_event(last)
        and _is_reason_event(ev)
        and _reason_texts_related(str(last.get("text") or ""), str(ev.get("text") or ""))
    ):
        _merge_reason_event(last, ev)
        return
    events.append(ev)


def _compact_activity_events(events) -> list:
    out: list = []
    for ev in events or []:
        if isinstance(ev, dict):
            _upsert_activity_event(out, ev)
        else:
            out.append(ev)
    return out


def _parse_agim_event_line(raw: str) -> Optional[dict]:
    payload = raw[len("[agim_ask] event ") :].strip()
    if not payload:
        return None
    if payload.startswith("{"):
        try:
            obj = json.loads(payload)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and (obj.get("text") or obj.get("kind")):
            return obj
    return {"kind": "status", "text": payload}


_MODEL_LOG_RE = re.compile(r"\[myfund\] model:\s*(pro|flash|auto|vision)\b", re.IGNORECASE)


def _extract_model_from_log(log_text: str) -> Optional[str]:
    last = None
    for match in _MODEL_LOG_RE.finditer(log_text or ""):
        last = match.group(1).lower()
    return last


def _extract_payload_from_log(log_text: str) -> dict:
    """从 bgjob 日志中提取最后一次 {"ok":true,"answer":...} 及 events。

    实时阶段：解析 [agim_ask] event JSON，过滤占位思考，合并连续前缀重复。
    终态：若 stdout 有完整 payload.events，以其为准再压一遍。
    """
    answer = None
    events: list = []
    model = _extract_model_from_log(log_text)
    for line in (log_text or "").splitlines():
        raw = line.strip()
        if raw.startswith("[agim_ask] event "):
            ev = _parse_agim_event_line(raw)
            if ev:
                _upsert_activity_event(events, ev)
            continue
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if (
            isinstance(obj, dict)
            and obj.get("ok") is True
            and isinstance(obj.get("answer"), str)
        ):
            answer = obj["answer"]
            if isinstance(obj.get("events"), list):
                events = _compact_activity_events(obj["events"])
            alias = obj.get("model")
            if alias in CHAT_MODELS or alias == "vision":
                model = alias
    return {"answer": answer, "events": _compact_activity_events(events), "model": model}


_PROPOSAL_MARK = re.compile(r'\{\s*"proposal"\s*:')
_ASK_USER_MARK = re.compile(r'\{\s*"ask_user"\s*:')
_TASK_TYPES = {
    "W1_WATCH_TIME",
    "W2_WATCH_REASON",
    "W3_CONDITION",
    "W4_PORTFOLIO_REVIEW",
    "W5_INDUSTRY_CHAIN",
    "W6_SCHEDULED_REPORT",
}
_SCHEDULE_TYPES = {"cron", "interval", "daily"}


def _extract_json_object(text: str, start: int) -> Optional[str]:
    """从 start（须为 '{'）起做括号匹配，返回完整 JSON 对象字符串。"""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def extract_ask_user(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"ask_user": {...}}。无 question 则返回 None。"""
    if not answer:
        return None
    last = None
    for match in _ASK_USER_MARK.finditer(answer):
        blob = _extract_json_object(answer, match.start())
        if not blob:
            continue
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        block = obj.get("ask_user")
        if not isinstance(block, dict):
            continue
        question = str(block.get("question") or "").strip()
        if not question:
            continue
        raw_choices = block.get("choices")
        choices = []
        if isinstance(raw_choices, list):
            for item in raw_choices:
                label = str(item).strip()
                if label:
                    choices.append(label[:80])
        allow = block.get("allow_custom")
        if allow is None:
            allow = True
        last = {
            "question": question[:1000],
            "choices": choices[:9],
            "allow_custom": bool(allow),
        }
    return last


def extract_proposal(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"proposal": {...}}，校验必填字段。失败返回 None。"""
    if not answer:
        return None
    last = None
    for match in _PROPOSAL_MARK.finditer(answer):
        blob = _extract_json_object(answer, match.start())
        if not blob:
            continue
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        prop = obj.get("proposal")
        if isinstance(prop, dict) and prop.get("name") and prop.get("task_type"):
            last = prop
    if last is None:
        return None
    task_type = str(last.get("task_type") or "").strip()
    schedule_type = str(last.get("schedule_type") or "").strip()
    schedule_value = str(last.get("schedule_value") or "").strip()
    name = str(last.get("name") or "").strip()
    if not name or task_type not in _TASK_TYPES or schedule_type not in _SCHEDULE_TYPES:
        return None
    if not schedule_value:
        return None
    symbols = last.get("symbols") if isinstance(last.get("symbols"), list) else []
    symbols = [str(s).strip() for s in symbols if str(s).strip()]
    clarification = last.get("clarification")
    if not isinstance(clarification, list):
        clarification = []
    return {
        "name": name[:128],
        "task_type": task_type,
        "schedule_type": schedule_type,
        "schedule_value": schedule_value[:256],
        "description": str(last.get("description") or "").strip()[:2000],
        "symbols": symbols[:200],
        "timezone": str(last.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai",
        "clarification": clarification,
        "raw": last,
    }


def _strip_marked_json(answer: str, mark: re.Pattern) -> str:
    """去掉答案中最后一块匹配 mark 的 JSON 对象（及尾部 markdown 围栏）。"""
    if not answer:
        return answer or ""
    last = None
    for match in mark.finditer(answer):
        last = match
    if last is None:
        return answer
    blob = _extract_json_object(answer, last.start())
    if not blob:
        return answer
    before = answer[: last.start()]
    after = answer[last.start() + len(blob) :]
    text = (before + after).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def strip_proposal_json(answer: str) -> str:
    """去掉答案末尾的 proposal JSON（及包裹它的 markdown 围栏），供展示。"""
    return _strip_marked_json(answer, _PROPOSAL_MARK)


def strip_ask_user_json(answer: str) -> str:
    """去掉答案末尾的 ask_user JSON，供展示。"""
    return _strip_marked_json(answer, _ASK_USER_MARK)


def strip_display_json(answer: str) -> str:
    """去掉供展示的 proposal / ask_user JSON 块。"""
    return strip_proposal_json(strip_ask_user_json(answer or ""))


def _proposal_view(persisted: dict) -> dict:
    """事件流里的提案视图：嵌套 proposal + 调度/创建时间，供前端双卡使用。"""
    view = dict(persisted.get("proposal") or {})
    for key in (
        "name",
        "description",
        "timezone",
        "schedule_type",
        "schedule_value",
        "created_at",
        "task_type",
        "symbols",
    ):
        if persisted.get(key) not in (None, "", []):
            view.setdefault(key, persisted.get(key))
    if persisted.get("created_at"):
        view["created_at"] = persisted["created_at"]
    return view


def _with_automations_context(user_id: int, message: str) -> str:
    """把当前用户自动化摘要注入 prompt，供任务构建者先查重。"""
    try:
        items = list_automations_summary(user_id)
    except Exception:
        items = []
    if items:
        lines = ["【现有自动化】先对照避免重复创建："]
        for it in items:
            symbols = ",".join(it.get("symbols") or []) or "-"
            lines.append(
                f"- #{it['id']} {it['name']} status={it['status']} "
                f"type={it['task_type']} {it['schedule_type']}={it['schedule_value']} "
                f"symbols={symbols}"
            )
    else:
        lines = ["【现有自动化】当前没有自动化任务。"]
    return f"{message}\n\n" + "\n".join(lines)


def _session_proposal_event(session_id: int) -> Optional[dict]:
    """从会话助理消息 events 里取已落库的 proposal（幂等）。"""
    try:
        with get_conn() as conn:
            _ensure_chat_message_table(conn)
            rows = conn.execute(
                "SELECT events FROM chat_message WHERE session_id = ? AND role = 'assistant' "
                "ORDER BY id DESC",
                (session_id,),
            ).fetchall()
    except Exception:
        return None
    for row in rows:
        if not row["events"]:
            continue
        try:
            evs = json.loads(row["events"])
        except (ValueError, TypeError):
            continue
        if not isinstance(evs, list):
            continue
        for ev in reversed(evs):
            if isinstance(ev, dict) and ev.get("proposal_id"):
                return ev
    return None


def persist_proposal_from_answer(
    user_id: int, answer: str, session_id: Optional[int] = None
) -> Optional[dict]:
    """解析 answer 中的 proposal JSON 并落库 pending_approval。失败静默返回 None。

    同一 session 已有提案则直接返回已有任务，不重复建。
    """
    if not config.PROPOSAL_ENABLED:
        return None
    if session_id:
        existing_ev = _session_proposal_event(session_id)
        if existing_ev and existing_ev.get("proposal_id"):
            try:
                with get_conn() as conn:
                    row = conn.execute(
                        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
                        (existing_ev["proposal_id"], user_id),
                    ).fetchone()
                if row is not None:
                    return _row_to_dict(row)
            except Exception:
                return existing_ev.get("proposal")
    parsed = extract_proposal(answer)
    if parsed is None:
        return None
    try:
        proposal_body = {
            "name": parsed["name"],
            "task_type": parsed["task_type"],
            "schedule_type": parsed["schedule_type"],
            "schedule_value": parsed["schedule_value"],
            "description": parsed["description"],
            "symbols": parsed["symbols"],
            "timezone": parsed["timezone"],
        }
        created = insert_automation(
            user_id,
            name=parsed["name"],
            description=parsed["description"],
            task_type=parsed["task_type"],
            schedule_type=parsed["schedule_type"],
            schedule_value=parsed["schedule_value"],
            symbols=parsed["symbols"],
            enabled=False,
            status="pending_approval",
            proposal=proposal_body,
            clarification=parsed.get("clarification") or [],
            timezone=parsed["timezone"],
        )
        if created and session_id:
            try:
                with get_conn() as conn:
                    _ensure_chat_session_columns(conn)
                    conn.execute(
                        "UPDATE chat_session SET automation_id = ? WHERE id = ?",
                        (created["id"], session_id),
                    )
            except Exception:
                pass
        return created
    except Exception:
        return None


def _persist_assistant_if_needed(session_id: int, content: str, events) -> None:
    """终态时写入一条助理消息；同一 session 已有相同内容则跳过。"""
    if not content and not events:
        return
    content = content or ""
    try:
        with get_conn() as conn:
            _ensure_chat_message_table(conn)
            last = conn.execute(
                "SELECT role, content FROM chat_message WHERE session_id = ? "
                "ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if last is not None and last["role"] == "assistant" and last["content"] == content:
                return
            _insert_chat_message(conn, session_id, "assistant", content, events)
            try:
                _ensure_chat_session_columns(conn)
                conn.execute(
                    "UPDATE chat_session SET updated_at = datetime('now') WHERE id = ?",
                    (session_id,),
                )
            except Exception:
                pass
    except OSError:
        pass
