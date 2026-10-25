# -*- coding: utf-8 -*-
"""mybot 路由纠偏（自学习层 1–2）：当轮重路由 + 写入 route_example。

只写样例库，不改 ``classify_mybot_intent`` 关键词表，也不改题库 criteria。
``MYBOT_DECISION_ROUTING`` 保持 off|shadow|on 均可；纠偏覆盖当轮 destination，
不依赖把开关打成 on。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_decision import jev_to_live_destination
from .mybot_route import extract_symbols
from .route_question_bank import ROUTE_OPTIONS

logger = logging.getLogger(__name__)

EXAMPLE_SOURCES = (
    "user_correct",
    "explicit_expert",
    "seed_keyword",
    "admin_label",
)
EXAMPLE_STATUSES = ("pending_review", "accepted", "used_in_train")
DEFAULT_EXAMPLE_STATUS = "pending_review"

# 先降后升：避免「不用专家」被「专家」升档。可扩展，勿写进关键词表。
_DOWNGRADE_TRIGGERS = (
    "不用专家",
    "本地查一下就行",
    "别拉麦放",
    "这其实本地就行",
    "本地就行",
)
_STRATEGY_TRIGGERS = (
    "这种该走自动化",
    "帮我做成策略",
)
_FACTOR_TRIGGERS = ("这个要做因子",)
_RESEARCH_TRIGGERS = (
    "这该麦放",
    "该麦放",
    "找专家",
    "要深度分析",
    "这种该出研报",
    "这该专家处理",
    "这该专家",
)
_EXPLICIT_EXPERT_TRIGGERS = ("请专家",)

_LOOKUP_HINTS = (
    "现价",
    "行情",
    "仓位",
    "持仓",
    "自选",
    "日线",
    "估值",
    "多少钱",
    "报价",
)

_SQLITE_ROUTE_EXAMPLE_DDL = """
CREATE TABLE IF NOT EXISTS route_example (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    text            TEXT NOT NULL,
    gold_route      TEXT NOT NULL,
    source          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending_review',
    bot_id          INTEGER,
    user_id         INTEGER,
    decision_id     INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_example_gold
    ON route_example(gold_route, status);
CREATE INDEX IF NOT EXISTS idx_route_example_dedupe
    ON route_example(gold_route, text);
"""

_MYSQL_ROUTE_EXAMPLE_DDL = (
    "CREATE TABLE IF NOT EXISTS route_example ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "text TEXT NOT NULL, "
    "gold_route VARCHAR(32) NOT NULL, "
    "source VARCHAR(32) NOT NULL, "
    "status VARCHAR(32) NOT NULL DEFAULT 'pending_review', "
    "bot_id BIGINT NULL, "
    "user_id BIGINT NULL, "
    "decision_id BIGINT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "KEY idx_route_example_gold (gold_route, status), "
    "KEY idx_route_example_dedupe (gold_route, text(191))"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


@dataclass(frozen=True)
class PriorTurn:
    run_id: int
    user_message: str
    decision_id: int | None = None
    live_destination: str | None = None


@dataclass(frozen=True)
class RouteCorrection:
    """当轮纠偏：gold 细类 + 执行面 + 样例文本。"""

    gold_route: str
    source: str
    trigger: str
    live_destination: str
    sample_text: str
    execution_text: str
    prior_run_id: int | None = None
    decision_id: int | None = None


def detect_route_correction(text: str) -> tuple[str, str, str] | None:
    """识别纠偏/显式专家触发。返回 (gold_route, source, trigger) 或 None。"""
    message = (text or "").strip()
    if not message:
        return None
    for trigger in _DOWNGRADE_TRIGGERS:
        if trigger in message:
            return "local_chat", "user_correct", trigger
    for trigger in _STRATEGY_TRIGGERS:
        if trigger in message:
            return "expert_strategy", "user_correct", trigger
    for trigger in _FACTOR_TRIGGERS:
        if trigger in message:
            return "expert_factor", "user_correct", trigger
    for trigger in _RESEARCH_TRIGGERS:
        if trigger in message:
            return "expert_research", "user_correct", trigger
    for trigger in _EXPLICIT_EXPERT_TRIGGERS:
        if trigger in message:
            return "expert_research", "explicit_expert", trigger
    return None


def load_prior_turn(*, bot_id: int, user_id: int, before_run_id: int) -> PriorTurn | None:
    """同一 bot/用户、本轮之前最近一条消息，尽量带上当时的 decision_id。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, user_message FROM mybot_run "
            "WHERE bot_id = ? AND user_id = ? AND id < ? "
            "ORDER BY id DESC LIMIT 1",
            (int(bot_id), int(user_id), int(before_run_id)),
        ).fetchone()
        if row is None:
            return None
        prior_id = int(row["id"])
        message = str(row["user_message"] or "").strip()
        decision_id = None
        live_destination = None
        if table_columns(conn, "mybot_route_decision"):
            decision = conn.execute(
                "SELECT id, live_destination FROM mybot_route_decision "
                "WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                (prior_id,),
            ).fetchone()
            if decision is not None:
                try:
                    decision_id = int(decision["id"])
                except (TypeError, ValueError):
                    decision_id = None
                live_destination = str(decision["live_destination"] or "") or None
    if not message:
        return PriorTurn(run_id=prior_id, user_message="")
    return PriorTurn(
        run_id=prior_id,
        user_message=message,
        decision_id=decision_id,
        live_destination=live_destination,
    )


