"""
Agent 监控 API — 展示 Agent 定义、状态、产出、调度配置与执行历史。
"""

import json, os, time
from pathlib import Path
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.common import read_text_prefix

router = APIRouter(prefix="/api/agents", tags=["agents"])

TZ_CN = timezone(timedelta(hours=8))
# 与 server.py CONFIG 默认对齐：长期跟踪 agent（stock-tracker / ash-daily 等）
# 真源在 ai-agent-platform 仓库内，opencode / Claude Code 入口走 symlink。
# AGENTS_PATH 可覆盖以观测其他位置（如调试用）。
AGENTS_DIR = Path(os.getenv("AGENTS_PATH", "/root/workspace/ai-agent-platform/agents"))
CRON_DIR = Path("/root/.config/opencode/cron").resolve()


def _safe_agent_dir(name: str) -> Path | None:
    """Resolve an agent dir under AGENTS_DIR with path-traversal protection.

    `name` arrives from the URL path (`{name}` or `{name}/session/{sname}`),
    so it can contain `..` or path separators. We block those rather than
    rely on `.resolve()` containment, because a legitimate symlink (e.g. when
    AGENTS_DIR is opencode/agents and an agent is symlinked into the
    ai-agent-platform real source-of-truth) would otherwise be falsely
    rejected as out-of-tree."""
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        return None
    target = AGENTS_DIR / name
    if not target.is_dir():
        return None
    return target


def _safe_leaf_name(name: str) -> bool:
    """Reject path separators / traversal so callers stay inside one directory."""
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name and not name.startswith(".")


def _safe_session_file(agent_dir: Path, sname: str) -> Path | None:
    if not _safe_leaf_name(sname):
        return None
    base = (agent_dir / "sessions").resolve()
    target = (base / sname).resolve()
    if not target.is_relative_to(base):
        return None
    return target


def _safe_subdir_file(agent_dir: Path, subdir: str, fname: str) -> Path | None:
    """通用版：解析 <agent_dir>/<subdir>/<fname>，校验不越界。
    用于 reports/ / data/ / 任何 agent 内部子目录的单文件读取。"""
    if not _safe_leaf_name(fname) or not _safe_leaf_name(subdir):
        return None
    base = (agent_dir / subdir).resolve()
    target = (base / fname).resolve()
    if not target.is_relative_to(base):
        return None
    return target

def _read(p: Path, limit: int | None = None) -> str | None:
    try:
        if limit is not None:
            return read_text_prefix(p, limit)[0]
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _mtime(p: Path) -> str | None:
    try: return datetime.fromtimestamp(p.stat().st_mtime).isoformat()
    except OSError: return None
def _size(p: Path) -> int:
    try: return p.stat().st_size
    except OSError: return 0
def _parse_frontmatter(text: str) -> dict:
    if not text.startswith("---\n"): return {}
    idx = text.find("\n---\n", 4)
    if idx == -1: return {}
    fm = {}
    for line in text[4:idx].strip().split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line: continue
        k, _, v = line.partition(":")
        fm[k.strip()] = v.strip().strip("'\"")
    return fm
def _parse_sections(text: str) -> dict:
    s = {}; cur = None
    for line in text.split("\n"):
        if line.startswith("## "): cur = line[3:].strip(); s[cur] = []
        elif cur and line.strip(): s[cur].append(line.strip())
    return s

# ── 列表 ────────────────────────────────────────────────

