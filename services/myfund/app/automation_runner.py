# -*- coding: utf-8 -*-
"""自动化任务执行：组装 prompt → 调 invoke_agent → 产物落盘 → 记 automation_run。

backend 语义与原先一致：flash/pro；role 透传 creator/executor/summarize/judge。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from . import config
from .agent_prompts import canonicalize_role
from .agent_runtime import (
    AgentError,
    _MARKDOWN_HEADING_RE,
    _PLAN_TEXT_RE,
    run_agent_sync,
)
from .artifacts import write_artifact
from .db import get_conn
from .points import consume_points, estimate_usage_tokens, normalize_usage

logger = logging.getLogger(__name__)

ERROR_SUMMARY_LEN = 500
_INVOKE_RETRY_MAX = 3
_INVOKE_RETRY_BASE_BACKOFF = 2
# executor 写完整分析报告（穿透体检/盘前解读等），输出上限走 model 表 max_tokens
#（已配置为 DeepSeek v4 最大 384K=393216；此前硬编码 8192 会覆盖表值导致长报告截断）。
# 默认 4096（DeepSeek 服务端默认）会截断长报告 → 「无 answer」误判失败。


class _AutomationAgentTimeout(Exception):
    """run_agent_sync 超过自动化单次调用时限。"""


def _distill_artifact(
    raw_answer: str,
    task_prompt: str,
    user_id: int,
    backend: str = "flash",
) -> str:
    """把 executor 原始输出当数据，结合原始任务提示词提炼最终产物（框架通用）。

    产物 = 提炼器（role=distill，无工具）按【原始任务提示词】要求生成的结论性文档；
    执行输出（可能含思考链/工具数据）只作为数据来源，不直接落盘。
    提炼失败（超时/无 answer/异常）返回空串，由调用方回退原始输出，
    保证自动化任务始终有产物落盘。
    """
    raw = str(raw_answer or "").strip()
    if not raw:
        return ""
    has_heading = bool(_MARKDOWN_HEADING_RE.search(raw))
    non_report = not has_heading and (
        len(raw) < 200 or bool(_PLAN_TEXT_RE.search(raw))
    )
    if non_report:
        distill_prompt = (
            "【原始任务提示词】\n"
            f"{task_prompt}\n\n"
            "【执行分析原始内容】（无效草稿，仅供识别，勿引用）\n"
            f"{raw}\n\n"
            "注意：执行原始内容不是有效分析（可能是被截断的计划文本）。"
            "请忽略其内容，直接依据【原始任务提示词】生成完整报告。"
        )
    else:
        distill_prompt = (
            "【原始任务提示词】\n"
            f"{task_prompt}\n\n"
            "【执行分析原始内容】（数据/草稿，供提炼参考，勿原样照搬）\n"
            f"{raw}"
        )
    try:
        distilled = invoke_agent(
            distill_prompt,
            backend=backend,
            role="distill",
            user_id=user_id,
        )
        if not distilled.get("ok"):
            logger.warning("distill failed: %s", distilled.get("error"))
            return ""
        answer = str(distilled.get("answer") or "").strip()
        if not answer or answer == "已达最大工具轮次":
            return ""
        return answer
    except Exception:
        logger.exception("distill artifact exception")
        return ""


def _max_iter_for_role(role_key: str) -> int:
    """executor 与 180s 墙钟对齐；其它角色保持短循环。

    executor 上限 24 由 AUTOMATION_EXECUTOR_MAX_ITER 控制，其它角色固定为 12。
    """
    if role_key == "executor":
        return max(1, int(getattr(config, "AUTOMATION_EXECUTOR_MAX_ITER", 24) or 24))
    return 12


def _request_agent_cancel(ctx: dict) -> None:
    """墙钟超时：置位 cancel_event + 取消孤儿线程内的 asyncio.Task（尽量中止 HTTP）。"""
    ev = ctx.get("_cancel_event")
    if ev is not None and hasattr(ev, "set"):
        ev.set()
    task = ctx.get("_agent_task")
    if task is None:
        return
    try:
        loop = task.get_loop()
        if loop.is_running():
            loop.call_soon_threadsafe(task.cancel)
    except Exception:
        logger.debug("cancel agent task failed", exc_info=True)


def _run_agent_sync_with_timeout(
    backend_key: str,
    prompt: str,
    *,
    role_key: str,
    max_tokens,
    context: dict | None,
    timeout_sec: float,
    max_iter: int | None = None,
    tools_allowlist: list | None = None,
):
    """在线程中执行同步 runtime；超时则取消请求并放弃等待。

    线程本身无法安全 kill。做法：
    1) 置位 context._cancel_event，下一轮/下一工具边界立刻收尾；
    2) call_soon_threadsafe 取消孤儿线程内的 asyncio.Task，
       从而取消 in-flight chat_completion（httpx 随 task cancel 中止）；
    3) shutdown(wait=False, cancel_futures=True) 取消未开始的 future。
    若请求已卡在不可取消的阻塞调用，孤儿线程可能仍短暂存活——记明确日志。
    """
    ctx = dict(context or {})
    cancel_event = threading.Event()
    ctx["_cancel_event"] = cancel_event
    iter_limit = int(max_iter) if max_iter is not None else _max_iter_for_role(role_key)
    executor = ThreadPoolExecutor(max_workers=1)
    timed_out = False
    try:
        future = executor.submit(
            run_agent_sync,
            backend_key,
            prompt,
            role=role_key,
            max_iter=iter_limit,
            max_tokens=max_tokens,
            context=ctx,
            tools_allowlist=tools_allowlist,
        )
        try:
            return future.result(timeout=timeout_sec)
        except FutureTimeoutError as exc:
            # concurrent.futures.TimeoutError 与任务自身抛出的 TimeoutError 同名；
            # 已完成的 future 交回原异常，避免改变 runtime 的既有错误重试语义。
            if future.done():
                return future.result()
            timed_out = True
            _request_agent_cancel(ctx)
            logger.warning(
                "automation agent timeout role=%s timeout=%ss: "
                "abandoned wait, cancel_event set, asyncio.Task cancel requested; "
                "orphan thread may still unwind until the in-flight request aborts",
                role_key,
                f"{timeout_sec:g}",
            )
            raise _AutomationAgentTimeout from exc
    finally:
        if timed_out:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                executor.shutdown(wait=False)
        else:
            executor.shutdown(wait=True)


# task_id → 开始运行的 unix 时间戳；模块级防抖。
_running: dict[int, float] = {}
_running_lock = threading.Lock()
# DB 租约时长，与 API executing 6h 窗口对齐。
_LEASE_SECONDS = 6 * 3600


def _now_local() -> datetime:
    return datetime.now()


def _now_text(dt: Optional[datetime] = None) -> str:
    return (dt or _now_local()).strftime("%Y-%m-%d %H:%M:%S")


def _stamp(dt: Optional[datetime] = None) -> str:
    return (dt or _now_local()).strftime("%Y%m%d_%H%M")


def _summarize_error(err: str) -> str:
    text = (err or "").strip().replace("\n", " ")
    if len(text) > ERROR_SUMMARY_LEN:
        return text[: ERROR_SUMMARY_LEN - 1] + "…"
    return text


def invoke_agent(
    prompt: str,
    backend: str = "flash",
    role: Optional[str] = None,
    *,
    user_id: Optional[int] = None,
    context: Optional[dict] = None,
    tools_allowlist: Optional[list] = None,
    timeout_sec: Optional[float] = None,
    max_iter: Optional[int] = None,
    emit: Optional[str] = None,
) -> dict:
    """同步调用自建 runtime，透传模型别名与 token usage。

    ``role`` 空/None → invest（对齐原先不传 ``--role``）。
    creator 未指定时 backend 默认 flash（原 --role creator 行为）。
    executor 默认开只读行情面：有快照则补数，无快照则按策略取数。
    """
    from .automation_policy import AUTOMATION_PROMPT_FETCH_TOOLS, budget_for_emit

    role_raw = str(role).strip() if role else ""
    role_key = canonicalize_role(role_raw or "invest")
    backend_key = str(backend or "flash").strip() or "flash"
    if role_key == "creator" and backend_key == "auto":
        backend_key = "flash"
    # executor 写完整分析报告，输出上限走 model 表 max_tokens（admin 可配）
    max_tokens = None
    wall_sec = config.AUTOMATION_AGENT_TIMEOUT_SEC
    iter_limit = int(max_iter) if max_iter is not None else _max_iter_for_role(role_key)
    if emit:
        emit_timeout, emit_iter = budget_for_emit(emit)
        wall_sec = min(float(wall_sec), float(emit_timeout))
        if max_iter is None:
            iter_limit = min(iter_limit, emit_iter)
    if timeout_sec is not None:
        wall_sec = float(timeout_sec)
    allowlist = tools_allowlist
    if allowlist is None and role_key == "executor":
        allowlist = list(AUTOMATION_PROMPT_FETCH_TOOLS)
    ctx = dict(context or {})
    if user_id is not None:
        ctx.setdefault("user_id", user_id)
    empty_obs = {"tool_names": [], "fetch_calls": 0, "llm_round_ms": []}
    for attempt in range(1, _INVOKE_RETRY_MAX + 1):
        started = time.monotonic()
        try:
            result = _run_agent_sync_with_timeout(
                backend_key,
                prompt,
                role_key=role_key,
                max_tokens=max_tokens,
                context=ctx or None,
                timeout_sec=wall_sec,
                max_iter=iter_limit,
                tools_allowlist=allowlist,
            )
            usage = normalize_usage(result.usage)
            obs = _obs_from_result(result)
            if result.error:
                response = {
                    "ok": False,
                    "answer": "",
                    "error": _summarize_error(str(result.error)),
                    "model": backend_key,
                    "usage": usage,
                    **obs,
                }
            else:
                answer = result.answer
                if not isinstance(answer, str) or not answer.strip():
                    logger.warning(
                        "automation invoke returned empty answer role=%s backend=%s "
                        "model=%s usage=%s attempt=%s/%s",
                        role_key,
                        backend_key,
                        backend_key,
                        usage,
                        attempt,
                        _INVOKE_RETRY_MAX,
                    )
                    response = {
                        "ok": False,
                        "answer": "",
                        "error": "无 answer",
                        "model": backend_key,
                        "usage": usage,
                        **obs,
                    }
                else:
                    response = {
                        "ok": True,
                        "answer": answer,
                        "error": "",
                        "model": backend_key,
                        "usage": usage,
                        **obs,
                    }
        except _AutomationAgentTimeout:
            timeout_text = f"{wall_sec:g}"
            timeout_error = f"执行超时（>{timeout_text} 秒），已中止本次运行"
            identity = ctx.get("task_id") or ctx.get("task_name")
            if identity is None:
                identity = re.sub(r"\s+", " ", str(prompt or "")).strip()[:120]
            logger.warning(
                "automation invoke timeout role=%s backend=%s timeout=%ss identity=%r",
                role_key,
                backend_key,
                timeout_text,
                identity,
            )
            return {
                "ok": False,
                "answer": "",
                "error": timeout_error,
                "model": backend_key,
                "usage": {},
                **empty_obs,
            }
        except AgentError as exc:
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(exc.message),
                "model": backend_key,
                "usage": None,
                **empty_obs,
            }
        except Exception as exc:  # noqa: BLE001 - upstream/runtime failures are retryable
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(f"进程异常: {exc}"),
                "model": backend_key,
                "usage": None,
                **empty_obs,
            }

        elapsed = time.monotonic() - started
        if response["ok"] and response["answer"]:
            return response

        reason = response["error"] or "unknown"
        if attempt < _INVOKE_RETRY_MAX:
            logger.warning(
                "automation invoke retry role=%s backend=%s attempt=%s/%s "
                "reason=%s duration=%.3fs",
                role_key,
                backend_key,
                attempt,
                _INVOKE_RETRY_MAX,
                reason,
                elapsed,
            )
            time.sleep(_INVOKE_RETRY_BASE_BACKOFF * (2 ** (attempt - 1)))
            continue

        logger.warning(
            "automation invoke final failure role=%s backend=%s attempt=%s/%s "
            "error=%s model=%s usage=%s duration=%.3fs",
            role_key,
            backend_key,
            attempt,
            _INVOKE_RETRY_MAX,
            reason,
            response["model"],
            response["usage"],
            elapsed,
        )
        return response


def charge_automation_run(
    user_id: int,
    run_id: int,
    model_key: str,
    usage,
    prompt: str,
    answer: str,
) -> Optional[int]:
    """自动化成功产出后扣点；ref_id=run_id 保证收尾重试不重复扣。"""
    input_tokens, output_tokens = estimate_usage_tokens(usage, prompt, answer)
    try:
        return consume_points(
            user_id,
            model_key or "flash",
            input_tokens,
            output_tokens,
            ref_id=str(run_id),
        )
    except Exception:
        # 计费不应把已经完成的自动化任务改写成失败；数据库异常留在日志供运维处理。
        logger.exception("consume automation points failed user_id=%s run_id=%s", user_id, run_id)
        return None


def charge_llm_result(
    user_id: Optional[int], result: object, prompt: str, ref_id: str
) -> Optional[int]:
    """对成功产出 answer 的辅助 LLM 调用计费；异常只记日志，不影响主流程。"""
    try:
        if user_id is None or not isinstance(result, dict):
            return None
        answer = result.get("answer")
        if not result.get("ok") or not answer:
            return None
        answer_text = str(answer)
        input_tokens, output_tokens = estimate_usage_tokens(
            result.get("usage"), prompt, answer_text
        )
        return consume_points(
            int(user_id),
            str(result.get("model") or "flash"),
            input_tokens,
            output_tokens,
            ref_id=ref_id,
        )
    except Exception:
        logger.exception(
            "consume auxiliary points failed user_id=%s ref_id=%s", user_id, ref_id
        )
        return None


def _lease_cutoff_text() -> str:
    return (datetime.now() - timedelta(seconds=_LEASE_SECONDS)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _try_db_lease(task_id: int) -> bool:
    """跨进程抢锁：exec_lease_until 为空或已过期才写入新租约。列缺失则视为成功。"""
    now = _now_text()
    cutoff = _lease_cutoff_text()
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE automation_task SET exec_lease_until = ? "
                "WHERE id = ? AND (exec_lease_until IS NULL OR exec_lease_until = '' "
                "OR exec_lease_until <= ?)",
                (now, int(task_id), cutoff),
            )
            if int(getattr(cur, "rowcount", 0) or 0) > 0:
                return True
            row = conn.execute(
                "SELECT id FROM automation_task WHERE id = ?", (int(task_id),)
            ).fetchone()
            return row is None
    except Exception as exc:  # noqa: BLE001 - 老库无列时回退内存锁
        logger.warning("db lease acquire skipped task_id=%s: %s", task_id, exc)
        return True


def _release_db_lease(task_id: int) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET exec_lease_until = NULL WHERE id = ?",
                (int(task_id),),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("db lease release skipped task_id=%s: %s", task_id, exc)


def try_acquire_task(task_id: int) -> bool:
    with _running_lock:
        if task_id in _running:
            return False
    if not _try_db_lease(task_id):
        return False
    with _running_lock:
        if task_id in _running:
            _release_db_lease(task_id)
            return False
        _running[task_id] = time.time()
        return True


def release_task(task_id: int) -> None:
    with _running_lock:
        _running.pop(task_id, None)
    _release_db_lease(task_id)


def is_task_running(task_id: int) -> bool:
    with _running_lock:
        if task_id in _running:
            return True
    try:
        cutoff = _lease_cutoff_text()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT exec_lease_until FROM automation_task WHERE id = ?",
                (int(task_id),),
            ).fetchone()
        lease = (row["exec_lease_until"] if row is not None else None) or ""
        return bool(lease) and str(lease) > cutoff
    except Exception:  # noqa: BLE001
        return False


def settle_stale_runs(task_id: int) -> None:
    """新执行开始前，把该任务遗留的 running 记录收口为 failed。

    覆盖进程崩溃 / 超时残留：保证同一任务任意时刻至多一条 running
    记录（executing 标志不失真），且不会出现两个"执行中"并存。
    """
    finished = _now_text()
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_run "
            "SET status = 'failed', finished_at = COALESCE(finished_at, ?), "
            "error = COALESCE(error, '执行中断：新的执行开始') "
            "WHERE task_id = ? AND status = 'running'",
            (finished, task_id),
        )


def _safe_artifact_stem(name: str) -> str:
    raw = (name or "任务").strip() or "任务"
    raw = re.sub(r"[\x00/\\]+", "_", raw)
    raw = raw.replace("..", "_")
    return raw[:80] or "任务"


def _load_task(task_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (task_id,)
        ).fetchone()
    if row is None:
        return None
    return dict(row)


def extract_ask_user(content: Optional[str]) -> Optional[dict]:
    """从产物文本提取第一个 {"ask_user":{...}}。裸块或 ``` 围栏均可。失败返回 None。"""
    if not content or not isinstance(content, str):
        return None
    idx = content.find('{"ask_user"')
    if idx < 0:
        return None
    blob = _slice_balanced_object(content, idx)
    if not blob:
        return None
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    inner = obj.get("ask_user")
    if not isinstance(inner, dict):
        return None
    question = inner.get("question")
    if question is None:
        question = ""
    elif not isinstance(question, str):
        question = str(question)
    raw_choices = inner.get("choices")
    if isinstance(raw_choices, list):
        choices = [c if isinstance(c, str) else str(c) for c in raw_choices]
    else:
        choices = []
    allow_custom = inner.get("allow_custom", True)
    if not isinstance(allow_custom, bool):
        allow_custom = bool(allow_custom)
    return {
        "question": question,
        "choices": choices,
        "allow_custom": allow_custom,
    }


def extract_proposal(content: Optional[str]) -> Optional[dict]:
    """从产物文本提取第一个 {"proposal":{...}}。裸块或 ``` 围栏均可。失败返回 None。"""
    if not content or not isinstance(content, str):
        return None
    idx = content.find('{"proposal"')
    if idx < 0:
        return None
    blob = _slice_balanced_object(content, idx)
    if not blob:
        return None
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    inner = obj.get("proposal")
    if not isinstance(inner, dict):
        return None
    return inner


def _slice_balanced_object(text: str, start: int) -> Optional[str]:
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


def _read_output_content(
    user_id: int,
    output_path: Optional[str],
    output_name: Optional[str],
) -> str:
    """output_path 相对 data/workspaces 根；实际文件在 {root}/{user_id}/artifacts/{name}。"""
    root = Path(config.ARTIFACTS_ROOT)
    name = (output_name or "").strip()
    rel = (output_path or "").strip()
    filename = name or (Path(rel).name if rel else "")
    candidates: list[Path] = []
    if filename:
        candidates.append(root / str(user_id) / "artifacts" / filename)
        candidates.append(root / str(user_id) / filename)
    if rel:
        candidates.append(root / str(user_id) / rel)
        candidates.append(root / str(user_id) / "artifacts" / Path(rel).name)
    user_root = (root / str(user_id)).resolve()
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            resolved = cand.resolve()
            resolved.relative_to(user_root)
        except (OSError, ValueError):
            continue
        try:
            if resolved.is_file():
                return resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return ""


def _pending_from_output(
    user_id: int,
    output_path: Optional[str],
    output_name: Optional[str],
) -> Optional[dict]:
    return extract_ask_user(_read_output_content(user_id, output_path, output_name))


def build_confirm_extra_prompt(task_id: int) -> str:
    """按时间正序注入该任务最近最多 5 条确认（含刚写入的一条）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT question, answer FROM automation_confirm "
            "WHERE task_id = ? ORDER BY id DESC LIMIT 5",
            (task_id,),
        ).fetchall()
    parts = []
    for row in reversed(list(rows)):
        parts.append(
            "【用户确认】问题：{q}\n答案：{a}\n"
            "以上确认已生效并写入任务。请按已确认参数直接执行分析并输出最终结论，不要再澄清或提问。".format(
                q=row["question"] or "",
                a=row["answer"] or "",
            )
        )
    return "\n\n".join(parts)


