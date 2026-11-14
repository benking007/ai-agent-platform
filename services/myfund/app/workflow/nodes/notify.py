"""通知节点（``notify``）：spec 装配、终端位置约束、成稿后按渠道投递。

投递失败只产生 warning 文案，绝不阻断已可发布的成稿；文案与抽取前逐字一致。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .. import contract as _contract
from .base import NodeHandler, as_text

logger = logging.getLogger(__name__)

MUST_BE_TERMINAL = "通知节点必须是终端节点"
MUST_FOLLOW_OUTPUT_OR_PROMPT = "通知节点必须连接在输出节点或提示词节点之后"
# 通知节点接受的上游：提示词 / 输出 / 哨兵判定节点（watch、gate）。
UPSTREAM_TYPES = ("prompt", "output", "watch", "gate")


def notify_spec(node: Mapping[str, Any]) -> dict[str, Any]:
    data = node.get("data") or {}
    channel = as_text(data.get("channel")).lower()
    if channel not in _contract.NOTIFY_CHANNELS:
        channel = ""
    return {"id": str(node.get("id") or ""), "channel": channel}


@dataclass
class NotifyOutcome:
    spec: dict[str, Any]
    status: str  # ok | failed | skipped
    reason: str = ""
    channel: str = ""
    source: str = ""  # output | prompt
    share_url: str | None = None
    notes: list[str] = field(default_factory=list)
    duration_ms: float = 0.0


def send_outcomes(
    notify_nodes: list[dict],
    *,
    user_id: int,
    task: dict[str, Any],
    content: str,
    run_id: int | None,
    analysis_content: str | None = None,
    output_path: str | None = None,
    as_of: str | None = None,
    material_gaps: list[str] | None = None,
) -> list[NotifyOutcome]:
    """逐节点投递；每个节点的 warning 片段收进 ``notes``，由 ``join_notes`` 拼回旧文案。"""
    from ...notify import send_notification
    from ...share_routes import ensure_artifact_share
    from ...gap_alert import dedupe_gap_texts, filter_repeated_gap_texts
    from ...workflow_notifications import (
        append_notification_footer,
        prompt_notification_body,
        summarize_notification,
    )

    outcomes: list[NotifyOutcome] = []
    if not notify_nodes:
        return outcomes
    summaries: dict[str, str] = {}
    title = str(task.get("name") or "").strip() or "工作流通知"
    gap_scope = f"workflow:{int(user_id)}:{task.get('id')}"
    if any(as_text(spec.get("channel")) for spec in notify_nodes):
        visible_gaps = filter_repeated_gap_texts(gap_scope, material_gaps or [])
    else:
        visible_gaps = dedupe_gap_texts(material_gaps or [])
    for spec in notify_nodes:
        started = time.monotonic()
        channel = as_text(spec.get("channel"))
        outcome = NotifyOutcome(spec=spec, status="ok", channel=channel)
        outcomes.append(outcome)
        if not channel:
            outcome.status = "skipped"
            outcome.reason = "通知节点未配置渠道，已跳过"
            outcome.notes.append(outcome.reason)
            outcome.duration_ms = round((time.monotonic() - started) * 1000, 3)
            continue
        try:
            input_types = set(spec.get("input_types") or ["output"])
            use_prompt = "prompt" in input_types
            use_output = "output" in input_types and not use_prompt
            if "output" in input_types and use_prompt:
                logger.warning(
                    "workflow notify dual inputs: prompt takes priority run_id=%s node_id=%s",
                    run_id,
                    spec.get("id"),
                )
            outcome.source = "output" if use_output else "prompt"
            if use_prompt:
                body = prompt_notification_body(analysis_content or "")
            else:
                if content not in summaries:
                    summaries[content] = summarize_notification(
                        content, user_id=user_id, run_id=run_id,
                        bot_id=task.get("bot_id"),
                    )
                body = summaries[content]
            if use_output:
                try:
                    if not output_path or run_id is None:
                        raise ValueError("产物路径或运行编号缺失")
                    url = ensure_artifact_share(
                        user_id, int(task["id"]), run_id, output_path
                    )
                    outcome.share_url = url
                    body += f"\n\n完整产物：{url}"
                except Exception as exc:  # noqa: BLE001 - sharing must not block delivery
                    logger.warning(
                        "workflow artifact share failed run_id=%s: %s", run_id, exc
                    )
                    outcome.notes.append(f"产物分享链接生成失败：{exc}")
            body = append_notification_footer(body, as_of=as_of, gaps=visible_gaps)
            if channel.lower() == "mybot":
                bot_raw = task.get("bot_id")
                try:
                    bot_id = int(bot_raw)
                except (TypeError, ValueError):
                    bot_id = 0
                if bot_id <= 0:
                    outcome.status = "failed"
                    outcome.reason = "通知渠道 mybot 未挂靠 bot"
                    outcome.notes.append(outcome.reason)
                    outcome.duration_ms = round((time.monotonic() - started) * 1000, 3)
                    continue
                from ...mybot_workflow_notify import deliver_mybot_workflow_summary

                result = deliver_mybot_workflow_summary(
                    user_id=int(user_id),
                    bot_id=bot_id,
                    task_id=int(task["id"]) if task.get("id") is not None else None,
                    title=title,
                    body=body,
                )
                if not isinstance(result, dict) or not result.get("ok"):
                    reason = ""
                    if isinstance(result, dict):
                        reason = str(result.get("error") or result.get("reason") or "").strip()
                    outcome.status = "failed"
                    outcome.reason = f"通知发送失败：{reason or '未知原因'}"
                    outcome.notes.append(outcome.reason)
                outcome.duration_ms = round((time.monotonic() - started) * 1000, 3)
                continue
            result = send_notification(
                int(user_id),
                "workflow_notify",
                {
                    "title": title,
                    "body": body,
                    "task_name": title,
                    "summary": body,
                },
                task_notify_channel=channel,
                idempotency_key=f"workflow-notify-{run_id}-{spec.get('id') or channel}",
                automation_run_id=int(run_id) if run_id is not None else None,
            )
        except Exception as exc:  # noqa: BLE001 - never block a finished draft
            outcome.status = "failed"
            outcome.reason = f"通知发送失败：{exc}"
            outcome.notes.append(outcome.reason)
            outcome.duration_ms = round((time.monotonic() - started) * 1000, 3)
            continue
        if not isinstance(result, dict) or not result.get("ok"):
            reason = ""
            if isinstance(result, dict):
                reason = str(result.get("error") or result.get("reason") or "").strip()
            outcome.status = "failed"
            outcome.reason = f"通知发送失败：{reason or '未知原因'}"
            outcome.notes.append(outcome.reason)
        outcome.duration_ms = round((time.monotonic() - started) * 1000, 3)
    return outcomes


def join_notes(outcomes: list[NotifyOutcome]) -> str | None:
    notes = [note for outcome in outcomes for note in outcome.notes]
    return "\n".join(notes) if notes else None


def send_notifications(
    notify_nodes: list[dict],
    *,
    user_id: int,
    task: dict[str, Any],
    content: str,
    run_id: int | None,
    analysis_content: str | None = None,
    output_path: str | None = None,
) -> str | None:
    """旧签名：返回拼好的 warning 文案（None 表示全部成功）。"""
    return join_notes(
        send_outcomes(
            notify_nodes,
            user_id=user_id,
            task=task,
            content=content,
            run_id=run_id,
            analysis_content=analysis_content,
            output_path=output_path,
        )
    )


class NotifyHandler(NodeHandler):
    type = "notify"

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        if graph.successors(node["id"]):
            raise ValueError(MUST_BE_TERMINAL)
        upstreams = graph.ids_of_type(*UPSTREAM_TYPES)
        if not any(node["id"] in graph.successors(src) for src in upstreams):
            raise ValueError(MUST_FOLLOW_OUTPUT_OR_PROMPT)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return {
            **notify_spec(node),
            "input_types": sorted(graph.predecessor_types(node["id"])),
        }


HANDLER = NotifyHandler()
