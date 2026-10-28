# -*- coding: utf-8 -*-
"""mybot Jev 式分流：题库决策接口 + 影子 / 切流。

默认 ``off``：live 仍走 ``classify_mybot_intent``，不写审计。
``shadow``：关键词决定 live destination，并行跑 ``DecisionBackend.decide``
写入 ``mybot_route_decision``。决策失败只打日志，不打断应答。

``on`` 按置信度门控切流（代码已完整支持）：高置信且 ``needs_expert``
一致才跟轻决策；中置信留 Bot；低置信 / clarify / 超时回退关键词。
默认与文档保持 shadow/off，不要在本 PR 把 Tokyo / 生产改成 on。

P2a：决策审计写入时并行 embedding shadow（见 ``mybot_embed``），只往
``answers_json.embed_shadow`` 双写建议，不改 live dest。
P2b：灰区再挂 LLM DecisionBackend（见 ``mybot_llm_decision``），只往
``answers_json.llm_shadow`` 写建议；live dest 仍由 KeywordStub /
``classify_mybot_intent`` 决定。
P2c：独立开关 ``MYBOT_DECISION_CUTOVER``（默认 off）才允许 embed / LLM
在门控下改 live dest；见 ``mybot_cutover``。未设时不改现网。

专家开口前还有 ``confirm_expert_candidate``：关键词 / JEV 只把本轮标成
专家候选。LLM 同意才打开 ExpertCall；否定、超时、解析失败 fail-closed
留在本地。显式请专家 / 研报 / 用户纠偏不挡。

对话入口默认不再调用本模块（``jev_demoted``）。ROUTING / CUTOVER / embed /
LLM shadow 的实现保留，只在 ``MYBOT_JEV_DEMOTED=0`` 回滚时重新消费回合。
"""
from __future__ import annotations

import json
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, replace
from typing import Any, Mapping, Protocol, Sequence

from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_route import (
    RouteDecision,
    classify_mybot_intent,
    is_quote_remainder_question,
)
from .mybot_route_dicts import trigger_group
from .route_question_bank import (
    BANK_VERSION,
    ROUTE_OPTIONS,
)

logger = logging.getLogger(__name__)

DecisionMode = str  # off | shadow | on

_SQLITE_ROUTE_DECISION_DDL = """
CREATE TABLE IF NOT EXISTS mybot_route_decision (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              INTEGER NOT NULL,
    bank_version        TEXT NOT NULL,
    answers_json        TEXT NOT NULL,
    confidence          REAL NOT NULL,
    shadow_destination  TEXT NOT NULL,
    live_destination    TEXT NOT NULL,
    fallback            INTEGER NOT NULL DEFAULT 0,
    corrected           INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mybot_route_decision_run
    ON mybot_route_decision(run_id);
"""