def _obs_from_result(result) -> dict:
    return {
        "tool_names": list(getattr(result, "tool_calls", None) or []),
        "fetch_calls": int(getattr(result, "fetch_calls", 0) or 0),
        "llm_round_ms": [
            float(x) for x in (getattr(result, "llm_round_ms", None) or [])
        ],
    }


def _is_status_check_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return (
        "check" in msg
        or "constraint" in msg
        or "3819" in msg
        or "constraint failed" in msg
    )


def _write_run_observability(record: dict) -> None:
    """每 run 一行 jsonl；失败不影响主流程。不扩展 automation_run 表。"""
    try:
        root = Path(
            getattr(config, "OBSERVABILITY_DIR", None)
            or (config.SERVICE_DIR / "data" / "observability")
        )
        root.mkdir(parents=True, exist_ok=True)
        path = root / "runs.jsonl"
        line = json.dumps(record, ensure_ascii=False, default=str)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        logger.exception("write run observability failed run_id=%s", record.get("run_id"))


SILENT_STATUS = "silent"
SILENT_FALLBACK_STATUS = "failed"
SILENT_ERROR = "条件未达成（silent）：无任务包命中/无产物，不视为成功"


# 保留该兜底以兼容尚未放开 silent 的旧库/异常 CHECK 约束。
def _fallback_silent_status(status: str, error: Optional[str]) -> tuple[str, Optional[str]]:
    if status != SILENT_STATUS:
        return status, error
    note = (error or "").strip() or SILENT_ERROR
    return SILENT_FALLBACK_STATUS, note


