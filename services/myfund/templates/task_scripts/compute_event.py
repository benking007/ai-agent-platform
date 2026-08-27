#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件/时间窗口判定：trigger 词表 + 可选时间窗，输出 {hit, detail}。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, time

from _common import add_common_args, emit, load_params, load_snapshot

DEFAULT_TRIGGERS = (
    "财报",
    "年报",
    "季报",
    "业绩",
    "发布会",
    "新品",
    "上市",
    "停牌",
    "复牌",
    "分红",
    "解禁",
    "回购",
    "增持",
    "减持",
)


def _flatten_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _parse_hhmm(raw: str) -> time | None:
    text = (raw or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _in_window(now: datetime, start_raw, end_raw) -> tuple[bool, str]:
    start = _parse_hhmm(str(start_raw or ""))
    end = _parse_hhmm(str(end_raw or ""))
    if start is None and end is None:
        return False, ""
    cur = now.time()
    if start and end:
        if start <= end:
            hit = start <= cur <= end
        else:
            hit = cur >= start or cur <= end
        return hit, f"时间窗 {start_raw}-{end_raw} → {'命中' if hit else '未命中'}"
    if start:
        hit = cur >= start
        return hit, f"时间窗 >={start_raw} → {'命中' if hit else '未命中'}"
    hit = cur <= end
    return hit, f"时间窗 <={end_raw} → {'命中' if hit else '未命中'}"


def _trigger_words(params: dict) -> list[str]:
    raw = params.get("trigger_words") or params.get("triggers")
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
        return parts or list(DEFAULT_TRIGGERS)
    if isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw if str(p).strip()]
        return parts or list(DEFAULT_TRIGGERS)
    event = str(params.get("event") or "").strip()
    if event:
        return [event]
    return list(DEFAULT_TRIGGERS)


def main() -> int:
    parser = argparse.ArgumentParser(description="compute event / time-window trigger")
    add_common_args(parser)
    args = parser.parse_args()
    params = load_params(args.param)
    snapshot = load_snapshot()
    print(f"compute_event task={args.task_id} date={args.date}", file=sys.stderr)

    now = datetime.now()
    details = []
    hits = []

    win_hit, win_detail = _in_window(
        now, params.get("window_start"), params.get("window_end")
    )
    if win_detail:
        hits.append(win_hit)
        details.append(win_detail)

    words = _trigger_words(params)
    haystack = _flatten_text(snapshot)
    matched = [w for w in words if w and w in haystack]
    if matched:
        hits.append(True)
        details.append("触发词命中：" + "、".join(matched))
    else:
        hits.append(False)
        details.append("触发词未命中")

    overall = any(hits)
    emit(True, data={"hit": overall, "detail": "；".join(details), "matched": matched})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
