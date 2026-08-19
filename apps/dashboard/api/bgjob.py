"""
bgjob API — background job management (wraps /root/.config/opencode/scripts/bgjob).

Supports three source roots:
  - "opencode": /root/.config/opencode/bgjobs (default, uses BGJOB_ROOT env)
  - "claude":   /root/.claude/bgjobs
  - "codex":    /root/.codex/bgjobs

The wrapper itself reads BGJOB_ROOT from the environment, so we just toggle
that env var per request. Single binary, three views.
"""

import json, logging, os, re, subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter(prefix="/api/bgjob", tags=["bgjob"])
logger = logging.getLogger("dashboard.bgjob")

BGJOB = "/root/.config/opencode/scripts/bgjob"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")

# /api/bgjob/start was effectively root RCE — any caller could inject
# arbitrary argv into the wrapper. We now require an explicit allow-list of
# command basenames. Operators who genuinely want a new entry edit this set
# server-side; the dashboard form posts a basename + args, never a raw cmd.
ALLOWED_START_CMDS: set[str] = set()  # empty = start endpoint disabled
START_DISABLED_MSG = (
    "Server-side launching is disabled in the dashboard. Run the bgjob CLI "
    "from a shell instead. To enable, set ALLOWED_START_CMDS in api/bgjob.py."
)


def _validate_id(job_id: str) -> str | None:
    """Returns an error message if invalid, else None."""
    if not job_id or not ID_RE.match(job_id):
        return "invalid job id"
    return None

# Source key → on-disk root. The wrapper itself decides the actual files;
# we only flip BGJOB_ROOT in its env.
SOURCES: dict[str, str] = {
    "opencode": "/root/.config/opencode/bgjobs",
    "claude":   "/root/.claude/bgjobs",
    "codex":    "/root/.codex/bgjobs",
}
DEFAULT_SOURCE = "opencode"


