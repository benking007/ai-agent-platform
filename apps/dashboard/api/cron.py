"""
Cron 调度 API — 任务定义、执行历史、runner 状态。
"""

import json, os, time
from pathlib import Path
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/cron", tags=["cron"])

TZ_CN = timezone(timedelta(hours=8))
CRON_DIR = Path("/root/.config/opencode/cron")
JOBS_FILE = CRON_DIR / "jobs.json"
RUNS_DIR = CRON_DIR / "runs"
EXEC_DIR = CRON_DIR / "exec_logs"
STATE_FILE = CRON_DIR / ".runner_state.json"


# ─── 任务列表 ─────────────────────────────────────────────

@router.get("/jobs")
async def list_jobs():
    if not JOBS_FILE.exists():
        return {"jobs": [], "runnerAlive": False}

    try:
        data = json.loads(JOBS_FILE.read_text())
        jobs = data.get("jobs", [])
    except Exception as e:
        return JSONResponse({"error": str(e)}, 500)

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
        run_file = RUNS_DIR / f"{jid}.jsonl"
        if run_file.exists():
            try:
                lines = [l for l in run_file.read_text().strip().split("\n") if l.strip()]
                if lines:
                    last = json.loads(lines[-1])
                    j["lastRun"] = {
                        "status": last.get("status", "unknown"),
                        "ts": last.get("ts"),
                        "summary": (last.get("summary", "") or "")[:300],
                        "pid": last.get("pid", 0),
                    }
                j["totalRuns"] = len(lines)
                ok = sum(1 for l in lines if json.loads(l).get("status") == "ok")
                j["successRate"] = round(ok / len(lines) * 100) if lines else 0
            except (OSError, json.JSONDecodeError, IndexError, ZeroDivisionError):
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
    run_file = RUNS_DIR / f"{job_id}.jsonl"
    if not run_file.exists():
        return {"jobId": job_id, "runs": [], "total": 0}

    try:
        lines = [l for l in run_file.read_text().strip().split("\n") if l.strip()]
        total = len(lines)
        runs = []
        for line in lines[-limit:]:
            r = json.loads(line)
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
    except Exception as e:
        return JSONResponse({"error": str(e)}, 500)


# ─── 执行日志内容 ─────────────────────────────────────────

@router.get("/exec-log/{log_name}")
async def get_exec_log(log_name: str, tail_bytes: int = Query(5000, ge=100, le=50000)):
    log_file = EXEC_DIR / log_name
    if not log_file.exists():
        return JSONResponse({"error": "日志不存在"}, 404)
    try:
        content = log_file.read_text()
        if len(content) > tail_bytes:
            content = content[-tail_bytes:]
        return {"name": log_name, "content": content, "totalSize": log_file.stat().st_size}
    except Exception as e:
        return JSONResponse({"error": str(e)}, 500)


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
                lines = [l for l in rf.read_text().strip().split("\n") if l.strip()]
                last = json.loads(lines[-1]) if lines else {}
                recent.append({
                    "jobId": rf.stem,
                    "status": last.get("status", "unknown"),
                    "ts": last.get("ts"),
                    "summary": (last.get("summary", "") or "")[:150],
                })
            except (OSError, json.JSONDecodeError):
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