def _insert_run(  # pylint: disable=too-many-arguments,too-many-locals
    *,
    task_id: int,
    user_id: int,
    status: str,
    trigger: str,
    started_at: str,
    finished_at: Optional[str],
    output_path: Optional[str],
    output_name: Optional[str],
    error: Optional[str],
    task_name: Optional[str] = None,
    pending_question: Optional[str] = None,
    pending_choices: Optional[str] = None,
    pending_proposal: Optional[str] = None,
    warning: Optional[str] = None,
) -> int:
    values = (
        task_id,
        user_id,
        task_name,
        status,
        trigger,
        started_at,
        finished_at,
        output_path,
        output_name,
        error,
        pending_question,
        pending_choices,
        pending_proposal,
        warning,
    )
    sql = (
        "INSERT INTO automation_run "
        "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
        "output_path, output_name, error, pending_question, pending_choices, "
        "pending_proposal, warning) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    try:
        with get_conn() as conn:
            cur = conn.execute(sql, values)
            return int(cur.lastrowid)
    except Exception as exc:
        if status == SILENT_STATUS and _is_status_check_error(exc):
            fb_status, fb_error = _fallback_silent_status(status, error)
            logger.warning(
                "automation_run CHECK rejected status=silent; fallback to %s",
                fb_status,
            )
            with get_conn() as conn:
                cur = conn.execute(
                    sql,
                    (
                        task_id,
                        user_id,
                        task_name,
                        fb_status,
                        trigger,
                        started_at,
                        finished_at,
                        output_path,
                        output_name,
                        fb_error,
                        pending_question,
                        pending_choices,
                        pending_proposal,
                        warning,
                    ),
                )
                return int(cur.lastrowid)
        raise


def _update_run(  # pylint: disable=too-many-arguments,too-many-locals
    run_id: int,
    *,
    status: str,
    finished_at: str,
    output_path: Optional[str] = None,
    output_name: Optional[str] = None,
    error: Optional[str] = None,
    user_id: Optional[int] = None,
    task_name: Optional[str] = None,
    pending_question: Optional[str] = None,
    pending_choices: Optional[str] = None,
    pending_proposal: Optional[str] = None,
    warning: Optional[str] = None,
) -> None:
    """收尾更新；不改 started_at（保持实际执行开始时间）。"""
    assignments = [
        "status = ?",
        "finished_at = ?",
        "output_path = ?",
        "output_name = ?",
        "error = ?",
        "pending_question = ?",
        "pending_choices = ?",
        "pending_proposal = ?",
        "warning = ?",
    ]
    params: list = [
        status,
        finished_at,
        output_path,
        output_name,
        error,
        pending_question,
        pending_choices,
        pending_proposal,
        warning,
    ]
    if user_id is not None:
        assignments.append("user_id = ?")
        params.append(user_id)
    if task_name is not None:
        assignments.append("task_name = ?")
        params.append(task_name)
    params.append(run_id)
    sql = f"UPDATE automation_run SET {', '.join(assignments)} WHERE id = ?"
    try:
        with get_conn() as conn:
            conn.execute(sql, params)
    except Exception as exc:
        if status == SILENT_STATUS and _is_status_check_error(exc):
            fb_status, fb_error = _fallback_silent_status(status, error)
            logger.warning(
                "automation_run CHECK rejected status=silent on update; fallback to %s",
                fb_status,
            )
            params[0] = fb_status
            params[4] = fb_error
            with get_conn() as conn:
                conn.execute(sql, params)
            return
        raise


def _finalize_run(  # pylint: disable=too-many-arguments,too-many-locals
    run_id: Optional[int],
    *,
    task_id: int,
    user_id: int,
    status: str,
    trigger: str,
    started_at: str,
    finished_at: str,
    output_path: Optional[str],
    output_name: Optional[str],
    error: Optional[str],
    task_name: Optional[str] = None,
    pending_question: Optional[str] = None,
    pending_choices: Optional[str] = None,
    pending_proposal: Optional[str] = None,
    warning: Optional[str] = None,
    tool_names: Optional[list] = None,
    fetch_calls: int = 0,
    llm_round_ms: Optional[list] = None,
    track: Optional[str] = None,
    stage_failed: Optional[str] = None,
    fallback_used: bool = False,
    spectrum: Optional[dict] = None,
) -> int:
    """有 run_id 则 update，否则 insert；同时写 jsonl。started_at 不覆盖。"""
    if run_id:
        _update_run(
            run_id,
            status=status,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=error,
            user_id=user_id,
            task_name=task_name,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            warning=warning,
        )
    else:
        run_id = _insert_run(
            task_id=task_id,
            user_id=user_id,
            status=status,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=error,
            task_name=task_name,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            warning=warning,
        )
    _write_run_observability(
        {
            "run_id": run_id,
            "task_id": task_id,
            "user_id": user_id,
            "task_name": task_name,
            "status": status,
            "trigger": trigger,
            "started_at": started_at,
            "finished_at": finished_at,
            "output_name": output_name,
            "error": error,
            "warning": warning,
            "tool_names": list(tool_names or []),
            "fetch_calls": int(fetch_calls or 0),
            "llm_round_ms": [float(x) for x in (llm_round_ms or [])],
            "track": track,
            "stage_failed": stage_failed,
            "fallback_used": bool(fallback_used),
            "spectrum": spectrum or {},
        }
    )
    return int(run_id)


def _executor_data_hint(*, has_snapshot: bool, fetch: str = "") -> str:
    from .automation_policy import executor_data_hint

    return executor_data_hint(has_snapshot=has_snapshot, fetch=fetch)


# 兼容旧引用：无快照时的默认取数提示。
EXECUTOR_DATA_HINT = _executor_data_hint(has_snapshot=False)


def compose_final_prompt(task: dict) -> str:
    """任务 prompt 非空则用之；否则按 task_type 四段模板拼装。占位符统一替换。"""
    from .automation import render_task_prompt

    stored = (task.get("prompt") or "").strip()
    if stored:
        return render_task_prompt(
            task.get("task_type") or "",
            name=task.get("name") or "",
            description=task.get("description") or "",
            symbols=_symbols_of(task),
            template=stored,
        )
    return render_task_prompt(
        task.get("task_type") or "",
        name=task.get("name") or "",
        description=task.get("description") or "",
        symbols=_symbols_of(task),
    )


def _symbols_of(task: dict) -> list[str]:
    raw = task.get("symbols")
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(s).strip() for s in parsed if str(s).strip()]


