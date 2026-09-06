"""Task-scoped report feedback and runtime preference projection.

Feedback is intentionally stored outside ``automation_task.definition``.  It is
mutable run-time guidance, not part of the versioned strategy contract.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

FEEDBACK_COMMENT_MAX_CHARS = 500
FEEDBACK_CONTEXT_MAX_CHARS = 800
FEEDBACK_CONTEXT_LIMIT = 5
FEEDBACK_RECENT_LIMIT = 20
FEEDBACK_PREFERENCE_LIMIT = 20

_SPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_PREFERENCE_SIGNAL_RE = re.compile(
    r"(?:"
    r"(?:下次|以后|后续|今后)?\s*(?:请|希望|建议)?\s*"
    r"(?:多|更|重点|优先|着重|持续|少|减少|不要|不再)\s*"
    r"(?:关注|分析|覆盖|展示|说明|提及|跟踪|突出|讨论|写)"
    r"|(?:关注重点|分析重点|报告偏好|我的偏好)\s*(?:是|为|[:：])"
    r"|(?:please\s+)?(?:focus|emphasize|prioriti[sz]e)\b"
    r")",
    re.IGNORECASE,
)


def normalize_feedback_comment(value: Any) -> str:
    return _SPACE_RE.sub(" ", str(value or "")).strip()[:FEEDBACK_COMMENT_MAX_CHARS]


def extract_feedback_preferences(comment: Any) -> list[str]:
    """Return explicit preference sentences without inventing user intent."""
    text = normalize_feedback_comment(comment)
    if not text:
        return []
    preferences: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        candidate = sentence.strip(" ，,。.；;：:")
        if not candidate or not _PREFERENCE_SIGNAL_RE.search(candidate):
            continue
        candidate = candidate[:200]
        if candidate not in preferences:
            preferences.append(candidate)
    return preferences


def _feedback_dict(row: Any) -> dict[str, Any]:
    keys = row.keys() if hasattr(row, "keys") else []
    helpful = row["helpful"] if "helpful" in keys else None
    comment = str(row["comment"] or "")
    return {
        "id": int(row["id"]),
        "task_id": int(row["task_id"]),
        "run_id": int(row["run_id"]),
        "helpful": None if helpful is None else bool(helpful),
        "comment": comment,
        "preferences": extract_feedback_preferences(comment),
        "created_at": str(row["created_at"] or ""),
    }


def _now_text() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")


def save_task_feedback(
    conn,
    *,
    task_id: int,
    run_id: int,
    user_id: int,
    helpful: bool | None,
    comment: Any,
) -> tuple[dict[str, Any], bool]:
    """Create or replace the current user's single feedback record for a run."""
    normalized = normalize_feedback_comment(comment)
    existing = conn.execute(
        "SELECT id FROM automation_task_feedback WHERE user_id = ? AND run_id = ?",
        (user_id, run_id),
    ).fetchone()
    now = _now_text()
    if existing is None:
        cur = conn.execute(
            "INSERT INTO automation_task_feedback "
            "(task_id, run_id, user_id, helpful, comment, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                task_id,
                run_id,
                user_id,
                None if helpful is None else int(helpful),
                normalized,
                now,
            ),
        )
        feedback_id = int(cur.lastrowid)
        created = True
    else:
        feedback_id = int(existing["id"])
        conn.execute(
            "UPDATE automation_task_feedback "
            "SET helpful = ?, comment = ?, created_at = ? "
            "WHERE id = ? AND user_id = ?",
            (
                None if helpful is None else int(helpful),
                normalized,
                now,
                feedback_id,
                user_id,
            ),
        )
        created = False
    row = conn.execute(
        "SELECT * FROM automation_task_feedback WHERE id = ? AND user_id = ?",
        (feedback_id, user_id),
    ).fetchone()
    return _feedback_dict(row), created