@router.get("/list")
async def list_agents():
    agents = []
    if not AGENTS_DIR.exists(): return {"agents": []}
    jobs = []
    jf = CRON_DIR / "jobs.json"
    if jf.exists():
        try: jobs = json.loads(jf.read_text()).get("jobs", [])
        except (OSError, json.JSONDecodeError): pass
    rs = {}
    sf = CRON_DIR / ".runner_state.json"
    if sf.exists():
        try: rs = json.loads(sf.read_text())
        except (OSError, json.JSONDecodeError): pass
    for d in sorted(AGENTS_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith("_"): continue
        md = d / "AGENT.md"; ctx = d / "context.md"; mem = d / "MEMORY.md"
        txt = _read(md) or ""; fm = _parse_frontmatter(txt)
        rd = d / "reports"; sd = d / "sessions"
        rpts = sorted(rd.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True) if rd.exists() else []
        sess = sorted(sd.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True) if sd.exists() else []
        lr = None
        if rpts: lr = {"name": rpts[0].name, "modified": _mtime(rpts[0]), "size": _size(rpts[0])}
        ajs = [j for j in jobs if j.get("agentId") == d.name]
        sch = [{"id": j.get("id", j.get("name")), "name": j.get("name", j.get("id")),
                "schedule": j.get("schedule", {}), "enabled": j.get("enabled", True)} for j in ajs]
        for ss in sch:
            sk = f"next:{ss['id']}"
            if sk in rs: ss["nextRun"] = rs[sk]
        agents.append({
            "name": d.name, "displayName": fm.get("name", d.name),
            "description": fm.get("description", ""), "model": fm.get("model", "—"),
            "mode": fm.get("mode", "subagent"),
            "hasContext": ctx.exists(), "hasMemory": mem.exists(),
            "contextSize": _size(ctx), "contextUpdated": _mtime(ctx),
            "reportCount": len(rpts), "sessionCount": len(sess),
            "latestReport": lr, "jobSchedules": sch,
        })
    return {"agents": agents, "total": len(agents)}


# ── 执行状态（必须在 /{name}/... 之前，避免 FastAPI 路由匹配覆盖） ──

@router.get("/execution/status")
async def execution_status():
    rd = CRON_DIR / "runs"; ed = CRON_DIR / "exec_logs"
    jr = {}
    if rd.exists():
        for f in sorted(rd.glob("*.jsonl")):
            jid = f.stem; lines = []
            try:
                for l in f.read_text().strip().split("\n"):
                    if l.strip(): lines.append(json.loads(l.strip()))
            except (OSError, json.JSONDecodeError): pass
            if lines:
                last = lines[-1]; total = len(lines)
                ok = sum(1 for r in lines if r.get("status") == "ok")
                jr[jid] = {
                    "total": total, "ok": ok, "fail": total - ok,
                    "successRate": round(ok / total * 100) if total else 0,
                    "lastStatus": last.get("status"), "lastTs": last.get("ts"),
                    "lastSummary": (last.get("summary", "") or "")[:200],
                    "lastError": (last.get("error", "") or "")[:200],
                    "isRunning": last.get("status") == "started",
                    "lastRunId": last.get("runId", ""), "lastPid": last.get("pid", 0),
                }
    ar = []
    if ed.exists():
        now = time.time()
        for f in sorted(ed.glob("*.log"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            if now - f.stat().st_mtime > 3600: continue
            fn = f.stem; parts = fn.rsplit("-", 1)
            jid = parts[0] if len(parts) == 2 else fn
            tail = ""
            try:
                c = f.read_text(); tail = c[-500:] if len(c) > 500 else c
            except OSError: pass
            ar.append({"jobId": jid, "logFile": f.name,
                       "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(),
                       "size": f.stat().st_size, "tail": tail})
    return {"jobs": jr, "activeRuns": ar}


# ── 报告列表（必须在 /{name}/status 之前） ──────────────────

@router.get("/{name}/reports")
async def agent_reports(name: str, limit: int = Query(10, ge=1, le=100)):
    d = _safe_agent_dir(name)
    if d is None or not d.exists(): return JSONResponse({"error": f"Agent '{name}' 不存在"}, 404)
    rd = d / "reports"
    if not rd.exists(): return {"agent": name, "reports": [], "count": 0}
    rpts = []
    for f in sorted(rd.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        rpts.append({"name": f.name, "size": _size(f), "modified": _mtime(f),
                     "content": _read(f, 3000) or ""})
    return {"agent": name, "reports": rpts, "count": len(rpts)}


# ── 单 Agent 详情 ─────────────────────────────────────────

@router.get("/{name}/status")
async def agent_status(name: str):
    d = _safe_agent_dir(name)
    if d is None or not d.exists() or not d.is_dir():
        return JSONResponse({"error": f"Agent '{name}' 不存在"}, 404)
    md = d / "AGENT.md"; ctx_file = d / "context.md"; mem_file = d / "MEMORY.md"
    txt = _read(md) or ""; fm = _parse_frontmatter(txt)
    ctx = _read(ctx_file) or ""; sections = _parse_sections(ctx)
    rd = d / "reports"; sd = d / "sessions"; dd = d / "data"
    rpts = []
    if rd.exists():
        for f in sorted(rd.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:10]:
            c = _read(f, 400); rpts.append({"name": f.name, "size": _size(f), "modified": _mtime(f), "preview": c if c else ""})
    sess = []
    if sd.exists():
        for f in sorted(sd.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            c = _read(f, 300); sess.append({"name": f.name, "size": _size(f), "modified": _mtime(f), "preview": c if c else ""})
    dff = []
    if dd.exists():
        for f in sorted(dd.glob("*"), key=lambda x: x.stat().st_mtime, reverse=True)[:20]:
            if f.is_file():
                c = _read(f, 300); dff.append({"name": f.name, "size": _size(f), "modified": _mtime(f), "preview": c if c else ""})
    kf = {}
    for line in ctx.split("\n"):
        line = line.strip()
        for label in ["总体仓位", "策略版本", "最后更新", "最后操作", "跟踪周期"]:
            if line.startswith(f"**{label}**"):
                kf[label] = line.split(":", 1)[-1].strip()
    return {
        "name": d.name, "displayName": fm.get("name", d.name),
        "description": fm.get("description", ""), "model": fm.get("model", "—"),
        "mode": fm.get("mode", "subagent"),
        "hasContext": ctx_file.exists(), "hasMemory": mem_file.exists(),
        "contextSize": _size(ctx_file), "contextUpdated": _mtime(ctx_file),
        "sections": list(sections.keys()), "keyFields": kf,
        "agentDefSize": _size(md), "reports": rpts, "sessions": sess, "dataFiles": dff,
    }


# ── 会话详情 ──────────────────────────────────────────────

@router.get("/{name}/session/{sname}")
async def agent_session(name: str, sname: str):
    d = _safe_agent_dir(name)
    if d is None: return JSONResponse({"error": "Agent 不存在"}, 404)
    sf = _safe_session_file(d, sname)
    if sf is None: return JSONResponse({"error": "路径越界"}, 403)
    if not sf.exists() or not sf.is_file(): return JSONResponse({"error": "Session 不存在"}, 404)
    return {"name": sname, "content": _read(sf) or ""}


# ── 报告全文 / 数据文件全文（modal 预览用） ────────────────
# /reports 和 /status 列表 API 各自只返回截断 preview（前 3000 / 300 字符），
# 给 dashboard modal 看完整内容时调下面的单文件端点。

@router.get("/{name}/report/{rname}")
async def agent_report_full(name: str, rname: str):
    d = _safe_agent_dir(name)
    if d is None: return JSONResponse({"error": "Agent 不存在"}, 404)
    rf = _safe_subdir_file(d, "reports", rname)
    if rf is None: return JSONResponse({"error": "路径越界"}, 403)
    if not rf.exists() or not rf.is_file():
        return JSONResponse({"error": "Report 不存在"}, 404)
    return {"name": rname, "size": _size(rf), "modified": _mtime(rf),
            "content": _read(rf) or ""}


@router.get("/{name}/data/{fname}")
async def agent_data_full(name: str, fname: str):
    d = _safe_agent_dir(name)
    if d is None: return JSONResponse({"error": "Agent 不存在"}, 404)
    df = _safe_subdir_file(d, "data", fname)
    if df is None: return JSONResponse({"error": "路径越界"}, 403)
    if not df.exists() or not df.is_file():
        return JSONResponse({"error": "数据文件不存在"}, 404)
    # data/ 下大文件可能很大（几 MB JSON），加个软上限避免内存炸：
    # 4 MB 字符 ~ 等价 4 MB 文本，超过返回截断标志，让前端提示。
    LIMIT = 4 * 1024 * 1024
    try:
        raw, truncated = read_text_prefix(df, LIMIT)
    except OSError:
        raw, truncated = "", False
    return {"name": fname, "size": _size(df), "modified": _mtime(df),
            "content": raw[:LIMIT], "truncated": truncated}
