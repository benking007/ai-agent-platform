# -*- coding: utf-8 -*-
"""L2 myfund expert façade: POST /api/v1/expert/calls.

Shared by the HTTP route and ``execute_mybot_run``. L1 must not call
``ensure_points_for_run`` / ``consume_points`` itself.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config
from .agent_runtime import run_agent
from .agent_summary import build_deterministic_chat_summary
from .answer_cards import build_answer_cards, report_title_from_request_meta
from .chat_gate_config import get_chat_gate_config
from .auth import get_current_user
from .db import _is_mysql_conn, get_conn, table_columns
from .db_engine import IntegrityError
from .mybot_delivery import record_expert_delivery
from .points import (
    InsufficientPointsError,
    consume_points,
    ensure_points_for_run,
    http_insufficient_points_body,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/expert", tags=["expert"])

EXPERT_SKILLS = ("quotes", "watch", "stock_pick", "review")
DEFAULT_TOOL_SCOPE = list(EXPERT_SKILLS)
PARTIAL_REPORT_TITLE = "部分报告（未完成）"
PARTIAL_FINISH_REASONS = {
    "max_iter_partial",
    "wall_timeout_partial",
    "graceful_partial",
    "child_budget_partial",
    "protocol_partial",
}
IDEMPOTENCY_KEY_MAX = 128
VISIBLE_FACTS_MAX_BYTES = 4096
VISIBLE_FACTS_MAX_KEYS = 32
_MEMORY_DUMP_MARK = re.compile(
    r"以下是该\s*bot\s*的全部记忆|该\s*bot\s*的全部记忆|memory\s*dump",
    re.I,
)

_ERROR_HTTP = {
    "auth_required": 401,
    "auth_forbidden": 403,
    "bot_not_found": 404,
    "bot_disabled": 409,
    "expert_not_mounted": 409,
    "invalid_request": 400,
    "memory_dump_forbidden": 400,
    "insufficient_points": 402,
    "data_unavailable": 503,
    "upstream_timeout": 504,
    "idempotency_conflict": 409,
    "expert_internal": 500,
}

_STATUS_HTTP = {
    "running": 202,
    "succeeded": 200,
    "partial": 200,
    "failed": 500,
    "insufficient_points": 402,
    "timeout": 504,
    "cancelled": 200,
}

_SQLITE_EXPERT_CALL_DDL = """
CREATE TABLE IF NOT EXISTS expert_call (
    id               TEXT PRIMARY KEY,
    user_id          INTEGER NOT NULL,
    bot_id           INTEGER NOT NULL,
    session_id       TEXT,
    idempotency_key  TEXT NOT NULL,
    request_hash     TEXT NOT NULL,
    status           TEXT NOT NULL,
    answer_json      TEXT,
    error_json       TEXT,
    billing_json     TEXT,
    tool_trace_json  TEXT,
    request_json     TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_expert_call_bot ON expert_call(bot_id, id);
"""

_MYSQL_EXPERT_CALL_DDL = (
    "CREATE TABLE IF NOT EXISTS expert_call ("
    "id VARCHAR(64) NOT NULL, "
    "user_id BIGINT NOT NULL, "
    "bot_id BIGINT NOT NULL, "
    "session_id VARCHAR(128) NULL, "
    "idempotency_key VARCHAR(128) NOT NULL, "
    "request_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, "
    "status VARCHAR(32) NOT NULL, "
    "answer_json MEDIUMTEXT NULL, "
    "error_json TEXT NULL, "
    "billing_json TEXT NULL, "
    "tool_trace_json TEXT NULL, "
    "request_json MEDIUMTEXT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_expert_call_user_key (user_id, idempotency_key), "
    "KEY idx_expert_call_bot (bot_id, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


class ExpertCallError(Exception):
    """Pre-insert or conflict error with a stable contract code."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        extra: dict[str, Any] | None = None,
    ):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.http_status = _ERROR_HTTP.get(code, 400)
        self.extra = extra or {}

    def as_body(self) -> dict[str, Any]:
        body = {"code": self.code, "detail": self.detail}
        body.update(self.extra)
        return body


