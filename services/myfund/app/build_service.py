# -*- coding: utf-8 -*-
"""任务异步构建：prompt 生成 + 可选任务包规划。后台线程自建 SQLite 连接。"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Optional

from .db import get_conn
from .time_semantics import ensure_utc, format_utc_storage, utc_now

logger = logging.getLogger("myfund.build_service")

BUILD_TIMEOUT = timedelta(minutes=10)
# 首次生成 + 最多两次重生成；用尽后走本地 fallback，仍过 lint 才激活。
PLAN_LINT_GENERATE_ATTEMPTS = 3

_lock = threading.Lock()
_started: dict[int, datetime] = {}

PlannerFn = Callable[..., Any]


def _load_planner() -> tuple[PlannerFn, PlannerFn]:
    """lazy import：另一 lane 实现 build_planner；此处只调接口。"""
    from .build_planner import generate_prompt, plan_task_package

    return generate_prompt, plan_task_package


def _row_to_task(row) -> dict:
    from .automation import hydrate_task_definition

    data = hydrate_task_definition(row)
    raw = data.get("symbols")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = []
        data["symbols"] = parsed if isinstance(parsed, list) else []
    elif raw is None:
        data["symbols"] = []
    return data


def _has_column(conn, name: str) -> bool:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(automation_task)")}
    return name in cols


def _parse_dt(raw: Any) -> Optional[datetime]:
    from .scheduler import parse_dt

    return parse_dt(raw)


def _stamp_build_started(task_id: int, when: datetime) -> None:
    stamp = format_utc_storage(when)
    try:
        with get_conn() as conn:
            if not _has_column(conn, "build_started_at"):
                return
            conn.execute(
                "UPDATE automation_task SET build_started_at = ? WHERE id = ?",
                (stamp, int(task_id)),
            )
    except Exception:
        logger.exception("stamp build_started_at failed task_id=%s", task_id)


def _clear_started_sql(conn) -> str:
    return ", build_started_at = NULL" if _has_column(conn, "build_started_at") else ""


def _lint_reason_text(lint_result: dict[str, Any] | None) -> str:
    reasons = []
    if isinstance(lint_result, dict):
        reasons = [str(item) for item in lint_result.get("reasons") or [] if str(item)]
    return "；".join(reasons)


def _notify_build_failed(task_id: int, error: str) -> None:
    """构建终态失败时走与 run_failed 相同的通道决策，不阻塞写库。"""
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?",
                (int(task_id),),
            ).fetchone()
        if row is None:
            return
        keys = row.keys() if hasattr(row, "keys") else []
        from .notify import send_notification
        from .workflow_notifications import append_notification_footer

        task_name = str(row["name"] or "").strip() or "任务"
        detail = (error or "构建失败").strip()[:240]
        body = append_notification_footer(f"任务创建失败：{detail}")
        stamp = ""
        if "build_started_at" in keys and row["build_started_at"]:
            stamp = str(row["build_started_at"])
        send_notification(
            int(row["user_id"]),
            "run_failed",
            {
                "title": f"【失败】{task_name}",
                "body": body,
                "link": "",
                "task_name": task_name,
                "summary": body,
                "pending": False,
            },
            task_notify_channel=(
                row["notify_channel"] if "notify_channel" in keys else None
            ),
            idempotency_key=f"build_failed:{int(task_id)}:{stamp or detail[:80]}",
        )
    except Exception:
        logger.exception("notify build failed task_id=%s", task_id)


def _write_failed(task_id: int, error: str) -> None:
    msg = (error or "构建失败")[:500]
    with get_conn() as conn:
        extra = _clear_started_sql(conn)
        changed = conn.execute(
            "UPDATE automation_task SET status = 'failed', enabled = 0, "
            f"rejected_reason = ?{extra} WHERE id = ? AND status = 'building'",
            (msg, int(task_id)),
        )
    if int(changed.rowcount or 0) == 1:
        _notify_build_failed(int(task_id), msg)


def _write_active(
    task_id: int, prompt: str, *, definition: Optional[dict[str, Any]] = None
) -> None:
    with get_conn() as conn:
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND status = 'building'",
            (int(task_id),),
        ).fetchone()
        if task is None:
            return
        from .automation_versions import (
            ensure_initial_automation_task_version,
            record_automation_task_version,
        )

        user_id = int(task["user_id"])
        keys = task.keys() if hasattr(task, "keys") else []
        current_version = (
            int(task["definition_version"] or 0)
            if "definition_version" in keys
            else 0
        )
        if current_version > 0:
            ensure_initial_automation_task_version(conn, task_id, user_id)
        extra = _clear_started_sql(conn)
        if definition is None:
            changed = conn.execute(
                "UPDATE automation_task SET status = 'active', enabled = 1, prompt = ?, "
                f"rejected_reason = ''{extra} WHERE id = ? AND status = 'building'",
                (prompt, int(task_id)),
            )
        else:
            changed = conn.execute(
                "UPDATE automation_task SET status = 'active', enabled = 1, prompt = ?, "
                f"definition = ?, rejected_reason = ''{extra} "
                "WHERE id = ? AND status = 'building'",
                (
                    prompt,
                    json.dumps(definition, ensure_ascii=False),
                    int(task_id),
                ),
            )
        if int(changed.rowcount or 0) != 1:
            return
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ?", (int(task_id),)
        ).fetchone()
        from .strategy_platform import sync_automation_strategy_from_task

        definition_fields = set(definition or {})
        if sync_automation_strategy_from_task(
            conn,
            task,
            changed_fields={"status", "enabled", "prompt"},
            definition_fields=definition_fields,
        ) is not None:
            task = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (int(task_id),)
            ).fetchone()
        if current_version == 0:
            ensure_initial_automation_task_version(
                conn,
                task_id,
                user_id,
                created_by="automation_build",
                change_note="任务首次构建成功",
            )
        else:
            record_automation_task_version(
                conn,
                task_id,
                user_id,
                created_by="automation_build",
                change_note="任务构建成功",
            )


def _merge_creator_metadata(task: dict, draft: Any) -> tuple[dict, Optional[dict]]:
    """Keep JSON metadata beside Markdown without overriding explicit API values."""
    enriched = dict(task)
    if not isinstance(draft, dict):
        return enriched, None
    from .automation_creator import task_draft_metadata

    metadata = task_draft_metadata(draft)
    definition = task.get("definition")
    definition = dict(definition) if isinstance(definition, dict) else {}
    definition.setdefault("schema_version", 1)
    definition["creator_task_draft"] = metadata["creator_task_draft"]
    enriched["creator_task_draft"] = metadata["creator_task_draft"]
    inferred_symbols = metadata.get("inferred_symbols")
    if isinstance(inferred_symbols, dict) and inferred_symbols.get("symbols"):
        explicit_symbols = {
            str(item).strip()
            for item in (enriched.get("symbols") or [])
            if str(item).strip()
        }
        candidates = list(inferred_symbols["symbols"])
        pending = [item for item in candidates if item not in explicit_symbols]
        definition["creator_inferred_symbols"] = {
            **inferred_symbols,
            "status": "pending_confirmation" if pending else "confirmed",
        }
    for key in (
        "required_dimensions",
        "optional_dimensions",
        "completion_criteria",
        "data_requirements",
    ):
        current = enriched.get(key)
        value = metadata.get(key)
        if current in (None, "", [], {}) and value:
            enriched[key] = value
            definition[key] = value
    generated_output = metadata.get("output_contract")
    explicit_output = enriched.get("output_contract")
    if isinstance(explicit_output, dict) and explicit_output:
        definition["output_contract"] = explicit_output
    elif isinstance(generated_output, dict) and generated_output:
        enriched["output_contract"] = generated_output
        definition["output_contract"] = generated_output
    enriched["definition"] = definition
    return enriched, definition


def _generate_with_compat(
    generate_prompt: PlannerFn,
    task: dict,
    *,
    template_prompt: str | None,
) -> Any:
    """Call the current planner while retaining compatibility with older doubles."""
    try:
        return generate_prompt(
            task,
            template_prompt=template_prompt,
            return_metadata=True,
        )
    except TypeError:
        try:
            return generate_prompt(task, template_prompt=template_prompt)
        except TypeError:
            return generate_prompt(task)


def _generated_parts(generated: Any) -> tuple[str, Any]:
    if isinstance(generated, dict):
        prompt = generated.get("prompt")
        draft = generated.get("task_draft")
    else:
        prompt = generated
        draft = None
    return "" if prompt is None else str(prompt), draft


def _bundle_from_generated(task: dict, generated: Any) -> tuple[str, Any, dict, Optional[dict]]:
    prompt, creator_draft = _generated_parts(generated)
    enriched_task, enriched_definition = _merge_creator_metadata(task, creator_draft)
    enriched_task["prompt"] = prompt
    return prompt, creator_draft, enriched_task, enriched_definition


def _local_fallback_bundle(task: dict) -> tuple[str, Any, dict, Optional[dict]]:
    """与 generate_prompt 格式失败相同：确定性 TaskDraft + 编译 Markdown。"""
    from .automation_creator import compile_task_prompt, fallback_task_draft
    from .build_planner import _with_notify

    draft = fallback_task_draft(task)
    prompt = _with_notify(compile_task_prompt(draft, task), task)
    enriched_task, enriched_definition = _merge_creator_metadata(task, draft)
    enriched_task["prompt"] = prompt
    return prompt, draft, enriched_task, enriched_definition


def _resolve_template_prompt(task: dict) -> Optional[str]:
    from .automation import lookup_template_prompt

    definition = task.get("definition")
    template_snapshot = (
        definition.get("template") if isinstance(definition, dict) else None
    )
    if isinstance(template_snapshot, dict):
        snapshot_prompt = str(template_snapshot.get("prompt") or "").strip()
        if snapshot_prompt:
            return snapshot_prompt

    tid = task.get("template_id")
    proposal = task.get("proposal")
    if isinstance(proposal, str):
        try:
            proposal = json.loads(proposal)
        except (ValueError, TypeError):
            proposal = {}
    if isinstance(proposal, dict) and not tid:
        tid = proposal.get("_template_id") or proposal.get("template_id")
    if not tid:
        return None
    return lookup_template_prompt(str(tid))


def reset_started(task_id: int) -> None:
    """允许同一任务再次 submit_build（rebuild / 超时）。"""
    with _lock:
        _started.pop(int(task_id), None)


def _run_build_thread(task_id: int) -> None:
    """线程入口：无论成功、失败或提前返回，都释放进程内去重状态。"""
    try:
        run_build(task_id)
    finally:
        reset_started(task_id)


def run_build(task_id: int) -> None:
    """同步构建一条 building 任务；task_type 只影响默认建议，不影响可构建性。"""
    tid = int(task_id)
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (tid,)
            ).fetchone()
        if row is None:
            return
        if row["status"] != "building":
            return
        task = _row_to_task(row)
        try:
            generate_prompt, plan_task_package = _load_planner()
        except Exception as exc:
            logger.exception("load planner failed task_id=%s", tid)
            _write_failed(tid, str(exc))
            return
        template_prompt = _resolve_template_prompt(task)
        # 用户已写提示词则不再调 creator（零点数/无模型时也能完成构建）
        existing_prompt = str(task.get("prompt") or "").strip()
        if existing_prompt and not template_prompt:
            template_prompt = existing_prompt
        try:
            generated = _generate_with_compat(
                generate_prompt,
                task,
                template_prompt=template_prompt,
            )
        except Exception as exc:
            logger.exception("generate_prompt failed task_id=%s", tid)
            _write_failed(tid, str(exc))
            return
        prompt, creator_draft, enriched_task, enriched_definition = (
            _bundle_from_generated(task, generated)
        )
        if not prompt.strip():
            _write_failed(tid, "generate_prompt 返回空 prompt")
            return
        from .automation_policy import plan_is_ready, plan_lint

        lint_result = plan_lint(enriched_task)
        attempt = 1
        while (
            not lint_result.get("ok")
            and isinstance(creator_draft, dict)
            and not template_prompt
            and attempt < PLAN_LINT_GENERATE_ATTEMPTS
        ):
            attempt += 1
            logger.warning(
                "creator plan lint failed; regenerating attempt=%s/%s task_id=%s reasons=%s",
                attempt,
                PLAN_LINT_GENERATE_ATTEMPTS,
                tid,
                lint_result.get("reasons"),
            )
            try:
                regenerated = _generate_with_compat(
                    generate_prompt,
                    task,
                    template_prompt=template_prompt,
                )
            except Exception as exc:
                reasons = _lint_reason_text(lint_result)
                _write_failed(
                    tid, f"任务契约质量检查失败：{reasons}；重生成失败：{exc}"
                )
                return
            prompt, creator_draft, enriched_task, enriched_definition = (
                _bundle_from_generated(task, regenerated)
            )
            if not prompt.strip():
                _write_failed(tid, "任务契约质量检查失败：重生成返回空 prompt")
                return
            lint_result = plan_lint(enriched_task)
        if not lint_result.get("ok") and not template_prompt:
            logger.warning(
                "creator plan lint failed after %s attempts; using local fallback task_id=%s reasons=%s",
                attempt,
                tid,
                lint_result.get("reasons"),
            )
            prompt, creator_draft, enriched_task, enriched_definition = (
                _local_fallback_bundle(task)
            )
            lint_result = plan_lint(enriched_task)
        if not lint_result.get("ok"):
            reasons = _lint_reason_text(lint_result) or "unknown"
            _write_failed(tid, f"任务契约质量检查失败：{reasons}")
            return
        task_type = str(task.get("task_type") or "")
        try:
            plan_result = plan_task_package(enriched_task) or {}
        except Exception as exc:
            logger.exception("plan_task_package failed task_id=%s", tid)
            plan_result = {"planned": False, "reason": str(exc)}
        if not plan_is_ready(plan_result, task_type):
            reason = ""
            if isinstance(plan_result, dict):
                reason = str(plan_result.get("reason") or "")
            _write_failed(tid, f"任务包规划失败：{reason or 'unknown'}")
            return
        _write_active(tid, prompt, definition=enriched_definition)
    except Exception as exc:
        logger.exception("run_build crashed task_id=%s", tid)
        try:
            _write_failed(tid, str(exc))
        except Exception:
            logger.exception("run_build could not persist failed task_id=%s", tid)


def submit_build(task_id: int) -> bool:
    """启动后台构建线程。同任务仅一次，重复调用返回 False。记录 build_started_at。"""
    from .service_role import current_role,require_execution
    require_execution()
    if current_role() in {"control","gateway"}:
        from .service_role import require_product_admission
        require_product_admission()
        from .service_commands import enqueue_build
        return enqueue_build(int(task_id))
    tid = int(task_id)
    now = utc_now()
    with _lock:
        if tid in _started:
            return False
        _started[tid] = now
    _stamp_build_started(tid, now)
    threading.Thread(
        target=_run_build_thread,
        args=(tid,),
        name=f"myfund-build-{tid}",
        daemon=True,
    ).start()
    return True


def expire_stale_builds(now: Optional[datetime] = None) -> int:
    """building 超过 10 分钟 → failed（error=构建超时）。返回过期条数。"""
    now = ensure_utc(now or utc_now())
    expired = 0
    expired_ids: list[int] = []
    with get_conn() as conn:
        has_started = _has_column(conn, "build_started_at")
        select = "id, created_at"
        if has_started:
            select += ", build_started_at"
        rows = conn.execute(
            f"SELECT {select} FROM automation_task WHERE status = 'building'"
        ).fetchall()
        extra = ", build_started_at = NULL" if has_started else ""
        for row in rows:
            tid = int(row["id"])
            started = None
            with _lock:
                mem = _started.get(tid)
            if isinstance(mem, datetime):
                started = mem
            if started is None and has_started:
                started = _parse_dt(row["build_started_at"])
            if started is None:
                started = _parse_dt(row["created_at"])
            if started is None:
                continue
            if now - started < BUILD_TIMEOUT:
                continue
            cur = conn.execute(
                "UPDATE automation_task SET status = 'failed', enabled = 0, "
                f"rejected_reason = ?{extra} WHERE id = ? AND status = 'building'",
                ("构建超时", tid),
            )
            if cur.rowcount:
                expired += 1
                expired_ids.append(tid)
                with _lock:
                    _started.pop(tid, None)
    for tid in expired_ids:
        _notify_build_failed(tid, "构建超时")
    return expired
