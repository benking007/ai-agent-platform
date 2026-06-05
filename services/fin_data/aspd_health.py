"""ASPD 上游健康快照——记录每个数据源最近一次调用的状态。

各 client 模块在每次请求后通过 `record_ok()` / `record_fail()` 更新本模块的
共享 dict；`/api/v1/aspd/health` 端点读出快照。**进程内**轻量观察用，
不持久化、不主动探活——只是把"最近一次发生了什么"以结构化方式暴露。

为什么不主动探活？因为 fin-data 进程不应该周期打东财；用户请求触发什么就
观察什么就够了，避免给上游加负载。
"""

from __future__ import annotations

import threading
import time
from typing import Any

# source name → snapshot dict
_lock = threading.Lock()
_snapshots: dict[str, dict[str, Any]] = {}


def record_ok(source: str, *, extra: dict[str, Any] | None = None) -> None:
    """标记某 source 上一次调用成功。extra 可放 latency / server / count 等。"""
    with _lock:
        s = _snapshots.setdefault(source, {})
        s["status"] = "ok"
        s["last_ok_at"] = time.time()
        s["last_check_at"] = time.time()
        s["last_error"] = None
        if extra:
            s.update(extra)


def record_fail(source: str, *, error: str, status_code: int | None = None,
                upstream_url: str | None = None) -> None:
    """标记某 source 上一次调用失败。"""
    with _lock:
        s = _snapshots.setdefault(source, {})
        s["status"] = "fail"
        s["last_fail_at"] = time.time()
        s["last_check_at"] = time.time()
        s["last_error"] = (error or "")[:300]
        if status_code is not None:
            s["last_status_code"] = status_code
        if upstream_url:
            s["upstream_url"] = upstream_url


def snapshot() -> dict[str, Any]:
    """返回所有 source 的快照（拷贝，可序列化）。"""
    with _lock:
        out: dict[str, Any] = {}
        now = time.time()
        for src, s in _snapshots.items():
            entry = dict(s)
            # 加可读相对时间
            if "last_check_at" in entry:
                entry["age_seconds"] = round(now - entry["last_check_at"], 1)
            out[src] = entry
        return out
