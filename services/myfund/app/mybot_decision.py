# -*- coding: utf-8 -*-
"""mybot Jev 式分流：题库决策接口 + 影子 / 切流。

默认 ``off``：live 仍走 ``classify_mybot_intent``，不写审计。
``shadow``：关键词决定 live destination，并行跑 ``DecisionBackend.decide``
写入 ``mybot_route_decision``。决策失败只打日志，不打断应答。

``on`` 已接线：live destination 跟 Jev（``expert_*`` → ExpertCall，
``local_lookup`` / ``local_chat`` / ``clarify`` → Bot LLM）。默认不要打开；
本模块不改 Tokyo / 生产环境变量。决策失败回退关键词 dest。
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_route import (
    RouteDecision,
    classify_mybot_intent,
    is_quote_remainder_question,
)
from .route_question_bank import (
    BANK_VERSION,
    ROUTE_OPTIONS,
    load_route_question_bank,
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

_STRATEGY_HINTS = ("策略", "自动化", "做成策略")
_FACTOR_HINTS = ("因子", "选股", "复盘", "stock_pick", "review")
_WATCH_HINTS = ("盯盘", "盯着", "提醒我", "提醒", "定时")
_JEV_EXPERT_ROUTES = frozenset(
    {
        "expert_research",
        "expert_strategy",
        "expert_factor",
        "expert_watch",
    }
)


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


def get_decision_backend() -> DecisionBackend:
    return KeywordStubBackend()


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
) -> str:
    """按开关跑 Jev。返回调用方应使用的 live destination。

    ``off``：原样返回关键词 dest，不写表（当轮纠偏除外：仍写审计并标 corrected）。
    ``shadow``：关键词 dest 不变，写审计。
    ``on``：live 跟 Jev；写审计。决策失败回退关键词 dest。
    当轮纠偏（``corrected=True``）覆盖 Jev/关键词，live 保持调用方传入的 gold dest。
    """
    mode = decision_routing_mode()
    if mode == "off" and not corrected:
        return live_destination
    try:
        if mode == "off" and corrected:
            shadow = str(gold_route or live_destination)
            answers = dict(extra_answers or {})
            persist_route_decision(
                run_id=run_id,
                bank_version=BANK_VERSION,
                answers=answers or {"correction": True},
                confidence=1.0,
                shadow_destination=shadow,
                live_destination=live_destination,
                fallback=False,
                corrected=True,
            )
            return live_destination
        bank = load_route_question_bank()
        engine = backend or get_decision_backend()
        result = engine.decide(
            DecisionState(
                text=text,
                bot_id=int(bot_id),
                user_id=int(user_id),
                persona=persona,
                bot_name=bot_name,
                live_decision=live_decision,
            ),
            bank["questions"],
        )
        chosen = (
            live_destination
            if corrected or mode != "on"
            else jev_to_live_destination(result.destination)
        )
        answers = dict(result.answers)
        if extra_answers:
            answers.update(dict(extra_answers))
        persist_route_decision(
            run_id=run_id,
            bank_version=str(bank.get("version") or BANK_VERSION),
            answers=answers,
            confidence=result.confidence,
            shadow_destination=result.destination,
            live_destination=chosen,
            fallback=result.fallback,
            corrected=corrected,
        )
        return chosen
    except Exception:  # noqa: BLE001 - 决策失败不得挡用户应答
        logger.exception("mybot decision routing failed run_id=%s mode=%s", run_id, mode)
        return live_destination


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
    if _contains_any(lowered, _STRATEGY_HINTS):
        return "expert_strategy", True, 3, 0.86, False
    if _contains_any(lowered, _FACTOR_HINTS):
        return "expert_factor", True, 2, 0.84, False
    if _contains_any(lowered, _WATCH_HINTS):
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


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle and needle in text for needle in needles)
