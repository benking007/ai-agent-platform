# -*- coding: utf-8 -*-
"""P2b 灰区 LLM DecisionBackend：结构化分类，影子审计本身不改 live dest。

仅当 L1 embed 低置信 / 空弱索引 / 与 keyword dest 分歧时调用。
超时默认 6s（``MYBOT_LLM_SHADOW_TIMEOUT_SEC`` 可覆盖）fail-closed 到 keyword 路径。词表只作 prompt hint。
``MYBOT_LLM_SHADOW=off|shadow``（默认 shadow；``on`` 亦当 shadow）。
**不改** ``MYBOT_DECISION_ROUTING`` 语义；影子层即使 flag=on 也不得切 live。

打开 ExpertCall 之前另有 ``confirm_expert_candidate``：关键词 / JEV 只算专家候选。
这道门同意才升级；否定、超时、解析失败 fail-closed 留在本地。
显式请专家 / 研报 / 用户纠偏不挡。

Tokyo #126：现网索引偏薄（约 18 条、多为 question_bank）。
灰区门槛偏保守——弱/空索引走更多 LLM，而不是假装高置信跳过。
P2c 切流见 ``mybot_cutover``（独立开关，默认 off；本模块仍不改 live）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .route_question_bank import ROUTE_OPTIONS

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SEC = 6.0
# 跳过 LLM 必须同时满足：分够高、索引够厚、且与 live keyword dest 一致。
# Tokyo 现网 ~18 条 < 32，会落灰区（更多 LLM），避免薄索引假高置信。
DEFAULT_SKIP_MIN_SCORE = 0.72
DEFAULT_SKIP_MIN_INDEX = 32
_EXPERT_ROUTES = frozenset(
    {
        "expert_research",
        "expert_strategy",
        "expert_factor",
        "expert_watch",
    }
)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_BOOL_TRUE = frozenset({"true", "yes", "1", "y"})
_BOOL_FALSE = frozenset({"false", "no", "0", "n"})
_RECENT_TURN_LIMIT = 3
_ROUTE_MAX_TOKENS = 512


@dataclass(frozen=True)
class LlmSuggestion:
    """灰区 LLM 建议。skipped=True 表示未调用模型。"""

    route: str | None
    needs_expert: bool | None
    destination: str | None
    confidence: float | None
    rationale: str | None
    skipped: bool = False
    skip_reason: str | None = None
    trigger: str | None = None
    agree_live: bool | None = None
    agree_keyword: bool | None = None
    agree_embed: bool | None = None
    error: str | None = None
    backend: str = "llm_shadow"
    timeout_sec: float | None = None

    def as_audit(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "needs_expert": self.needs_expert,
            "destination": self.destination,
            "confidence": self.confidence,
            "rationale": self.rationale,
            "skipped": self.skipped,
            "skip_reason": self.skip_reason,
            "trigger": self.trigger,
            "agree_live": self.agree_live,
            "agree_keyword": self.agree_keyword,
            "agree_embed": self.agree_embed,
            "error": self.error,
            "backend": self.backend,
            "timeout_sec": self.timeout_sec,
        }


def llm_shadow_mode() -> str:
    """``off`` | ``shadow``。``on`` 也当 shadow——P2b 不得切 live。"""
    raw = (os.getenv("MYBOT_LLM_SHADOW") or "shadow").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return "off"
    if raw in {"1", "true", "yes", "on", "shadow"}:
        return "shadow"
    logger.warning("unknown MYBOT_LLM_SHADOW=%r; treating as shadow", raw)
    return "shadow"


def llm_shadow_enabled() -> bool:
    return llm_shadow_mode() == "shadow"


def llm_shadow_timeout_sec() -> float:
    raw = os.getenv("MYBOT_LLM_SHADOW_TIMEOUT_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_TIMEOUT_SEC
    try:
        return max(0.05, float(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_LLM_SHADOW_TIMEOUT_SEC=%r; using default", raw)
        return DEFAULT_TIMEOUT_SEC


def llm_skip_min_score() -> float:
    raw = os.getenv("MYBOT_LLM_SKIP_MIN_SCORE")
    if raw is None or not str(raw).strip():
        return DEFAULT_SKIP_MIN_SCORE
    try:
        return min(0.99, max(0.0, float(raw)))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_LLM_SKIP_MIN_SCORE=%r; using default", raw)
        return DEFAULT_SKIP_MIN_SCORE


def llm_skip_min_index() -> int:
    raw = os.getenv("MYBOT_LLM_SKIP_MIN_INDEX")
    if raw is None or not str(raw).strip():
        return DEFAULT_SKIP_MIN_INDEX
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_LLM_SKIP_MIN_INDEX=%r; using default", raw)
        return DEFAULT_SKIP_MIN_INDEX


def gray_zone_trigger(
    embed: Mapping[str, Any] | None,
    *,
    keyword_destination: str | None = None,
    live_destination: str | None = None,
) -> str | None:
    """返回灰区原因；``None`` 表示高置信 embed 同意，可跳过 LLM。

    空/弱索引、编码失败、缺 embed、低分、或 dest 与 keyword 不一致 → 灰区。
    比较 dest 优先用 keyword（「与 live keyword 分歧」），否则退 live。
    """
    if not isinstance(embed, Mapping):
        return "embed_missing"
    error = str(embed.get("error") or "").strip()
    if error == "empty_index":
        return "empty_index"
    if error:
        return "embed_error"
    try:
        index_size = int(embed.get("index_size") or 0)
    except (TypeError, ValueError):
        index_size = 0
    if index_size <= 0:
        return "empty_index"
    if index_size < llm_skip_min_index():
        return "weak_index"
    score = _as_float(embed.get("score"))
    if score is None or score < llm_skip_min_score():
        return "low_score"
    embed_dest = str(embed.get("destination") or "").strip()
    compare = str(keyword_destination or live_destination or "").strip()
    if embed_dest and compare and embed_dest != compare:
        return "dest_disagree"
    if not embed_dest:
        return "low_score"
    return None


def parse_llm_decision_json(raw: str) -> dict[str, Any]:
    """从模型输出抽出结构化 JSON。无效则抛 ValueError。"""
    payload = _extract_json_object(raw)
    route = str(payload.get("route") or "").strip()
    if route not in ROUTE_OPTIONS:
        raise ValueError(f"invalid route {route!r}")
    needs = _as_bool(payload.get("needs_expert"))
    if needs is None:
        needs = route in _EXPERT_ROUTES
    confidence = _as_float(payload.get("confidence"))
    if confidence is None:
        raise ValueError("missing confidence")
    confidence = min(1.0, max(0.0, confidence))
    rationale = str(payload.get("rationale") or "").strip() or None
    return {
        "route": route,
        "needs_expert": needs,
        "confidence": confidence,
        "rationale": rationale,
    }


class LlmDecisionBackend:
    """结构化 LLM 分类器。P2b 只给影子审计用，不进入 ``get_decision_backend``。"""

    name = "llm_shadow"

    def decide(
        self,
        state: Any,
        questions: Sequence[Mapping[str, Any]],
    ) -> Any:
        from .mybot_decision import DecisionAnswers

        text = str(getattr(state, "text", "") or "")
        live = getattr(state, "live_decision", None)
        live_dest = getattr(live, "destination", None) if live is not None else None
        suggestion = classify_llm_route(
            text,
            live_destination=str(live_dest or "") or None,
            keyword_destination=str(live_dest or "") or None,
            recent_context=tuple(getattr(state, "recent_context", ()) or ()),
            persona=str(getattr(state, "persona", "") or ""),
            bot_name=str(getattr(state, "bot_name", "") or ""),
            bot_id=getattr(state, "bot_id", None),
            user_id=getattr(state, "user_id", None),
        )
        if suggestion.error or not suggestion.route:
            return DecisionAnswers(
                answers={"error": suggestion.error or "unavailable"},
                confidence=0.0,
                destination="unavailable",
                fallback=True,
                backend=self.name,
            )
        question_ids = {
            str(item.get("id"))
            for item in questions
            if isinstance(item, Mapping) and item.get("id")
        }
        answers: dict[str, Any] = {}
        confidence = float(suggestion.confidence or 0.0)
        if "route" in question_ids:
            answers["route"] = {
                "type": "choice",
                "value": suggestion.route,
                "confidence": confidence,
            }
        if "needs_expert" in question_ids:
            answers["needs_expert"] = {
                "type": "noul",
                "value": "yes" if suggestion.needs_expert else "no",
                "p_yes": 0.88 if suggestion.needs_expert else 0.12,
                "confidence": confidence,
            }
        if suggestion.rationale:
            answers["rationale"] = suggestion.rationale
        return DecisionAnswers(
            answers=answers,
            confidence=confidence,
            destination=suggestion.route,
            fallback=False,
            backend=self.name,
        )


def classify_llm_route(
    text: str,
    *,
    live_destination: str | None = None,
    keyword_destination: str | None = None,
    keyword_route: str | None = None,
    embed: Mapping[str, Any] | None = None,
    recent_context: Sequence[str] = (),
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
) -> LlmSuggestion:
    """调轻量 ``run_agent`` 做结构化分类。超时 / 解析失败只填 error。"""
    timeout = llm_shadow_timeout_sec()
    try:
        raw = _invoke_llm_classify(
            text=text,
            live_destination=live_destination,
            keyword_destination=keyword_destination,
            keyword_route=keyword_route,
            embed=embed,
            recent_context=recent_context,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
            timeout=timeout,
        )
        parsed = parse_llm_decision_json(raw)
    except (TimeoutError, FuturesTimeoutError):
        logger.warning("llm shadow classify timeout text=%r", (text or "")[:40])
        return _error_suggestion("timeout", timeout=timeout)
    except Exception:  # noqa: BLE001 - 分类失败不得挡 live
        logger.exception("llm shadow classify failed")
        return _error_suggestion("unavailable", timeout=timeout)
    route = str(parsed["route"])
    needs = bool(parsed["needs_expert"])
    destination = "expert" if route in _EXPERT_ROUTES else "local"
    return LlmSuggestion(
        route=route,
        needs_expert=needs,
        destination=destination,
        confidence=float(parsed["confidence"]),
        rationale=parsed.get("rationale"),
        skipped=False,
        trigger=None,
        agree_live=_agree(destination, live_destination),
        agree_keyword=_agree(destination, keyword_destination),
        agree_embed=_agree(destination, _embed_dest(embed)),
        error=None,
        timeout_sec=timeout,
    )


def attach_llm_shadow(
    answers: Mapping[str, Any],
    text: str,
    *,
    live_destination: str | None = None,
    keyword_destination: str | None = None,
    recent_context: Sequence[str] = (),
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    """把 llm_shadow 并进 answers_json。开关关闭则原样返回。永不抛、不改 live。"""
    payload = dict(answers)
    if not llm_shadow_enabled():
        return payload
    embed = payload.get("embed_shadow")
    embed_map = embed if isinstance(embed, Mapping) else None
    keyword_dest = str(keyword_destination or live_destination or "").strip() or None
    live_dest = str(live_destination or "").strip() or None
    trigger = gray_zone_trigger(
        embed_map,
        keyword_destination=keyword_dest,
        live_destination=live_dest,
    )
    if trigger is None:
        payload["llm_shadow"] = LlmSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            confidence=None,
            rationale=None,
            skipped=True,
            skip_reason="high_confidence_embed_agree",
            trigger=None,
            agree_live=None,
            agree_keyword=None,
            agree_embed=None,
            error=None,
            timeout_sec=llm_shadow_timeout_sec(),
        ).as_audit()
        return payload
    keyword_route = _keyword_route_from_answers(payload)
    recent = tuple(str(item).strip() for item in recent_context if str(item).strip())
    if not recent and bot_id is not None and user_id is not None and run_id is not None:
        recent = _load_recent_context(
            bot_id=int(bot_id), user_id=int(user_id), run_id=int(run_id)
        )
    try:
        suggestion = classify_llm_route(
            text,
            live_destination=live_dest,
            keyword_destination=keyword_dest,
            keyword_route=keyword_route,
            embed=embed_map,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
        )
        payload["llm_shadow"] = LlmSuggestion(
            route=suggestion.route,
            needs_expert=suggestion.needs_expert,
            destination=suggestion.destination,
            confidence=suggestion.confidence,
            rationale=suggestion.rationale,
            skipped=False,
            skip_reason=None,
            trigger=trigger,
            agree_live=suggestion.agree_live,
            agree_keyword=suggestion.agree_keyword,
            agree_embed=suggestion.agree_embed,
            error=suggestion.error,
            timeout_sec=suggestion.timeout_sec,
        ).as_audit()
    except Exception:  # noqa: BLE001 - 影子层失败只记 error
        logger.exception("llm shadow attach failed")
        payload["llm_shadow"] = _error_suggestion(
            "unavailable", timeout=llm_shadow_timeout_sec(), trigger=trigger
        ).as_audit()
    return payload


# 用户已经点名专家，或本地做不了的市场能力缺口：分类器宕机也不拦。
_EXPLICIT_EXPERT_REASONS = frozenset(
    {
        "explicit_expert",
        "long_text",
        "kline_us_unsupported",
        "daily_basic_market_unsupported",
    }
)


def confirm_expert_candidate(
    live: Any,
    *,
    text: str,
    decision: Any = None,
    corrected: bool = False,
    local_routing: bool = True,
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
) -> Any:
    """关键词 / JEV 标成专家之后，决定要不要打开 ExpertCall。

    候选（关键词 deep_work、JEV expert_*，且还没被显式请求或切流模型确认）：
    复用本轮已有的 llm_shadow；没有则再调 ``classify_llm_route``。
    只有 route 属于专家类、``needs_expert`` 为真、且 confidence ≥ 高置信门槛才升级。
    否定、低置信、超时、解析失败、模型错误一律 **fail-closed 留本地**，不打开 ExpertCall。

    以下不挡（分类器不可用时仍可进专家，fail-open）：
    显式请专家 / 长文 / 本地不支持的市场、用户纠偏到专家、
    分流总开关关闭、以及 embed / LLM 切流已经收下的专家结论。
    本函数不会把 local 回合升成专家。
    """
    from dataclasses import replace

    from .mybot_decision import EXPERT_GATE_TIP, HIGH_CONFIDENCE

    destination = str(getattr(live, "destination", "") or "")
    if destination != "expert":
        return live
    if not local_routing or corrected:
        return live
    reason = str(getattr(decision, "reason", "") or "")
    if reason in _EXPLICIT_EXPERT_REASONS:
        return live
    source = str(getattr(live, "source", "") or "")
    if source in {"embed", "llm"} and not getattr(live, "fallback", False):
        return live

    suggestion = _suggestion_from_routed_live(live)
    if suggestion is None:
        recent: tuple[str, ...] = ()
        if bot_id is not None and user_id is not None and run_id is not None:
            recent = _load_recent_context(
                bot_id=int(bot_id), user_id=int(user_id), run_id=int(run_id)
            )
        suggestion = classify_llm_route(
            text,
            live_destination="expert",
            keyword_destination="expert",
            keyword_route=reason or None,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
        )
    if _llm_opens_expert(suggestion, min_conf=HIGH_CONFIDENCE):
        return replace(
            live,
            destination="expert",
            fallback=False,
            reason="expert_gate_yes",
            tip="",
            source="llm",
        )
    denied = "expert_gate_unavailable" if suggestion.error else "expert_gate_no"
    tip = "" if suggestion.error else EXPERT_GATE_TIP
    logger.info(
        "expert gate keep local reason=%s error=%s route=%s",
        denied,
        suggestion.error,
        suggestion.route,
    )
    return replace(
        live,
        destination="local",
        fallback=True,
        reason=denied,
        tip=tip,
        source="llm",
    )


def _suggestion_from_routed_live(live: Any) -> LlmSuggestion | None:
    """本轮影子已经判过就复用，避免专家门再打一次模型。"""
    if not getattr(live, "llm_judged", False):
        return None
    route = str(getattr(live, "llm_route", "") or "").strip() or None
    if route in _EXPERT_ROUTES:
        destination = "expert"
    elif route:
        destination = "local"
    else:
        destination = None
    error = str(getattr(live, "llm_error", "") or "").strip() or None
    confidence = getattr(live, "llm_confidence", None)
    try:
        confidence = float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        confidence = None
    needs = getattr(live, "llm_needs_expert", None)
    if not isinstance(needs, bool):
        needs = None
    return LlmSuggestion(
        route=route,
        needs_expert=needs,
        destination=destination,
        confidence=confidence,
        rationale=None,
        skipped=False,
        error=error,
    )


def _llm_opens_expert(suggestion: LlmSuggestion, *, min_conf: float) -> bool:
    if suggestion.error or suggestion.skipped:
        return False
    if suggestion.destination != "expert" or suggestion.needs_expert is not True:
        return False
    try:
        confidence = float(suggestion.confidence if suggestion.confidence is not None else 0)
    except (TypeError, ValueError):
        return False
    return confidence >= float(min_conf)


def _invoke_llm_classify(
    *,
    text: str,
    live_destination: str | None,
    keyword_destination: str | None,
    keyword_route: str | None,
    embed: Mapping[str, Any] | None,
    recent_context: Sequence[str],
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    timeout: float,
) -> str:
    """在独立线程 + 新 loop 里跑 ``run_agent``，避免卡住已有事件循环。

    不用 ``run_agent_sync``：它会关共享 HTTP client。超时在 future 上切断。
    """

    async def _once() -> str:
        return await _llm_classify(
            text=text,
            live_destination=live_destination,
            keyword_destination=keyword_destination,
            keyword_route=keyword_route,
            embed=embed,
            recent_context=recent_context,
            persona=persona,
            bot_name=bot_name,
            bot_id=bot_id,
            user_id=user_id,
        )

    def _in_thread() -> str:
        return asyncio.run(_once())

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jev-llm")
    try:
        return pool.submit(_in_thread).result(timeout=timeout)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


async def _llm_classify(
    *,
    text: str,
    live_destination: str | None,
    keyword_destination: str | None,
    keyword_route: str | None,
    embed: Mapping[str, Any] | None,
    recent_context: Sequence[str],
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
) -> str:
    from .agent_runtime import run_agent
    from .mybot_models import resolve_mybot_model

    model = resolve_mybot_model(None)
    writer = (
        "你是 mybot 的路由分类器，只判断本轮该走本地还是专家。"
        "不要回答用户，不要写气泡，不要调用工具。"
        "只输出一个 JSON 对象，不要 Markdown，不要其它文字。"
        "字段：route, needs_expert, confidence, rationale。"
        f"route 只能是：{', '.join(ROUTE_OPTIONS)}。"
        "needs_expert 为 true/false；confidence 是 0 到 1 的小数；"
        "rationale 一句中文。"
        "bot-first：行情/持仓/自选/短答/闲聊/生活一次性提醒走 local_lookup 或 local_chat。"
        "深度分析、研报、策略、因子选股、条件盯盘，以及用户明确要专家时，才 expert_*。"
        "「过几分钟提醒我喝水/站一会儿/休息」是本地定时，不是盯盘，不要因为出现「提醒」就升专家。"
        "拿不准宁可 local / clarify，不要误升专家。"
        "关键词与 embedding 只是提示，不是决定。"
    )
    extra = (persona or "").strip()
    if extra:
        writer = f"{writer}\n人设（仅供理解用户语气）：{extra}"
    prompt = _classify_user_prompt(
        text=text,
        live_destination=live_destination,
        keyword_destination=keyword_destination,
        keyword_route=keyword_route,
        embed=embed,
        recent_context=recent_context,
        bot_name=bot_name,
    )
    context: dict[str, object] = {
        "surface": "mybot_llm_shadow",
        "_accept_short_final": True,
        "_skip_todo_plan": True,
        "_agent_run": {"surface": "mybot_llm_shadow"},
        "_input_gate_text": text,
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
        max_tokens=_ROUTE_MAX_TOKENS,
        thinking={"type": "disabled"},
        tools_allowlist=[],
        image_paths=[],
    )
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return answer
    error = str(getattr(result, "error", "") or "").strip()
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(error or reason or "empty_llm_decision")


def _classify_user_prompt(
    *,
    text: str,
    live_destination: str | None,
    keyword_destination: str | None,
    keyword_route: str | None,
    embed: Mapping[str, Any] | None,
    recent_context: Sequence[str],
    bot_name: str,
) -> str:
    parts = ["请根据下列材料输出路由 JSON。"]
    title = (bot_name or "").strip()
    if title:
        parts.append(f"Bot：{title}")
    if recent_context:
        parts.append("近窗：\n" + "\n".join(f"- {item}" for item in recent_context))
    else:
        parts.append("近窗：无更多上下文")
    parts.append(f"本轮用户消息：\n{(text or '').strip() or '（空）'}")
    hints: list[str] = []
    if keyword_destination:
        hints.append(f"keyword_dest={keyword_destination}")
    if live_destination and live_destination != keyword_destination:
        hints.append(f"live_dest={live_destination}")
    if keyword_route:
        hints.append(f"keyword_route={keyword_route}")
    groups = _keyword_group_hints(text)
    if groups:
        hints.append("keyword_groups=" + ",".join(groups))
    if isinstance(embed, Mapping):
        embed_bits = []
        if embed.get("destination"):
            embed_bits.append(f"dest={embed.get('destination')}")
        if embed.get("route"):
            embed_bits.append(f"route={embed.get('route')}")
        if embed.get("score") is not None:
            embed_bits.append(f"score={embed.get('score')}")
        if embed.get("error"):
            embed_bits.append(f"error={embed.get('error')}")
        if embed.get("index_size") is not None:
            embed_bits.append(f"index_size={embed.get('index_size')}")
        if embed_bits:
            hints.append("embed " + " ".join(embed_bits))
    if hints:
        parts.append("提示（仅供参考，不要照抄）：\n" + "\n".join(f"- {item}" for item in hints))
    return "\n\n".join(parts)


def _keyword_group_hints(text: str) -> tuple[str, ...]:
    try:
        from .mybot_route_dicts import KEYWORD_GROUPS, keyword_group
    except Exception:  # noqa: BLE001 - hint 失败不影响分类
        return ()
    message = text or ""
    lowered = message.lower()
    hits: list[str] = []
    try:
        for name in KEYWORD_GROUPS:
            if keyword_group(name).matches(lowered, message):
                hits.append(name)
    except Exception:  # noqa: BLE001
        logger.exception("keyword hint scan failed")
        return ()
    return tuple(hits)


def _load_recent_context(*, bot_id: int, user_id: int, run_id: int) -> tuple[str, ...]:
    """短摘录最多 3 轮。禁止在此组装 / 注入整段近窗（影子超时约 300ms）。"""
    try:
        from .mybot_dispatch import load_recent_turns

        return load_recent_turns(
            bot_id=bot_id,
            user_id=user_id,
            before_run_id=run_id,
            limit=_RECENT_TURN_LIMIT,
        )
    except Exception:  # noqa: BLE001 - 近窗失败仍可分类
        logger.exception("llm shadow recent context failed run_id=%s", run_id)
        return ()


def _keyword_route_from_answers(answers: Mapping[str, Any]) -> str | None:
    route = answers.get("route")
    if isinstance(route, Mapping):
        value = str(route.get("value") or "").strip()
        if value:
            return value
    return None


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("empty llm output")
    fenced = _JSON_FENCE_RE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("llm output is not json") from None
        loaded = json.loads(text[start : end + 1])
    if not isinstance(loaded, dict):
        raise ValueError("llm json is not an object")
    return loaded


def _error_suggestion(
    error: str,
    *,
    timeout: float | None = None,
    trigger: str | None = None,
) -> LlmSuggestion:
    return LlmSuggestion(
        route=None,
        needs_expert=None,
        destination=None,
        confidence=None,
        rationale=None,
        skipped=False,
        trigger=trigger,
        agree_live=None,
        agree_keyword=None,
        agree_embed=None,
        error=error,
        timeout_sec=timeout,
    )


def _agree(left: str | None, right: str | None) -> bool | None:
    if not left or not right:
        return None
    return str(left) == str(right)


def _embed_dest(embed: Mapping[str, Any] | None) -> str | None:
    if not isinstance(embed, Mapping):
        return None
    dest = str(embed.get("destination") or "").strip()
    return dest or None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in _BOOL_TRUE:
        return True
    if text in _BOOL_FALSE:
        return False
    return None