_STATUS_LABEL = {
    "success": "完成",
    "waiting_user": "待确认",
    "waiting_proposal": "待批准",
    "failed": "失败",
    "silent": "未达成",
    "running": "运行中",
}

# 半成品/占位/过程叙述（视为执行失败，不推送成功摘要）
_PLACEHOLDER_RE = re.compile(
    r"本轮已被取消|未完成|可回[「\"]?重试|等待重试|无结论|无法生成摘要"
    r"|先读技能正文|技能已读|现在批量拉取|数据已确认[：:]|读技能正文",
    re.I,
)


def _is_valid_output(content: Optional[str]) -> bool:
    """产物有效性：非空、不含占位/取消/过程叙述（半成品拦截）。

    长度不再作为判定依据——短结论（如监控任务"未触发，静默"）也是有效交付。
    """
    text = (content or "").strip()
    if not text:
        return False
    # 半成品通常行数少：占位/过程关键词命中且行数 <6 判无效
    if _PLACEHOLDER_RE.search(text) and text.count("\n") < 6:
        return False
    return True


def _strip_md(text: str) -> str:
    """去除 markdown 符号与多余空白，保留可读文本。"""
    t = re.sub(r"[#*>`\[\]]+", " ", text or "")
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _extract_human_summary(content: Optional[str], limit: int = 400) -> str:
    """产物 → 人话摘要：优先「## 结论/总结」段；否则首个自然语言段落；剔除 JSON 块。"""
    if not content or not isinstance(content, str):
        return ""
    # 剔除 ask_user / proposal JSON 块（含围栏）
    cleaned = re.sub(
        r"```(?:json)?\s*\{[^{}]*\"(?:ask_user|proposal)\".*?```",
        "",
        content,
        flags=re.S,
    )
    cleaned = re.sub(
        r"\{\s*\"(?:ask_user|proposal)\".*?\}\s*\}?",
        "",
        cleaned,
        flags=re.S,
    )
    # 结论段
    m = re.search(
        r"#+\s*(?:结论|总结|要点|结论摘要)\s*[:：]?\s*\n(.+?)(?=\n\s*#|\Z)",
        cleaned,
        re.S,
    )
    if m:
        text = _strip_md(m.group(1))
        if text:
            return text[:limit]
    # 回退：首个≥12 字的非标题非 JSON 行
    for line in cleaned.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("{"):
            continue
        if len(line) < 12:
            continue
        return _strip_md(line)[:limit]
    return ""


