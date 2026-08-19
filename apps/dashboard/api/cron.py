"""
Cron 调度 API — 任务定义、执行历史、runner 状态。
"""

import json, logging, os, time
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.common import error_response, internal_error, is_safe_name, safe_child_path

router = APIRouter(prefix="/api/cron", tags=["cron"])
logger = logging.getLogger("dashboard.cron")

_OPENCODE_HOME = Path(os.getenv("OPENCODE_HOME", "/root/.config/opencode"))
CRON_DIR = Path(os.getenv("CRON_DIR", str(_OPENCODE_HOME / "cron"))).resolve()
JOBS_FILE = CRON_DIR / "jobs.json"
RUNS_DIR = CRON_DIR / "runs"
EXEC_DIR = CRON_DIR / "exec_logs"
STATE_FILE = CRON_DIR / ".runner_state.json"


def _safe_run_file(job_id: str) -> Path | None:
    if not is_safe_name(job_id):
        return None
    return safe_child_path(RUNS_DIR, f"{job_id}.jsonl")


def _safe_exec_log(log_name: str) -> Path | None:
    if not is_safe_name(log_name):
        return None
    return safe_child_path(EXEC_DIR, log_name)


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _read_tail_text(path: Path, tail_bytes: int) -> str:
    with path.open("rb") as f:
        try:
            f.seek(-tail_bytes, os.SEEK_END)
        except OSError:
            f.seek(0)
        return f.read().decode("utf-8", errors="replace")


# ─── 任务列表 ─────────────────────────────────────────────

@router.get("/jobs")
async def list_jobs():
    if not JOBS_FILE.exists():
        return {"jobs": [], "runnerAlive": False}

    try:
        data = json.loads(JOBS_FILE.read_text())
        jobs = data.get("jobs", [])
    except (OSError, json.JSONDecodeError) as e:
        return internal_error(logger, "failed to read cron jobs", error=e)

    # runner 状态
    runner_state = {}
    if STATE_FILE.exists():
        try:
            runner_state = json.loads(STATE_FILE.read_text())
        except (OSError, json.JSONDecodeError):
            pass

    for j in jobs:
        jid = j.get("id", j.get("name", ""))

        # 下次触发时间
        state_key = f"next:{jid}"
        if state_key in runner_state:
            j["nextRun"] = runner_state[state_key]

        # 运行历史
        run_file = _safe_run_file(str(jid))
        if run_file is not None and run_file.exists():
            try:
                rows = _read_jsonl(run_file)
                if rows:
                    last = rows[-1]
                    j["lastRun"] = {
                        "status": last.get("status", "unknown"),
                        "ts": last.get("ts"),
                        "summary": (last.get("summary", "") or "")[:300],
                        "pid": last.get("pid", 0),
                    }
                j["totalRuns"] = len(rows)
                ok = sum(1 for r in rows if r.get("status") == "ok")
                j["successRate"] = round(ok / len(rows) * 100) if rows else 0
            except OSError:
                pass

    # runner 是否存活（检测 runner.log 最近修改时间）
    runner_log = CRON_DIR / "runner.log"
    runner_alive = False
    if runner_log.exists():
        runner_alive = (time.time() - runner_log.stat().st_mtime) < 120

    return {
        "jobs": jobs,
        "total": len(jobs),
        "enabled": sum(1 for j in jobs if j.get("enabled")),
        "runnerAlive": runner_alive,
    }


# ─── 运行历史 ─────────────────────────────────────────────

@router.get("/runs/{job_id}")
async def get_job_runs(job_id: str, limit: int = Query(20, ge=1, le=100)):
    run_file = _safe_run_file(job_id)
    if run_file is None:
        return error_response("invalid job id", 400)
    if not run_file.exists():
        return {"jobId": job_id, "runs": [], "total": 0}

    try:
        rows = _read_jsonl(run_file)
        total = len(rows)
        runs = []
        for r in rows[-limit:]:
            runs.append({
                "ts": r.get("ts"),
                "status": r.get("status", "unknown"),
                "summary": (r.get("summary", "") or "")[:500],
                "error": (r.get("error", "") or "")[:200],
                "runId": r.get("runId", ""),
                "pid": r.get("pid", 0),
            })
        # 最新在前
        runs.reverse()
        return {"jobId": job_id, "runs": runs, "total": total}
    except OSError as e:
        return internal_error(logger, "failed to read cron runs job_id=%s", job_id, error=e)


# ─── 执行日志内容 ─────────────────────────────────────────

@router.get("/exec-log/{log_name}")
async def get_exec_log(log_name: str, tail_bytes: int = Query(5000, ge=100, le=50000)):
    log_file = _safe_exec_log(log_name)
    if log_file is None:
        return error_response("invalid log name", 400)
    if not log_file.exists():
        return JSONResponse({"error": "日志不存在"}, 404)
    try:
        content = _read_tail_text(log_file, tail_bytes)
        return {"name": log_name, "content": content, "totalSize": log_file.stat().st_size}
    except OSError as e:
        return internal_error(logger, "failed to read cron exec log name=%s", log_name, error=e)


# ─── 统计汇总 ────────────────────────────────────────────

@router.get("/stats")
async def cron_stats():
    if not JOBS_FILE.exists():
        return {"total": 0, "enabled": 0, "recentRuns": [], "runnerAlive": False}

    # Default values so a parse failure below doesn't NameError when we
    # build the response. Used to silently 500 the endpoint.
    total = 0
    enabled = 0
    try:
        data = json.loads(JOBS_FILE.read_text())
        jobs = data.get("jobs", [])
        total = len(jobs)
        enabled = sum(1 for j in jobs if j.get("enabled"))
    except (OSError, json.JSONDecodeError):
        pass

    # 最近运行记录
    recent = []
    if RUNS_DIR.exists():
        for rf in sorted(RUNS_DIR.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:10]:
            try:
                rows = _read_jsonl(rf)
                last = rows[-1] if rows else {}
                recent.append({
                    "jobId": rf.stem,
                    "status": last.get("status", "unknown"),
                    "ts": last.get("ts"),
                    "summary": (last.get("summary", "") or "")[:150],
                })
            except OSError:
                continue

    # runner 存活
    runner_log = CRON_DIR / "runner.log"
    runner_alive = False
    if runner_log.exists():
        runner_alive = (time.time() - runner_log.stat().st_mtime) < 120

    # 磁盘
    disk_info = None
    try:
        s = os.statvfs(str(CRON_DIR))
        total_gb = s.f_frsize * s.f_blocks / (1024**3)
        free_gb = s.f_frsize * s.f_bavail / (1024**3)
        disk_info = {
            "totalGb": round(total_gb, 1),
            "freeGb": round(free_gb, 1),
            "usedPercent": round((1 - s.f_bavail / s.f_blocks) * 100, 1),
        }
    except OSError:
        pass

    return {
        "total": total, "enabled": enabled,
        "recentRuns": recent, "runnerAlive": runner_alive,
        "disk": disk_info,
    }