@dataclass
class ExpertCallResult:
    envelope: dict[str, Any]
    http_status: int
    replayed: bool = False


class ExpertInputIn(BaseModel):
    kind: str
    text: str | None = None
    skill: str | None = None
    skill_args: dict[str, Any] = Field(default_factory=dict)


class ExpertContextIn(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    locale: str | None = None
    visible_facts: dict[str, Any] = Field(default_factory=dict)


class ExpertCallIn(BaseModel):
    session_id: str | None = None
    idempotency_key: str | None = None
    bot_id: int | None = None
    user_id: int | None = None
    input: ExpertInputIn
    tool_scope: list[str] | None = None
    context: ExpertContextIn | None = None


def ensure_expert_call_schema(conn=None) -> None:
    """Idempotent: add ``mybot.expert_mounted`` and create ``expert_call``."""

    def apply(owned) -> None:
        cols = table_columns(owned, "mybot")
        if cols and "expert_mounted" not in cols:
            try:
                if _is_mysql_conn(owned):
                    owned.execute(
                        "ALTER TABLE `mybot` ADD COLUMN `expert_mounted` "
                        "TINYINT(1) NOT NULL DEFAULT 1"
                    )
                else:
                    owned.execute(
                        "ALTER TABLE mybot ADD COLUMN expert_mounted "
                        "INTEGER NOT NULL DEFAULT 1"
                    )
            except Exception as exc:  # noqa: BLE001 - start-up must stay up
                logger.warning("mybot.expert_mounted unavailable: %s", exc)
        cols = table_columns(owned, "expert_call")
        if not cols:
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_EXPERT_CALL_DDL)
                else:
                    owned.executescript(_SQLITE_EXPERT_CALL_DDL)
            except Exception as exc:  # noqa: BLE001 - start-up must stay up
                logger.warning("expert_call table unavailable: %s", exc)
            cols = table_columns(owned, "expert_call")
        if cols and "request_json" not in cols:
            try:
                if _is_mysql_conn(owned):
                    owned.execute(
                        "ALTER TABLE expert_call ADD COLUMN request_json MEDIUMTEXT NULL"
                    )
                else:
                    owned.execute(
                        "ALTER TABLE expert_call ADD COLUMN request_json TEXT"
                    )
            except Exception as exc:  # noqa: BLE001 - 缺列时仍可派发，只少审计旁路
                logger.warning("expert_call.request_json unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _row_get(row, key: str, default=None):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return bool(value)


def _json_dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _json_load(raw: Any) -> Any:
    if raw in (None, ""):
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _request_hash(
    *,
    kind: str,
    text: str,
    skill: str | None,
    tool_scope: list[str] | None,
    symbols: list[str],
) -> str:
    payload = {
        "kind": kind,
        "skill": skill or None,
        "symbols": list(symbols or []),
        "text": text or "",
        "tool_scope": None if tool_scope is None else list(tool_scope),
    }
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _new_call_id() -> str:
    return f"exp_{uuid.uuid4().hex}"


def _billing(*, charged: bool) -> dict[str, Any]:
    return {"surface": "expert", "gate": "entry", "charged": bool(charged)}


def _error_payload(code: str, detail: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    body = {"code": code, "detail": detail}
    if extra:
        body.update(extra)
    return body


def _envelope(
    *,
    call_id: str,
    bot_id: int,
    session_id: str | None,
    idempotency_key: str,
    status: str,
    answer: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    billing: dict[str, Any] | None = None,
    tool_trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "call_id": call_id,
        "bot_id": int(bot_id),
        "session_id": session_id,
        "idempotency_key": idempotency_key,
        "status": status,
        "answer": answer,
        "tool_trace": tool_trace,
        "error": error,
        "billing": billing or _billing(charged=False),
    }


def _row_to_envelope(row) -> dict[str, Any]:
    return _envelope(
        call_id=str(row["id"]),
        bot_id=int(row["bot_id"]),
        session_id=_row_get(row, "session_id"),
        idempotency_key=str(row["idempotency_key"]),
        status=str(row["status"]),
        answer=_json_load(_row_get(row, "answer_json")),
        error=_json_load(_row_get(row, "error_json")),
        billing=_json_load(_row_get(row, "billing_json")) or _billing(charged=False),
        tool_trace=_json_load(_row_get(row, "tool_trace_json")),
    )


def _http_status_for(envelope: dict[str, Any]) -> int:
    error = envelope.get("error") or {}
    code = str(error.get("code") or "")
    if code in _ERROR_HTTP:
        return _ERROR_HTTP[code]
    return _STATUS_HTTP.get(str(envelope.get("status") or ""), 200)


def _persist_envelope(call_id: str, envelope: dict[str, Any]) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE expert_call SET status = ?, answer_json = ?, error_json = ?, "
            "billing_json = ?, tool_trace_json = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ?",
            (
                envelope["status"],
                _json_dump(envelope.get("answer")),
                _json_dump(envelope.get("error")),
                _json_dump(envelope.get("billing")),
                _json_dump(envelope.get("tool_trace")),
                call_id,
            ),
        )


def _load_by_key(user_id: int, idempotency_key: str):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM expert_call WHERE user_id = ? AND idempotency_key = ?",
            (int(user_id), idempotency_key),
        ).fetchone()