def _summarize_for_push(
    content: Optional[str],
    user_id: Optional[int] = None,
    run_id: Optional[int] = None,
) -> str:
    """调用 summarize 角色（大模型）从产物提炼 IM 推送摘要；失败回退截取。

    不再硬性截断——以完整传达结论为准（模型侧约束 ≤400 字）；仅剔除疑似 JSON 漏出。
    """
    text = (content or "").strip()
    if not text:
        return ""
    try:
        summary_prompt = f"请根据以下分析报告生成推送摘要：\n\n{text[:6000]}"
        res = invoke_agent(
            summary_prompt,
            backend="flash",
            role="summarize",
            user_id=user_id,
        )
        if res.get("ok") and res.get("answer"):
            if user_id is not None and run_id is not None:
                try:
                    charge_llm_result(
                        user_id,
                        res,
                        summary_prompt,
                        ref_id=f"sum:{run_id}",
                    )
                except Exception:
                    logger.exception(
                        "charge summarize points failed user_id=%s run_id=%s",
                        user_id,
                        run_id,
                    )
            txt = re.sub(r"\s+", " ", str(res["answer"])).strip()
            if txt and '{"ask_user"' not in txt and '{"proposal"' not in txt:
                return txt
    except Exception:
        logger.exception("summarize_for_push failed, fallback")
    return _extract_human_summary(text)