def _run_bgjob(*args, source: str = DEFAULT_SOURCE, timeout: int = 15):
    """Run bgjob CLI under the given source's root. Returns (rc, stdout, stderr)."""
    root = SOURCES.get(source)
    if root is None:
        return 2, "", f"unknown source: {source}"
    env = {**os.environ, "HOME": os.environ.get("HOME", "/root"), "BGJOB_ROOT": root}
    try:
        p = subprocess.run(
            ["python3", BGJOB] + list(args),
            capture_output=True, text=True, timeout=timeout, env=env,
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        logger.warning("bgjob command timed out source=%s args=%s", source, args[:2])
        return 124, "", "bgjob command timed out"
    except OSError as e:
        logger.exception("bgjob command failed source=%s", source)
        return 127, "", f"bgjob command failed: {type(e).__name__}"


def _parse_list_output(stdout: str) -> list[dict]:
    """Parse `bgjob list` fixed-width table into list of dicts."""
    lines = stdout.splitlines()
    if not lines or lines[0].startswith("(no jobs)"):
        return []
    # Header is line 0, separator line 1, data from line 2 onwards
    rows = []
    for line in lines[2:]:
        if not line.strip():
            continue
        # Fixed-width columns: ID(48) NAME(24) STATUS(10) PID(8) STARTED(25) PROGRESS(22) EXIT(5)
        id_ = line[0:48].strip()
        name = line[48:72].strip()
        status = line[72:82].strip()
        pid_str = line[82:90].strip()
        started = line[90:115].strip()
        progress = line[115:137].strip()
        exit_str = line[137:].strip()
        row = {
            "id": id_, "name": name, "status": status,
            "pid": pid_str, "started_at": started,
            "progress": progress if progress != "-" else None,
            "exit_code": exit_str if exit_str != "-" else None,
        }
        rows.append(row)
    return rows


_RESOLVE_CACHE: dict[str, tuple[float, str]] = {}
_RESOLVE_TTL = 60.0  # seconds


def _resolve_source(source: str | None, job_id: str | None = None) -> str | None:
    """
    Resolve which source a request targets. Explicit `source=` wins. If none
    is given and we have a job_id, probe each configured source to find the
    one that actually owns the job. Returns None if not found.

    Probe results are cached for _RESOLVE_TTL seconds to avoid spawning
    `bgjob status` once per source on every status/tail/kill call — without
    the cache, a 1 req/s polling client could fork 2 root subprocesses every
    second per request.
    """
    if source and source in SOURCES:
        return source
    if source and source not in SOURCES:
        return None
    if not job_id:
        return DEFAULT_SOURCE

    import time as _t
    now = _t.time()
    hit = _RESOLVE_CACHE.get(job_id)
    if hit and now - hit[0] < _RESOLVE_TTL:
        return hit[1]

    for src in SOURCES:
        rc, _, _ = _run_bgjob("status", job_id, "--short", source=src, timeout=5)
        if rc == 0:
            _RESOLVE_CACHE[job_id] = (now, src)
            # opportunistic eviction so the dict doesn't grow unbounded
            if len(_RESOLVE_CACHE) > 512:
                cutoff = now - _RESOLVE_TTL
                stale = [k for k, (ts, _) in _RESOLVE_CACHE.items() if ts < cutoff]
                for k in stale:
                    _RESOLVE_CACHE.pop(k, None)
            return src
    return None


def _stats_from_jobs(jobs: list[dict]) -> dict:
    now = datetime.now(timezone.utc).astimezone()
    today_str = now.strftime("%Y-%m-%d")
    running = sum(1 for j in jobs if j["status"] == "running")
    completed = sum(1 for j in jobs if j["status"] == "completed")
    failed = sum(1 for j in jobs if j["status"] == "failed")
    killed = sum(1 for j in jobs if j["status"] == "killed")
    today_completed = sum(
        1 for j in jobs if j["status"] == "completed" and (j.get("started_at") or "").startswith(today_str)
    )
    return {
        "running": running, "completed": completed, "failed": failed,
        "killed": killed, "total": len(jobs), "today_completed": today_completed,
    }


# ─── list ───────────────────────────────────────────────────

@router.get("/list")
async def list_jobs(
    status: str = Query(None),
    name: str = Query(None),
    source: str = Query("all", description="opencode | claude | codex | all"),
):
    """
    Return jobs from one source or merged across all. Each job is tagged with
    its `source` so the UI can render mixed lists.
    """
    sources_to_query: list[str]
    if source == "all":
        sources_to_query = list(SOURCES.keys())
    elif source in SOURCES:
        sources_to_query = [source]
    else:
        return JSONResponse({"error": f"unknown source: {source}"}, 400)
    if status and status not in {"running", "completed", "failed", "killed", "paused"}:
        return JSONResponse({"error": "invalid status"}, 400)
    if name and not NAME_RE.match(name):
        return JSONResponse({"error": "invalid name"}, 400)

    def fetch_one(src: str) -> list[dict]:
        args = ["list"]
        if name:
            args.append(f"--name={name}")
        if status == "running":
            args.append("--running")
        rc, stdout, _ = _run_bgjob(*args, source=src)
        rows = _parse_list_output(stdout) if rc == 0 else []
        for r in rows:
            r["source"] = src
        # Apply non-running status filter client-side (wrapper only knows --running).
        if status and status != "running":
            rows = [r for r in rows if r["status"] == status]
        return rows

    # Parallelize when querying multiple sources — each subprocess takes ~30-80ms.
    with ThreadPoolExecutor(max_workers=len(sources_to_query)) as ex:
        results = list(ex.map(fetch_one, sources_to_query))

    # Newest first (started_at is ISO; lexical sort works)
    jobs = [j for batch in results for j in batch]
    jobs.sort(key=lambda j: j.get("started_at") or "", reverse=True)

    return {
        "jobs": jobs,
        "stats": _stats_from_jobs(jobs),
        "sources": [{"id": s, "label": s, "root": SOURCES[s]} for s in SOURCES],
        "active_sources": sources_to_query,
    }


# ─── status ─────────────────────────────────────────────────

@router.get("/status/{job_id:path}")
async def job_status(job_id: str, source: str = Query(None)):
    """Return full meta + progress + resources for one job."""
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("status", job_id, "--json", source=src)
    if rc != 0:
        return JSONResponse({"error": stderr.strip() or "not found", "source": src}, 404)
    try:
        meta = json.loads(stdout)
        meta["source"] = src
        return meta
    except json.JSONDecodeError:
        logger.error("bad json from bgjob status job_id=%s source=%s", job_id, src)
        return JSONResponse({"error": "bad json from bgjob"}, 500)


# ─── tail ───────────────────────────────────────────────────

@router.get("/tail/{job_id:path}")
async def job_tail(job_id: str, lines: int = Query(default=50, ge=1, le=5000), source: str = Query(None)):
    """Return last N log lines."""
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("tail", job_id, "-n", str(lines), source=src)
    if rc != 0:
        return JSONResponse({"error": stderr.strip() or "not found", "source": src}, 404)
    return {"text": stdout, "job_id": job_id, "lines": len(stdout.splitlines()), "source": src}


# ─── start ──────────────────────────────────────────────────

class StartBody(BaseModel):
    name: str
    cmd: str
    workdir: str = "/root"
    env_keys: str = ""
    source: str = DEFAULT_SOURCE


@router.post("/start")
async def start_job(body: StartBody):
    # SECURITY: this endpoint used to take an arbitrary `cmd` string and
    # shlex-split it straight into the wrapper's argv — anyone reaching the
    # dashboard could spawn arbitrary processes as root. We now hard-deny
    # unless ALLOWED_START_CMDS contains the cmd's basename.
    if not ALLOWED_START_CMDS:
        return JSONResponse({"error": START_DISABLED_MSG}, 403)
    if body.source not in SOURCES:
        return JSONResponse({"error": f"unknown source: {body.source}"}, 400)
    if not NAME_RE.match(body.name or ""):
        return JSONResponse({"error": "invalid name"}, 400)
    try:
        workdir = Path(body.workdir).expanduser().resolve()
    except OSError:
        return JSONResponse({"error": "invalid workdir"}, 400)
    if not workdir.is_dir():
        return JSONResponse({"error": "workdir does not exist"}, 400)

    import shlex
    try:
        cmd_parts = shlex.split(body.cmd)
    except ValueError as e:
        return JSONResponse({"error": f"Invalid command: {e}"}, 400)
    if not cmd_parts:
        return JSONResponse({"error": "empty command"}, 400)
    basename = os.path.basename(cmd_parts[0])
    if basename not in ALLOWED_START_CMDS:
        return JSONResponse(
            {"error": f"command '{basename}' not in allowlist; edit ALLOWED_START_CMDS to permit it"},
            403,
        )

    args = ["start", body.name, "--dir", str(workdir)]
    if body.env_keys.strip():
        args.extend(["--env", body.env_keys.strip()])
    args.append("--")
    args.extend(cmd_parts)
    rc, stdout, stderr = _run_bgjob(*args, source=body.source)
    if rc != 0:
        return JSONResponse({"error": stderr.strip() or stdout.strip()}, 400)
    jid = stdout.strip().splitlines()[0].split()[-1] if stdout else ""
    return {"ok": True, "job_id": jid, "output": stdout, "source": body.source}


# ─── kill / pause / resume / restart / rm ────────────────────

@router.post("/kill/{job_id:path}")
async def kill_job(job_id: str, source: str = Query(None)):
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("kill", job_id, source=src)
    return {"ok": rc == 0, "output": stdout, "error": stderr, "source": src}

@router.post("/pause/{job_id:path}")
async def pause_job(job_id: str, source: str = Query(None)):
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("pause", job_id, source=src)
    return {"ok": rc == 0, "output": stdout, "error": stderr, "source": src}

@router.post("/resume/{job_id:path}")
async def resume_job(job_id: str, source: str = Query(None)):
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("resume", job_id, source=src)
    return {"ok": rc == 0, "output": stdout, "error": stderr, "source": src}

@router.post("/restart/{job_id:path}")
async def restart_job(job_id: str, source: str = Query(None)):
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    rc, stdout, stderr = _run_bgjob("restart", job_id, source=src)
    if rc != 0:
        return JSONResponse({"error": stderr.strip() or stdout.strip(), "source": src}, 400)
    jid = stdout.strip().splitlines()[0].split()[-1] if stdout else ""
    return {"ok": True, "job_id": jid, "output": stdout, "source": src}

@router.delete("/jobs/{job_id:path}")
async def delete_job(job_id: str, force: bool = Query(False), source: str = Query(None)):
    if (err := _validate_id(job_id)):
        return JSONResponse({"error": err}, 400)
    src = _resolve_source(source, job_id)
    if not src:
        return JSONResponse({"error": "not found in any source"}, 404)
    args = ["rm", job_id]
    if force:
        args.append("--force")
    rc, stdout, stderr = _run_bgjob(*args, source=src)
    return {"ok": rc == 0, "output": stdout, "error": stderr, "source": src}


# ─── sources (UI introspection) ──────────────────────────────

@router.get("/sources")
async def list_sources():
    """Return all configured sources for the UI's source filter."""
    return {"sources": [{"id": s, "label": s, "root": SOURCES[s]} for s in SOURCES]}


# ─── commands template ───────────────────────────────────────

@router.get("/commands")
async def command_templates():
    return {
        "templates": [
            {"label": "查看所有任务", "cmd": "bgjob list"},
            {"label": "查看运行中任务", "cmd": "bgjob list --running"},
            {"label": "查看任务状态（详细）", "cmd": "bgjob status <id>"},
            {"label": "查看任务状态（一行）", "cmd": "bgjob status <id> --short"},
            {"label": "查看任务状态（JSON）", "cmd": "bgjob status <id> --json"},
            {"label": "查看最近 50 行日志", "cmd": "bgjob tail <id> -n 50"},
            {"label": "实时追随日志", "cmd": "bgjob tail <id> -f"},
            {"label": "暂停运行中任务", "cmd": "bgjob pause <id>"},
            {"label": "恢复已暂停任务", "cmd": "bgjob resume <id>"},
            {"label": "终止运行中任务", "cmd": "bgjob kill <id>"},
            {"label": "重启已停止任务", "cmd": "bgjob restart <id>"},
            {"label": "删除任务（含强制）", "cmd": "bgjob rm <id> --force"},
            {"label": "裁剪旧任务（预览）", "cmd": "bgjob prune --older-than 30d --dry-run"},
            {"label": "裁剪旧任务（确认）", "cmd": "bgjob prune --older-than 30d --yes"},
            {"label": "切换到 Claude 数据源", "cmd": "BGJOB_ROOT=/root/.claude/bgjobs bgjob list"},
        ]
    }