def resolve_route_correction(
    text: str,
    *,
    bot_id: int,
    user_id: int,
    run_id: int,
    prior: PriorTurn | None = None,
) -> RouteCorrection | None:
    """结合短会话上下文，解析当轮纠偏并选定样例文本 / 执行文本。"""
    hit = detect_route_correction(text)
    if hit is None:
        return None
    gold_route, source, trigger = hit
    session_prior = prior
    if session_prior is None:
        try:
            session_prior = load_prior_turn(
                bot_id=bot_id, user_id=user_id, before_run_id=run_id
            )
        except Exception:  # noqa: BLE001 - 缺上下文不得挡当轮纠偏
            logger.exception("load prior turn failed run_id=%s", run_id)
            session_prior = None
    prior_text = (session_prior.user_message if session_prior else "") or ""
    if gold_route in {"local_chat", "local_lookup"}:
        gold_route = _choose_local_gold(text, prior_text)
    sample_text, execution_text = _sample_and_execution_text(
        text, prior_text, trigger, gold_route
    )
    return RouteCorrection(
        gold_route=gold_route,
        source=source,
        trigger=trigger,
        live_destination=jev_to_live_destination(gold_route),
        sample_text=sample_text,
        execution_text=execution_text,
        prior_run_id=session_prior.run_id if session_prior else None,
        decision_id=session_prior.decision_id if session_prior else None,
    )