_STORED_INPUT_CHARS = 16_000


def _stored_request_json(
    request_meta: dict[str, Any] | None,
    *,
    kind: str,
    text: str,
    skill: str | None,
) -> dict[str, Any]:
    """Audit JSON for ``expert_call.request_json``.

    Keeps caller meta (``user_text`` / ``brief_*``) and always records the
    prompt that was actually sent as ``input_text``. P4 reads this for the
    in-app peer thread. The idempotency hash stays on the full prompt; this
    copy is clipped so the column cannot grow without bound.
    """

    payload = dict(request_meta) if isinstance(request_meta, dict) else {}
    stored = text if len(text) <= _STORED_INPUT_CHARS else (text[: _STORED_INPUT_CHARS - 1] + "…")
    payload["input_text"] = stored
    nested = {"kind": kind, "text": stored}
    if skill:
        nested["skill"] = skill
    payload["input"] = nested
    return payload


def _insert_expert_call_row(
    *,
    call_id: str,
    user_id: int,
    bot_id: int,
    session_id: str | None,
    idempotency_key: str,
    request_hash: str,
    request_meta: dict[str, Any] | None,
) -> None:
    """Insert running row; persist request_json when the additive column exists."""

    with get_conn() as conn:
        cols = table_columns(conn, "expert_call")
        if "request_json" in cols and request_meta:
            conn.execute(
                "INSERT INTO expert_call "
                "(id, user_id, bot_id, session_id, idempotency_key, request_hash, "
                "status, request_json) "
                "VALUES (?, ?, ?, ?, ?, ?, 'running', ?)",
                (
                    call_id,
                    user_id,
                    bot_id,
                    session_id,
                    idempotency_key,
                    request_hash,
                    _json_dump(request_meta),
                ),
            )
            return
        conn.execute(
            "INSERT INTO expert_call "
            "(id, user_id, bot_id, session_id, idempotency_key, request_hash, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'running')",
            (call_id, user_id, bot_id, session_id, idempotency_key, request_hash),
        )


def _load_bot(user_id: int, bot_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM mybot WHERE id = ? AND user_id = ?",
            (int(bot_id), int(user_id)),
        ).fetchone()


def _validate_identity(
    *,
    user_id: int,
    bot_id: int,
    claimed_user_id: int | None,
    claimed_bot_id: int | None,
) -> None:
    if claimed_user_id is not None and int(claimed_user_id) != int(user_id):
        raise ExpertCallError("auth_forbidden", "调用方身份与凭证不一致")
    if claimed_bot_id is not None and int(claimed_bot_id) != int(bot_id):
        raise ExpertCallError("auth_forbidden", "调用方身份与凭证不一致")


