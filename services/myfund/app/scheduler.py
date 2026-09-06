# -*- coding: utf-8 -*-
"""自动化调度：asyncio 后台循环，每 30s 扫描 enabled 任务。

无 APScheduler。存储与调度比较使用服务器本地（Asia/Shanghai），日历型任务按任务时区计算。
纯函数 next_run_for(task_row, last_run_at, now=None) 可单测。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta
from datetime import time as datetime_time
from typing import Any, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config

logger = logging.getLogger("myfund.scheduler")
_DEFAULT_TIMEZONE = "Asia/Shanghai"
_SERVER_TIMEZONE = ZoneInfo(_DEFAULT_TIMEZONE)
_breaker_fails = 0
_breaker_open_until = 0.0


def _breaker_threshold() -> int:
    return max(1, int(getattr(config, "AUTOMATION_BREAKER_FAILS", 5) or 5))


def _breaker_cooldown() -> float:
    return float(getattr(config, "AUTOMATION_BREAKER_COOLDOWN_SEC", 120) or 120)


def breaker_is_open() -> bool:
    return time.monotonic() < _breaker_open_until


def record_tick_result(result: Any) -> None:
    """连续上游失败则打开熔断，本进程跳过后续 due。"""
    global _breaker_fails, _breaker_open_until
    if not isinstance(result, dict) or result.get("skipped"):
        return
    from .automation_policy import is_upstream_error

    status = str(result.get("status") or "")
    if status == "failed" and is_upstream_error(result.get("error")):
        _breaker_fails += 1
        if _breaker_fails >= _breaker_threshold():
            _breaker_open_until = time.monotonic() + _breaker_cooldown()
            logger.warning(
                "automation upstream breaker opened fails=%s cooldown=%ss",
                _breaker_fails,
                _breaker_cooldown(),
            )
        return
    if status in ("success", "partial", "silent"):
        _breaker_fails = 0


def reset_breaker_for_tests() -> None:
    global _breaker_fails, _breaker_open_until
    _breaker_fails = 0
    _breaker_open_until = 0.0
# interval 且从未跑过：避免进程重启后全部立即 due。
_INTERVAL_NULL_LAST_COOLDOWN = timedelta(seconds=60)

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
    """简化 cron：`MM HH * * *` 或 `MM HH * * DOW`（DOW 支持列表/范围）。"""
    parts = (value or "").strip().split()
    if len(parts) != 5 or parts[2] != "*" or parts[3] != "*":
        return None
    try:
        minute = int(parts[0])
        hour = int(parts[1])
    except ValueError:
        return None
    if minute < 0 or minute > 59 or hour < 0 or hour > 23:
        return None
    dow_field = parts[4]
    if dow_field == "*":
        return minute, hour, None
    allowed: set[int] = set()
    for token in dow_field.split(","):
        token = token.strip()
        if not token or token == "*":
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                start, end = int(bounds[0]), int(bounds[1])
            except ValueError:
                return None
            if start < 0 or end > 7 or start > end:
                return None
            allowed.update(range(start, end + 1))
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


def _definition_value(task_row: Any, key: str) -> Any:
    row = _as_mapping(task_row)
    direct = row.get(key)
    if direct is not None and str(direct).strip():
        return direct
    raw = row.get("definition")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if isinstance(raw, dict):
        return raw.get(key)
    return None


def _plan_type(task_row: Any) -> str:
    return str(_definition_value(task_row, "plan_type") or "").strip().lower()


ONCE_COMPLETION_STATUSES: dict[str, frozenset[str]] = {
    "any_terminal": frozenset({"success", "partial", "silent", "failed"}),
    "success_only": frozenset({"success"}),
    "publishable": frozenset({"success", "partial"}),
}


def once_completion_policy(task_row: Any) -> str:
    """Return the stored once policy; missing/unknown legacy values keep old behavior."""
    value = str(
        _definition_value(task_row, "completion_policy") or "any_terminal"
    ).strip().lower()
    return value if value in ONCE_COMPLETION_STATUSES else "any_terminal"


def once_completion_reached(task_row: Any, terminal_status: Any) -> bool:
    """Whether a terminal result permanently completes this one-off task."""
    if _plan_type(task_row) != "once":
        return False
    status = str(terminal_status or "").strip().lower()
    if not status:
        # Old callers only supplied a terminal timestamp. Preserve that contract for
        # the default policy, while non-default policies require a known status.
        return once_completion_policy(task_row) == "any_terminal"
    return status in ONCE_COMPLETION_STATUSES[once_completion_policy(task_row)]


def _cron_dow_ok(dt: datetime, allowed: Optional[set[int]]) -> bool:
    if not allowed:
        return True
    # Python: Mon=0 … Sun=6；cron: Sun=0/7, Mon=1 … Sat=6
    cron_sun0 = (dt.weekday() + 1) % 7
    return cron_sun0 in allowed or (cron_sun0 == 0 and 7 in allowed)


def _resolve_timezone(raw: Any) -> str:
    value = str(raw).strip() if raw is not None else _DEFAULT_TIMEZONE
    value = value or _DEFAULT_TIMEZONE
    try:
        ZoneInfo(value)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return _DEFAULT_TIMEZONE
    return value


def _next_clock(
    now: datetime,
    hour: int,
    minute: int,
    last: Optional[datetime],
    dow_allowed: Optional[set[int]] = None,
    tz: str = _DEFAULT_TIMEZONE,
) -> datetime:
    task_timezone = ZoneInfo(_resolve_timezone(tz))
    local_now = now.replace(tzinfo=None).replace(tzinfo=_SERVER_TIMEZONE).astimezone(
        task_timezone
    )

    def _candidate_for(local_date):
        local_candidate = datetime.combine(
            local_date,
            datetime_time(hour, minute),
            tzinfo=task_timezone,
        )
        server_candidate = local_candidate.astimezone(_SERVER_TIMEZONE).replace(tzinfo=None)
        return local_candidate, server_candidate

    candidate_local, candidate = _candidate_for(local_now.date())

    def _advance_one_day():
        return _candidate_for(candidate_local.date() + timedelta(days=1))

    if last is not None and last >= candidate:
        candidate_local, candidate = _advance_one_day()
    guard = 0
    while not _cron_dow_ok(candidate_local, dow_allowed) or (
        last is not None and last >= candidate
    ):
        candidate_local, candidate = _advance_one_day()
        guard += 1
        if guard > 14:
            break
    return candidate


def next_run_for(
    task_row: Any,
    last_run_at: Union[str, datetime, None],
    now: Optional[datetime] = None,
    *,
    last_run_status: Optional[str] = None,
) -> Optional[datetime]:
    """计算下一次应触发的本地时刻。无法解析则返回 None（不触发）。

    daily: schedule_value='HH:MM'
    interval: '30m' / '1h' 等；无 last 则冷静期后再到期，避免重启全量触发
    cron: 'MM HH * * *' 或 'MM HH * * DOW'，按分钟匹配
    """
    row = _as_mapping(task_row)
    task_timezone = _resolve_timezone(row.get("timezone"))
    now = (now or datetime.now()).replace(tzinfo=None)
    last = parse_dt(last_run_at)
    kind = (row.get("schedule_type") or "").strip()
    value = (row.get("schedule_value") or "").strip()

    # 单次计划沿用已有存储格式；仅命中其 completion policy 后永不再 due。
    if last is not None and once_completion_reached(row, last_run_status):
        return None

    if kind == "daily":
        hm = parse_daily_hm(value)
        if hm is None:
            return None
        return _next_clock(now, hm[0], hm[1], last, tz=task_timezone)

    if kind == "interval":
        delta = parse_interval(value)
        if delta is None:
            return None
        if last is None:
            created = parse_dt(row.get("created_at"))
            if created is not None:
                candidate = created + delta
                if candidate > now:
                    return candidate
            return now + min(delta, _INTERVAL_NULL_LAST_COOLDOWN)
        return last + delta

    if kind == "cron":
        parsed = parse_cron(value)
        if parsed is None:
            return None
        minute, hour, dow = parsed
        return _next_clock(now, hour, minute, last, dow, tz=task_timezone)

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
    from .automation_runner import collect_due_tasks, run_automation_task_async
    from .build_service import expire_stale_builds

    await asyncio.to_thread(expire_stale_builds)
    if breaker_is_open():
        logger.warning("automation upstream breaker open, skip this tick")
        return
    due = await asyncio.to_thread(collect_due_tasks)
    if not due:
        return
    global_n = max(1, int(getattr(config, "AUTOMATION_TICK_CONCURRENCY", 4) or 4))
    user_n = max(1, int(getattr(config, "AUTOMATION_USER_CONCURRENCY", 2) or 2))
    sem = asyncio.Semaphore(global_n)
    user_sems: dict[int, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(user_n))

    async def _run(item: dict):
        tid = int(item["id"])
        uid = int(item.get("user_id") or 0)
        async with user_sems[uid]:
            async with sem:
                result = await run_automation_task_async(tid, "schedule")
                record_tick_result(result)
                return result

    results = await asyncio.gather(
        *[_run(item) for item in due], return_exceptions=True
    )
    for item, result in zip(due, results):
        if not isinstance(result, BaseException):
            continue
        logger.error(
            "scheduled automation raised task_id=%s error=%s",
            item.get("id"),
            result,
            exc_info=(type(result), result, result.__traceback__),
        )
