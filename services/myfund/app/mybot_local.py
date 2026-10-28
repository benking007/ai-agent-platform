# -*- coding: utf-8 -*-
"""mybot L1 本地执行面：所有非专家去向都走 LLM + 白名单工具。

不打 ``ensure_points_for_run``，不创建 ExpertCall。身份只认调用方传入的 user_id。
分流（关键词或 Jev）只决定 expert vs Bot；Bot 侧不再拼罐装行情 / 持仓 /
自选 / 日线 / 估值 / 身份卡片。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from .mybot_route import Market, RouteDecision

logger = logging.getLogger(__name__)

_ANSWER_SOFT_LIMIT = 8000
_NAME_STOP = frozenset(
    {
        "现在",
        "多少",
        "行情",
        "现价",
        "涨跌",
        "盘口",
        "日线",
        "估值",
        "市值",
        "换手",
        "持仓",
        "仓位",
        "自选",
        "看看",
        "查一下",
        "帮我",
        "怎么",
        "今天",
        "一下",
        "我们",
        "你们",
        "什么",
        "这个",
        "那个",
        "最新",
        "价格",
        "多少钱",
        "请帮",
        "请问",
        "能否",
        "可以",
        "大盘",
        "上证",
        "深成",
    }
)
# 目录为空时的常见别名，避免「茅台多少钱」无代码就让模型空转。
_NAME_ALIASES: dict[str, tuple[str, Market]] = {
    "茅台": ("600519", "a"),
    "贵州茅台": ("600519", "a"),
    "五粮液": ("000858", "a"),
    "宁德时代": ("300750", "a"),
    "比亚迪": ("002594", "a"),
    "腾讯": ("00700", "hk"),
    "腾讯控股": ("00700", "hk"),
}

_LIGHT_TOOLS = (
    "quote_a_realtime",
    "quote_hk_realtime",
    "quote_us_realtime",
    "quote_index_realtime",
    "kline_a_daily",
    "kline_hk_daily",
    "stock_daily_basic",
    "myfunds_quotes",
    "watchlist_list",
    "agim_now",
    "create_bot_schedule",
    "create_bot_price_alert",
    "suggest_price_alert_migration",
    "migrate_prompt_price_watch",
)
# 查数至少 1 轮工具 + 1 轮短答；再留收尾 / 换参余量。
_LIGHT_MAX_ITER = 6


async def execute_local_turn(
    decision: RouteDecision,
    *,
    user_id: int,
    bot_id: int,
    text: str,
    persona: str = "",
    bot_name: str = "",
    run_id: int | None = None,
    history_pack: Any | None = None,
    on_event: Any | None = None,
    image_paths: list[str] | None = None,
    schedule_wake: bool = False,
) -> str:
    """本地去向一律 ``run_agent``。intent 不再选择 formatter。"""
    from .uploads import visible_user_text

    lookup = visible_user_text(text) or text
    pack = _resolve_history_pack(
        history_pack,
        user_id=user_id,
        bot_id=bot_id,
        run_id=run_id,
        text=lookup,
    )
    symbols = list(decision.symbols)
    if not symbols:
        symbols, _market = await resolve_named_symbols(
            lookup, fallback_market=decision.market
        )
    if not symbols and pack is not None and pack.focus_hint:
        symbols = list(pack.focus_codes)
    return await _execute_light_chat(
        user_id=user_id,
        bot_id=bot_id,
        text=text,
        persona=persona,
        bot_name=bot_name,
        symbols=symbols,
        history_pack=pack,
        on_event=on_event,
        image_paths=image_paths,
        schedule_wake=schedule_wake,
    )


async def resolve_named_symbols(
    text: str, *, fallback_market: Market | None = None
) -> tuple[list[str], Market | None]:
    message = text or ""
    for name, (code, market) in _NAME_ALIASES.items():
        if name in message:
            return [code], market
    names = [
        token
        for token in re.findall(r"[\u4e00-\u9fff]+", message)
        if 2 <= len(token) <= 4 and token not in _NAME_STOP
    ]
    for name in names:
        rows = _search_master(name)
        if not rows:
            continue
        row = rows[0]
        code = str(row.get("symbol") or row.get("ts_code") or "").strip()
        market = _market_from_row(row) or fallback_market or "a"
        digits = re.sub(r"[^0-9A-Za-z]", "", code)
        if market == "a":
            digits = re.sub(r"[^0-9]", "", code)[-6:]
        elif market == "hk":
            digits = re.sub(r"[^0-9]", "", code).zfill(5)
        if digits:
            return [digits], market
    return [], fallback_market


def _search_master(name: str) -> list[dict[str, Any]]:
    try:
        from .security_master import search_security_master

        rows = search_security_master(name, 3)
    except Exception:  # noqa: BLE001 - 目录不可用时走别名/模型自行调工具
        logger.info("mybot local name lookup skipped", exc_info=True)
        return []
    if not rows:
        return []
    return [row if isinstance(row, dict) else dict(row) for row in rows]


def _market_from_row(row: dict[str, Any]) -> Market | None:
    market = str(row.get("market") or "").strip().upper()
    if market in {"A", "CN", "SH", "SZ", "BJ"}:
        return "a"
    if market in {"HK", "HKEX"}:
        return "hk"
    if market in {"US", "NYSE", "NASDAQ"}:
        return "us"
    ts_code = str(row.get("ts_code") or "")
    if ts_code.endswith((".SH", ".SZ", ".BJ")):
        return "a"
    if ts_code.endswith(".HK"):
        return "hk"
    return None


async def _execute_light_chat(
    *,
    user_id: int,
    bot_id: int,
    text: str,
    persona: str,
    bot_name: str,
    symbols: list[str] | None = None,
    history_pack: Any | None = None,
    on_event: Any | None = None,
    image_paths: list[str] | None = None,
    schedule_wake: bool = False,
) -> str:
    """Bot 本地：短答 invest 循环 + 工具白名单。失败留在 Bot，露出真实错误。"""
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    system_extra = (
        f"你是用户的 Bot「{title}」。用一两段短中文直接回答当前问题。"
        "需要现价、日线、估值、持仓或自选时先调用工具，再根据工具结果作答。"
        "短答即可结束，不要写成研报，不要承诺收益。"
        "需要当前时间，或「N分钟后 / N小时后」这类相对延迟，先调用 agim_now；"
        "不要声称系统没有时钟。"
        "盯盘、到价、跌破、涨过、高于或低于某个价格时，调用 create_bot_price_alert，"
        "不要调用 create_bot_schedule，也不要写成研报。"
        "用户问有没有半小时提示词盯盘可以换成工作流时，先调用 suggest_price_alert_migration；"
        "只有用户明确同意后，才调用 migrate_prompt_price_watch 且 confirm=true。"
        "只有用户明确要求定时提醒、周期任务或只提醒一次时，才调用 create_bot_schedule；"
        "一次性传 plan=once，重复传 plan=repeat 或让工具从原话判断。"
        "相对延迟的一次性提醒：用 agim_now 的 Asia/Shanghai 时间换算后，"
        "把绝对钟点写进 text，或传五段 cron（分 时 日 月 *）且 plan=once；"
        "不要把「N分钟后」写成每 N 分钟重复，也不要只把原话塞进 text。"
        "不要只口头答应。到点唤醒默认由这个 bot 本地短答，不会自动进专家。"
        "做不到就据实说明原因，并提示用户可以说「请专家」。"
    )
    if schedule_wake:
        system_extra += (
            "\n本轮是定时或手动唤醒，不是一条新的用户闲聊。"
            "默认按任务原文做提醒或短答：喝水、休息、站起来这类提醒就直接提醒，"
            "不要写成研报，也不要因为人设改去分析行情。"
            "需要现价、日线、持仓时可以调用工具，但仍然短答。"
            "本拍不会自动打开专家。任务若确实要深度研报，"
            "请在回复里告诉用户下一句说「请专家」；那条新消息才走原来的分流。"
        )
    if extra:
        system_extra = f"{system_extra}\n人设：{extra}"
    summary_text = ""
    if history_pack is not None:
        summary_text = str(getattr(history_pack, "summary_text", "") or "").strip()
    if summary_text:
        system_extra = (
            f"{system_extra}\n较早会话摘要（仅供指代，不是本轮行情）：\n{summary_text}"
        )
    if history_pack is not None and getattr(history_pack, "focus_hint", ""):
        system_extra = (
            f"{system_extra}\n当前会话焦点：{history_pack.focus_hint}。"
            "省略主语或「这只/刚才那只/现在适合买吗」默认仍指该标的；"
            "猜不准就反问确认，不替用户下买卖结论。"
        )
    if summary_text or (
        history_pack is not None and getattr(history_pack, "focus_hint", "")
    ):
        system_extra = f"{system_extra}\n历史与摘要里的旧行情不得压过本轮工具新鲜数。"
    transcript = _history_transcript(history_pack)
    if transcript:
        # 近窗不能再作为 chat history 交给 invest。该角色带工具时
        # thinking_with_tools 会把缺少 reasoning_content 的助手轮改写成 user，
        # 于是更早的用户原话和本轮问题变成同一角色。计划只看本轮 user_prompt，
        # 回答阶段却会把旧问题复述成 “The user asks”。
        system_extra = (
            f"{system_extra}\n"
            "更早轮次只供指代，不是本轮要回答的问题。"
            "本轮只回答用户刚刚发来的那一条；"
            "不要把下面任何一条「用户」原话当成当前问题，"
            "也不要把「助手」旧答复整段当作本轮答案。\n"
            f"{transcript}"
        )
    from .mybot_models import resolve_mybot_model

    route = resolve_mybot_model(None)
    context = {
        "user_id": int(user_id),
        "bot_id": int(bot_id),
        "surface": "mybot_local",
        "_accept_short_final": True,
        "_agent_run": {"surface": "mybot_local"},
        "_answer_streaming_enabled": True,
        "_reasoning_streaming_enabled": True,
        "_todo_plan_model": route.key,
        "_mybot_model": route.key,
    }
    cleaned_symbols = [item for item in (symbols or []) if str(item).strip()]
    try:
        from .agent_runtime import run_agent

        result = await run_agent(
            route.key,
            text,
            role="invest",
            persona=extra or None,
            symbols=cleaned_symbols or None,
            history=None,
            context=context,
            system_extra=system_extra,
            max_iter=_LIGHT_MAX_ITER,
            tools_allowlist=list(_LIGHT_TOOLS),
            on_event=on_event,
            image_paths=image_paths or None,
        )
    except Exception:
        logger.warning("mybot local light chat failed", exc_info=True)
        raise
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return _clip(answer)
    error = str(getattr(result, "error", "") or "").strip()
    if error:
        raise RuntimeError(error)
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(reason or "empty_answer")


def _clip(text: str) -> str:
    if len(text) <= _ANSWER_SOFT_LIMIT:
        return text
    return text[: _ANSWER_SOFT_LIMIT - 12] + "\n…(已截断)"


def _resolve_history_pack(
    pack: Any | None,
    *,
    user_id: int,
    bot_id: int,
    run_id: int | None,
    text: str,
) -> Any | None:
    if pack is not None:
        return pack
    try:
        from .mybot_history import assemble_history_pack, history_pack_enabled

        if not history_pack_enabled():
            return None
        return assemble_history_pack(
            user_id=int(user_id),
            bot_id=int(bot_id),
            before_run_id=int(run_id) if run_id is not None else None,
            current_text=text,
        )
    except Exception:  # noqa: BLE001 - 历史失败不得挡本轮
        logger.warning("mybot history pack skipped", exc_info=True)
        return None


def _history_transcript(pack: Any | None) -> str:
    """近窗写成「用户 / 助手」摘录，不进入 chat 的 user 角色。"""

    if pack is None:
        return ""
    messages = getattr(pack, "messages", ()) or ()
    lines: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        label = "用户" if role == "user" else "助手"
        lines.append(f"{label}：{content}")
    return "\n".join(lines)