def _validate_input(
    *,
    kind: str,
    text: str,
    skill: str | None,
    skill_args: dict[str, Any],
    tool_scope: list[str] | None,
    visible_facts: dict[str, Any],
) -> None:
    if kind not in {"text", "skill"}:
        raise ExpertCallError("invalid_request", "input.kind 必须是 text 或 skill")
    if kind == "text" and not text.strip():
        raise ExpertCallError("invalid_request", "input.text 不能为空")
    if kind == "skill":
        if not (skill or "").strip():
            raise ExpertCallError("invalid_request", "input.skill 不能为空")
        if skill not in EXPERT_SKILLS:
            raise ExpertCallError("invalid_request", f"未知技能: {skill}")
    if tool_scope is not None:
        unknown = [item for item in tool_scope if item not in EXPERT_SKILLS]
        if unknown:
            raise ExpertCallError("invalid_request", f"未知 tool_scope: {unknown[0]}")
        if skill and skill not in tool_scope:
            raise ExpertCallError("invalid_request", "input.skill 不在 tool_scope 内")
    _reject_memory_dump(text, skill_args, visible_facts)


def _reject_memory_dump(
    text: str,
    skill_args: dict[str, Any],
    visible_facts: dict[str, Any],
) -> None:
    blobs = [text or ""]
    if visible_facts:
        if len(visible_facts) > VISIBLE_FACTS_MAX_KEYS:
            raise ExpertCallError(
                "memory_dump_forbidden",
                "visible_facts 超出上限",
            )
        serialized = json.dumps(visible_facts, ensure_ascii=False)
        if len(serialized.encode("utf-8")) > VISIBLE_FACTS_MAX_BYTES:
            raise ExpertCallError(
                "memory_dump_forbidden",
                "visible_facts 超出上限",
            )
        blobs.append(serialized)
    if skill_args:
        blobs.append(json.dumps(skill_args, ensure_ascii=False))
    for blob in blobs:
        if _MEMORY_DUMP_MARK.search(blob or ""):
            raise ExpertCallError(
                "memory_dump_forbidden",
                "禁止把 bot 私有记忆全文交给专家",
            )


def _expert_max_iter() -> int:
    """Same resolved round budget ordinary chat uses before ``run_agent``.

    Prefer ``get_chat_gate_config().max_rounds`` (env/process > DB > default).
    Fall back to ``config.CHAT_MAX_ITER`` / ``MYFUND_CHAT_MAX_ITER`` if the
    gate snapshot cannot be read. No separate expert-only knob.
    """
    try:
        return max(1, int(get_chat_gate_config().max_rounds))
    except Exception:
        logger.warning(
            "expert max_iter gate read failed; using CHAT_MAX_ITER",
            exc_info=True,
        )
        try:
            return max(1, int(config.CHAT_MAX_ITER))
        except (TypeError, ValueError):
            return max(1, int(config.CHAT_MAX_ITER_DEFAULT))


