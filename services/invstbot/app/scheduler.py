"""自动化调度：asyncio 后台循环，每 30s 扫描 enabled 任务。

无 APScheduler。存储与调度比较使用 aware UTC，日历型任务按任务时区计算。
纯函数 next_run_for(task_row, last_run_at, now=None) 可单测。

``_tick`` 只扫描并把到期工作交给后台。长的 ``run_automation_task_async``
不会占住这一拍，下一拍仍按 ``SCHEDULER_INTERVAL_SEC`` 继续扫，bot 唤醒
不必等上一拍的 W6 跑完。同一 task 在跑完前不会再派一次。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as datetime_time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config
from .time_semantics import UTC, ensure_utc, parse_timestamp, utc_now

logger = logging.getLogger("myfund.scheduler")
_DEFAULT_TIMEZONE = "Asia/Shanghai"
_SERVER_TIMEZONE = ZoneInfo(_DEFAULT_TIMEZONE)
_SUCCESS_STATUSES = frozenset({"success", "partial", "silent", "completed"})
_breaker_fails: dict[int, int] = defaultdict(int)
_breaker_open_until: dict[int, float] = defaultdict(float)


def _breaker_threshold() -> int:
    return max(1, int(getattr(config, "AUTOMATION_BREAKER_FAILS", 5) or 5))


def _breaker_cooldown() -> float:
    return float(getattr(config, "AUTOMATION_BREAKER_COOLDOWN_SEC", 120) or 120)


def _breaker_user_id(user_id: Any = None, result: Any = None) -> int:
    if user_id is not None:
        return int(user_id)
    if isinstance(result, dict) and result.get("user_id") is not None:
        return int(result["user_id"])
    return 0


def breaker_is_open(user_id: Any = None) -> bool:
    """仅在熔断曾打开且冷却到期时清零；未达阈值的失败计数必须保留。"""
    uid = _breaker_user_id(user_id)
    until = _breaker_open_until.get(uid, 0.0)
    if until and time.monotonic() >= until:
        _breaker_fails[uid] = 0
        _breaker_open_until[uid] = 0.0
        return False
    return bool(until) and time.monotonic() < until


def record_tick_result(result: Any, user_id: Any = None) -> None:
    """按用户隔离上游失败熔断；工作流 ``completed`` / 库内 success 都会复位。"""
    if not isinstance(result, dict) or result.get("skipped"):
        return
    from .automation_policy import is_upstream_error

    uid = _breaker_user_id(user_id, result)
    status = str(result.get("status") or "")
    storage_status = str(result.get("storage_status") or "")
    if status == "failed" and is_upstream_error(result.get("error")):
        _breaker_fails[uid] += 1
        if _breaker_fails[uid] >= _breaker_threshold():
            _breaker_open_until[uid] = time.monotonic() + _breaker_cooldown()
            logger.warning(
                "automation upstream breaker opened user_id=%s fails=%s cooldown=%ss",
                uid,
                _breaker_fails[uid],
                _breaker_cooldown(),
            )
        return
    if status in _SUCCESS_STATUSES or storage_status == "success":
        _breaker_fails[uid] = 0
        _breaker_open_until[uid] = 0.0


def reset_breaker_for_tests() -> None:
    _breaker_fails.clear()
    _breaker_open_until.clear()


# 跨拍保留：长任务还在跑时，下一拍扫描不能把同一槽位再派一次。
_inflight_lock = threading.Lock()
_inflight_task_ids: set[int] = set()
_dispatch_tasks: set[asyncio.Task[Any]] = set()
_watch_task: asyncio.Task[Any] | None = None


class _TickLimits:
    """同一事件循环上共享的并发闸门。每拍新建会让限流失效。"""

    __slots__ = ("due", "watch", "users", "due_n", "watch_n", "user_n")

    def __init__(self, due_n: int, watch_n: int, user_n: int) -> None:
        self.due_n = due_n
        self.watch_n = watch_n
        self.user_n = user_n
        self.due = asyncio.Semaphore(due_n)
        self.watch = asyncio.Semaphore(watch_n)
        self.users: dict[int, asyncio.Semaphore] = {}

    def user(self, user_id: int) -> asyncio.Semaphore:
        sem = self.users.get(user_id)
        if sem is None:
            sem = asyncio.Semaphore(self.user_n)
            self.users[user_id] = sem
        return sem


class _UserSemAdapter:
    """给 ``poll_watches`` 的 ``user_semaphores[uid]`` 下标用。"""

    def __init__(self, limits: _TickLimits) -> None:
        self._limits = limits

    def __getitem__(self, user_id: int) -> asyncio.Semaphore:
        return self._limits.user(int(user_id))


def _tick_limits() -> _TickLimits:
    due_n = max(1, int(getattr(config, "AUTOMATION_TICK_CONCURRENCY", 4) or 4))
    watch_n = max(1, int(getattr(config, "AUTOMATION_WATCH_CONCURRENCY", 4) or 4))
    user_n = max(1, int(getattr(config, "AUTOMATION_USER_CONCURRENCY", 2) or 2))
    loop = asyncio.get_running_loop()
    limits = getattr(loop, "_myfund_tick_limits", None)
    if (
        isinstance(limits, _TickLimits)
        and limits.due_n == due_n
        and limits.watch_n == watch_n
        and limits.user_n == user_n
    ):
        return limits
    limits = _TickLimits(due_n, watch_n, user_n)
    setattr(loop, "_myfund_tick_limits", limits)
    return limits


def _claim_due_slot(task_id: int) -> bool:
    with _inflight_lock:
        if task_id in _inflight_task_ids:
            return False
        _inflight_task_ids.add(task_id)
        return True


def _release_due_slot(task_id: int) -> None:
    with _inflight_lock:
        _inflight_task_ids.discard(task_id)


def _track_dispatch(task: asyncio.Task[Any]) -> None:
    _dispatch_tasks.add(task)

    def _done(done: asyncio.Task[Any]) -> None:
        global _watch_task
        _dispatch_tasks.discard(done)
        if _watch_task is done:
            _watch_task = None

    task.add_done_callback(_done)


async def join_scheduler_dispatches() -> None:
    """测试用：等这一循环里 ``_tick`` 丢出的后台任务结束。

    生产 ``scheduler_loop`` 不调用它。扫描本身不再等待长任务。
    """
    loop = asyncio.get_running_loop()
    while True:
        pending = [
            task
            for task in list(_dispatch_tasks)
            if task.get_loop() is loop and not task.done()
        ]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


def reset_scheduler_dispatch_for_tests() -> None:
    """清掉测试残留的在途槽位。不取消仍在跑的协程。"""
    global _watch_task
    with _inflight_lock:
        _inflight_task_ids.clear()
    _dispatch_tasks.clear()
    _watch_task = None


def _watch_scan_running() -> bool:
    task = _watch_task
    if task is None or task.done():
        return False
    try:
        return task.get_loop() is asyncio.get_running_loop()
    except RuntimeError:
        return False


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
        return {k: task_row[k] for k in task_row.keys()}  # noqa: SIM118 - sqlite Row membership requires keys()
    return {}


def parse_dt(
    raw: str | datetime | None,
    *,
    naive_timezone=UTC,
) -> datetime | None:
    """Parse stored timestamps as aware UTC; offsets are converted, never dropped."""
    return parse_timestamp(raw, naive_timezone=naive_timezone)


def parse_interval(value: str) -> timedelta | None:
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


def parse_daily_hm(value: str) -> tuple[int, int] | None:
    match = _DAILY_RE.match((value or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


@dataclass(frozen=True)
class CronExpression:
    """Validated numeric five-field cron subset (lists, ranges and steps)."""

    minutes: frozenset[int]
    hours: frozenset[int]
    days_of_month: frozenset[int]
    months: frozenset[int]
    days_of_week: frozenset[int]
    dom_restricted: bool
    dow_restricted: bool


_CRON_FIELD_SPECS = (
    ("分钟", 0, 59, False),
    ("小时", 0, 23, False),
    ("日期", 1, 31, False),
    ("月份", 1, 12, False),
    ("星期", 0, 7, True),
)


def _cron_int(raw: str, *, label: str, minimum: int, maximum: int) -> int:
    if not raw.isdecimal():
        raise ValueError(f"{label}必须是 {minimum}-{maximum} 的整数")
    value = int(raw)
    if value < minimum or value > maximum:
        raise ValueError(f"{label}超出范围 {minimum}-{maximum}: {value}")
    return value


def _parse_cron_field(
    raw: str,
    *,
    label: str,
    minimum: int,
    maximum: int,
    sunday_alias: bool = False,
) -> frozenset[int]:
    text = str(raw or "").strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    values: set[int] = set()
    for token in text.split(","):
        token = token.strip()
        if not token:
            raise ValueError(f"{label}列表包含空项")
        if token.count("/") > 1:
            raise ValueError(f"{label}步长格式非法: {token}")
        base, separator, step_raw = token.partition("/")
        step = 1
        if separator:
            if not step_raw.isdecimal() or int(step_raw) <= 0:
                raise ValueError(f"{label}步长必须是正整数: {token}")
            step = int(step_raw)
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            if base.count("-") != 1:
                raise ValueError(f"{label}范围格式非法: {token}")
            start_raw, end_raw = base.split("-", 1)
            start = _cron_int(start_raw, label=label, minimum=minimum, maximum=maximum)
            end = _cron_int(end_raw, label=label, minimum=minimum, maximum=maximum)
            if start > end:
                raise ValueError(f"{label}范围起点不得大于终点: {token}")
        else:
            start = _cron_int(base, label=label, minimum=minimum, maximum=maximum)
            end = maximum if separator else start
        values.update(range(start, end + 1, step))
    if sunday_alias and 7 in values:
        values.discard(7)
        values.add(0)
    if not values:
        raise ValueError(f"{label}没有可触发值")
    return frozenset(values)


def _cron_date_matches(expression: CronExpression, candidate: datetime) -> bool:
    if candidate.month not in expression.months:
        return False
    dom_matches = candidate.day in expression.days_of_month
    cron_dow = (candidate.weekday() + 1) % 7
    dow_matches = cron_dow in expression.days_of_week
    if expression.dom_restricted and expression.dow_restricted:
        return dom_matches and dow_matches
    if expression.dom_restricted:
        return dom_matches
    if expression.dow_restricted:
        return dow_matches
    return True


def _cron_has_possible_date(expression: CronExpression) -> bool:
    """Validate calendar combinations across one Gregorian 400-year cycle."""
    for year in range(2000, 2400):
        for month in sorted(expression.months):
            for day in sorted(expression.days_of_month):
                try:
                    candidate = datetime(year, month, day)  # noqa: DTZ001 - calendar-only candidate; timezone is applied by the caller
                except ValueError:
                    continue
                if _cron_date_matches(expression, candidate):
                    return True
    return False


def parse_cron(value: str, *, raise_on_error: bool = False) -> CronExpression | None:
    """Parse a numeric five-field cron subset; return None for invalid input."""
    try:
        parts = (value or "").strip().split()
        if len(parts) != 5:
            raise ValueError("cron 必须恰好包含 5 段：分 时 日 月 星期")
        parsed = [
            _parse_cron_field(
                raw,
                label=label,
                minimum=minimum,
                maximum=maximum,
                sunday_alias=sunday_alias,
            )
            for raw, (label, minimum, maximum, sunday_alias) in zip(
                parts, _CRON_FIELD_SPECS
            )
        ]
        expression = CronExpression(
            minutes=parsed[0],
            hours=parsed[1],
            days_of_month=parsed[2],
            months=parsed[3],
            days_of_week=parsed[4],
            dom_restricted=parts[2] != "*",
            dow_restricted=parts[4] != "*",
        )
        if not _cron_has_possible_date(expression):
            raise ValueError("cron 的日期、月份与星期组合永远不会触发")
        return expression
    except ValueError:
        if raise_on_error:
            raise
        return None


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
    value = str(_definition_value(task_row, "plan_type") or "").strip().lower()
    return value if value in {"repeat", "once", "manual"} else "repeat"


ONCE_COMPLETION_STATUSES: dict[str, frozenset[str]] = {
    "any_terminal": frozenset({"success", "partial", "silent", "failed", "no_hit"}),
    "success_only": frozenset({"success"}),
    "publishable": frozenset({"success", "partial"}),
}


def once_completion_policy(task_row: Any) -> str:
    """Return the stored once policy; missing/unknown legacy values keep old behavior."""
    value = (
        str(_definition_value(task_row, "completion_policy") or "any_terminal")
        .strip()
        .lower()
    )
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
    last: datetime | None,
    tz: str = _DEFAULT_TIMEZONE,
) -> datetime:
    task_timezone = ZoneInfo(_resolve_timezone(tz))
    local_now = ensure_utc(now).astimezone(task_timezone)

    def _candidate_for(local_date):
        local_candidate = datetime.combine(
            local_date,
            datetime_time(hour, minute),
            tzinfo=task_timezone,
        )
        utc_candidate = local_candidate.astimezone(UTC)
        return local_candidate, utc_candidate

    candidate_local, candidate = _candidate_for(local_now.date())

    def _advance_one_day():
        return _candidate_for(candidate_local.date() + timedelta(days=1))

    if last is not None and last >= candidate:
        candidate_local, candidate = _advance_one_day()
    while last is not None and last >= candidate:
        candidate_local, candidate = _advance_one_day()
    return candidate


def _next_cron(
    now: datetime,
    last: datetime | None,
    expression: CronExpression,
    *,
    tz: str = _DEFAULT_TIMEZONE,
) -> datetime | None:
    task_timezone = ZoneInfo(_resolve_timezone(tz))
    local_now = ensure_utc(now).astimezone(task_timezone)
    start_date = local_now.date()
    # A Gregorian calendar repeats every 400 years. Parser validation guarantees
    # at least one match within such a cycle, including Feb-29 + DOW conjunctions.
    for year in range(start_date.year, start_date.year + 401):
        for month in sorted(expression.months):
            if year == start_date.year and month < start_date.month:
                continue
            for day in sorted(expression.days_of_month):
                try:
                    candidate_date = datetime(year, month, day)  # noqa: DTZ001 - calendar-only candidate; timezone is applied by the caller
                except ValueError:
                    continue
                if candidate_date.date() < start_date:
                    continue
                if not _cron_date_matches(expression, candidate_date):
                    continue
                for hour in sorted(expression.hours):
                    for minute in sorted(expression.minutes):
                        local_candidate = datetime(
                            year,
                            month,
                            day,
                            hour,
                            minute,
                            tzinfo=task_timezone,
                        )
                        utc_candidate = local_candidate.astimezone(UTC)
                        if last is None or last < utc_candidate:
                            return utc_candidate
    return None


def next_run_for(
    task_row: Any,
    last_run_at: str | datetime | None,
    now: datetime | None = None,
    *,
    last_run_status: str | None = None,
) -> datetime | None:
    """计算下一次应触发的 aware UTC 时刻。无法解析则返回 None（不触发）。

    daily: schedule_value='HH:MM'
    interval: '30m' / '1h' 等；无 last 则冷静期后再到期，避免重启全量触发
    cron: 数字五段式，支持每段的通配、列表、范围与步长；DOM+DOW 为 AND
    """
    row = _as_mapping(task_row)
    if _plan_type(row) == "manual" or row.get("schedule_type") == "none":
        return None
    task_timezone = _resolve_timezone(row.get("timezone"))
    # Naive ``now`` is accepted only for the old in-process call contract and
    # means the former server timezone, including its peer inputs and return
    # value. The scheduler supplies aware UTC, so DB values use the UTC contract.
    current = now or utc_now()
    legacy_naive_boundary = now is not None and now.tzinfo is None
    source_timezone = _SERVER_TIMEZONE if legacy_naive_boundary else UTC
    now = ensure_utc(current, naive_timezone=_SERVER_TIMEZONE)
    last = parse_dt(last_run_at, naive_timezone=source_timezone)
    kind = (row.get("schedule_type") or "").strip()
    value = (row.get("schedule_value") or "").strip()

    def boundary_result(value: datetime | None) -> datetime | None:
        if value is None or not legacy_naive_boundary:
            return value
        return value.astimezone(_SERVER_TIMEZONE).replace(tzinfo=None)

    # 单次计划沿用已有存储格式；仅命中其 completion policy 后永不再 due。
    if last is not None and once_completion_reached(row, last_run_status):
        return None

    if kind == "daily":
        hm = parse_daily_hm(value)
        if hm is None:
            return None
        return boundary_result(_next_clock(now, hm[0], hm[1], last, tz=task_timezone))

    if kind == "interval":
        delta = parse_interval(value)
        if delta is None:
            return None
        if last is None:
            created = parse_dt(row.get("created_at"), naive_timezone=source_timezone)
            if created is not None:
                candidate = created + delta
                if candidate > now:
                    return boundary_result(candidate)
            return boundary_result(now + min(delta, _INTERVAL_NULL_LAST_COOLDOWN))
        return boundary_result(last + delta)

    if kind == "cron":
        parsed = parse_cron(value)
        if parsed is None:
            return None
        return boundary_result(_next_cron(now, last, parsed, tz=task_timezone))

    return None


def _bot_task_uses_workflow(item: dict) -> bool:
    """Use the saved graph even when the due row predates the editor save."""
    if not item.get("bot_id"):
        return False
    from .db import get_conn
    from .workflow_sentinels import workflow_graph

    with get_conn() as conn:
        row = conn.execute(
            "SELECT task_type, definition FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(item["id"]), int(item.get("user_id") or 0), int(item["bot_id"])),
        ).fetchone()
    return bool(row is not None and (row["task_type"] == "workflow" or workflow_graph(row["definition"]) is not None))


async def dispatch_due_task(item: dict) -> dict:
    """带 bot_id 的到期任务唤醒该 bot；其余仍走自动化执行。"""
    bot_id = item.get("bot_id")
    task_id = int(item["id"])
    user_id = int(item.get("user_id") or 0)
    workflow = _bot_task_uses_workflow(item)
    if bot_id and not workflow:
        from .mybot_wake import wake_scheduled_bot

        return await wake_scheduled_bot(
            user_id=user_id,
            bot_id=int(bot_id),
            task_id=task_id,
        )
    if bot_id:
        from .db import get_conn
        with get_conn() as conn:
            bot = conn.execute("SELECT enabled FROM mybot WHERE id = ? AND user_id = ?", (int(bot_id), user_id)).fetchone()
        if bot is None or not bot["enabled"]:
            return {"skipped": True, "reason": "bot_disabled" if bot else "missing", "user_id": user_id}
    from .automation_runner import run_automation_task_async

    return await run_automation_task_async(task_id, "schedule")


async def scheduler_loop() -> None:
    """lifespan 后台任务：先睡一拍再扫，避免 TestClient 启动瞬间误触发。

    睡眠只发生在两拍扫描之间。``_tick`` 返回后长任务仍可在后台跑，
    下一拍不用等它结束。
    """
    interval = max(5, int(getattr(config, "SCHEDULER_INTERVAL_SEC", 30)))
    while True:
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:  # noqa: TRY203 - explicit cancellation propagation
            raise
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("scheduler tick failed")


def _spawn_due(item: dict, limits: _TickLimits) -> None:
    """派发一条到期任务后立即返回。自动化占并发槽；bot 唤醒不排在长任务后面。"""
    tid = int(item["id"])
    uid = int(item.get("user_id") or 0)
    if not _claim_due_slot(tid):
        logger.debug("scheduler due still running task_id=%s", tid)
        return
    if breaker_is_open(uid):
        _release_due_slot(tid)
        logger.warning(
            "automation upstream breaker open user_id=%s, skip due task_id=%s",
            uid,
            tid,
        )
        return

    async def _job() -> None:
        try:
            # bot 唤醒自己会很快返回（真正的 mybot_run 另有后台任务），
            # 不能和 W6 抢同一把并发锁，否则长任务会把短提醒饿死。
            if item.get("bot_id") and not _bot_task_uses_workflow(item):
                result = await dispatch_due_task(item)
                record_tick_result(result, user_id=uid)
                return
            async with limits.user(uid), limits.due:
                if breaker_is_open(uid):
                    logger.warning(
                        "automation upstream breaker open user_id=%s, skip due task_id=%s",
                        uid,
                        tid,
                    )
                    return
                result = await dispatch_due_task(item)
                record_tick_result(result, user_id=uid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "scheduled automation raised task_id=%s error=%s",
                tid,
                exc,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
        finally:
            _release_due_slot(tid)

    try:
        from .background_tasks import spawn_background_task

        task = spawn_background_task(_job(), name=f"scheduler-due-{tid}")
    except Exception:
        _release_due_slot(tid)
        raise
    _track_dispatch(task)


def _spawn_watch_scan(limits: _TickLimits) -> None:
    """盯盘扫描也丢到后台。上一轮还在跑时不叠第二轮。"""
    global _watch_task
    if _watch_scan_running():
        return
    from .workflow_signals import poll_watches

    async def _job() -> None:
        try:
            await poll_watches(
                semaphore=limits.watch,
                user_semaphores=_UserSemAdapter(limits),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("workflow watch scan failed: %s", exc)

    from .background_tasks import spawn_background_task

    _watch_task = spawn_background_task(_job(), name="scheduler-watch-scan")
    _track_dispatch(_watch_task)


async def _tick() -> None:
    from .automation_runner import collect_due_tasks, sweep_dead_automation_runs
    from .build_service import expire_stale_builds

    await asyncio.to_thread(sweep_dead_automation_runs)
    await asyncio.to_thread(expire_stale_builds)
    due = await asyncio.to_thread(collect_due_tasks)
    limits = _tick_limits()
    for item in due:
        _spawn_due(item, limits)
    _spawn_watch_scan(limits)