def ensure_route_example_schema(conn=None) -> None:
    """幂等创建 ``route_example``。缺表时启动/纠偏写入都能自愈。"""

    def apply(owned) -> None:
        if table_columns(owned, "route_example"):
            return
        try:
            if _is_mysql_conn(owned):
                owned.execute(_MYSQL_ROUTE_EXAMPLE_DDL)
            else:
                owned.executescript(_SQLITE_ROUTE_EXAMPLE_DDL)
        except Exception as exc:  # noqa: BLE001 - 样例缺表不得挡应答
            logger.warning("route_example table unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def persist_route_example(
    *,
    text: str,
    gold_route: str,
    source: str,
    status: str = DEFAULT_EXAMPLE_STATUS,
    bot_id: int | None = None,
    user_id: int | None = None,
    decision_id: int | None = None,
) -> int | None:
    """写入金标样例。同文+同 gold_route 去重，返回已有或新行 id。"""
    sample = _normalize_sample_text(text)
    route = str(gold_route or "").strip()
    src = str(source or "").strip()
    st = str(status or DEFAULT_EXAMPLE_STATUS).strip() or DEFAULT_EXAMPLE_STATUS
    if not sample or route not in ROUTE_OPTIONS:
        logger.warning("skip route_example persist; text/gold_route invalid")
        return None
    if src not in EXAMPLE_SOURCES:
        src = "user_correct"
    if st not in EXAMPLE_STATUSES:
        st = DEFAULT_EXAMPLE_STATUS
    with get_conn() as conn:
        ensure_route_example_schema(conn)
        if not table_columns(conn, "route_example"):
            logger.warning("skip route_example persist; table missing")
            return None
        existing = conn.execute(
            "SELECT id FROM route_example WHERE text = ? AND gold_route = ? "
            "ORDER BY id ASC LIMIT 1",
            (sample, route),
        ).fetchone()
        if existing is not None:
            return int(existing["id"])
        cur = conn.execute(
            "INSERT INTO route_example "
            "(text, gold_route, source, status, bot_id, user_id, decision_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sample,
                route,
                src,
                st,
                int(bot_id) if bot_id is not None else None,
                int(user_id) if user_id is not None else None,
                int(decision_id) if decision_id is not None else None,
            ),
        )
        return int(cur.lastrowid) if cur.lastrowid else None


def latest_decision_id(run_id: int) -> int | None:
    with get_conn() as conn:
        if not table_columns(conn, "mybot_route_decision"):
            return None
        row = conn.execute(
            "SELECT id FROM mybot_route_decision WHERE run_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (int(run_id),),
        ).fetchone()
    if row is None:
        return None
    try:
        return int(row["id"])
    except (TypeError, ValueError):
        return None


def apply_route_example(
    correction: RouteCorrection,
    *,
    bot_id: int,
    user_id: int,
    run_id: int,
) -> int | None:
    """把当轮纠偏落成 pending_review 样例；失败只打日志。"""
    decision_id = correction.decision_id or latest_decision_id(run_id)
    try:
        return persist_route_example(
            text=correction.sample_text,
            gold_route=correction.gold_route,
            source=correction.source,
            bot_id=bot_id,
            user_id=user_id,
            decision_id=decision_id,
        )
    except Exception:  # noqa: BLE001 - 样例失败不得挡当轮重路由
        logger.exception("persist route_example failed run_id=%s", run_id)
        return None


def _choose_local_gold(text: str, prior_text: str) -> str:
    blob = f"{prior_text} {text}"
    symbols, _market = extract_symbols(blob)
    if symbols:
        return "local_lookup"
    if any(hint and hint in blob for hint in _LOOKUP_HINTS):
        return "local_lookup"
    return "local_chat"


def _sample_and_execution_text(
    text: str, prior_text: str, trigger: str, gold_route: str
) -> tuple[str, str]:
    current = (text or "").strip()
    prior = (prior_text or "").strip()
    if prior and _is_mostly_trigger(current, trigger):
        execution = prior
        if jev_to_live_destination(gold_route) == "expert":
            execution = f"{prior}\n\n（用户纠偏：本条应走专家/{gold_route}）"
        return prior, execution
    return current, current


def _is_mostly_trigger(text: str, trigger: str) -> bool:
    if not trigger or trigger not in (text or ""):
        return False
    remainder = (text or "").replace(trigger, " ", 1)
    compact = re.sub(r"[\s，,。.!！？?、~～]+", "", remainder)
    return len(compact) < 8


def _normalize_sample_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def correction_answers(correction: RouteCorrection) -> dict[str, Any]:
    """写入审计 answers_json 的纠偏附注，不改题库结构。"""
    return {
        "correction": {
            "gold_route": correction.gold_route,
            "source": correction.source,
            "trigger": correction.trigger,
            "prior_run_id": correction.prior_run_id,
        }
    }
