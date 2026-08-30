# -*- coding: utf-8 -*-
"""自动化调度：asyncio 后台循环，每 30s 扫描 enabled 任务。

无 APScheduler。时区按服务器本地（Asia/Shanghai）。
纯函数 next_run_for(task_row, last_run_at, now=None) 可单测。
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Optional, Union

from . import config

logger = logging.getLogger("myfund.scheduler")

_INTERVAL_RE = re.compile(
    r"^(\d+)\s*(s|sec|secs|m|min|mins|h|hr|hrs|d|day|days)$",
    re.IGNORECASE,
)
_DAILY_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _as_mapping(task_row: Any) -> dict:
    if isinstance(task_row, dict):
        return task_row
    if hasattr(task_row, "keys"):
        return {k: task_row[k] for k in task_row.keys()}
    return {}


def parse_dt(raw: Union[str, datetime, None]) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None)
    text = str(raw).strip()
    if not text:
        return None
    text = text.replace("T", " ").replace("Z", "")
    if "+" in text[10:]:
        text = text.split("+", 1)[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text[:26], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def parse_interval(value: str) -> Optional[timedelta]:
    if not value:
        return None
    match = _INTERVAL_RE.match(value.strip())
    if not match:
        return None
    n = int(match.group(1))
    unit = match.group(2).lower()
    if unit in {"s", "sec", "secs"}:
        return timedelta(seconds=n)
    if unit in {"m", "min", "mins"}:
        return timedelta(minutes=n)
    if unit in {"h", "hr", "hrs"}:
        return timedelta(hours=n)
    return timedelta(days=n)


def parse_daily_hm(value: str) -> Optional[tuple[int, int]]:
    match = _DAILY_RE.match((value or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def parse_cron(value: str) -> Optional[tuple[int, int, Optional[set[int]]]]:
    """简化 cron：`MM HH * * *` 或 `MM HH * * DOW`（DOW 支持 0-7，0/7=周日）。"""
    parts = (value or "").strip().split()
    if len(parts) < 5:
        return None
    try:
        minute = int(parts[0])
        hour = int(parts[1])
    except ValueError:
        return None
    if minute > 59 or hour > 23:
        return None
    dow_field = parts[4]
    if dow_field == "*":
        return minute, hour, None
    allowed: set[int] = set()
    for token in dow_field.split(","):
        token = token.strip()
        if not token or token == "*":
            continue
        try:
            n = int(token)
        except ValueError:
            return None
        if n < 0 or n > 7:
            return None
        allowed.add(n)
    if not allowed:
        return None
    return minute, hour, allowed


def _cron_dow_ok(dt: datetime, allowed: Optional[set[int]]) -> bool:
    if not allowed:
        return True
    # Python: Mon=0 … Sun=6；cron: Sun=0/7, Mon=1 … Sat=6
    cron_sun0 = (dt.weekday() + 1) % 7
    return cron_sun0 in allowed or (cron_sun0 == 0 and 7 in allowed)


def _next_clock(
    now: datetime,
    hour: int,
    minute: int,
    last: Optional[datetime],
    dow_allowed: Optional[set[int]] = None,
) -> datetime:
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if last is not None and last >= candidate:
        candidate = candidate + timedelta(days=1)
    guard = 0
    while not _cron_dow_ok(candidate, dow_allowed) or (
        last is not None and last >= candidate
    ):
        candidate = candidate + timedelta(days=1)
        guard += 1
        if guard > 14:
            break
    return candidate


def next_run_for(
    task_row: Any,
    last_run_at: Union[str, datetime, None],
    now: Optional[datetime] = None,
) -> Optional[datetime]:
    """计算下一次应触发的本地时刻。无法解析则返回 None（不触发）。

    daily: schedule_value='HH:MM'
    interval: '30m' / '1h' 等；无 last 则立即到期（返回 now）
    cron: 'MM HH * * *' 或 'MM HH * * DOW'，按分钟匹配
    """
    now = (now or datetime.now()).replace(tzinfo=None)
    last = parse_dt(last_run_at)
    row = _as_mapping(task_row)
    kind = (row.get("schedule_type") or "").strip()
    value = (row.get("schedule_value") or "").strip()

    if kind == "daily":
        hm = parse_daily_hm(value)
        if hm is None:
            return None
        return _next_clock(now, hm[0], hm[1], last)

    if kind == "interval":
        delta = parse_interval(value)
        if delta is None:
            return None
        if last is None:
            return now
        return last + delta

    if kind == "cron":
        parsed = parse_cron(value)
        if parsed is None:
            return None
        minute, hour, dow = parsed
        return _next_clock(now, hour, minute, last, dow)

    return None


async def scheduler_loop() -> None:
    """lifespan 后台任务：先睡一拍再扫，避免 TestClient 启动瞬间误触发。"""
    interval = max(5, int(getattr(config, "SCHEDULER_INTERVAL_SEC", 30)))
    while True:
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("scheduler tick failed")


async def _tick() -> None:
    from .automation_runner import collect_due_task_ids, run_automation_task
    from .build_service import expire_stale_builds

    await asyncio.to_thread(expire_stale_builds)
    due = await asyncio.to_thread(collect_due_task_ids)
    if not due:
        return
    sem = asyncio.Semaphore(4)

    async def _run(tid: int):
        async with sem:
            return await asyncio.to_thread(run_automation_task, tid, "schedule")

    await asyncio.gather(*[_run(tid) for tid in due], return_exceptions=True)
