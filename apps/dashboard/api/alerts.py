"""
告警引擎 — 监控系统状态并生成告警
"""

import json
import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/alerts", tags=["alerts"])
logger = logging.getLogger("dashboard.alerts")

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

# Quality alerts have a small local durable history. This is deliberately a
# JSON file, not a new database/dependency; the existing cron/memory alerts
# remain in-memory for backwards compatibility.
QUALITY_ALERTS_PATH = Path(
    os.getenv("DASHBOARD_QUALITY_ALERTS_PATH", "~/.system-dashboard/quality-alerts.json")
).expanduser()
_quality_state_lock = threading.RLock()
_quality_state_path: Path | None = None
_quality_state: dict = {"next_id": 0, "alerts": [], "active": {}}
_quality_max_alerts = 500
_QUALITY_STATUS_RANK = {"ok": 0, "unknown": 1, "warn": 2, "critical": 3}


def _quality_status(value: str | None) -> str:
    aliases = {
        "healthy": "ok", "normal": "ok", "pass": "ok", "passed": "ok",
        "success": "ok", "warning": "warn", "degraded": "warn", "stale": "warn",
        "fail": "critical", "failed": "critical", "error": "critical",
        "missing": "critical", "timeout": "critical", "unreachable": "critical",
    }
    value = str(value or "unknown").strip().lower()
    return value if value in _QUALITY_STATUS_RANK else aliases.get(value, "unknown")