_MYSQL_ROUTE_DECISION_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_route_decision ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "run_id BIGINT NOT NULL, "
    "bank_version VARCHAR(32) NOT NULL, "
    "answers_json TEXT NOT NULL, "
    "confidence DOUBLE NOT NULL, "
    "shadow_destination VARCHAR(32) NOT NULL, "
    "live_destination VARCHAR(16) NOT NULL, "
    "fallback TINYINT(1) NOT NULL DEFAULT 0, "
    "corrected TINYINT(1) NOT NULL DEFAULT 0, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "KEY idx_mybot_route_decision_run (run_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_JEV_EXPERT_ROUTES = frozenset(
    {
        "expert_research",
        "expert_strategy",
        "expert_factor",
        "expert_watch",
    }
)
# P2 on 模式门控。专家升档比留本地更严：必须高置信且 needs_expert 一致。
HIGH_CONFIDENCE = 0.75
MID_CONFIDENCE = 0.55
DEFAULT_DECISION_TIMEOUT_SEC = 2.0
MID_PREFER_BOT_TIP = "如需深度研报或专家分析，可以说「请专家」。"
EXPERT_GATE_TIP = "如需专家处理，可以说「请专家」。"


@dataclass(frozen=True)
class DecisionState:
    """轻决策输入：本轮文本 + bot 摘要 + 可选短上下文。"""

    text: str
    bot_id: int | None = None
    user_id: int | None = None
    persona: str = ""
    bot_name: str = ""
    recent_context: tuple[str, ...] = ()
    live_decision: RouteDecision | None = None


@dataclass(frozen=True)
class DecisionAnswers:
    """Jev 形状输出：三题答案 + 影子 destination。"""

    answers: dict[str, Any]
    confidence: float
    destination: str
    fallback: bool = False
    backend: str = "keyword_stub"


@dataclass(frozen=True)
class RoutedLive:
    """调用方应使用的 live destination，以及 on 模式门控附注。"""

    destination: str
    fallback: bool = False
    reason: str = ""
    tip: str = ""
    source: str = ""
    # 本轮 llm_shadow 的摘要。专家门复用，避免再打一次模型。
    llm_route: str | None = None
    llm_needs_expert: bool | None = None
    llm_confidence: float | None = None
    llm_error: str | None = None
    llm_skipped: bool | None = None
    llm_judged: bool = False


class DecisionBackend(Protocol):
    """可替换决策面：state + questions → typed answers。

    P0 用关键词 stub；日后可换成 AnyJev / Kev / 托管 Jev，不必改审计或开关。
    """

    name: str

    def decide(
        self,
        state: DecisionState,
        questions: Sequence[Mapping[str, Any]],
    ) -> DecisionAnswers: ...


_JEV_DEMOTED_OFF = frozenset({"0", "off", "false", "no"})
_JEV_DEMOTED_ON = frozenset({"1", "on", "true", "yes"})


def jev_demoted() -> bool:
    """对话入口是否已停用 Jev。默认停用。

    ``MYBOT_JEV_DEMOTED=0|off|false|no`` 才恢复关键词分流、ROUTING、
    CUTOVER、embed / LLM shadow，以及到价预编译短路。未知值当降级，
    避免东京开关仍为 on 时继续派专家或为分流调模型。
    """
    raw = (os.getenv("MYBOT_JEV_DEMOTED") or "1").strip().lower()
    if raw in _JEV_DEMOTED_OFF:
        return False
    if raw not in _JEV_DEMOTED_ON:
        logger.warning("unknown MYBOT_JEV_DEMOTED=%r; treating as demoted", raw)
    return True


def record_jev_demoted_audit(*, run_id: int, text: str) -> None:
    """记一笔降级审计。不跑 embed、LLM shadow 或 CUTOVER。"""
    try:
        persist_route_decision(
            run_id=int(run_id),
            bank_version=BANK_VERSION,
            answers={
                "jev_demoted": 1,
                "live_source": "local_forced",
                "text_chars": len(text or ""),
            },
            confidence=1.0,
            shadow_destination="local",
            live_destination="local",
            fallback=False,
            corrected=False,
        )
    except Exception:  # noqa: BLE001 - 审计失败不得挡应答
        logger.exception("jev demoted audit failed run_id=%s", run_id)


def decision_routing_mode() -> DecisionMode:
    """运行时读 ``MYBOT_DECISION_ROUTING``。默认 off；未知值当 off。"""
    raw = (os.getenv("MYBOT_DECISION_ROUTING") or "off").strip().lower()
    if raw in {"off", "shadow", "on"}:
        return raw
    logger.warning("unknown MYBOT_DECISION_ROUTING=%r; treating as off", raw)
    return "off"


class KeywordStubBackend:
    """把现有 ``classify_mybot_intent`` 映射成题库答案，便于影子对照。

    不调用外部 API，CI 无需 TypeSafe / Venice 密钥。
    """

    name = "keyword_stub"

    def decide(
        self,
        state: DecisionState,
        questions: Sequence[Mapping[str, Any]],
    ) -> DecisionAnswers:
        question_ids = {
            str(item.get("id"))
            for item in questions
            if isinstance(item, Mapping) and item.get("id")
        }
        live = state.live_decision or classify_mybot_intent(state.text)
        route, needs_expert, complexity, confidence, fallback = _map_keyword(
            live, state.text
        )
        answers: dict[str, Any] = {}
        if "route" in question_ids:
            answers["route"] = {
                "type": "choice",
                "value": route,
                "probabilities": _choice_probs(route, confidence),
                "confidence": confidence,
            }
        if "needs_expert" in question_ids:
            p_yes = 0.88 if needs_expert else (0.28 if fallback else 0.08)
            answers["needs_expert"] = {
                "type": "noul",
                "value": "yes" if needs_expert else "no",
                "p_yes": p_yes,
                "confidence": confidence,
            }
        if "complexity" in question_ids:
            answers["complexity"] = {
                "type": "score",
                "value": complexity,
                "confidence": confidence,
            }
        return DecisionAnswers(
            answers=answers,
            confidence=confidence,
            destination=route,
            fallback=fallback,
            backend=self.name,
        )


def decision_timeout_sec() -> float:
    raw = os.getenv("MYBOT_DECISION_TIMEOUT_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_DECISION_TIMEOUT_SEC
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_DECISION_TIMEOUT_SEC=%r; using default", raw)
        return DEFAULT_DECISION_TIMEOUT_SEC


class TemperatureScaledBackend:
    """把内层概率按温度缩放。不引入新 ML 依赖。"""

    name = "temperature"

    def __init__(self, inner: DecisionBackend, temperature: float = 1.0) -> None:
        self._inner = inner
        self.temperature = max(0.05, float(temperature) or 1.0)

    def decide(
        self,
        state: DecisionState,
        questions: Sequence[Mapping[str, Any]],
    ) -> DecisionAnswers:
        result = self._inner.decide(state, questions)
        answers = dict(result.answers)
        route = answers.get("route")
        if isinstance(route, Mapping):
            route = dict(route)
            probs = route.get("probabilities")
            if isinstance(probs, Mapping) and probs:
                scaled = _scale_probs(probs, self.temperature)
                route["probabilities"] = scaled
                winner = str(route.get("value") or result.destination)
                if winner in scaled:
                    route["confidence"] = scaled[winner]
                answers["route"] = route
        confidence = float(result.confidence)
        route_ans = answers.get("route")
        if isinstance(route_ans, Mapping) and route_ans.get("confidence") is not None:
            try:
                confidence = float(route_ans["confidence"])
            except (TypeError, ValueError):
                confidence = float(result.confidence)
        return DecisionAnswers(
            answers=answers,
            confidence=confidence,
            destination=result.destination,
            fallback=result.fallback,
            backend=self.name,
        )


def get_decision_backend() -> DecisionBackend:
    """默认关键词 stub；若有激活的 temperature release 则包一层温度缩放。

    P2b 的 ``LlmDecisionBackend`` 只给 ``answers_json.llm_shadow`` 用，
    不得从这里返回——live dest 仍走 keyword / 已校准 temperature stub。
    """
    release = None
    try:
        from .mybot_route_calibrate import load_active_route_model_release

        release = load_active_route_model_release()
    except Exception:  # noqa: BLE001 - release 读失败不得挡分流
        logger.exception("active route_model_release unavailable")
    if not release:
        return KeywordStubBackend()
    backend = str(release.get("backend") or "").strip() or "keyword_stub"
    if backend == "temperature":
        metrics = release.get("metrics") or {}
        try:
            temperature = float(metrics.get("temperature") or 1.0)
        except (TypeError, ValueError):
            temperature = 1.0
        return TemperatureScaledBackend(KeywordStubBackend(), temperature)
    return KeywordStubBackend()


def load_online_question_bank() -> dict[str, Any] | None:
    """在线决策只加载已发布 DB 行。缺失则 fail-closed，不回退内置大题库。"""
    try:
        from .mybot_route_bank import load_published_route_bank

        published = load_published_route_bank()
        if published:
            return published
    except Exception:  # noqa: BLE001 - 发版表失败不得挡分流
        logger.exception("load published route_question_bank failed")
    logger.error(
        "published route_question_bank missing; fail closed to keyword/fallback path"
    )
    return None


def resolve_on_mode_destination(
    result: DecisionAnswers,
    keyword_destination: str,
) -> RoutedLive:
    """P2 on 模式：高置信跟轻决策，中置信留 Bot，低置信/clarify/不可用回退关键词。"""
    route = str(result.destination or "")
    try:
        confidence = float(result.confidence)
    except (TypeError, ValueError):
        confidence = 0.0
    keyword_dest = keyword_destination if keyword_destination in {"local", "expert"} else "local"

    if result.fallback:
        return RoutedLive(
            destination=keyword_dest,
            fallback=True,
            reason="unavailable",
        )
    if route == "clarify" or confidence < MID_CONFIDENCE:
        return RoutedLive(
            destination=keyword_dest,
            fallback=True,
            reason="clarify" if route == "clarify" else "low_confidence",
        )
    if confidence < HIGH_CONFIDENCE:
        return RoutedLive(
            destination="local",
            fallback=jev_to_live_destination(route) != "local",
            reason="mid_prefer_bot",
            tip=MID_PREFER_BOT_TIP,
        )
    if route in _JEV_EXPERT_ROUTES and not _needs_expert_consistent(result):
        return RoutedLive(
            destination="local",
            fallback=True,
            reason="expert_gate",
            tip=EXPERT_GATE_TIP,
        )
    live = jev_to_live_destination(route)
    return RoutedLive(
        destination=live,
        fallback=False,
        reason="high_confidence",
    )


def ensure_route_decision_schema(conn=None) -> None:
    """幂等创建 ``mybot_route_decision``，并补 ``corrected`` 列。"""

    def apply(owned) -> None:
        cols = table_columns(owned, "mybot_route_decision")
        if not cols:
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_ROUTE_DECISION_DDL)
                else:
                    owned.executescript(_SQLITE_ROUTE_DECISION_DDL)
            except Exception as exc:  # noqa: BLE001 - 影子缺表不得挡应答
                logger.warning("mybot_route_decision table unavailable: %s", exc)
            cols = table_columns(owned, "mybot_route_decision")
        if cols and "corrected" not in cols:
            try:
                if _is_mysql_conn(owned):
                    owned.execute(
                        "ALTER TABLE mybot_route_decision "
                        "ADD COLUMN corrected TINYINT(1) NOT NULL DEFAULT 0"
                    )
                else:
                    owned.execute(
                        "ALTER TABLE mybot_route_decision "
                        "ADD COLUMN corrected INTEGER NOT NULL DEFAULT 0"
                    )
            except Exception as exc:  # noqa: BLE001 - 缺列时纠偏仍可写样例
                logger.warning(
                    "mybot_route_decision.corrected unavailable: %s", exc
                )

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _persist_decision_audit(
    *,
    run_id: int,
    bank_version: str,
    answers: Mapping[str, Any],
    confidence: float,
    shadow_destination: str,
    live_destination: str,
    fallback: bool,
    corrected: bool,
    text: str,
    keyword_destination: str | None = None,
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    prior: RoutedLive | None = None,
) -> tuple[int | None, RoutedLive]:
    """写审计前并入 P2a/P2b 影子与 P2c cutover。影子 / 切流失败不得挡 persist。

    embed / llm 的 ``agree_live`` 对照 **keyword dest**（切流前基线），
    最终 live 以返回的 ``RoutedLive`` 为准。``CUTOVER=off`` 不改 dest。
    """
    from .mybot_cutover import attach_decision_cutover
    from .mybot_embed import attach_embed_shadow
    from .mybot_llm_decision import attach_llm_shadow

    keyword_dest = keyword_destination or live_destination
    payload = attach_embed_shadow(
        answers, text, live_destination=keyword_dest
    )
    payload = attach_llm_shadow(
        payload,
        text,
        live_destination=keyword_dest,
        keyword_destination=keyword_dest,
        persona=persona,
        bot_name=bot_name,
        bot_id=bot_id,
        user_id=user_id,
        run_id=run_id,
    )
    payload, cutover = attach_decision_cutover(
        payload,
        keyword_destination=keyword_dest,
        current_destination=live_destination,
        corrected=corrected,
    )
    if cutover.mode == "on" and not corrected:
        chosen = RoutedLive(
            destination=cutover.destination,
            fallback=bool(cutover.fallback),
            reason=cutover.reason,
            tip=prior.tip if prior else "",
            source=cutover.source,
        )
    else:
        chosen = prior or RoutedLive(
            destination=live_destination,
            fallback=fallback,
            reason="corrected" if corrected else (cutover.reason or "keyword"),
            source=cutover.source if cutover.mode == "shadow" else "",
        )
        if cutover.mode == "shadow":
            chosen = RoutedLive(
                destination=chosen.destination,
                fallback=chosen.fallback,
                reason=chosen.reason,
                tip=chosen.tip,
                source="keyword",
            )
    chosen = _with_llm_shadow(chosen, payload)
    row_id = persist_route_decision(
        run_id=run_id,
        bank_version=bank_version,
        answers=payload,
        confidence=confidence,
        shadow_destination=shadow_destination,
        live_destination=chosen.destination,
        fallback=chosen.fallback,
        corrected=corrected,
    )
    return row_id, chosen


def _with_llm_shadow(chosen: RoutedLive, answers: Mapping[str, Any]) -> RoutedLive:
    """把本轮 llm_shadow 摘要挂到 RoutedLive，供专家门复用。"""
    llm = answers.get("llm_shadow")
    if not isinstance(llm, Mapping):
        return chosen
    skipped = bool(llm.get("skipped"))
    if skipped:
        return replace(chosen, llm_skipped=True, llm_judged=False)
    needs = llm.get("needs_expert")
    if not isinstance(needs, bool):
        needs = None
    confidence = llm.get("confidence")
    try:
        confidence = float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        confidence = None
    route = str(llm.get("route") or "").strip() or None
    error = str(llm.get("error") or "").strip() or None
    return replace(
        chosen,
        llm_route=route,
        llm_needs_expert=needs,
        llm_confidence=confidence,
        llm_error=error,
        llm_skipped=False,
        llm_judged=True,
    )


def annotate_expert_gate(run_id: int, gated: RoutedLive) -> None:
    """专家门把 live 从 expert 改回 local 时，改审计行，便于和实际执行对齐。"""
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, answers_json FROM mybot_route_decision "
                "WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                (int(run_id),),
            ).fetchone()
            if row is None:
                return
            try:
                answers = json.loads(row["answers_json"] or "{}")
            except json.JSONDecodeError:
                answers = {}
            if not isinstance(answers, dict):
                answers = {}
            answers["expert_gate"] = {
                "reason": gated.reason,
                "destination": gated.destination,
                "fallback": bool(gated.fallback),
            }
            conn.execute(
                "UPDATE mybot_route_decision "
                "SET live_destination = ?, fallback = ?, answers_json = ? "
                "WHERE id = ?",
                (
                    gated.destination,
                    1 if gated.fallback else 0,
                    json.dumps(answers, ensure_ascii=False),
                    int(row["id"]),
                ),
            )
    except Exception:  # noqa: BLE001 - 审计失败不得挡应答
        logger.exception("expert gate audit failed run_id=%s", run_id)


