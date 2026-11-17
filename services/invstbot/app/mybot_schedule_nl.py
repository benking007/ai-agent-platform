# -*- coding: utf-8 -*-
"""自然语言 → cron。管理页和 create_bot_schedule 工具共用。

重复任务用五段 cron（每天 / 工作日 / 每周 / 小时间隔）。
今天、明天、后天，或带「一次」的钟点，落成只触发一个日期的 cron，
plan_type=once。到点成功唤醒后由 mybot_wake 删除任务行。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .scheduler import parse_cron
from .time_semantics import UTC

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_CN_DIGIT = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_DOW = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "日": 0,
    "天": 0,
}
_CLOCK_RE = re.compile(
    r"(?P<hour>[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})"
    r"\s*点(?:\s*(?P<half>半)|\s*(?P<minute>[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})\s*分)?"
)
_HM_RE = re.compile(r"(?P<hour>[0-9]{1,2})\s*[:：]\s*(?P<minute>[0-9]{2})")
_CRON_RE = re.compile(r"^[0-9*/,\-]+(?:\s+[0-9*/,\-]+){4}$")
_SYMBOL_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")


class ScheduleParseError(ValueError):
    """用户这句话转不成可执行的 cron。"""


def parse_schedule_nl(text: str, *, now: datetime | None = None) -> dict:
    """返回 schedule_type=cron 的字段。失败抛 ScheduleParseError。"""
    raw = re.sub(r"\s+", " ", str(text or "").replace("：", ":")).strip()
    if not raw:
        raise ScheduleParseError("请写一句定时，例如「每个工作日早上 9 点」")
    local_now = _as_shanghai(now)
    if _CRON_RE.match(raw) and parse_cron(raw) is not None:
        plan = "once" if _wants_once(raw) else "repeat"
        return _payload(raw, raw, plan=plan, prompt=raw)
    interval = _interval_cron(raw)
    if interval is not None:
        return _payload(raw, interval, plan="repeat", prompt=raw)

    clock = _clock(raw)
    if clock is None:
        raise ScheduleParseError(
            "没能读出时间。试试「每天早上 9 点」「每个工作日 9:30」"
            "「明天下午 3 点」或五段 cron"
        )
    hour, minute = _apply_period(raw, *clock)
    explicit_once = _wants_once(raw)
    repeat = _is_repeat_phrase(raw)
    if repeat and not explicit_once:
        cron = _repeat_cron(raw, hour, minute)
        _ensure_cron(cron)
        return _payload(raw, cron, plan="repeat", prompt=raw)
    if repeat and explicit_once:
        cron = _repeat_cron(raw, hour, minute)
        _ensure_cron(cron)
        target = _next_repeat_occurrence(local_now, hour, minute, cron)
        if target is None or target <= local_now:
            raise ScheduleParseError("这个时间已经过了")
        cron = f"{minute} {hour} {target.day} {target.month} *"
        _ensure_cron(cron)
        return _payload(raw, cron, plan="once", prompt=raw)

    target = _absolute_day(raw, local_now)
    once_day = _once_offset(raw)
    if target is None and once_day is None and not explicit_once:
        raise ScheduleParseError(
            "请说明是每天、每周、每个工作日，还是只提醒一次"
        )
    if target is None:
        offset = 0 if once_day is None else once_day
        target = (local_now + timedelta(days=offset)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if once_day is None and target <= local_now:
            target = target + timedelta(days=1)
    else:
        target = target.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= local_now:
        raise ScheduleParseError("这个时间已经过了")
    cron = f"{minute} {hour} {target.day} {target.month} *"
    _ensure_cron(cron)
    return _payload(raw, cron, plan="once", prompt=raw)


def _payload(text: str, cron: str, *, plan: str, prompt: str) -> dict:
    name = text if len(text) <= 32 else text[:32].rstrip()
    return {
        "name": name or "定时任务",
        "schedule_type": "cron",
        "schedule_value": cron,
        "plan_type": plan,
        "prompt": prompt,
        "description": text,
        "timezone": "Asia/Shanghai",
        "symbols": _SYMBOL_RE.findall(text)[:12],
    }


def _as_shanghai(now: datetime | None) -> datetime:
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(_SHANGHAI)


def _ensure_cron(cron: str) -> None:
    if parse_cron(cron) is None:
        raise ScheduleParseError("转换出的 cron 无法执行")


def _cn_int(raw: str) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if len(text) == 2 and text[0] == "十" and text[1] in _CN_DIGIT:
        return 10 + _CN_DIGIT[text[1]]
    if len(text) == 2 and text[1] == "十" and text[0] in _CN_DIGIT:
        return _CN_DIGIT[text[0]] * 10
    if len(text) == 3 and text[1] == "十" and text[0] in _CN_DIGIT and text[2] in _CN_DIGIT:
        return _CN_DIGIT[text[0]] * 10 + _CN_DIGIT[text[2]]
    if text in _CN_DIGIT:
        return _CN_DIGIT[text]
    return None


def _clock(text: str) -> tuple[int, int] | None:
    matched = _HM_RE.search(text)
    if matched:
        return int(matched.group("hour")), int(matched.group("minute"))
    matched = _CLOCK_RE.search(text)
    if not matched:
        return None
    hour = _cn_int(matched.group("hour"))
    if hour is None:
        return None
    if matched.group("half"):
        minute = 30
    elif matched.group("minute"):
        minute = _cn_int(matched.group("minute"))
        if minute is None:
            return None
    else:
        minute = 0
    return hour, minute


def _apply_period(text: str, hour: int, minute: int) -> tuple[int, int]:
    if hour > 23 or minute > 59 or hour < 0 or minute < 0:
        raise ScheduleParseError("时间超出 00:00–23:59")
    period = ""
    for label in ("凌晨", "早上", "上午", "中午", "下午", "傍晚", "晚上"):
        if label in text:
            period = label
    if period in {"下午", "傍晚", "晚上"} and hour < 12:
        hour += 12
    elif period == "中午" and hour < 11:
        hour += 12
    elif period in {"凌晨", "早上", "上午"} and hour == 12:
        hour = 0
    if period == "晚上" and hour == 24:
        hour = 0
    if hour > 23:
        raise ScheduleParseError("时间超出 00:00–23:59")
    return hour, minute


def _interval_cron(text: str) -> str | None:
    if re.search(r"每\s*(个)?\s*小时", text) and not re.search(r"每\s*\d+\s*小时", text):
        return "0 * * * *"
    matched = re.search(
        r"每\s*([0-9]{1,3}|[一二两三四五六七八九十]{1,3})\s*分钟",
        text,
    )
    if matched:
        minutes = _cn_int(matched.group(1))
        if minutes is None or minutes <= 0 or minutes > 59:
            raise ScheduleParseError("分钟间隔要在 1 到 59 之间")
        return f"*/{minutes} * * * *"
    matched = re.search(
        r"每\s*([0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*小时",
        text,
    )
    if matched:
        hours = _cn_int(matched.group(1))
        if hours is None or hours <= 0 or hours > 23:
            raise ScheduleParseError("小时间隔要在 1 到 23 之间")
        return f"0 */{hours} * * *"
    return None


def _wants_once(text: str) -> bool:
    return any(token in text for token in ("一次性", "仅此一次", "只提醒一次", "只一次", "一次"))


def _is_repeat_phrase(text: str) -> bool:
    return any(token in text for token in ("每天", "每日", "工作日", "每周", "每星期", "每月"))


def _once_offset(text: str) -> int | None:
    if "大后天" in text:
        return 3
    if "后天" in text:
        return 2
    if "明天" in text:
        return 1
    if "今天" in text:
        return 0
    return None


def _absolute_day(text: str, local_now: datetime) -> datetime | None:
    if "每月" in text:
        return None
    matched = re.search(r"([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*[日号]", text)
    if not matched:
        return None
    month = int(matched.group(1))
    day = int(matched.group(2))
    year = local_now.year
    try:
        target = datetime(year, month, day, tzinfo=_SHANGHAI)
    except ValueError as exc:
        raise ScheduleParseError("日期无效") from exc
    if target.date() < local_now.date():
        try:
            target = target.replace(year=year + 1)
        except ValueError as exc:
            raise ScheduleParseError("日期无效") from exc
    return target


def _repeat_cron(text: str, hour: int, minute: int) -> str:
    month_day = re.search(r"每月\s*([0-9]{1,2}|[一二三]?\s*十?[一二三四五六七八九]?)\s*[日号]", text)
    if month_day:
        day = _cn_int(re.sub(r"\s+", "", month_day.group(1)))
        if day is None or day < 1 or day > 31:
            raise ScheduleParseError("每月的日期要在 1 到 31 之间")
        return f"{minute} {hour} {day} * *"
    week = re.search(r"每\s*[周星期]\s*([一二三四五六日天])", text)
    if week:
        return f"{minute} {hour} * * {_DOW[week.group(1)]}"
    if "工作日" in text:
        return f"{minute} {hour} * * 1-5"
    return f"{minute} {hour} * * *"


def _next_repeat_occurrence(
    local_now: datetime,
    hour: int,
    minute: int,
    cron: str,
) -> datetime | None:
    parsed = parse_cron(cron)
    if parsed is None:
        return None
    for offset in range(0, 370):
        day = (local_now + timedelta(days=offset)).date()
        candidate = datetime(
            day.year, day.month, day.day, hour, minute, tzinfo=_SHANGHAI
        )
        if candidate <= local_now:
            continue
        cron_dow = (candidate.weekday() + 1) % 7
        if candidate.day not in parsed.days_of_month and parsed.dom_restricted:
            continue
        if candidate.month not in parsed.months:
            continue
        if parsed.dow_restricted and cron_dow not in parsed.days_of_week:
            continue
        if parsed.dom_restricted and candidate.day not in parsed.days_of_month:
            continue
        return candidate
    return None