def _notify_run_result(  # pylint: disable=too-many-arguments,too-many-locals,too-many-branches
    task: dict,
    status: str,
    run_id: int,
    output_path: Optional[str],
    output_name: Optional[str],
    error: Optional[str],
    pending_question: Optional[str] = None,
    pending_proposal: Optional[str] = None,
    warning: Optional[str] = None,
) -> None:
    """任务收尾推送。失败不影响 run 结果。提案不推送 IM（用户到产物页批准）。

    status=success 且 warning 非空时走预警分支：标题【预警】，正文为摘要+预警说明。
    """
    from .notify import send_notification

    if status in ("waiting_proposal", SILENT_STATUS, "running"):
        return
    task_name = (task.get("name") or "").strip() or "任务"
    label = _STATUS_LABEL.get(status, "通知")
    title = f"【{label}】{task_name}"
    warn = (warning or "").strip()
    if status == "failed":
        from .automation_policy import format_failed_notify

        body = format_failed_notify(error)[:300]
    elif status == "waiting_user":
        q = str(pending_question or "").strip()
        body = f"任务需要你确认：{q[:80]}" if q else "任务需要你确认，请在产物页查看"
    elif status == "success" and warn:
        # 预警流：脚本失败但 executor 仍产出报告，标题改【预警】
        title = f"【预警】{task_name}"
        content = _read_output_content(int(task["user_id"]), output_path, output_name)
        summary = (
            _summarize_for_push(content, int(task["user_id"]), run_id)
            or "任务已完成，详见产物"
        )
        note = warn[:300]
        body = f"{summary}\n预警：{note}"
    else:
        content = _read_output_content(int(task["user_id"]), output_path, output_name)
        body = (
            _summarize_for_push(content, int(task["user_id"]), run_id)
            or "任务已完成，详见产物"
        )
    path = output_path or output_name or ""
    payload = {
        "title": title,
        "body": body,
        # IM 链接不可达且干扰，不推送产物地址（产物页内获取）
        "link": "",
        "task_name": task_name,
        "summary": body,
        "pending": status in ("waiting_user", "waiting_proposal"),
    }
    try:
        send_notification(
            int(task["user_id"]),
            f"run_{status}",
            payload,
            task_notify_channel=task.get("notify_channel"),
        )
    except Exception:
        logger.exception(
            "send_notification failed task_id=%s status=%s",
            task.get("id"),
            status,
        )