def persist_route_decision(
    *,
    run_id: int,
    bank_version: str,
    answers: Mapping[str, Any],
    confidence: float,
    shadow_destination: str,
    live_destination: str,
    fallback: bool,
    corrected: bool = False,
) -> int | None:
    """写入一条分流审计。表不存在时先 ensure。"""
    payload = json.dumps(dict(answers), ensure_ascii=False)
    with get_conn() as conn:
        ensure_route_decision_schema(conn)
        cols = table_columns(conn, "mybot_route_decision")
        if not cols:
            logger.warning(
                "skip mybot_route_decision persist; table missing run_id=%s", run_id
            )
            return None
        if "corrected" in cols:
            cur = conn.execute(
                "INSERT INTO mybot_route_decision "
                "(run_id, bank_version, answers_json, confidence, "
                "shadow_destination, live_destination, fallback, corrected) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(run_id),
                    str(bank_version),
                    payload,
                    float(confidence),
                    str(shadow_destination),
                    str(live_destination),
                    1 if fallback else 0,
                    1 if corrected else 0,
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO mybot_route_decision "
                "(run_id, bank_version, answers_json, confidence, "
                "shadow_destination, live_destination, fallback) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    int(run_id),
                    str(bank_version),
                    payload,
                    float(confidence),
                    str(shadow_destination),
                    str(live_destination),
                    1 if fallback else 0,
                ),
            )
        return int(cur.lastrowid) if cur.lastrowid else None


