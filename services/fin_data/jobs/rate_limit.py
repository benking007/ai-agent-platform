"""Tushare 任务限频：可调间隔 + 指数退避。禁止暴力重试。"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

from jobs.tushare_global_limiter import (
    DEFAULT_GLOBAL_RATE_PER_MIN,
    shared_tushare_limiter,
)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# 每分钟理论上限（文档/经验值）；实际 pacing 用 min_interval。
RATE_LIMITS: dict[str, dict[str, float]] = {
    "daily": {
        "per_min": 500,
        "min_interval": _env_float("FIN_DATA_RL_DAILY_INTERVAL", 0.15),
    },
    "daily_basic": {
        "per_min": 500,
        "min_interval": _env_float("FIN_DATA_RL_DAILY_BASIC_INTERVAL", 0.15),
    },
    "adj_factor": {
        "per_min": 500,
        "min_interval": _env_float("FIN_DATA_RL_ADJ_FACTOR_INTERVAL", 0.15),
    },
    # 2026-09-30 实测 0.3s 间隔连续 6 次成功；hk_daily 按日全市场每轮 1 次请求，
    # 3600s 间隔对 cron 无实际约束。
    "hk_daily": {
        "per_min": 1,
        "min_interval": _env_float("FIN_DATA_RL_HK_DAILY_INTERVAL", 3600.0),
    },
    "hk_adjfactor": {
        "per_min": 1,
        "min_interval": _env_float("FIN_DATA_RL_HK_ADJ_INTERVAL", 3600.0),
    },
    # 按日分页每轮约 3 次请求。
    "us_daily": {
        "per_min": 60,
        "min_interval": _env_float("FIN_DATA_RL_US_DAILY_INTERVAL", 1.2),
    },
    "us_adjfactor": {
        "per_min": 60,
        "min_interval": _env_float("FIN_DATA_RL_US_ADJ_INTERVAL", 1.2),
    },
}

BASE_SLEEP = _env_float("FIN_DATA_JOB_BASE_SLEEP", 2.0)
MAX_BACKOFF = _env_float("FIN_DATA_JOB_MAX_BACKOFF", 120.0)
DEFAULT_MAX_RETRY = _env_int("FIN_DATA_JOB_API_MAX_RETRY", 5)

_last_call: dict[str, float] = {}
_lock = threading.Lock()


def min_interval(api_name: str) -> float:
    cfg = RATE_LIMITS.get(api_name) or {}
    return float(cfg.get("min_interval") or 0.0)


def pace(api_name: str, sleeper: Callable[[float], None] | None = None) -> float:
    """调用前等待，保证 endpoint 间隔和跨进程 Tushare 总闸。"""
    wait = 0.0
    interval = min_interval(api_name)
    now = time.monotonic()
    with _lock:
        last = _last_call.get(api_name, 0.0)
        gap = now - last
        if interval > 0 and gap < interval:
            wait = interval - gap
        _last_call[api_name] = now + wait
    if wait > 0:
        (sleeper or time.sleep)(wait)
    # The host-wide reservation is deliberately last, so a long endpoint wait
    # cannot move the real request back into another worker's global slot.
    global_wait = shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN).wait()
    return wait + global_wait


def mark_called(api_name: str) -> None:
    with _lock:
        _last_call[api_name] = time.monotonic()


def backoff_sleep(attempt: int) -> float:
    return min(MAX_BACKOFF, BASE_SLEEP * (2 ** max(0, attempt)))


def record_global_rate_limit(
    api_name: str, attempt: int, ex: BaseException
) -> dict[str, Any]:
    """Downshift the same host-wide limiter used by backfill and daily jobs."""
    return shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN).on_rate_limit(
        endpoint=api_name,
        attempt=attempt,
        error=ex,
    )


def is_rate_limit(ex: BaseException) -> bool:
    s = str(ex)
    sl = s.lower()
    return "频率超限" in s or "限频" in s or "rate limit" in sl or "retry shortly" in sl


def is_permanent(ex: BaseException) -> bool:
    s = str(ex)
    markers = ("权限不足", "没有接口", "参数错误", "请指定正确", "非法", "not set")
    return any(m in s for m in markers) and not is_rate_limit(ex)


def rate_limit_summary() -> dict[str, Any]:
    return {
        "endpoints": {k: dict(v) for k, v in RATE_LIMITS.items()},
        "tushare_global_per_min": DEFAULT_GLOBAL_RATE_PER_MIN,
    }
