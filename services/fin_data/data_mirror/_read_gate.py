"""Five-open-day gate for quote/daily shadow audits.

``day_ok`` uses the blocking columns written by ``compare_rows``: same-day
missing rows and same-day value diffs. Historical gaps and ``canonical_only``
(holes in the old mirror table) are reported and do not reset the streak.

There is no separate ``day_ok`` column. ``missing_in_canonical`` and
``value_diff`` on ``shadow_read_audit`` are already the same-day counts.
"""

from __future__ import annotations

import json
from typing import Any


def _compact_day(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return digits[:8]


def audit_day_key(row: dict[str, Any]) -> str:
    """Group audits by the request window end, else the audit timestamp."""
    day = _compact_day(row.get("window_end"))
    if len(day) == 8:
        return day
    return _compact_day(row.get("created_at"))


def judgment_field(row: dict[str, Any], field: str) -> int:
    samples = row.get("samples")
    if samples is None:
        samples = row.get("samples_json")
    if isinstance(samples, str):
        try:
            samples = json.loads(samples)
        except (TypeError, ValueError):
            return 0
    if (
        isinstance(samples, list)
        and samples
        and isinstance(samples[0], dict)
        and samples[0].get("kind") == "judgment"
    ):
        try:
            return int(samples[0].get(field) or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def row_day_ok(row: dict[str, Any]) -> bool:
    """True only for a completed same-day match.

    ``ERROR``, ``DIFF`` and ``INCOMPLETE`` fail. ``PASS`` and ``EMPTY`` pass
    when the blocking columns are zero. Historical counts in the judgment
    sample are ignored.
    """
    status = str(row.get("status") or "")
    if status not in {"PASS", "EMPTY"}:
        return False
    if int(row.get("missing_in_canonical") or 0):
        return False
    if int(row.get("value_diff") or 0):
        return False
    return True


def summarize_audits(
    rows: list[dict[str, Any]],
    *,
    mirror_only_by_day: dict[str, int] | None = None,
    required: int = 5,
) -> dict[str, Any]:
    """Newest-first streak. The first day that is not ``day_ok`` stops it.

    When ``mirror_only_by_day`` is supplied, a day counts only if that map
    has the compact date and the value is 0. Days absent from the map are
    not ``day_ok``. Omit the map to judge the audit columns alone.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(audit_day_key(row), []).append(row)

    mirror_compact: dict[str, int] | None = None
    if mirror_only_by_day is not None:
        mirror_compact = {_compact_day(key): int(value) for key, value in mirror_only_by_day.items()}

    days: list[dict[str, Any]] = []
    for day in sorted(grouped, reverse=True):
        audits = grouped[day]
        ok = bool(audits) and all(row_day_ok(item) for item in audits)
        mirror_only: int | None = None
        if mirror_compact is not None:
            if day not in mirror_compact:
                ok = False
            else:
                mirror_only = mirror_compact[day]
                if mirror_only:
                    ok = False
        days.append({
            "day": day,
            "day_ok": ok,
            "audits": len(audits),
            "historical_missing": sum(judgment_field(item, "historical_missing") for item in audits),
            "historical_value_diff": sum(
                judgment_field(item, "historical_value_diff") for item in audits
            ),
            "canonical_only": sum(int(item.get("canonical_only") or 0) for item in audits),
            "mirror_only": mirror_only,
        })

    streak = 0
    for item in days:
        if not item["day_ok"]:
            break
        streak += 1
    return {
        "required": required,
        "streak": streak,
        "ready": streak >= required and required > 0,
        "days": days,
    }


def format_cutover_summary(summary: dict[str, Any]) -> str:
    """Operator / mail text. Historical gaps and mirror holes do not count."""
    lines = [
        f"quote/daily day_ok streak {summary['streak']}/{summary['required']}",
        "historical_missing 与 canonical_only（旧 mirror 空洞）只报告，不计入 streak。",
        "当日 missing_in_canonical、当日 value_diff、以及 mirror_only>0 会打断 streak。",
    ]
    for item in summary.get("days") or []:
        mirror = "-" if item.get("mirror_only") is None else str(item["mirror_only"])
        lines.append(
            f"{item['day']} day_ok={1 if item['day_ok'] else 0} "
            f"audits={item['audits']} historical_missing={item['historical_missing']} "
            f"historical_value_diff={item['historical_value_diff']} "
            f"canonical_only={item['canonical_only']} mirror_only={mirror}"
        )
    if not summary.get("days"):
        lines.append("没有可判定的 shadow 审计。")
    return "\n".join(lines)