def jev_to_live_destination(route: str) -> str:
    """Jev 细类 → 执行面：专家子类升 ExpertCall，其余一律 Bot LLM。"""
    return "expert" if str(route or "") in _JEV_EXPERT_ROUTES else "local"


def maybe_record_shadow_decision(
    *,
    run_id: int,
    text: str,
    bot_id: int,
    user_id: int,
    live_destination: str,
    live_decision: RouteDecision | None = None,
    persona: str = "",
    bot_name: str = "",
    backend: DecisionBackend | None = None,
    corrected: bool = False,
    gold_route: str | None = None,
    extra_answers: Mapping[str, Any] | None = None,
) -> RoutedLive:
    """按开关跑 Jev。返回调用方应使用的 live destination。

    ``off``：原样返回关键词 dest，不写表（当轮纠偏除外：仍写审计并标 corrected）。
    ``shadow``：关键词 dest 不变，写审计。决策失败不改 dest、不写审计。
    ``on``：高置信跟轻决策；中置信留 Bot；低置信 / clarify / 超时回退关键词。
    当轮纠偏（``corrected=True``）覆盖 Jev/关键词，live 保持调用方传入的 gold dest。

    P2c ``MYBOT_DECISION_CUTOVER``：默认 off，不改上述 dest。``on`` 时在
    审计写入前按 embed → LLM → keyword 级联覆盖 live（纠偏除外）。
    """
    from .mybot_cutover import decision_cutover_mode

    mode = decision_routing_mode()
    cutover_mode = decision_cutover_mode()
    keyword_dest = live_destination
    audit_ctx = {
        "keyword_destination": keyword_dest,
        "persona": persona,
        "bot_name": bot_name,
        "bot_id": bot_id,
        "user_id": user_id,
    }
    if mode == "off" and not corrected and cutover_mode == "off":
        return RoutedLive(destination=keyword_dest, reason="off")
    try:
        if mode == "off" and (corrected or cutover_mode != "off"):
            shadow = str(gold_route or live_destination)
            answers = dict(extra_answers or {})
            prior = RoutedLive(
                destination=keyword_dest,
                reason="corrected" if corrected else "off",
            )
            _row_id, chosen = _persist_decision_audit(
                run_id=run_id,
                bank_version=BANK_VERSION,
                answers=answers or ({"correction": True} if corrected else {}),
                confidence=1.0,
                shadow_destination=shadow,
                live_destination=live_destination,
                fallback=False,
                corrected=corrected,
                text=text,
                prior=prior,
                **audit_ctx,
            )
            return chosen
        bank = load_online_question_bank()
        if bank is None:
            logger.error(
                "online question bank unavailable; using keyword dest run_id=%s",
                run_id,
            )
            if cutover_mode != "off" and not corrected:
                _row_id, chosen = _persist_decision_audit(
                    run_id=run_id,
                    bank_version=BANK_VERSION,
                    answers={"error": "bank_missing"},
                    confidence=0.0,
                    shadow_destination="unavailable",
                    live_destination=keyword_dest,
                    fallback=True,
                    corrected=False,
                    text=text,
                    prior=RoutedLive(
                        destination=keyword_dest,
                        fallback=True,
                        reason="bank_missing",
                    ),
                    **audit_ctx,
                )
                return chosen
            return RoutedLive(
                destination=keyword_dest, fallback=True, reason="bank_missing"
            )
        engine = backend or get_decision_backend()
        state = DecisionState(
            text=text,
            bot_id=int(bot_id),
            user_id=int(user_id),
            persona=persona,
            bot_name=bot_name,
            live_decision=live_decision,
        )
        try:
            result = _decide_or_timeout(engine, state, bank["questions"])
        except (TimeoutError, FuturesTimeoutError):
            if (mode != "on" and cutover_mode == "off") or corrected:
                return RoutedLive(destination=keyword_dest, reason=mode)
            _row_id, chosen = _persist_decision_audit(
                run_id=run_id,
                bank_version=str(bank.get("version") or BANK_VERSION),
                answers={"error": "timeout"},
                confidence=0.0,
                shadow_destination="unavailable",
                live_destination=keyword_dest,
                fallback=True,
                corrected=False,
                text=text,
                prior=RoutedLive(
                    destination=keyword_dest, fallback=True, reason="timeout"
                ),
                **audit_ctx,
            )
            return chosen
        if corrected:
            chosen = RoutedLive(destination=keyword_dest, reason="corrected")
        elif mode == "on":
            chosen = resolve_on_mode_destination(result, keyword_dest)
        else:
            chosen = RoutedLive(destination=keyword_dest, reason="shadow")
        answers = dict(result.answers)
        if extra_answers:
            answers.update(dict(extra_answers))
        if chosen.reason:
            answers["on_mode"] = {
                "reason": chosen.reason,
                "tip": chosen.tip,
                "confidence": result.confidence,
            }
        _row_id, chosen = _persist_decision_audit(
            run_id=run_id,
            bank_version=str(bank.get("version") or BANK_VERSION),
            answers=answers,
            confidence=result.confidence,
            shadow_destination=result.destination,
            live_destination=chosen.destination,
            fallback=bool(chosen.fallback or result.fallback),
            corrected=corrected,
            text=text,
            prior=chosen,
            **audit_ctx,
        )
        return chosen
    except Exception:  # noqa: BLE001 - 决策失败不得挡用户应答
        logger.exception("mybot decision routing failed run_id=%s mode=%s", run_id, mode)
        if (mode == "on" or cutover_mode == "on") and not corrected:
            try:
                _row_id, chosen = _persist_decision_audit(
                    run_id=run_id,
                    bank_version=BANK_VERSION,
                    answers={"error": "unavailable"},
                    confidence=0.0,
                    shadow_destination="unavailable",
                    live_destination=keyword_dest,
                    fallback=True,
                    corrected=False,
                    text=text,
                    prior=RoutedLive(
                        destination=keyword_dest,
                        fallback=True,
                        reason="unavailable",
                    ),
                    **audit_ctx,
                )
                return chosen
            except Exception:  # noqa: BLE001 - 回退审计失败仍返回关键词 dest
                logger.exception("fallback audit failed run_id=%s", run_id)
        return RoutedLive(
            destination=keyword_dest, fallback=True, reason="unavailable"
        )


