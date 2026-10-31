# -*- coding: utf-8 -*-
"""Expert / peer 派发与交付时，本 bot 对用户说的话。

只在 live dest=expert（含投递到 peer_bot 的同一 ExpertCall 路径）调用。
不改 MYBOT_DECISION_ROUTING / CUTOVER / compose_dispatch_brief。
不写进专家报告正文；落在 mybot_run.progress_json。

- ``dispatch``：短进度，任务已经交给代理人。
- ``complete``：没有回包正文时仍是短进度。有回包时这一条改成 bot 对回包的解读
  （``kind=readout``），替代「已经完成」短句，避免和研报卡再叠一条完成态。
  解读走 ``role=summarize``（无工具、不跑 invest 的 todo 规划），材料带标题和
  结论/风险等关键段。只有超时或空回答才降级成短失败句，不当成产品解读。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from . import config
from .agent_runtime import run_agent
from .db import get_conn, table_columns
from .mybot_delivery import DEFAULT_AGENT_NAME, ensure_mybot_delivery_schema, resolve_delivery_agent

logger = logging.getLogger(__name__)

PHASE_DISPATCH = "dispatch"
PHASE_COMPLETE = "complete"
PHASES = (PHASE_DISPATCH, PHASE_COMPLETE)
KIND_READOUT = "readout"
DEFAULT_ACK_TIMEOUT_SEC = 2.5
# 旧值 8s 包不住一次写解读的模型调用（invest 路径还要先跑 todo 规划）。
# 现走 summarize，单次写完；20s 是硬失败上限，不是产品文案的开关。
READOUT_TIMEOUT_SEC = 20.0
_READOUT_MAX_TOKENS = 1024
_NOTE_MAX_TOKENS = 512
_NOTE_MAX_CHARS = 240
_READOUT_MAX_CHARS = 900
_READOUT_SOURCE_CHARS = 4_800
_READOUT_SECTION_CHARS = 900
_SECTION_HINTS = ("结论", "摘要", "风险", "估值", "建议", "总结", "要点", "展望", "判断")
_CANNED_READOUT_MARKERS = ("没有把原文再贴一遍", "交来的材料了")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)
_DEFAULT_SYSTEM_EXTRA = (
    "你是用户在 mybot 里创建的一个 bot，只服务当前这条对话。"
    "解释和盯盘，不替用户下单，不承诺收益。"
)
_BAD_MARKERS = ("需求背景", "实现指引", "交付要求", "```")


@dataclass(frozen=True)
class ProgressNote:
    """用户可见的 bot 气泡 + 审计字段。``kind=readout`` 是对代理人回包的解读。"""

    text: str
    fallback: bool
    phase: str
    agent_name: str = ""
    kind: str = ""


def progress_ack_enabled() -> bool:
    """``MYBOT_PROGRESS_ACK`` 默认开；``0/false/off`` 关闭。运行时读 env。"""

    return config._env_bool("MYBOT_PROGRESS_ACK", True)


def readout_timeout_sec() -> float:
    """解读写作用的墙钟。不是 ``MYBOT_*`` 开关，不改路由默认值。"""

    return READOUT_TIMEOUT_SEC


def progress_ack_timeout_sec() -> float:
    raw = os.getenv("MYBOT_PROGRESS_ACK_TIMEOUT_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_ACK_TIMEOUT_SEC
    try:
        return max(0.05, float(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_PROGRESS_ACK_TIMEOUT_SEC=%r; using default", raw)
        return DEFAULT_ACK_TIMEOUT_SEC


def parse_progress_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def progress_notes_for_api(raw: Any) -> list[dict[str, Any]]:
    """出站：按 dispatch → complete 顺序，只带有正文的条目。"""

    from .mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE, sanitize_public_response
    payload = parse_progress_json(raw)
    notes: list[dict[str, Any]] = []
    for phase in PHASES:
        item = payload.get(phase)
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        shown = sanitize_public_response(text)
        if shown.issue_categories and shown.text == NEUTRAL_UNAVAILABLE_RESPONSE:
            continue
        text = shown.text
        note = {
            "phase": phase,
            "text": text,
            "fallback": _as_flag(item.get("fallback")),
            "agent": str(item.get("agent") or "").strip(),
        }
        kind = str(item.get("kind") or "").strip()
        if kind:
            note["kind"] = kind
        notes.append(note)
    return notes


def fallback_progress_note(
    *,
    phase: str,
    agent_name: str = "",
    bot_name: str = "",
) -> ProgressNote:
    """LLM 失败时的最小模板，不当最终分析结论。"""

    dest = str(phase or "").strip() or PHASE_DISPATCH
    agent = (agent_name or "").strip() or DEFAULT_AGENT_NAME
    if dest == PHASE_COMPLETE:
        text = f"{agent}已经完成，结果在下面。"
    else:
        text = f"分析任务已发给{agent}，结果会在对话里回来。"
    return ProgressNote(
        text=_clip_note(text),
        fallback=True,
        phase=dest,
        agent_name=agent,
    )


def fallback_readout_note(*, agent_name: str = "", bot_name: str = "") -> ProgressNote:
    """保留可用操作入口，不披露解读失败或冒称报告已完整验收。"""

    agent = (agent_name or "").strip() or DEFAULT_AGENT_NAME
    text = "可以查看上方结果，或继续提问。"
    return ProgressNote(
        text=_clip_readout(text),
        fallback=True,
        phase=PHASE_COMPLETE,
        agent_name=agent,
        kind=KIND_READOUT,
    )


def resolve_progress_agent_name(*, user_id: int | None, bot_id: int | None) -> str:
    """与投递 pill 同一名录：peer bot 用对方名字，否则麦复AI专家。"""

    if not user_id or not bot_id:
        return DEFAULT_AGENT_NAME
    try:
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            agent = resolve_delivery_agent(
                conn, user_id=int(user_id), bot_id=int(bot_id)
            )
        if agent is None:
            return DEFAULT_AGENT_NAME
        return str(agent["display_name"] or "").strip() or DEFAULT_AGENT_NAME
    except Exception:  # noqa: BLE001 - 名字失败仍用默认专家称呼
        logger.exception(
            "resolve progress agent name failed user_id=%s bot_id=%s",
            user_id,
            bot_id,
        )
        return DEFAULT_AGENT_NAME


def persist_progress_note(run_id: int, phase: str, note: ProgressNote) -> bool:
    """合并写入 ``mybot_run.progress_json``。缺列 / 失败不阻断主路径。"""

    dest = str(phase or "").strip()
    if dest not in PHASES or note is None:
        return False
    text = str(note.text or "").strip()
    if not text:
        return False
    try:
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            if "progress_json" not in cols:
                logger.warning("mybot_run.progress_json missing; skip progress note")
                return False
            row = conn.execute(
                "SELECT progress_json FROM mybot_run WHERE id = ?",
                (int(run_id),),
            ).fetchone()
            if row is None:
                return False
            payload = parse_progress_json(_row_get(row, "progress_json"))
            stored = _clip_readout(text) if note.kind == KIND_READOUT else _clip_note(text)
            entry = {
                "text": stored,
                "fallback": 1 if note.fallback else 0,
                "agent": str(note.agent_name or "").strip(),
            }
            if note.kind:
                entry["kind"] = note.kind
            payload[dest] = entry
            conn.execute(
                "UPDATE mybot_run SET progress_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), int(run_id)),
            )
        return True
    except Exception:  # noqa: BLE001 - 进度气泡失败不得挡派发/交付
        logger.exception("persist progress note failed run_id=%s phase=%s", run_id, dest)
        return False


async def compose_progress_note(
    *,
    phase: str,
    user_text: str = "",
    exec_text: str = "",
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    agent_name: str = "",
    agent_answer: str = "",
    system_extra: str | None = None,
) -> ProgressNote:
    """用本 bot 的 ``run_agent`` 写进度；有代理人回包时改写解读。失败则模板降级。"""

    dest = str(phase or "").strip() or PHASE_DISPATCH
    agent = (agent_name or "").strip() or DEFAULT_AGENT_NAME
    raw = (user_text or "").strip()
    work = (exec_text or "").strip() or raw
    source = str(agent_answer or "").strip()
    if dest == PHASE_COMPLETE and source:
        return await _compose_readout(
            user_text=raw,
            exec_text=work,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
            run_id=run_id,
            agent_name=agent,
            agent_answer=source,
            system_extra=system_extra,
        )
    try:
        drafted = await asyncio.wait_for(
            _llm_compose_note(
                phase=dest,
                user_text=raw,
                exec_text=work,
                persona=persona,
                bot_name=bot_name,
                bot_id=bot_id,
                user_id=user_id,
                agent_name=agent,
                system_extra=system_extra,
            ),
            timeout=progress_ack_timeout_sec(),
        )
    except Exception:  # noqa: BLE001 - 润色失败不得阻断专家派发/交付
        logger.warning(
            "compose_progress_note failed; using fallback run_id=%s phase=%s",
            run_id,
            dest,
            exc_info=True,
        )
        return fallback_progress_note(phase=dest, agent_name=agent, bot_name=bot_name)
    if not _usable_note(drafted, raw, work):
        logger.info(
            "compose_progress_note unusable; using fallback run_id=%s phase=%s",
            run_id,
            dest,
        )
        return fallback_progress_note(phase=dest, agent_name=agent, bot_name=bot_name)
    return ProgressNote(
        text=_clip_note(drafted),
        fallback=False,
        phase=dest,
        agent_name=agent,
    )


async def emit_progress_ack(
    *,
    run_id: int,
    phase: str,
    user_text: str = "",
    exec_text: str = "",
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    agent_name: str | None = None,
    agent_answer: str = "",
    system_extra: str | None = None,
) -> ProgressNote | None:
    """开关打开则润色并落库；任何失败返回 None / 模板，不抛给调用方。"""

    if not progress_ack_enabled():
        return None
    try:
        name = (agent_name or "").strip() or resolve_progress_agent_name(
            user_id=user_id, bot_id=bot_id
        )
        note = await compose_progress_note(
            phase=phase,
            user_text=user_text,
            exec_text=exec_text,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
            run_id=int(run_id),
            agent_name=name,
            agent_answer=agent_answer,
            system_extra=system_extra,
        )
        persist_progress_note(int(run_id), note.phase, note)
        return note
    except Exception:  # noqa: BLE001 - 进度气泡不得挡 ExpertCall
        logger.exception("emit_progress_ack crashed run_id=%s phase=%s", run_id, phase)
        try:
            if str(agent_answer or "").strip() and str(phase or "") == PHASE_COMPLETE:
                note = fallback_readout_note(
                    agent_name=agent_name or DEFAULT_AGENT_NAME,
                    bot_name=bot_name,
                )
            else:
                note = fallback_progress_note(
                    phase=phase,
                    agent_name=agent_name or DEFAULT_AGENT_NAME,
                    bot_name=bot_name,
                )
            persist_progress_note(int(run_id), note.phase, note)
            return note
        except Exception:  # noqa: BLE001
            logger.exception(
                "emit_progress_ack fallback persist failed run_id=%s", run_id
            )
            return None


async def _compose_readout(
    *,
    user_text: str,
    exec_text: str,
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    run_id: int | None,
    agent_name: str,
    agent_answer: str,
    system_extra: str | None,
) -> ProgressNote:
    """把 complete 槽写成 bot 解读。失败仍占这一条，不再另写「已经完成」。"""

    try:
        drafted = await asyncio.wait_for(
            _llm_compose_readout(
                user_text=user_text,
                exec_text=exec_text,
                persona=persona,
                bot_name=bot_name,
                bot_id=bot_id,
                user_id=user_id,
                agent_name=agent_name,
                agent_answer=agent_answer,
                system_extra=system_extra,
            ),
            timeout=readout_timeout_sec(),
        )
    except Exception:  # noqa: BLE001 - 解读失败不得挡交付
        logger.warning(
            "compose readout failed; using fallback run_id=%s",
            run_id,
            exc_info=True,
        )
        return fallback_readout_note(agent_name=agent_name, bot_name=bot_name)
    if not _usable_readout(drafted, user_text, agent_answer):
        logger.info("compose readout unusable; using fallback run_id=%s", run_id)
        return fallback_readout_note(agent_name=agent_name, bot_name=bot_name)
    return ProgressNote(
        text=_clip_readout(drafted),
        fallback=False,
        phase=PHASE_COMPLETE,
        agent_name=agent_name,
        kind=KIND_READOUT,
    )


async def _llm_compose_readout(
    *,
    user_text: str,
    exec_text: str,
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    agent_name: str,
    agent_answer: str,
    system_extra: str | None,
) -> str:
    from .mybot_models import resolve_mybot_model

    model = resolve_mybot_model(None)
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    compliance = (system_extra or "").strip() or _DEFAULT_SYSTEM_EXTRA
    agent = (agent_name or "").strip() or DEFAULT_AGENT_NAME
    material = readout_material(agent_answer)
    writer = (
        f"你是用户的 Bot「{title}」，正在主会话里跟用户说话。"
        f"代理人「{agent}」刚把材料交回来。用户消息里是给你读的摘录，不是要你转发的原文。"
        "用你自己的话写一段解读，让用户不用翻完整篇也能接着聊。"
        "必须写到这四样，放在一两段里，不要写成研报："
        "你的结论；摘录里出现的关键数字或事实（没有就明说材料没给数字）；主要风险；"
        "用户下一步可以追问的一个具体问题。"
        "不要粘贴原文，不要大段摘抄，不要复述免责声明。"
        "不要说「我看过交来的材料了，没有把原文再贴一遍」。"
        "不要只说已经完成、写完了、结果在下面。"
        "不要编造摘录里没有的数字，不要用简报标题，不要代码块，不要用列表把原文重排一遍。"
        "这条写作要求优先于简讯或推送模板：这是聊天，不是 IM 通知。"
        f"\n合规与身份：{compliance}"
    )
    if extra:
        writer = f"{writer}\n人设：{extra}"
    parts = [f"请解读同事「{agent}」交回的材料，用你的话说给用户。"]
    work = (exec_text or "").strip()
    raw = (user_text or "").strip()
    if work:
        parts.append(f"用户这次要办的事：\n{work[:400]}")
    if raw and raw != work:
        parts.append(f"用户原话：\n{raw[:400]}")
    parts.append(f"材料摘录：\n{material}")
    context: dict[str, object] = {
        "surface": "mybot_agent_readout",
        "_accept_short_final": True,
        "_skip_todo_plan": True,
        "_agent_run": {"surface": "mybot_agent_readout"},
        "_input_gate_text": work or raw or agent,
    }
    if user_id is not None:
        context["user_id"] = int(user_id)
    if bot_id is not None:
        context["bot_id"] = int(bot_id)
    result = await run_agent(
        model.key,
        "\n\n".join(parts),
        role="summarize",
        persona=extra or None,
        context=context,
        system_extra=writer,
        max_iter=1,
        max_tokens=_READOUT_MAX_TOKENS,
        thinking={"type": "disabled"},
        tools_allowlist=[],
        image_paths=[],
    )
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return answer
    error = str(getattr(result, "error", "") or "").strip()
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(error or reason or "empty_readout")


async def _llm_compose_note(
    *,
    phase: str,
    user_text: str,
    exec_text: str,
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    agent_name: str,
    system_extra: str | None,
) -> str:
    from .mybot_models import resolve_mybot_model

    model = resolve_mybot_model(None)
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    compliance = (system_extra or "").strip() or _DEFAULT_SYSTEM_EXTRA
    agent = (agent_name or "").strip() or DEFAULT_AGENT_NAME
    if phase == PHASE_COMPLETE:
        job = (
            f"同事「{agent}」已经完成刚才的分析。"
            "用一两句告诉用户：对方做完了，结果就在下面这条消息 / 附件里。"
            "不要复述报告，不要编造结论或数字，不要标题或列表。"
        )
    else:
        job = (
            f"你刚把分析任务发给同事「{agent}」。"
            "用一两句告诉用户：任务已经发出去，结果会直接回到本对话。"
            "不要编造结论或数字，不要标题或列表，不要承诺时效。"
        )
    writer = (
        f"你是用户的 Bot「{title}」，正在跟用户说话。"
        "只输出用户能直接看到的短回复，像聊天，不要引号包裹全文。"
        f"{job}"
        f"\n合规与身份：{compliance}"
    )
    if extra:
        writer = f"{writer}\n人设：{extra}"
    prompt = _note_user_prompt(
        phase=phase,
        user_text=user_text,
        exec_text=exec_text,
        agent_name=agent,
    )
    context: dict[str, object] = {
        "surface": "mybot_progress_ack",
        "_accept_short_final": True,
        "_skip_todo_plan": True,
        "_agent_run": {"surface": "mybot_progress_ack"},
        "_input_gate_text": exec_text or user_text or agent,
    }
    if user_id is not None:
        context["user_id"] = int(user_id)
    if bot_id is not None:
        context["bot_id"] = int(bot_id)
    result = await run_agent(
        model.key,
        prompt,
        role="invest",
        persona=extra or None,
        context=context,
        system_extra=writer,
        max_iter=1,
        max_tokens=_NOTE_MAX_TOKENS,
        thinking={"type": "disabled"},
        tools_allowlist=[],
        image_paths=[],
    )
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return answer
    error = str(getattr(result, "error", "") or "").strip()
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(error or reason or "empty_progress_note")


def _note_user_prompt(
    *,
    phase: str,
    user_text: str,
    exec_text: str,
    agent_name: str,
) -> str:
    if phase == PHASE_COMPLETE:
        parts = [f"请写一句完成说明。同事：{agent_name}"]
    else:
        parts = [f"请写一句派发说明。同事：{agent_name}"]
    work = (exec_text or "").strip()
    raw = (user_text or "").strip()
    if work:
        parts.append(f"本轮任务：\n{work[:400]}")
    if raw and raw != work:
        parts.append(f"用户原话：\n{raw[:400]}")
    return "\n\n".join(parts)


def _usable_note(text: str, user_text: str, exec_text: str) -> bool:
    body = (text or "").strip()
    if len(body) < 6:
        return False
    if body == (user_text or "").strip() or body == (exec_text or "").strip():
        return False
    if any(marker in body for marker in _BAD_MARKERS):
        return False
    if body.count("\n") >= 4:
        return False
    return True


def _as_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(int(value))
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _clip_note(text: str) -> str:
    return _clip_chars(text, _NOTE_MAX_CHARS)


def _clip_readout(text: str) -> str:
    return _clip_chars(text, _READOUT_MAX_CHARS)


def _clip_chars(text: str, limit: int) -> str:
    body = (text or "").strip()
    if len(body) <= limit:
        return body
    return body[: limit - 1].rstrip() + "…"


def _plain_heading(text: str) -> str:
    return re.sub(r"[*_`]+", "", str(text or "")).strip()


def _first_plain_line(text: str) -> str:
    for line in str(text or "").splitlines():
        plain = re.sub(r"^#+\s*", "", line).strip()
        plain = re.sub(r"[*_`>#]+", "", plain).strip()
        if plain:
            return plain[:80]
    return "材料"


def readout_material(agent_answer: str) -> str:
    """给解读模型的摘录：标题、章节，以及结论/风险等关键段。

    长报告的结论通常在文末。只截开头会让模型看不见数字和风险，
    再把开篇原句写进气泡时还会被可用性检查丢掉。
    """

    body = str(agent_answer or "").strip()
    if not body:
        return ""
    matches = list(_HEADING_RE.finditer(body))
    if not matches:
        title = _first_plain_line(body)
        head = body[:1400]
        tail = body[-1400:] if len(body) > 1800 else ""
        chunks = [f"标题：{title}", "正文：", head]
        if tail and tail not in head:
            chunks.extend(["文末：", tail])
        return _clip_chars("\n".join(chunks), _READOUT_SOURCE_CHARS)

    sections: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        name = _plain_heading(match.group(2)) or f"第{index + 1}节"
        sections.append((name, body[start:end].strip()))
    title = sections[0][0]
    order: list[int] = []

    def take(index: int) -> None:
        if index not in order:
            order.append(index)

    for index, (name, _text) in enumerate(sections):
        if any(hint in name for hint in _SECTION_HINTS):
            take(index)
    take(len(sections) - 1)
    take(0)
    lines = [
        f"标题：{title}",
        "章节：" + "；".join(name for name, _text in sections[:12]),
    ]
    for index in order:
        name, text = sections[index]
        # 开篇若不是结论/风险，只留导语，避免 3500 字前言把文末结论挤出窗口。
        limit = _READOUT_SECTION_CHARS
        if index == 0 and not any(hint in name for hint in _SECTION_HINTS):
            limit = 280
        snippet = _clip_chars(text, limit)
        if snippet:
            lines.append(f"【{name}】\n{snippet}")
    return _clip_chars("\n\n".join(lines), _READOUT_SOURCE_CHARS)


def _copies_source(body: str, source: str, window: int = 160) -> bool:
    """整段照抄，或连续贴出一大段原文。点到标题或一句原话不算。"""

    if len(body) >= 40 and body in source:
        return True
    if len(body) < window or len(source) < window:
        return False
    step = 40
    for index in range(0, len(body) - window + 1, step):
        if body[index : index + window] in source:
            return True
    return False


def _usable_readout(text: str, user_text: str, agent_answer: str) -> bool:
    """解读必须是 bot 自己的话，不能是回包摘抄、一句「完成了」或那句固定模板。"""

    body = (text or "").strip()
    if len(body) < 12:
        return False
    raw = (user_text or "").strip()
    source = (agent_answer or "").strip()
    if body == raw or body == source:
        return False
    if all(marker in body for marker in _CANNED_READOUT_MARKERS):
        return False
    if _copies_source(body, source):
        return False
    if any(marker in body for marker in _BAD_MARKERS):
        return False
    if len(body) < 36 and any(phrase in body for phrase in ("已经完成", "结果在下面", "写完了")):
        return False
    return True


def _row_get(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value