def _try_snapshot_injection(task: dict, run_id) -> str:
    """数据快照接入：预取任务 symbols 的 K线快照落盘，返回给 executor 的注入文本。

    快照链路任何异常都不阻塞主流程（返回空串 → 回退 EXECUTOR_DATA_HINT 旧行为）。
    """
    try:
        import sys

        _scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
        if _scripts_dir not in sys.path:
            sys.path.insert(0, _scripts_dir)
        import fetch_snapshot  # noqa: F401

        from .snapshot import build_snapshot_injection, list_task_snapshots

        symbols = task.get("symbols") or []
        if isinstance(symbols, str):
            try:
                symbols = json.loads(symbols)
            except ValueError:
                symbols = [s.strip() for s in symbols.split(",") if s.strip()]
        if not symbols:
            return ""
        run_id_s = str(run_id or "")
        task_id_s = str(task.get("id") or "adhoc")
        # 预取总预算 ~10s：数据源慢/不可达时快速放弃，回退 executor 自取数（守卫兜底）
        deadline = time.monotonic() + 10
        for sym in symbols:
            if time.monotonic() > deadline:
                logger.warning("snapshot prefetch over budget, fallback to executor")
                return ""
            try:
                fetch_snapshot.run_fetch(
                    symbol=str(sym), task_id=task_id_s, run_id=run_id_s
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("snapshot prefetch failed for %s: %s", sym, exc)
        # 没有真实文件就不注入「已预取」文案，避免锁死提示词任务的取数面
        try:
            files = list_task_snapshots(task_id_s, run_id_s or None)
        except Exception:  # noqa: BLE001
            files = []
        if not files:
            return ""
        return build_snapshot_injection({**task, "run_id": run_id_s})
    except Exception as exc:  # noqa: BLE001
        logger.warning("snapshot injection disabled: %s", exc)
        return ""


def run_automation_task(
    task_id: int,
    trigger: str = "schedule",
    extra_prompt: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    """执行一条任务。并发中再触发返回 {skipped: True}。

    开始时先插 status=running（started_at=_now_local 实际开跑时间），
    结束后 update 同一行；charge 的 ref_id 仍是该 run_id。
    """
    if not try_acquire_task(task_id):
        return {"skipped": True}
    settle_stale_runs(task_id)
    started = _now_local()
    started_at = _now_text(started)
    output_path = None
    output_name = None
    error = None
    status = "failed"
    uid = int(user_id) if user_id is not None else 0
    task_name = None
    pending_question = None
    pending_choices = None
    pending_proposal = None
    task = None
    charge_result = None
    charge_prompt = ""
    charge_answer = ""
    run_id: Optional[int] = None
    obs_tool_names: list = []
    obs_fetch_calls = 0
    obs_llm_round_ms: list = []
    try:
        from .scripts_runner import load_task_package, run_task_with_scripts

        task = _load_task(task_id)
        if task is not None:
            uid = int(task["user_id"])
            task_name = (task.get("name") or "").strip() or None
        run_id = _insert_run(
            task_id=task_id,
            user_id=uid,
            status="running",
            trigger=trigger,
            started_at=started_at,
            finished_at=None,
            output_path=None,
            output_name=None,
            error=None,
            task_name=task_name,
        )
        if load_task_package(task_id) is not None:
            return run_task_with_scripts(
                task_id,
                trigger,
                extra_prompt=extra_prompt,
                user_id=user_id,
                run_id=run_id,
                started=started,
            )
        from .automation_policy import allows_llm_track, resolve_spectrum

        task_type = str((task or {}).get("task_type") or "")
        if task is not None and not allows_llm_track(task_type):
            error = "任务包缺失，已拒绝纯 LLM 执行"
            _finalize_run(
                run_id,
                task_id=task_id,
                user_id=uid,
                status="failed",
                trigger=trigger,
                started_at=started_at,
                finished_at=_now_text(),
                output_path=None,
                output_name=None,
                error=error,
                task_name=task_name,
                track="llm",
                stage_failed="missing_package",
                spectrum=resolve_spectrum(None, task),
            )
            _notify_run_result(
                task, "failed", run_id, None, None, error
            )
            return {
                "skipped": False,
                "run_id": run_id,
                "status": "failed",
                "output_name": None,
                "output_path": None,
                "error": error,
            }
        if task is None:
            error = "任务不存在"
            _finalize_run(
                run_id,
                task_id=task_id,
                user_id=uid,
                status="failed",
                trigger=trigger,
                started_at=started_at,
                finished_at=_now_text(),
                output_path=None,
                output_name=None,
                error=error,
                task_name=None,
            )
            return {
                "skipped": False,
                "run_id": run_id,
                "status": "failed",
                "output_name": None,
                "output_path": None,
                "error": error,
            }
        prompt = compose_final_prompt(task)
        extra = (extra_prompt or "").strip()
        if extra:
            prompt = f"{prompt}\n\n{extra}"
        # 数据快照：预取成功则以快照为主并允许按策略补数；失败则直接按策略取数
        spec = resolve_spectrum(None, task)
        snapshot_inj = _try_snapshot_injection(task, run_id)
        from .automation_policy import executor_data_hint, executor_tools_for

        if snapshot_inj:
            prompt = (
                f"{prompt}\n\n{snapshot_inj}\n\n"
                f"{executor_data_hint(has_snapshot=True, fetch=spec.get('fetch'))}"
            )
        else:
            prompt = (
                f"{prompt}\n\n"
                f"{executor_data_hint(has_snapshot=False, fetch=spec.get('fetch'))}"
            )
        result = invoke_agent(
            prompt,
            backend="flash",
            role="executor",
            user_id=uid,
            emit=spec.get("emit"),
            tools_allowlist=executor_tools_for(
                has_snapshot=bool(snapshot_inj), fetch=spec.get("fetch")
            ),
        )
        obs_tool_names = list(result.get("tool_names") or [])
        obs_fetch_calls = int(result.get("fetch_calls") or 0)
        obs_llm_round_ms = list(result.get("llm_round_ms") or [])
        if result.get("ok") and result.get("answer"):
            charge_result = result
            charge_prompt = prompt
            charge_answer = str(result["answer"])
            stem = (
                f"{_safe_artifact_stem(task.get('name') or '任务')}"
                f"_{_stamp(started)}"
            )
            try:
                # ask_user/proposal 需用户澄清：提炼器会滤掉这些 JSON，命中时保留原始输出
                if extract_ask_user(charge_answer) or extract_proposal(charge_answer):
                    final_answer = charge_answer
                else:
                    # 产物提炼（框架通用）：执行输出仅作数据，结合任务 prompt 提炼结论；
                    # 提炼失败回退原始输出，保证产物不丢。
                    final_answer = _distill_artifact(charge_answer, prompt, uid) or charge_answer
                art = write_artifact(uid, stem, final_answer, "md")
                output_name = art.get("name") or f"{stem}.md"
                output_path = art.get("path") or output_name
                status = "success"
                content = _read_output_content(uid, output_path, output_name)
                asked = extract_ask_user(content)
                if asked:
                    status = "waiting_user"
                    pending_question = asked.get("question") or ""
                    pending_choices = json.dumps(
                        asked.get("choices")
                        if isinstance(asked.get("choices"), list)
                        else [],
                        ensure_ascii=False,
                    )
                else:
                    proposed = extract_proposal(content)
                    if proposed:
                        status = "waiting_proposal"
                        pending_proposal = json.dumps(proposed, ensure_ascii=False)
                    elif not _is_valid_output(content):
                        status = "failed"
                        error = "执行未产出有效结论（数据链路超时或输出为过程占位说明），本次不推送成功摘要"
            except Exception as exc:
                error = _summarize_error(f"产物写入失败: {exc}")
                status = "failed"
        else:
            error = _summarize_error(str(result.get("error") or "无 answer"))
            status = "failed"
        finished_at = _now_text()
        run_id = _finalize_run(
            run_id,
            task_id=task_id,
            user_id=uid,
            status=status,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=error,
            task_name=task_name,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            tool_names=obs_tool_names,
            fetch_calls=obs_fetch_calls,
            llm_round_ms=obs_llm_round_ms,
            track="llm",
            spectrum=resolve_spectrum(None, task) if task else None,
        )
        if (
            status in ("success", "waiting_user", "waiting_proposal")
            and charge_result is not None
            and charge_answer
        ):
            charge_automation_run(
                uid,
                run_id,
                str(charge_result.get("model") or "flash"),
                charge_result.get("usage"),
                charge_prompt,
                charge_answer,
            )
        _notify_run_result(
            task,
            status,
            run_id,
            output_path,
            output_name,
            error,
            pending_question,
            pending_proposal,
        )
        return {
            "skipped": False,
            "run_id": run_id,
            "status": status,
            "output_name": output_name,
            "output_path": output_path,
            "error": error,
        }
    except Exception as exc:
        error = _summarize_error(f"执行异常: {exc}")
        finished_at = _now_text()
        run_id = _finalize_run(
            run_id,
            task_id=task_id,
            user_id=uid,
            status="failed",
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            output_path=None,
            output_name=None,
            error=error,
            task_name=task_name,
            tool_names=obs_tool_names,
            fetch_calls=obs_fetch_calls,
            llm_round_ms=obs_llm_round_ms,
            track="llm",
        )
        if task is not None:
            _notify_run_result(
                task, "failed", run_id, None, None, error
            )
        return {
            "skipped": False,
            "run_id": run_id,
            "status": "failed",
            "output_name": None,
            "output_path": None,
            "error": error,
        }
    finally:
        release_task(task_id)


async def execute_task(
    task_id: int,
    trigger: str,
    user_id: int,
    extra_prompt: Optional[str] = None,
) -> int:
    """调度 / 手动 run / confirm-rerun 共用执行入口。返回 run_id；跳过时返回 0。"""
    result = await asyncio.to_thread(
        run_automation_task,
        task_id,
        trigger,
        extra_prompt,
        user_id,
    )
    if result.get("skipped"):
        return 0
    return int(result["run_id"])


def schedule_execute_task(
    task_id: int,
    trigger: str,
    user_id: int,
    extra_prompt: Optional[str] = None,
) -> None:
    """异步启动 execute_task。失败只记 run.failed，不向外抛。"""

    async def _job():
        try:
            await execute_task(task_id, trigger, user_id, extra_prompt)
        except Exception:
            logger.exception(
                "confirm-rerun execute_task failed task_id=%s trigger=%s",
                task_id,
                trigger,
            )

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_job())
    except RuntimeError:
        threading.Thread(target=lambda: asyncio.run(_job()), daemon=True).start()


def generate_task_prompt(
    name: str,
    description: str = "",
    task_type: Optional[str] = None,
    symbols: Optional[list[str]] = None,
    user_id: Optional[int] = None,
    request_id: Optional[str] = None,
) -> str:
    """调 LLM 生成四段式详细 prompt；失败则本地模板降级。不落库。"""
    from .automation import render_task_prompt

    kind = task_type or "W6_SCHEDULED_REPORT"
    symbols = symbols or []
    symbols_text = "、".join(symbols) if symbols else "（未指定标的）"
    ask = (
        "请根据以下信息生成一份详细的自动化投研任务 prompt。\n"
        "必须且只输出以下四个段落（使用这些标题）：\n"
        "## 目标\n"
        "## 任务内容\n"
        "## 自检方式\n"
        "## 输出约束\n"
        "「任务内容」必须写清所需数据、工具、技能、执行步骤，要求详细。\n"
        "不要寒暄，不要买卖建议。\n\n"
        f"名称：{name}\n"
        f"说明：{description or '（无）'}\n"
        f"类型：{kind}\n"
        f"标的：{symbols_text}\n"
    )
    result = invoke_agent(ask, backend="flash", user_id=user_id)
    answer = (result.get("answer") or "").strip() if result.get("ok") else ""
    if result.get("ok") and answer:
        try:
            request_key = str(request_id or name or "request").strip() or "request"
            charge_llm_result(
                user_id,
                result,
                ask,
                ref_id=f"gen:{request_key}:{time.time_ns()}",
            )
        except Exception:
            logger.exception("charge legacy generate points failed user_id=%s", user_id)
    if _looks_like_four_sections(answer):
        return answer
    return render_task_prompt(
        kind, name=name, description=description, symbols=symbols
    )


def _looks_like_four_sections(text: str) -> bool:
    if not text:
        return False
    return all(key in text for key in ("目标", "任务内容", "自检方式", "输出约束"))


def last_schedule_started_at(task_id: int) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT started_at FROM automation_run "
            "WHERE task_id = ? AND trigger = 'schedule' "
            "ORDER BY id DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    if row is None:
        return None
    return row["started_at"]


def collect_due_tasks(now: Optional[datetime] = None) -> list[dict]:
    """扫描 enabled=1 任务，返回本拍应触发的 {id, user_id}。"""
    from .scheduler import next_run_for

    now = now or _now_local()
    due: list[dict] = []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT t.*, r.started_at AS last_schedule_started_at "
            "FROM automation_task t "
            "LEFT JOIN ("
            "  SELECT task_id, MAX(started_at) AS started_at "
            "  FROM automation_run WHERE trigger = 'schedule' "
            "  GROUP BY task_id"
            ") r ON r.task_id = t.id "
            "WHERE t.enabled = 1 AND IFNULL(t.status, 'active') = 'active'"
        ).fetchall()
    for row in rows:
        try:
            task_id = int(row["id"])
            last = row["last_schedule_started_at"] if "last_schedule_started_at" in row.keys() else None
            nxt = next_run_for(row, last, now=now)
            if nxt is not None and now >= nxt:
                due.append({"id": task_id, "user_id": int(row["user_id"] or 0)})
        except Exception:
            continue
    return due


def collect_due_task_ids(now: Optional[datetime] = None) -> list[int]:
    """扫描 enabled=1 任务，JOIN 最近 schedule run，返回本拍应触发的 task_id。"""
    return [int(item["id"]) for item in collect_due_tasks(now)]