def _map_keyword(
    decision: RouteDecision, text: str
) -> tuple[str, bool, int, float, bool]:
    """keyword RouteDecision → (route, needs_expert, complexity, conf, fallback)."""
    lowered = (text or "").lower()
    if decision.destination == "local":
        # Bot-first 把未分类留在 local；影子仍记 clarify，对照 live dest。
        if decision.reason == "unclassified" or decision.intent == "chat":
            # 代码/指数 + 剩余问句：题库半分析 → local_chat，不是意图不清。
            if is_quote_remainder_question(text):
                return "local_chat", False, 1, 0.80, False
            return "clarify", False, 1, 0.45, True
        # live 若仍误标 bare_symbol/quote，影子不得记成查数成功。
        if is_quote_remainder_question(text):
            return "local_chat", False, 1, 0.80, False
        return "local_lookup", False, 0, 0.90, False

    # 先用话术提示细化专家子类，再回退 unclassified → clarify。
    # 「盯着…提醒我」当前关键词表是 unclassified，影子仍应对上 expert_watch。
    if trigger_group("jev_strategy").matches(lowered, text or ""):
        return "expert_strategy", True, 3, 0.86, False
    if trigger_group("jev_factor").matches(lowered, text or ""):
        return "expert_factor", True, 2, 0.84, False
    if trigger_group("jev_watch").matches(lowered, text or ""):
        return "expert_watch", True, 3, 0.86, False
    if decision.reason == "unclassified":
        return "clarify", False, 1, 0.45, True
    if decision.reason in {"explicit_expert", "long_text"}:
        return "expert_research", True, 3, 0.90, False
    if decision.reason in {
        "kline_us_unsupported",
        "daily_basic_market_unsupported",
    }:
        return "expert_research", True, 2, 0.70, True
    return "expert_research", True, 2, 0.75, False