def _answer_payload(text: str, *, request_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    report_title = report_title_from_request_meta(request_meta)
    display, cards = build_answer_cards(text, report_title=report_title)
    return {"text": display, "cards": cards}


def _event_field(event: Any, name: str) -> Any:
    if isinstance(event, dict):
        return event.get(name)
    return getattr(event, name, None)


def _is_partial_finish(result: Any) -> bool:
    reason = str(getattr(result, "finish_reason", "") or "")
    return reason in PARTIAL_FINISH_REASONS or reason.endswith("_partial")


def _has_usable_partial(result: Any) -> bool:
    if str(getattr(result, "answer", "") or "").strip():
        return True
    if any(str(item).strip() for item in (getattr(result, "tool_calls", None) or [])):
        return True
    for event in getattr(result, "events", None) or []:
        kind = _event_field(event, "kind")
        text = str(_event_field(event, "text") or "").strip()
        if kind in {"tool", "answer"} and text:
            return True
    return False


def _mark_partial_answer(text: str) -> str:
    body = str(text or "").strip()
    if not body:
        return body
    if body.lstrip().startswith(f"# {PARTIAL_REPORT_TITLE}"):
        return body
    return f"# {PARTIAL_REPORT_TITLE}\n\n{body}"


def _partial_answer_from_result(prompt: str, result: Any) -> str:
    existing = str(getattr(result, "answer", "") or "").strip()
    if existing:
        return existing
    reason = str(
        getattr(result, "error", "")
        or getattr(result, "finish_reason", "")
        or "执行未完整完成"
    )
    return build_deterministic_chat_summary(
        prompt,
        events=getattr(result, "events", None),
        tool_calls=getattr(result, "tool_calls", None),
        reason=reason,
    )


def _empty_tool_trace(
    *,
    finish_reason: str = "",
    error: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {"summary": [], "truncated": False}
    if finish_reason:
        payload["finish_reason"] = finish_reason
    if error:
        payload["error"] = str(error)[:300]
    return payload


def _tool_trace_from_result(
    result: Any,
    *,
    required: bool = False,
) -> dict[str, Any] | None:
    names = [str(item) for item in (getattr(result, "tool_calls", None) or []) if item]
    ok_by_name: dict[str, bool] = {}
    for event in getattr(result, "events", None) or []:
        if _event_field(event, "kind") != "tool":
            continue
        label = str(_event_field(event, "label") or "").strip()
        if not label:
            continue
        status = str(_event_field(event, "status") or "").lower()
        if status == "failed":
            ok_by_name[label] = False
        elif label not in ok_by_name:
            ok_by_name[label] = True
    if not names and not required:
        return None
    payload: dict[str, Any] = {
        "summary": [
            {
                "skill": None,
                "name": name,
                "ok": ok_by_name.get(name, True) if required else True,
            }
            for name in names[:20]
        ],
        "truncated": len(names) > 20,
    }
    if required:
        finish = str(getattr(result, "finish_reason", "") or "")
        if finish:
            payload["finish_reason"] = finish
        error = str(getattr(result, "error", "") or "")
        if error:
            payload["error"] = error[:300]
    return payload


def _looks_like_data_unavailable(error: str) -> bool:
    lowered = (error or "").lower()
    return "market_incomplete" in lowered or "data_unavailable" in lowered


def _notify_insufficient(user_id: int, bot_name: str, exc: InsufficientPointsError) -> None:
    try:
        from .automation_runner import notify_insufficient_points_run

        notify_insufficient_points_run(
            {"user_id": int(user_id), "name": bot_name or "专家调用", "id": None},
            None,
            exc,
        )
    except Exception:  # noqa: BLE001 - notification must not fail the gate
        logger.exception("expert insufficient-points notify failed user_id=%s", user_id)


def _charge_usage(user_id: int, call_id: str, result: Any) -> bool:
    usage = getattr(result, "usage", None) or {}
    try:
        input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        output_tokens = int(
            usage.get("output_tokens") or usage.get("completion_tokens") or 0
        )
        cached = int(usage.get("cached_input_tokens") or usage.get("cached_tokens") or 0)
    except (TypeError, ValueError):
        return False
    if input_tokens <= 0 and output_tokens <= 0:
        return False
    consume_points(
        int(user_id),
        "auto",
        input_tokens,
        output_tokens,
        ref_id=call_id,
        cached_input_tokens=cached,
        allow_overdraft=True,
    )
    return True


def _system_extra(
    *,
    visible_facts: dict[str, Any],
    extra: str | None,
) -> str:
    parts = [
        extra
        or (
            "你是挂载在 mybot 上的 myfund 综合专家。"
            "解释和盯盘，不替用户下单，不承诺收益。"
        )
    ]
    if visible_facts:
        parts.append(
            "可见事实："
            + json.dumps(visible_facts, ensure_ascii=False)[:2000]
        )
    return "\n".join(part for part in parts if part)


async def create_expert_call(
    *,
    user_id: int,
    bot_id: int,
    idempotency_key: str,
    input_kind: str,
    input_text: str = "",
    input_skill: str | None = None,
    input_skill_args: dict[str, Any] | None = None,
    tool_scope: list[str] | None = None,
    symbols: list[str] | None = None,
    visible_facts: dict[str, Any] | None = None,
    session_id: str | None = None,
    message_id: int | None = None,
    claimed_user_id: int | None = None,
    claimed_bot_id: int | None = None,
    persona: str | None = None,
    system_extra: str | None = None,
    request_meta: dict[str, Any] | None = None,
    image_paths: list[str] | None = None,
) -> ExpertCallResult:
    """Single expert door: validate, mount, idempotency, gate, then ``run_agent``."""

    ensure_expert_call_schema()
    user_id = int(user_id)
    bot_id = int(bot_id)
    key = str(idempotency_key or "").strip()
    if not key:
        raise ExpertCallError("invalid_request", "idempotency_key 不能为空")
    if len(key) > IDEMPOTENCY_KEY_MAX:
        raise ExpertCallError("invalid_request", "idempotency_key 最长 128")

    kind = str(input_kind or "").strip()
    text = str(input_text or "")
    skill = (str(input_skill).strip() if input_skill else None) or None
    skill_args = input_skill_args if isinstance(input_skill_args, dict) else {}
    facts = visible_facts if isinstance(visible_facts, dict) else {}
    symbol_list = [str(item).strip() for item in (symbols or []) if str(item).strip()]
    scope = None if tool_scope is None else [str(item) for item in tool_scope]

    _validate_identity(
        user_id=user_id,
        bot_id=bot_id,
        claimed_user_id=claimed_user_id,
        claimed_bot_id=claimed_bot_id,
    )
    _validate_input(
        kind=kind,
        text=text,
        skill=skill,
        skill_args=skill_args,
        tool_scope=scope,
        visible_facts=facts,
    )

    bot = _load_bot(user_id, bot_id)
    if bot is None:
        raise ExpertCallError("bot_not_found", "bot 不存在")
    if not _as_bool(_row_get(bot, "enabled"), True):
        raise ExpertCallError("bot_disabled", "bot 已停用")
    if not _as_bool(_row_get(bot, "expert_mounted"), True):
        raise ExpertCallError("expert_not_mounted", "未开通专家")

    request_hash = _request_hash(
        kind=kind,
        text=text,
        skill=skill,
        tool_scope=scope,
        symbols=symbol_list,
    )
    existing = _load_by_key(user_id, key)
    if existing is not None:
        if str(existing["request_hash"]) != request_hash:
            raise ExpertCallError("idempotency_conflict", "幂等键与请求内容不一致")
        envelope = _row_to_envelope(existing)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        return ExpertCallResult(
            envelope=envelope,
            http_status=_http_status_for(envelope),
            replayed=True,
        )

    call_id = _new_call_id()
    stored_request = _stored_request_json(
        request_meta,
        kind=kind,
        text=text,
        skill=skill,
    )
    try:
        _insert_expert_call_row(
            call_id=call_id,
            user_id=user_id,
            bot_id=bot_id,
            session_id=session_id,
            idempotency_key=key,
            request_hash=request_hash,
            request_meta=stored_request,
        )
    except IntegrityError:
        raced = _load_by_key(user_id, key)
        if raced is None:
            raise ExpertCallError("expert_internal", "幂等写入冲突") from None
        if str(raced["request_hash"]) != request_hash:
            raise ExpertCallError("idempotency_conflict", "幂等键与请求内容不一致")
        envelope = _row_to_envelope(raced)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        return ExpertCallResult(
            envelope=envelope,
            http_status=_http_status_for(envelope),
            replayed=True,
        )

    record_expert_delivery(
        call_id=call_id,
        direction="to",
        message_id=message_id,
        session_id=session_id,
    )

    prompt = text.strip() if kind == "text" else (skill or "skill")
    if kind == "skill" and skill_args:
        prompt = f"{skill} {json.dumps(skill_args, ensure_ascii=False)}"
    bot_persona = persona
    if bot_persona is None:
        bot_persona = str(_row_get(bot, "persona") or "").strip() or None

    try:
        ensure_points_for_run(user_id, "expert", "auto", reserve=False, ref_id=call_id)
    except InsufficientPointsError as exc:
        body = http_insufficient_points_body(exc, surface="expert")
        envelope = _envelope(
            call_id=call_id,
            bot_id=bot_id,
            session_id=session_id,
            idempotency_key=key,
            status="insufficient_points",
            error=_error_payload(
                "insufficient_points",
                str(exc),
                {
                    key_name: body[key_name]
                    for key_name in (
                        "estimated_points",
                        "balance",
                        "available",
                        "surface",
                    )
                    if key_name in body
                },
            ),
            billing=_billing(charged=False),
            tool_trace=_empty_tool_trace(finish_reason="insufficient_points"),
        )
        _persist_envelope(call_id, envelope)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        _notify_insufficient(user_id, str(_row_get(bot, "name") or ""), exc)
        return ExpertCallResult(envelope=envelope, http_status=402)

    context = {
        "user_id": user_id,
        "_user_id": user_id,
        "bot_id": bot_id,
        "_mybot_id": bot_id,
        "surface": "expert",
    }
    allowlist = [] if scope == [] else None
    try:
        from .agent_harness import (AgentExecutionMode, AgentRunIdentity, AgentRunSpec,
                                    AgentSurface, execute_async_agent_run)
        harness = await execute_async_agent_run(
            AgentRunSpec(
                identity=AgentRunIdentity.create(
                    run_id=call_id, surface=AgentSurface.EXPERT, mode=AgentExecutionMode.SINGLE,
                    role="invest", backend="auto", session_id=session_id,
                ),
                prompt=prompt,
                persona=bot_persona,
                symbols=symbol_list or None,
                context=context,
                system_extra=_system_extra(visible_facts=facts, extra=system_extra),
                max_iter=_expert_max_iter(),
                tools_allowlist=allowlist,
                image_paths=image_paths,
            ),
            run_single=run_agent,
        )
        result = harness.result
    except TimeoutError as exc:
        envelope = _envelope(
            call_id=call_id,
            bot_id=bot_id,
            session_id=session_id,
            idempotency_key=key,
            status="timeout",
            error=_error_payload("upstream_timeout", str(exc) or "专家调用超时"),
            tool_trace=_empty_tool_trace(
                finish_reason="timeout",
                error=str(exc) or "专家调用超时",
            ),
        )
        _persist_envelope(call_id, envelope)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        return ExpertCallResult(envelope=envelope, http_status=504)
    except Exception as exc:  # noqa: BLE001 - expert door must return a terminal envelope
        logger.exception("expert call failed call_id=%s", call_id)
        envelope = _envelope(
            call_id=call_id,
            bot_id=bot_id,
            session_id=session_id,
            idempotency_key=key,
            status="failed",
            error=_error_payload("expert_internal", str(exc) or "专家内部错误"),
            tool_trace=_empty_tool_trace(
                finish_reason="error",
                error=str(exc) or "专家内部错误",
            ),
        )
        _persist_envelope(call_id, envelope)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        return ExpertCallResult(envelope=envelope, http_status=500)

    answer_text = str(getattr(result, "answer", "") or "").strip()
    error_text = str(getattr(result, "error", "") or "").strip()
    charged = False
    try:
        charged = _charge_usage(user_id, call_id, result)
    except InsufficientPointsError as exc:
        logger.warning("expert consume skipped call_id=%s: %s", call_id, exc)

    if not answer_text and error_text and _has_usable_partial(result):
        answer_text = _partial_answer_from_result(prompt, result)

    failure_trace = _tool_trace_from_result(result, required=True)
    if error_text and not answer_text:
        if _looks_like_data_unavailable(error_text):
            envelope = _envelope(
                call_id=call_id,
                bot_id=bot_id,
                session_id=session_id,
                idempotency_key=key,
                status="failed",
                error=_error_payload(
                    "data_unavailable",
                    "数据未齐，可重试",
                    {"cause": error_text[:200]},
                ),
                billing=_billing(charged=charged),
                tool_trace=failure_trace,
            )
            _persist_envelope(call_id, envelope)
            _sync_expert_delivery(
                envelope,
                message_id=message_id,
                session_id=session_id,
            )
            return ExpertCallResult(envelope=envelope, http_status=503)
        envelope = _envelope(
            call_id=call_id,
            bot_id=bot_id,
            session_id=session_id,
            idempotency_key=key,
            status="failed",
            error=_error_payload("expert_internal", error_text),
            billing=_billing(charged=charged),
            tool_trace=failure_trace,
        )
        _persist_envelope(call_id, envelope)
        _sync_expert_delivery(
            envelope,
            message_id=message_id,
            session_id=session_id,
        )
        return ExpertCallResult(envelope=envelope, http_status=500)

    is_partial = bool(error_text and answer_text) or _is_partial_finish(result)
    if is_partial:
        answer_text = _mark_partial_answer(answer_text)
    status = "partial" if is_partial else "succeeded"
    envelope = _envelope(
        call_id=call_id,
        bot_id=bot_id,
        session_id=session_id,
        idempotency_key=key,
        status=status,
        answer=_answer_payload(answer_text, request_meta=stored_request),
        tool_trace=(
            _tool_trace_from_result(result, required=True)
            if is_partial
            else _tool_trace_from_result(result)
        ),
        billing=_billing(charged=charged),
    )
    _persist_envelope(call_id, envelope)
    _sync_expert_delivery(
        envelope,
        message_id=message_id,
        session_id=session_id,
    )
    return ExpertCallResult(envelope=envelope, http_status=_http_status_for(envelope))


def _sync_expert_delivery(
    envelope: dict[str, Any],
    *,
    message_id: int | None,
    session_id: str | None,
) -> None:
    """to 在 ExpertCall 插入后写；from 仅 succeeded/partial。失败只标 to=failed。"""

    call_id = str(envelope.get("call_id") or "")
    if not call_id:
        return
    env_status = str(envelope.get("status") or "")
    record_expert_delivery(
        call_id=call_id,
        direction="to",
        envelope_status=env_status,
        message_id=message_id,
        session_id=session_id,
    )
    record_expert_delivery(
        call_id=call_id,
        direction="from",
        envelope_status=env_status,
        message_id=message_id,
        session_id=session_id,
    )


def _merge_idempotency_key(body_key: str | None, header_key: str | None) -> str:
    body = str(body_key or "").strip()
    header = str(header_key or "").strip()
    if body and header and body != header:
        raise ExpertCallError("invalid_request", "Idempotency-Key 与正文不一致")
    return body or header


def _response_for(result: ExpertCallResult) -> JSONResponse:
    envelope = result.envelope
    content: dict[str, Any] = dict(envelope)
    error = envelope.get("error") or {}
    if error.get("code"):
        content.setdefault("code", error["code"])
        content.setdefault("detail", error.get("detail") or "")
        for field in ("estimated_points", "balance", "available", "surface", "cause"):
            if field in error and field not in content:
                content[field] = error[field]
    return JSONResponse(status_code=result.http_status, content=content)


@router.post("/calls")
async def post_expert_call(
    body: ExpertCallIn,
    user: dict = Depends(get_current_user),
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
):
    user_id = int(user["id"])
    try:
        key = _merge_idempotency_key(body.idempotency_key, idempotency_key_header)
        if body.bot_id is None:
            raise ExpertCallError("invalid_request", "bot_id 不能为空")
        ctx = body.context or ExpertContextIn()
        result = await create_expert_call(
            user_id=user_id,
            bot_id=int(body.bot_id),
            idempotency_key=key,
            input_kind=body.input.kind,
            input_text=body.input.text or "",
            input_skill=body.input.skill,
            input_skill_args=body.input.skill_args,
            tool_scope=body.tool_scope,
            symbols=ctx.symbols,
            visible_facts=ctx.visible_facts,
            session_id=body.session_id,
            claimed_user_id=body.user_id,
            claimed_bot_id=body.bot_id,
        )
    except ExpertCallError as exc:
        return JSONResponse(status_code=exc.http_status, content=exc.as_body())
    return _response_for(result)


@router.get("/calls/{call_id}")
def get_expert_call(call_id: str, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM expert_call WHERE id = ? AND user_id = ?",
            (str(call_id), int(user["id"])),
        ).fetchone()
    if row is None:
        return JSONResponse(
            status_code=404,
            content={"code": "bot_not_found", "detail": "调用不存在"},
        )
    envelope = _row_to_envelope(row)
    return _response_for(
        ExpertCallResult(envelope=envelope, http_status=_http_status_for(envelope))
    )
