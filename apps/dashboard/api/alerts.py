"""
告警引擎 — 监控系统状态并生成告警
"""

import json
import os
import threading
from pathlib import Path
from datetime import datetime, timedelta

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/alerts", tags=["alerts"])

# Match server.py defaults. Old hard-coded /root/.openclaw paths meant
# every alert check was a no-op against an empty directory.
_OPENCODE_HOME = Path(os.getenv("OPENCODE_HOME", "/root/.config/opencode"))
CRON_RUNS = Path(os.getenv("CRON_RUNS_PATH", str(_OPENCODE_HOME / "cron" / "runs")))
MEMORY_DIR = Path(os.getenv("MEMORY_PATH", str(_OPENCODE_HOME / "memory")))

# ─── In-memory alert store ────────────────────────────
_alerts = []
_max_alerts = 100
_alerts_lock = threading.Lock()
_next_alert_id = 0
DEDUP_WINDOW_MINUTES = 60


def _add_alert(level, source, title, detail, dedup_minutes=DEDUP_WINDOW_MINUTES):
    global _next_alert_id
    with _alerts_lock:
        if dedup_minutes:
            cutoff = datetime.now() - timedelta(minutes=dedup_minutes)
            for a in _alerts:
                if a.get("source") != source or a.get("title") != title:
                    continue
                if a.get("acknowledged"):
                    continue
                try:
                    t = datetime.fromisoformat(a["time"])
                except (KeyError, TypeError, ValueError):
                    continue
                if t >= cutoff:
                    return
        _next_alert_id += 1
        _alerts.append({
            "id": _next_alert_id,
            "level": level,
            "source": source,
            "title": title,
            "detail": detail,
            "time": datetime.now().isoformat(),
            "acknowledged": False,
        })
        if len(_alerts) > _max_alerts:
            _alerts.pop(0)


def _check_cron_failures():
    """检查最近 Cron 运行是否失败。

    Skips any line that doesn't parse as JSON (a stray blank line used to take
    down the entire alert engine via a swallowed JSONDecodeError)."""
    if not CRON_RUNS.exists():
        return
    for rf in sorted(CRON_RUNS.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:6]:
        try:
            lines = [l for l in rf.read_text(encoding="utf-8").splitlines() if l.strip()]
            if not lines:
                continue
            try:
                last = json.loads(lines[-1])
            except json.JSONDecodeError:
                continue
            if last.get("status") != "error":
                continue
            errors = 0
            for l in lines[-5:]:
                try:
                    if json.loads(l).get("status") == "error":
                        errors += 1
                except json.JSONDecodeError:
                    continue
            if errors >= 3:
                _add_alert("critical", "cron", f"Cron 任务连续失败: {rf.stem}",
                          f"最近 {errors}/5 次运行失败，最后: {last.get('summary','')[:200]}")
            elif errors >= 1:
                _add_alert("warning", "cron", f"Cron 任务失败: {rf.stem}",
                          f"最后错误: {last.get('summary','')[:200]}")
        except OSError:
            continue


def _check_memory_fragmentation():
    """检查记忆文件碎片是否超标"""
    if not MEMORY_DIR.exists():
        return
    auto_dir = MEMORY_DIR / "auto"
    if not auto_dir.exists():
        return
    files = list(auto_dir.glob("*.md"))
    if len(files) >= 20:
        _add_alert("warning", "memory", "记忆碎片过多",
                   f"auto 目录已有 {len(files)} 个记忆文件，建议触发合并")


def _check_white_pig_expiry():
    """主动从面板控制，这里留接口"""
    pass


def run_alert_check():
    """执行一轮检查"""
    _check_cron_failures()
    _check_memory_fragmentation()
    with _alerts_lock:
        return list(_alerts[-5:]) if _alerts else []


# ─── API ──────────────────────────────────────────────
@router.get("/check")
async def trigger_check():
    """手动触发告警检查"""
    recent = run_alert_check()
    with _alerts_lock:
        alerts_count = len(_alerts)
    return {"checked": True, "alertsCount": alerts_count, "recent": recent[-5:]}


@router.get("/list")
async def list_alerts(limit: int = Query(20, ge=1, le=100)):
    """列出所有告警"""
    with _alerts_lock:
        return {"alerts": list(_alerts[-limit:]), "total": len(_alerts)}


@router.post("/acknowledge/{alert_id}")
async def acknowledge_alert(alert_id: int):
    """确认告警"""
    with _alerts_lock:
        for a in _alerts:
            if a["id"] == alert_id:
                a["acknowledged"] = True
                return {"ok": True, "alertId": alert_id}
    return JSONResponse({"error": "告警不存在"}, 404)


@router.post("/clear")
async def clear_alerts():
    """清除已确认告警"""
    global _alerts
    with _alerts_lock:
        _alerts = [a for a in _alerts if not a["acknowledged"]]
        remaining = len(_alerts)
    return {"ok": True, "remaining": remaining}