def _ensure_quality_state_loaded() -> None:
    """Load once per configured path; corrupt history is safely ignored."""
    global _quality_state_path, _quality_state
    path = Path(QUALITY_ALERTS_PATH).expanduser()
    if _quality_state_path == path:
        return
    state = {"next_id": 0, "alerts": [], "active": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            alerts = raw.get("alerts") if isinstance(raw.get("alerts"), list) else []
            active = raw.get("active") if isinstance(raw.get("active"), dict) else {}
            state = {
                "next_id": int(raw.get("next_id") or 0),
                "alerts": alerts[-_quality_max_alerts:],
                "active": active,
            }
    except (OSError, ValueError, TypeError):
        pass
    _quality_state = state
    _quality_state_path = path


def _persist_quality_state_unlocked() -> None:
    path = Path(QUALITY_ALERTS_PATH).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(
            json.dumps(_quality_state, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except OSError:
        # Alert persistence must never take down the quality endpoint.
        logger.warning("quality alert history persistence failed", exc_info=True)


def _quality_event_unlocked(
    *,
    event: str,
    observation: dict,
    status: str,
    previous_status: str | None = None,
    change: str | None = None,
) -> dict:
    _quality_state["next_id"] = int(_quality_state.get("next_id") or 0) + 1
    now = datetime.now().astimezone().isoformat()
    record = {
        "id": _quality_state["next_id"],
        "event": event,
        "key": str(observation.get("key")),
        "source": observation.get("source"),
        "dataset": observation.get("dataset"),
        "title": observation.get("title") or observation.get("dataset") or "质量告警",
        "level": status,
        "status": status,
        "previous_status": previous_status,
        "change": change,
        "detail": observation.get("detail") or "",
        "evidence": observation.get("evidence") or [],
        "as_of": observation.get("as_of"),
        "time": now,
        "first_seen_at": now,
        "last_seen_at": now,
        "recovered_at": now if event == "recovered" else None,
        "occurrences": 1,
        "active": event != "recovered",
        "acknowledged": False,
    }
    _quality_state["alerts"].append(record)
    _quality_state["alerts"] = _quality_state["alerts"][-_quality_max_alerts:]
    return record


def record_quality_observations(
    observations: list[dict],
    *,
    observed_keys: set[str] | None = None,
) -> list[dict]:
    """Persist quality transitions and broadcast alert/recovery events.

    ``observed_keys`` prevents a temporary upstream outage from falsely
    recovering alerts for datasets that were not observed in this run.
    """
    emitted: list[dict] = []
    seen: set[str] = set()
    with _quality_state_lock:
        _ensure_quality_state_loaded()
        active = _quality_state.setdefault("active", {})
        for observation in observations or []:
            key = str(observation.get("key") or "")
            if not key:
                continue
            status = _quality_status(observation.get("level") or observation.get("status"))
            if status == "ok":
                continue
            seen.add(key)
            current = active.get(key)
            if current is None:
                record = _quality_event_unlocked(event="alert", observation=observation, status=status)
                active[key] = {
                    "id": record["id"],
                    "status": status,
                    "source": observation.get("source"),
                    "dataset": observation.get("dataset"),
                    "title": observation.get("title") or observation.get("dataset"),
                    "last_seen_at": record["last_seen_at"],
                    "occurrences": 1,
                }
                emitted.append(record)
                continue

            old_status = _quality_status(current.get("status"))
            current["last_seen_at"] = datetime.now().astimezone().isoformat()
            current["occurrences"] = int(current.get("occurrences") or 0) + 1
            root_record = next(
                (item for item in _quality_state["alerts"] if item.get("id") == current.get("id")),
                None,
            )
            if root_record is not None:
                root_record["last_seen_at"] = current["last_seen_at"]
                root_record["occurrences"] = current["occurrences"]
                root_record["detail"] = observation.get("detail") or root_record.get("detail")
                root_record["evidence"] = observation.get("evidence") or root_record.get("evidence")
                root_record["as_of"] = observation.get("as_of")
            if status == old_status:
                continue
            current["status"] = status
            event = "alert" if _QUALITY_STATUS_RANK[status] > _QUALITY_STATUS_RANK[old_status] else "changed"
            if root_record is not None:
                root_record["active"] = False
            record = _quality_event_unlocked(
                event=event,
                observation=observation,
                status=status,
                previous_status=old_status,
                change="escalated" if event == "alert" else "deescalated",
            )
            current["id"] = record["id"]
            current["source"] = observation.get("source") or current.get("source")
            current["dataset"] = observation.get("dataset") or current.get("dataset")
            current["title"] = observation.get("title") or current.get("title")
            emitted.append(record)

        if observed_keys is not None:
            for key in list(active):
                if key not in observed_keys or key in seen:
                    continue
                current = active.pop(key)
                root_record = next(
                    (item for item in _quality_state["alerts"] if item.get("id") == current.get("id")),
                    None,
                )
                if root_record is not None:
                    root_record["active"] = False
                observation = {
                    "key": key,
                    "source": current.get("source") or (root_record or {}).get("source"),
                    "dataset": current.get("dataset") or (root_record or {}).get("dataset"),
                    "title": current.get("title") or (root_record or {}).get("title"),
                    "detail": "质量状态恢复正常",
                }
                record = _quality_event_unlocked(
                    event="recovered",
                    observation=observation,
                    status="ok",
                    previous_status=_quality_status(current.get("status")),
                )
                emitted.append(record)
        if observations or emitted:
            _persist_quality_state_unlocked()

    if emitted:
        try:
            from api.sse import broadcast_event

            for record in emitted:
                broadcast_event(record["event"], record)
        except Exception:
            logger.debug("quality SSE broadcast failed", exc_info=True)
    return emitted


def list_quality_alerts(*, limit: int = 30, active_only: bool = False) -> list[dict]:
    with _quality_state_lock:
        _ensure_quality_state_loaded()
        records = _quality_state.get("alerts", [])
        if active_only:
            records = [item for item in records if item.get("active")]
        return [dict(item) for item in records[-max(1, min(500, int(limit))):][::-1]]


def acknowledge_quality_alert(alert_id: int) -> bool:
    with _quality_state_lock:
        _ensure_quality_state_loaded()
        for record in _quality_state.get("alerts", []):
            if int(record.get("id") or 0) == int(alert_id):
                record["acknowledged"] = True
                _persist_quality_state_unlocked()
                return True
    return False


def reset_quality_alerts_for_test() -> None:
    global _quality_state_path, _quality_state
    with _quality_state_lock:
        _quality_state_path = None
        _quality_state = {"next_id": 0, "alerts": [], "active": {}}


def _add_alert(level, source, title, detail, dedup_minutes=DEDUP_WINDOW_MINUTES):
    global _next_alert_id
    with _alerts_lock:
        if dedup_minutes:
            cutoff = datetime.now().astimezone().replace(tzinfo=None) - timedelta(minutes=dedup_minutes)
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
            "time": datetime.now().astimezone().replace(tzinfo=None).isoformat(),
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


@router.get("/quality")
async def list_quality_alerts_api(
    limit: int = Query(30, ge=1, le=100),
    active_only: bool = Query(False),
):
    """质量告警历史（含 active/recovered 状态）。"""
    return {"alerts": list_quality_alerts(limit=limit, active_only=active_only)}


@router.post("/quality/{alert_id}/acknowledge")
async def acknowledge_quality_alert_api(alert_id: int):
    if not acknowledge_quality_alert(alert_id):
        return JSONResponse({"error": "质量告警不存在"}, 404)
    return {"ok": True, "alertId": alert_id}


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
