"""ASPD routes — 上游健康面板（被动观察，不主动探活）。"""

from __future__ import annotations

from fastapi import APIRouter

from clients.aspd_health import snapshot as health_snapshot

router = APIRouter()


@router.get("/health")
def aspd_health():
    """ASPD 各上游数据源最近一次调用的状态快照。

    返回 `{ sources: { <source>: { status, last_check_at, last_ok_at?,
    last_fail_at?, last_error?, last_status_code?, age_seconds, ... } } }`。
    `age_seconds` 越大说明越久没用到该上游（不代表挂了）。
    所有 status=fail 都是历史快照、不是当前实时。
    """
    snap = health_snapshot()
    return {
        "service": "fin-data.aspd",
        "note": "passive snapshot — 各 source 由实际请求触发更新，不主动探活",
        "source_count": len(snap),
        "sources": snap,
    }