def _choice_probs(winner: str, mass: float) -> dict[str, float]:
    rest = [opt for opt in ROUTE_OPTIONS if opt != winner]
    leftover = max(0.0, 1.0 - mass)
    each = leftover / len(rest) if rest else 0.0
    return {opt: (round(mass, 4) if opt == winner else round(each, 4)) for opt in ROUTE_OPTIONS}


def _needs_expert_consistent(result: DecisionAnswers) -> bool:
    """专家升档必须 needs_expert=yes（或 p_yes 达高置信）。缺答不当作一致。"""
    answer = result.answers.get("needs_expert")
    if not isinstance(answer, Mapping):
        return False
    value = str(answer.get("value") or "").strip().lower()
    if value == "yes":
        return True
    try:
        p_yes = float(answer.get("p_yes"))
    except (TypeError, ValueError):
        return False
    return p_yes >= HIGH_CONFIDENCE


def _decide_or_timeout(
    engine: DecisionBackend,
    state: DecisionState,
    questions: Sequence[Mapping[str, Any]],
) -> DecisionAnswers:
    timeout = decision_timeout_sec()
    if timeout <= 0:
        return engine.decide(state, questions)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jev-decide")
    try:
        return pool.submit(engine.decide, state, questions).result(timeout=timeout)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _scale_probs(probs: Mapping[str, Any], temperature: float) -> dict[str, float]:
    keys = [str(key) for key in probs]
    logits: list[float] = []
    for key in keys:
        try:
            mass = float(probs[key])
        except (TypeError, ValueError):
            mass = 0.0
        logits.append(math.log(max(mass, 1e-9)) / max(float(temperature), 0.05))
    peak = max(logits) if logits else 0.0
    exps = [math.exp(item - peak) for item in logits]
    total = sum(exps) or 1.0
    return {key: round(exps[index] / total, 6) for index, key in enumerate(keys)}