def list_task_feedback(
    conn,
    *,
    task_id: int,
    user_id: int,
    limit: int = FEEDBACK_RECENT_LIMIT,
) -> dict[str, Any]:
    """List recent feedback and aggregate all feedback for one owned task."""
    safe_limit = max(1, min(int(limit), 100))
    rows = conn.execute(
        "SELECT * FROM automation_task_feedback "
        "WHERE task_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
        (task_id, user_id, safe_limit),
    ).fetchall()
    aggregate = conn.execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN helpful = 1 THEN 1 ELSE 0 END) AS helpful_count, "
        "SUM(CASE WHEN helpful = 0 THEN 1 ELSE 0 END) AS unhelpful_count, "
        "SUM(CASE WHEN helpful IS NULL THEN 1 ELSE 0 END) AS unrated_count "
        "FROM automation_task_feedback WHERE task_id = ? AND user_id = ?",
        (task_id, user_id),
    ).fetchone()
    preference_rows = conn.execute(
        "SELECT comment FROM automation_task_feedback "
        "WHERE task_id = ? AND user_id = ? AND TRIM(comment) <> '' "
        "ORDER BY id DESC LIMIT ?",
        (task_id, user_id, FEEDBACK_PREFERENCE_LIMIT),
    ).fetchall()
    preferences: list[str] = []
    for row in preference_rows:
        for preference in extract_feedback_preferences(row["comment"]):
            if preference not in preferences:
                preferences.append(preference)

    total = int(aggregate["total"] or 0)
    helpful_count = int(aggregate["helpful_count"] or 0)
    unhelpful_count = int(aggregate["unhelpful_count"] or 0)
    rated = helpful_count + unhelpful_count
    return {
        "task_id": int(task_id),
        "recent": [_feedback_dict(row) for row in rows],
        "aggregate": {
            "total": total,
            "helpful_count": helpful_count,
            "unhelpful_count": unhelpful_count,
            "unrated_count": int(aggregate["unrated_count"] or 0),
            "helpful_rate": round(helpful_count / rated, 4) if rated else None,
        },
        "feedback_preferences": preferences,
    }


def load_task_feedback_context(
    *, task_id: Any, user_id: Any, limit: int = FEEDBACK_CONTEXT_LIMIT
) -> str:
    """Project recent feedback into a bounded, source-labelled B2 context string.

    Schema absence is tolerated during a DBA-first rolling deployment; once the
    additive migration lands, the next run starts injecting feedback.
    """
    try:
        from .db import get_conn

        with get_conn() as conn:
            rows = conn.execute(
                "SELECT run_id, helpful, comment, created_at "
                "FROM automation_task_feedback "
                "WHERE task_id = ? AND user_id = ? AND TRIM(comment) <> '' "
                "ORDER BY id DESC LIMIT ?",
                (int(task_id), int(user_id), max(1, min(int(limit), 20))),
            ).fetchall()
    except Exception:  # rolling migration compatibility; feedback is advisory
        return ""

    entries: list[str] = []
    for row in rows:
        raw = row["helpful"]
        rating = "未评分" if raw is None else ("有用" if bool(raw) else "无用")
        comment = normalize_feedback_comment(row["comment"])
        preferences = extract_feedback_preferences(comment)
        preference_note = f"；显式偏好={'；'.join(preferences)}" if preferences else ""
        entries.append(
            f"[来源：用户报告反馈；run_id={row['run_id']}；时间={row['created_at']}] "
            f"评价={rating}；原话={comment}{preference_note}"
        )
    rendered = "\n".join(entries)
    return rendered[:FEEDBACK_CONTEXT_MAX_CHARS]


def combine_feedback_context(*values: Any) -> str:
    """Merge legacy/package feedback with persisted E2 feedback, preserving order."""
    parts: list[str] = []
    for value in values:
        text = _SPACE_RE.sub(" ", str(value or "")).strip()
        if text and text not in parts:
            parts.append(text)
    return "\n".join(parts)[:FEEDBACK_CONTEXT_MAX_CHARS]
