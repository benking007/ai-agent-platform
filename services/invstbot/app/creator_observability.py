"""Structured Creator quality events and seven-day aggregates."""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import config

logger = logging.getLogger(__name__)

_TZ_SH = ZoneInfo("Asia/Shanghai")
_WRITE_LOCK = threading.Lock()
_GENERIC_DIMENSION_PATTERNS = (
    re.compile(r"任务涉及的关键事实、最新变化与证据边界分别是什么"),
    re.compile(r"关于『.+』，?当前证据支持的核心结论是什么"),
)


def _safe_int(value: Any, default: int | None = None) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _nonnegative_int(value: Any) -> int:
    return max(0, _safe_int(value, 0) or 0)


def _quality_path() -> Path:
    root = Path(
        getattr(config, "OBSERVABILITY_DIR", None)
        or (config.SERVICE_DIR / "data" / "observability")
    )
    return root / "creator_quality.jsonl"


def _required_questions(draft: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(draft, Mapping):
        return []
    dimensions = draft.get("dimensions")
    required = dimensions.get("required") if isinstance(dimensions, Mapping) else []
    return [
        str(item.get("question") or "").strip()
        for item in required or []
        if isinstance(item, Mapping) and str(item.get("question") or "").strip()
    ]


def _is_generic_dimension(question: str) -> bool:
    return any(pattern.search(question) for pattern in _GENERIC_DIMENSION_PATTERNS)


def _result_quality(result: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = result if isinstance(result, Mapping) else {}
    annotated = payload.get("_creator_quality")
    if isinstance(annotated, Mapping):
        return {
            "llm_response_count": _nonnegative_int(annotated.get("llm_response_count")),
            "format_failure_count": _nonnegative_int(
                annotated.get("format_failure_count")
            ),
            "final_format_failed": bool(annotated.get("final_format_failed")),
            "retry_attempted": bool(annotated.get("retry_attempted")),
        }

    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return {
            "llm_response_count": 0,
            "format_failure_count": 0,
            "final_format_failed": False,
            "retry_attempted": False,
        }
    from .automation_creator import _strict_json_object

    _parsed, error = _strict_json_object(answer)
    failed = error is not None
    return {
        "llm_response_count": 1,
        "format_failure_count": 1 if failed else 0,
        "final_format_failed": failed,
        "retry_attempted": False,
    }


def record_creator_quality(
    *,
    result: Mapping[str, Any] | None,
    draft: Mapping[str, Any] | None,
    fallback_hit: bool,
    source: str,
    task_id: Any = None,
    user_id: Any = None,
    task_type: Any = None,
    request_ref: str = "",
    outcome: str = "completed",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append one non-blocking event for one logical Creator request."""
    stamp = now or datetime.now(_TZ_SH)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_TZ_SH)
    else:
        stamp = stamp.astimezone(_TZ_SH)
    questions = _required_questions(draft)
    result_quality = _result_quality(result)
    record = {
        "event": "creator_quality",
        "created_at": stamp.isoformat(timespec="seconds"),
        "date": stamp.date().isoformat(),
        "timezone": "Asia/Shanghai",
        "source": str(source or "unknown")[:40],
        "task_id": _safe_int(task_id),
        "user_id": _safe_int(user_id),
        "task_type": str(task_type or "")[:64] or None,
        "request_ref": str(request_ref or "")[:240],
        "outcome": str(outcome or "completed")[:80],
        "llm_call_ok": bool(result and result.get("ok")),
        **result_quality,
        "fallback_hit": bool(fallback_hit),
        "draft_available": isinstance(draft, Mapping),
        "generic_dimension_hit": any(
            _is_generic_dimension(question) for question in questions
        ),
        "required_question_count": len(questions),
        "model": str((result or {}).get("model") or "")[:120] or None,
    }
    try:
        path = _quality_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, default=str)
        with _WRITE_LOCK, path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        logger.info("creator_quality %s", line)
    except Exception:
        logger.exception(
            "write creator quality failed task_id=%s request_ref=%s",
            record["task_id"],
            record["request_ref"],
        )
    return record


def _record_date(record: Mapping[str, Any]) -> date | None:
    raw = str(record.get("date") or record.get("created_at") or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    event_count = len(records)
    output_count = sum(
        _nonnegative_int(item.get("llm_response_count")) for item in records
    )
    format_failures = sum(
        _nonnegative_int(item.get("format_failure_count")) for item in records
    )
    draft_records = [item for item in records if item.get("draft_available")]
    draft_count = len(draft_records)
    fallback_count = sum(bool(item.get("fallback_hit")) for item in records)
    generic_count = sum(
        bool(item.get("generic_dimension_hit")) for item in draft_records
    )
    required_total = sum(
        _nonnegative_int(item.get("required_question_count")) for item in draft_records
    )
    return {
        "event_count": event_count,
        "draft_count": draft_count,
        "llm_output_count": output_count,
        "format_failure_count": format_failures,
        "format_failure_rate": round(format_failures / output_count, 4)
        if output_count
        else 0.0,
        "fallback_count": fallback_count,
        "fallback_hit_rate": round(fallback_count / event_count, 4)
        if event_count
        else 0.0,
        "generic_dimension_count": generic_count,
        "generic_dimension_rate": round(generic_count / draft_count, 4)
        if draft_count
        else 0.0,
        "avg_required_question_count": round(required_total / draft_count, 2)
        if draft_count
        else 0.0,
    }


def creator_quality_summary(
    *,
    days: int = 7,
    user_id: int | None = None,
    task_type: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read JSONL and aggregate the current Shanghai calendar-day window."""
    window_days = max(1, min(int(days), 90))
    current = now or datetime.now(_TZ_SH)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_TZ_SH)
    else:
        current = current.astimezone(_TZ_SH)
    end_date = current.date()
    start_date = end_date - timedelta(days=window_days - 1)
    selected_type = str(task_type or "").strip() or None
    records: list[dict[str, Any]] = []
    try:
        with _quality_path().open("r", encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if not isinstance(item, dict) or item.get("event") != "creator_quality":
                    continue
                item_date = _record_date(item)
                if item_date is None or not start_date <= item_date <= end_date:
                    continue
                if user_id is not None and _safe_int(item.get("user_id")) != int(
                    user_id
                ):
                    continue
                if selected_type and str(item.get("task_type") or "") != selected_type:
                    continue
                records.append(item)
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("read creator quality failed path=%s", _quality_path())

    by_date: dict[str, list[dict[str, Any]]] = {}
    for item in records:
        by_date.setdefault(str(item.get("date") or ""), []).append(item)
    daily = []
    for offset in range(window_days):
        day = start_date + timedelta(days=offset)
        daily.append(
            {"date": day.isoformat(), **_aggregate(by_date.get(day.isoformat(), []))}
        )
    latest_events = [
        {
            key: item.get(key)
            for key in (
                "created_at",
                "source",
                "task_id",
                "task_type",
                "request_ref",
                "outcome",
                "format_failure_count",
                "llm_response_count",
                "fallback_hit",
                "generic_dimension_hit",
                "required_question_count",
            )
        }
        for item in records[-20:]
    ]
    return {
        "period": {
            "days": window_days,
            "timezone": "Asia/Shanghai",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        **_aggregate(records),
        "daily": daily,
        "latest_events": latest_events,
        "definitions": {
            "format_failure_rate": "TaskDraft JSON 解析失败的 LLM 输出数 / 非空 LLM 输出数",
            "fallback_hit_rate": "采用确定性 fallback 的 Creator 请求数 / Creator 请求数",
            "generic_dimension_rate": "命中万金油必答模板的成稿数 / 有 TaskDraft 成稿数",
            "avg_required_question_count": "有 TaskDraft 成稿的必答问题总数 / 成稿数",
        },
    }
