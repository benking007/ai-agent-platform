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
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config
from .agent_prompts import canonicalize_role
from .agent_runtime import AgentError, run_agent_sync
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

# task_id → 开始运行的 unix 时间戳；模块级防抖。
_running: dict[int, float] = {}
_running_lock = threading.Lock()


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
) -> dict:
    """同步调用自建 runtime，透传模型别名与 token usage。

    ``role`` 空/None → invest（对齐原先不传 ``--role``）。
    creator 未指定时 backend 默认 flash（原 --role creator 行为）。
    """
    role_raw = str(role).strip() if role else ""
    role_key = canonicalize_role(role_raw or "invest")
    backend_key = str(backend or "flash").strip() or "flash"
    if role_key == "creator" and backend_key == "auto":
        backend_key = "flash"
    # executor 写完整分析报告，输出上限走 model 表 max_tokens（admin 可配）
    max_tokens = None
    ctx = dict(context or {})
    if user_id is not None:
        ctx.setdefault("user_id", user_id)
    for attempt in range(1, _INVOKE_RETRY_MAX + 1):
        started = time.monotonic()
        try:
            result = run_agent_sync(
                backend_key,
                prompt,
                role=role_key,
                max_iter=100,
                max_tokens=max_tokens,
                context=ctx or None,
            )
            usage = normalize_usage(result.usage)
            if result.error:
                response = {
                    "ok": False,
                    "answer": "",
                    "error": _summarize_error(str(result.error)),
                    "model": backend_key,
                    "usage": usage,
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
                    }
                else:
                    response = {
                        "ok": True,
                        "answer": answer,
                        "error": "",
                        "model": backend_key,
                        "usage": usage,
                    }
        except AgentError as exc:
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(exc.message),
                "model": backend_key,
                "usage": None,
            }
        except Exception as exc:  # noqa: BLE001 - upstream/runtime failures are retryable
            response = {
                "ok": False,
                "answer": "",
                "error": _summarize_error(f"进程异常: {exc}"),
                "model": backend_key,
                "usage": None,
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


def try_acquire_task(task_id: int) -> bool:
    with _running_lock:
        if task_id in _running:
            return False
        _running[task_id] = time.time()
        return True


def release_task(task_id: int) -> None:
    with _running_lock:
        _running.pop(task_id, None)


def is_task_running(task_id: int) -> bool:
    with _running_lock:
        return task_id in _running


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


def _insert_run(  # pylint: disable=too-many-arguments,too-many-locals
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
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO automation_run "
            "(task_id, user_id, task_name, status, trigger, started_at, finished_at, "
            "output_path, output_name, error, pending_question, pending_choices, "
            "pending_proposal, warning) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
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
            ),
        )
        return int(cur.lastrowid)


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

    if status == "waiting_proposal":
        return
    task_name = (task.get("name") or "").strip() or "任务"
    label = _STATUS_LABEL.get(status, "通知")
    title = f"【{label}】{task_name}"
    warn = (warning or "").strip()
    if status == "failed":
        body = str(error or "执行失败").strip()[:300]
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


def run_automation_task(
    task_id: int,
    trigger: str = "schedule",
    extra_prompt: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    """执行一条任务。并发中再触发返回 {skipped: True}。"""
    if not try_acquire_task(task_id):
        return {"skipped": True}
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
    try:
        from .scripts_runner import load_task_package, run_task_with_scripts

        if load_task_package(task_id) is not None:
            return run_task_with_scripts(
                task_id, trigger, extra_prompt=extra_prompt, user_id=user_id
            )
        task = _load_task(task_id)
        if task is None:
            error = "任务不存在"
            finished_at = _now_text()
            run_id = _insert_run(
                task_id=task_id,
                user_id=uid,
                status="failed",
                trigger=trigger,
                started_at=started_at,
                finished_at=finished_at,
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
        uid = int(task["user_id"])
        task_name = (task.get("name") or "").strip() or None
        prompt = compose_final_prompt(task)
        extra = (extra_prompt or "").strip()
        if extra:
            prompt = f"{prompt}\n\n{extra}"
        result = invoke_agent(prompt, backend="flash", role="executor", user_id=uid)
        if result.get("ok") and result.get("answer"):
            charge_result = result
            charge_prompt = prompt
            charge_answer = str(result["answer"])
            stem = (
                f"{_safe_artifact_stem(task.get('name') or '任务')}"
                f"_{_stamp(started)}"
            )
            try:
                art = write_artifact(uid, stem, result["answer"], "md")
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
        run_id = _insert_run(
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
        )
        if charge_result is not None and charge_answer:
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
        run_id = _insert_run(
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


def collect_due_task_ids(now: Optional[datetime] = None) -> list[int]:
    """扫描 enabled=1 任务，JOIN 最近 schedule run，返回本拍应触发的 task_id。"""
    from .scheduler import next_run_for

    now = now or _now_local()
    due: list[int] = []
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
                due.append(task_id)
        except Exception:
            continue
    return due
