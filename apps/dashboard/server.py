#!/usr/bin/env python3
"""fin-Agent System Dashboard — FastAPI Server"""

import os, json, asyncio, secrets, logging, ipaddress, re, sys
import urllib.request, urllib.error
from pathlib import Path
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import httpx

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response, RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from api.white_pig import router as white_pig_router
from api.agents import router as agents_router
from api.cron import router as cron_router
from api.memory import router as sessions_router
from api.skills import router as skills_router
from api.system import router as system_router
from api.alerts import router as alerts_router
from api.quality import router as quality_router
from api.audit import router as audit_router
from api.sse import router as sse_router
from api.bgjob import router as bgjob_router
from api.subtasks import router as subtasks_router
from api.agent_chat import router as agent_chat_router
from api.agent_sessions import router as agent_sessions_router
from api.model_config import router as model_config_router
from api.open_platform_probe import router as open_platform_probe_router

logger = logging.getLogger("dashboard")

# ─── Auth ────────────────────────────────────────────────
# Single shared token. Anyone with the token has full control of the dashboard.
# Bind to 0.0.0.0 is intentional (the operator wants external access), so
# auth is non-negotiable. The token file is mode 0600 in the operator's home.
TOKEN_FILE = Path(os.getenv("DASHBOARD_TOKEN_FILE", os.path.expanduser("~/.system-dashboard/token")))
COOKIE_NAME = "dashboard_token"
HEADER_NAME = "X-Dashboard-Token"
COOKIE_SECURE = os.getenv("DASHBOARD_COOKIE_SECURE", "").lower() in {"1", "true", "yes", "on"}

def _load_or_create_token() -> str:
    if TOKEN_FILE.exists():
        try:
            t = TOKEN_FILE.read_text().strip()
            if t:
                return t
        except OSError:
            pass
    # First run — generate
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    TOKEN_FILE.write_text(token)
    try:
        TOKEN_FILE.chmod(0o600)
        TOKEN_FILE.parent.chmod(0o700)
    except OSError:
        pass
    return token

DASHBOARD_TOKEN = _load_or_create_token()

app = FastAPI(title="fin-Agent Dashboard", version="0.1.0")

# Paths the auth middleware lets through unconditionally. Keep this tiny:
# /static/findata/reports is mounted from generated report output and must stay
# behind the dashboard cookie/header.
PUBLIC_PATHS_PREFIX: tuple[str, ...] = ()
PUBLIC_PATHS_EXACT = {"/favicon.ico"}


def _auth_ok(request: Request) -> bool:
    """Check header → cookie. Tokens are never accepted in URLs."""
    hdr = request.headers.get(HEADER_NAME)
    if hdr and secrets.compare_digest(hdr, DASHBOARD_TOKEN):
        return True
    cookie = request.cookies.get(COOKIE_NAME)
    if cookie and secrets.compare_digest(cookie, DASHBOARD_TOKEN):
        return True
    return False


async def _login_response(request: Request) -> Response:
    body = await request.body()
    token = ""
    next_url = "/"
    try:
        form = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=False)
        token = (form.get("token") or [""])[0].strip()
        next_url = _sanitize_login_redirect((form.get("next") or [""])[0])
    except ValueError:
        token = ""
    if not token or not secrets.compare_digest(token, DASHBOARD_TOKEN):
        return HTMLResponse(_LOGIN_HTML, status_code=401)
    response = RedirectResponse(url=next_url, status_code=303)
    response.set_cookie(
        key=COOKIE_NAME,
        value=DASHBOARD_TOKEN,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        max_age=60 * 60 * 24 * 30,
    )
    return response


def _sanitize_login_redirect(raw: str) -> str:
    """Allow only same-origin relative redirects captured by the login page."""
    value = (raw or "").strip()
    if not value or any(c in value for c in "\r\n"):
        return "/"
    if value.startswith("#"):
        return "/" + value
    if not value.startswith("/") or value.startswith(("//", "/\\")):
        return "/"
    return value


# CSRF: cookie auth alone isn't enough — a malicious page could still POST
# cross-origin and the browser will attach our cookie. Require state-changing
# requests to either present the explicit token header (a CORS preflight will
# block cross-origin requests from setting a custom header without the server
# acknowledging it via Access-Control-Allow-Headers, but we don't acknowledge
# arbitrary origins) OR have an Origin/Referer that matches the request host.
STATE_CHANGING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}


def _csrf_ok(request: Request) -> bool:
    if request.method not in STATE_CHANGING_METHODS:
        return True
    # Explicit token header is itself proof — a cross-origin script can't
    # add this header without an Access-Control-Allow-Headers grant we don't issue.
    hdr = request.headers.get(HEADER_NAME)
    if hdr:
        return secrets.compare_digest(hdr, DASHBOARD_TOKEN)
    origin = request.headers.get("origin") or ""
    referer = request.headers.get("referer") or ""
    host = request.headers.get("host") or ""
    if not host:
        return False

    def _same_host(url: str) -> bool:
        if not url:
            return False
        # cheap-and-correct: host must appear right after scheme://
        try:
            after_scheme = url.split("://", 1)[1] if "://" in url else url
            url_host = after_scheme.split("/", 1)[0]
            return url_host == host
        except IndexError:
            return False

    if origin and _same_host(origin):
        return True
    # Browsers often omit Origin on same-origin GETs; for state-changing
    # requests Origin is normally present. Referer is the fallback.
    if referer and _same_host(referer):
        return True
    return False


def _with_cache_headers(path: str, response: Response) -> Response:
    if path.startswith("/static/findata/reports"):
        response.headers["Cache-Control"] = "private, no-store"
    elif path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "private, max-age=86400")
    elif path in PUBLIC_PATHS_EXACT:
        response.headers.setdefault("Cache-Control", "public, max-age=86400")
    return response


_LOGIN_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Dashboard auth</title>
<style>body{font-family:system-ui,sans-serif;background:#0e0e10;color:#eee;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{background:#1a1a1d;border:1px solid #2a2a2e;padding:24px 32px;border-radius:8px;max-width:480px}
h1{margin-top:0;font-size:18px}p{color:#aaa;line-height:1.5;font-size:14px}code{background:#0e0e10;padding:2px 6px;border-radius:3px;font-size:12px}
input{background:#0e0e10;color:#eee;border:1px solid #2a2a2e;padding:8px 12px;border-radius:4px;width:100%;font-family:monospace;font-size:13px;box-sizing:border-box}
button{background:#0066cc;color:#fff;border:none;padding:8px 16px;border-radius:4px;margin-top:8px;cursor:pointer}</style></head>
<body><div class="box"><h1>🔐 Dashboard auth required</h1>
<p>Provide the dashboard token to continue. The token is stored at
<code>~/.system-dashboard/token</code> on the server (mode 0600).</p>
<form method="post" action="/login"><input type="hidden" name="next" id="login-next" value="/"><input name="token" placeholder="paste token here" autofocus required><button type="submit">Sign in</button></form>
<p style="margin-top:20px;font-size:12px;color:#888">Once accepted, the token is stored in an HttpOnly cookie scoped to this host.</p>
<script>(function(){var n=document.getElementById('login-next');if(n){n.value=location.pathname+location.search+location.hash;}})();</script>
</div></body></html>"""


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path

    if path == "/login" and request.method == "POST":
        return await _login_response(request)

    # Static assets require auth too; generated reports live under /static.
    if path in PUBLIC_PATHS_EXACT or any(path.startswith(p) for p in PUBLIC_PATHS_PREFIX):
        response = await call_next(request)
        return _with_cache_headers(path, response)

    # API: require token, never auto-redirect (clients should use the header)
    if path.startswith("/api/"):
        if not _auth_ok(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if not _csrf_ok(request):
            return JSONResponse({"error": "csrf check failed"}, status_code=403)
        return await call_next(request)

    # Everything else (i.e. "/" and static assets): require header/cookie auth.
    if _auth_ok(request):
        response = await call_next(request)
        return _with_cache_headers(path, response)

    return HTMLResponse(_LOGIN_HTML, status_code=401)


app.include_router(white_pig_router)
app.include_router(agents_router)
app.include_router(cron_router)
app.include_router(sessions_router)
app.include_router(skills_router)
app.include_router(system_router)
app.include_router(alerts_router)
app.include_router(quality_router)
app.include_router(audit_router)
app.include_router(sse_router)
app.include_router(bgjob_router)
app.include_router(subtasks_router)
app.include_router(agent_chat_router)
app.include_router(agent_sessions_router)
app.include_router(model_config_router)
app.include_router(open_platform_probe_router)
# CORS: controlled via DASHBOARD_CORS_ORIGINS env var. Defaults to same-origin
# only (empty list = browser blocks cross-origin). The operator can whitelist
# specific origins; wildcard "*" is rejected to prevent accidental exposure.
_cors_raw = os.getenv("DASHBOARD_CORS_ORIGINS", "").strip()
_cors_origins = [o.strip() for o in _cors_raw.split(",") if o.strip()] if _cors_raw else []
if _cors_origins:
    if "*" in _cors_origins:
        print(
            "FATAL: DASHBOARD_CORS_ORIGINS='*' is rejected. List explicit origins.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
        allow_headers=[HEADER_NAME, "Content-Type"],
    )

def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validated_upstream_url(env_name: str, default: str) -> str:
    raw = os.getenv(env_name, default).strip().rstrip("/")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        print(f"FATAL: {env_name} must be an absolute http(s) URL.", file=sys.stderr)
        raise SystemExit(1)
    allow_remote = os.getenv("DASHBOARD_ALLOW_REMOTE_UPSTREAMS", "").lower() in {"1", "true", "yes", "on"}
    if not allow_remote and not _is_loopback_host(parsed.hostname):
        print(
            f"FATAL: {env_name} must point to a loopback host unless "
            "DASHBOARD_ALLOW_REMOTE_UPSTREAMS=1 is set.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    return raw


FIN_DATA_URL = _validated_upstream_url("FIN_DATA_URL", "http://localhost:8000")
RESONANCE_URL = _validated_upstream_url("RESONANCE_URL", "http://localhost:8002")
IFUND_URL = _validated_upstream_url("IFUND_URL", "http://localhost:8003")


# Config
CONFIG = {
    "fin_data_url": FIN_DATA_URL,
    "ifund_url": IFUND_URL,
    "workspace": Path(os.getenv("WORKSPACE_PATH", "/root/.config/opencode")),
    "memory": Path(os.getenv("MEMORY_PATH", "/root/.config/opencode/memory")),
    # 长期跟踪类 agent（stock-tracker / ash-daily 等）的真源在 ai-agent-platform
    # 仓库内；opencode / Claude Code 入口通过 symlink 共享同一份。dashboard 默认
    # 列出真源目录下的所有 agent。AGENTS_PATH 可覆盖以观测其他位置（如调试用）。
    "agents": Path(os.getenv("AGENTS_PATH", "/root/workspace/ai-agent-platform/agents")),
    "cron_jobs": Path(os.getenv("CRON_JOBS_PATH", "/root/.config/opencode/cron/jobs.json")),
    "cron_runs": Path(os.getenv("CRON_RUNS_PATH", "/root/.config/opencode/cron/runs")),
    "docs": Path(os.getenv("DOCS_ROOT", "/root/")).expanduser(),
    "skills": Path(os.getenv("SKILLS_PATH", "/root/.config/opencode/skills")),
}

# ─── Static Files ───────────────────────────────────────
@app.get("/")
async def root():
    """Serve index.html after authentication."""
    html_path = Path(__file__).parent / "static" / "index.html"
    try:
        html = html_path.read_text(encoding="utf-8")
    except OSError:
        logger.exception("failed to read dashboard index")
        return JSONResponse({"error": "index_unavailable"}, 500)
    # Ensure dashboard API fetches carry the same-origin cookie. Do not expose
    # DASHBOARD_TOKEN to browser JavaScript; HttpOnly cookie + CSRF checks are
    # enough for the SPA.
    inject = (
        "<script>(function(){const f=window.fetch;window.fetch=function(input,init){"
        "init=init||{};const url=typeof input==='string'?input:(input&&input.url)||'';"
        "if(url.indexOf('/api/')===0||url.indexOf(location.origin+'/api/')===0){"
        "init.credentials=init.credentials||'same-origin';}"
        "return f.call(this,input,init);};})();"
        "</script>"
    )
    if "</head>" in html:
        html = html.replace("</head>", inject + "</head>", 1)
    else:
        html = inject + html
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})

# ─── Dashboard API ──────────────────────────────────────
def _http_get_status(url: str, timeout: int = 3) -> tuple[int, bytes | None]:
    """Sync helper for one-shot GET — returns (status_code, body) or (0, None).
    Wrapped in asyncio.to_thread by callers so the event loop isn't blocked."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.read()
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, None


@app.get("/api/dashboard/status")
async def dashboard_status():
    """系统总览状态"""
    now = datetime.now()
    is_weekday = now.weekday() < 5

    # Check fin-data health off the event loop. Previously this synchronous
    # urlopen sat right inside the async handler — every request blocked
    # the loop for up to 3 seconds, killing SSE / parallel requests.
    #
    # 并行 ping 两路：/sources（Tushare 入口）+ /aspd/health（直连数据源）。
    # 任一 200 即认 fin-data 服务存活；ASPD 单独算上游可用率。
    fin_url = CONFIG["fin_data_url"]
    sources_task = asyncio.to_thread(_http_get_status, f"{fin_url}/api/v1/sources", 3)
    aspd_task = asyncio.to_thread(_http_get_status, f"{fin_url}/api/v1/aspd/health", 3)
    (fin_status, _), (aspd_status, aspd_body) = await asyncio.gather(sources_task, aspd_task)
    fin_ok = fin_status == 200 or aspd_status == 200

    # 解析 ASPD 上游快照：source_count + ok / fail 个数（用于总览展示）
    aspd_summary = {
        "ok": False,
        "source_count": 0,
        "ok_count": 0,
        "fail_count": 0,
    }
    if aspd_status == 200 and aspd_body:
        try:
            aspd_data = json.loads(aspd_body.decode("utf-8"))
            if not isinstance(aspd_data, dict):
                raise TypeError("ASPD health payload is not an object")
            sources = aspd_data.get("sources") or {}
            if not isinstance(sources, dict):
                sources = {}
            ok_n = sum(1 for v in sources.values() if isinstance(v, dict) and v.get("status") == "ok")
            fail_n = sum(1 for v in sources.values() if isinstance(v, dict) and v.get("status") == "fail")
            aspd_summary = {
                "ok": True,
                "source_count": int(aspd_data.get("source_count") or len(sources)),
                "ok_count": ok_n,
                "fail_count": fail_n,
            }
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
            aspd_summary["ok"] = False

    # Count skills — 跟 /api/skills/list 同一套过滤：忽略 .git/.venv 等
    # 隐藏目录与 _template 这类内部模板。
    skills_count = 0
    if CONFIG["skills"].is_dir():
        try:
            skills_count = len([
                d for d in CONFIG["skills"].iterdir()
                if d.is_dir() and not d.name.startswith((".", "_"))
            ])
        except OSError:
            logger.warning("failed to count skills", exc_info=True)

    agim_dir = Path(os.path.expanduser("~/.agim"))
    agim_workspace = Path(os.path.expanduser("~/.agim-workspaces/agim"))
    agim_available = agim_dir.exists() or agim_workspace.exists()

    agim_skill_roots = (
        agim_workspace / "skills",
        agim_workspace / ".skills",
        agim_dir / "skills",
    )
    seen_agim_skills: set[str] = set()
    for skill_root in agim_skill_roots:
        if not skill_root.is_dir():
            continue
        try:
            for skill_file in skill_root.rglob("SKILL.md"):
                rel_parts = skill_file.relative_to(skill_root).parts
                if any(part.startswith((".", "_")) for part in rel_parts):
                    continue
                seen_agim_skills.add(str(skill_file.resolve()))
        except OSError:
            continue
    agim_skills_count = len(seen_agim_skills)

    # Count agents
    agents = []
    if CONFIG["agents"].is_dir():
        try:
            agent_dirs = list(CONFIG["agents"].iterdir())
        except OSError:
            logger.warning("failed to list agents", exc_info=True)
            agent_dirs = []
        for d in agent_dirs:
            try:
                if not d.is_dir() or d.name.startswith("_"):
                    continue
                ctx_file = d / "context.md"
                mtime = ctx_file.stat().st_mtime if ctx_file.exists() else 0
                agents.append({
                    "name": d.name,
                    "hasContext": ctx_file.exists(),
                    "lastUpdated": datetime.fromtimestamp(mtime).isoformat() if mtime else None
                })
            except OSError:
                logger.warning("failed to inspect agent dir=%s", d, exc_info=True)

    # Sessions across all sources (opencode SQLite + claude-code/codex jsonl + agim json).
    # Reuses the same stat helpers behind /api/sessions/stats so the top card
    # numbers match the per-source breakdown the user sees on the Sessions page.
    # Each source is wrapped in its own try — if e.g. _oc_stats hits a schema
    # drift, claude-code/codex still report.
    sessions_per_source: dict[str, int] = {}
    session_count = 0
    session_recent = []
    try:
        from api.memory import _oc_stats as _mem_oc_stats
    except Exception:
        _mem_oc_stats = None
    try:
        from api.memory import _claude_stats as _mem_claude_stats
    except Exception:
        _mem_claude_stats = None
    try:
        from api.memory import _codex_stats as _mem_codex_stats
    except Exception:
        _mem_codex_stats = None
    try:
        from api.memory import _agim_stats as _mem_agim_stats
    except Exception:
        _mem_agim_stats = None
    try:
        from api.memory import _pi_stats as _mem_pi_stats
    except Exception:
        _mem_pi_stats = None
    try:
        from api.memory import _cursor_stats as _mem_cursor_stats
    except Exception:
        _mem_cursor_stats = None

    def _safe_total(fn):
        if fn is None:
            return None
        try:
            d = fn()
            return int((d or {}).get("total", 0) or 0)
        except Exception:
            return None

    def _safe_runtime_stats(fn) -> dict[str, int]:
        if fn is None:
            return {"sessions": 0, "bgjobs": 0}
        try:
            d = fn()
            return {
                "sessions": int((d or {}).get("sessions", 0) or 0),
                "bgjobs": int((d or {}).get("bgjobs", 0) or 0),
            }
        except Exception:
            return {"sessions": 0, "bgjobs": 0}

    oc_total = _safe_total(_mem_oc_stats)
    claude_total = _safe_total(_mem_claude_stats)
    codex_total = _safe_total(_mem_codex_stats)
    agim_stats = _safe_runtime_stats(_mem_agim_stats)
    pi_stats = _safe_runtime_stats(_mem_pi_stats)
    cursor_stats = _safe_runtime_stats(_mem_cursor_stats)

    # Last-resort opencode count: direct SQLite query if the stat helper failed
    # (schema drift, missing tables). Keeps the top card alive on cold installs.
    if oc_total is None:
        conn = None
        try:
            import sqlite3
            db_path = Path(os.path.expanduser("~/.local/share/opencode/opencode.db"))
            if db_path.exists():
                conn = sqlite3.connect(str(db_path))
                row = conn.execute("SELECT COUNT(*) FROM session WHERE time_archived IS NULL").fetchone()
                oc_total = row[0] if row else 0
        except Exception:
            oc_total = None
        finally:
            if conn is not None:
                conn.close()

    if oc_total is not None:
        sessions_per_source["opencode"] = oc_total
        session_count += oc_total
    if claude_total is not None:
        sessions_per_source["claude-code"] = claude_total
        session_count += claude_total
    if codex_total is not None:
        sessions_per_source["codex"] = codex_total
        session_count += codex_total
    sessions_per_source["agim"] = agim_stats["sessions"]
    session_count += agim_stats["sessions"]
    sessions_per_source["pi"] = pi_stats["sessions"]
    session_count += pi_stats["sessions"]
    sessions_per_source["cursor"] = cursor_stats["sessions"]
    session_count += cursor_stats["sessions"]

    # Runtime panel — one card per agent runtime (claude-code / opencode /
    # codex / agim / pi / cursor) with sessions + bgjob counts. Counting bgjobs reads each
    # source's index.json (cheap; updated by the bgjob CLI on every start).
    # We don't surface "running" here because that requires probing each
    # process — drill-down lives on the dedicated /bgjob page.
    def _bgjob_total(root: str) -> int | None:
        idx = Path(os.path.expanduser(root)) / "index.json"
        if not idx.is_file():
            return None
        try:
            return len((json.loads(idx.read_text()) or {}).get("jobs", []))
        except Exception:
            return None

    runtimes = {
        "claude-code": {
            "sessions": claude_total,
            "bgjobs": _bgjob_total("~/.claude/bgjobs"),
            "label": "Claude Code", "icon": "🧠",
        },
        "opencode": {
            "sessions": oc_total,
            "bgjobs": _bgjob_total("~/.config/opencode/bgjobs"),
            "label": "OpenCode", "icon": "🔧",
        },
        "codex": {
            "sessions": codex_total,
            "bgjobs": _bgjob_total("~/.codex/bgjobs"),
            "label": "Codex", "icon": "⚙️",
        },
        "agim": {
            "sessions": agim_stats["sessions"],
            "bgjobs": agim_stats["bgjobs"],
            "label": "Agim", "icon": "🧩",
        },
        "pi": {
            "sessions": pi_stats["sessions"],
            "bgjobs": pi_stats["bgjobs"],
            "label": "Pi", "icon": "π",
        },
        "cursor": {
            "sessions": cursor_stats["sessions"],
            "bgjobs": cursor_stats["bgjobs"],
            "label": "Cursor", "icon": "🖱️",
        },
    }

    # opencode "recent sessions" sidebar — only opencode has titles + timestamps
    # in a fast-to-query shape (SQLite). Claude/codex would require iterating
    # JSONL files which is slower; we keep this card opencode-only.
    conn = None
    try:
        import sqlite3
        db_path = Path(os.path.expanduser("~/.local/share/opencode/opencode.db"))
        if db_path.exists():
            conn = sqlite3.connect(str(db_path))
            rows = conn.execute(
                "SELECT title, time_created FROM session WHERE time_archived IS NULL ORDER BY time_created DESC LIMIT 5"
            ).fetchall()
            for r in rows:
                session_recent.append({
                    "title": r[0] or "(untitled)",
                    "created": datetime.fromtimestamp(r[1] / 1000).isoformat() if r[1] else None,
                })
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()

    # Cron status
    cron_status = {"total": 0, "enabled": 0, "lastRunOk": 0, "recentRuns": []}
    if CONFIG["cron_jobs"].exists():
        try:
            jobs_data = json.loads(CONFIG["cron_jobs"].read_text())
            jobs = jobs_data.get("jobs", []) if isinstance(jobs_data, dict) else []
            if not isinstance(jobs, list):
                jobs = []
            cron_status["total"] = len(jobs)
            cron_status["enabled"] = sum(1 for j in jobs if isinstance(j, dict) and j.get("enabled"))
        except (OSError, json.JSONDecodeError):
            pass

    # Recent cron runs
    if CONFIG["cron_runs"].is_dir():
        run_entries: list[tuple[float, Path]] = []
        try:
            candidates = CONFIG["cron_runs"].glob("*.jsonl")
            for rf in candidates:
                try:
                    run_entries.append((rf.stat().st_mtime, rf))
                except OSError:
                    continue
        except OSError:
            run_entries = []
        run_files = [rf for _, rf in sorted(run_entries, key=lambda x: x[0], reverse=True)]
        for rf in run_files[:5]:
            try:
                lines = rf.read_text().strip().split("\n")
                last = json.loads(lines[-1]) if lines else {}
                if not isinstance(last, dict):
                    last = {}
                cron_status["recentRuns"].append({
                    "jobId": rf.stem,
                    "status": last.get("status", "unknown"),
                    "ts": last.get("ts"),
                    "summary": (last.get("summary", "") or "")[:200]
                })
                if last.get("status") == "ok":
                    cron_status["lastRunOk"] += 1
            except (OSError, json.JSONDecodeError, IndexError):
                pass

    return {
        "timestamp": now.isoformat(),
        "isWeekday": is_weekday,
        "services": {
            "finData": {"status": "ok" if fin_ok else "error", "port": 8000},
            "dashboard": {"status": "ok", "port": 8001},
            "agim": {
                "status": "ok" if agim_available else "error",
                "workspace": str(agim_workspace),
                "skills": agim_skills_count,
            },
        },
        "aspd": aspd_summary,
        "counts": {
            "skills": skills_count,
            "agimSkills": agim_skills_count,
            "agents": len(agents),
            "sessions": session_count,
            "sessionsPerSource": sessions_per_source,
        },
        "agents": agents,
        "runtimes": runtimes,
        "cron": cron_status,
        "sessions": {"total": session_count, "recent": session_recent},
    }

# ─── Docs API ────────────────────────────────────────────
_DOCS_LIST_LIMIT = 500
_DOCS_MAX_FILE_SIZE = 4 * 1024 * 1024
_DOCS_EXCLUDED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", ".next", ".ssh"}
_DOCS_SENSITIVE_FILES = {".git-credentials", ".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
_DOCS_SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}
_DOCS_DOTDIR_ALLOWLIST = {".agim-workspaces"}


def _docs_env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _docs_root() -> Path:
    return CONFIG["docs"].expanduser().resolve()


def _docs_limit() -> int:
    return max(1, _docs_env_int("DOCS_LIST_LIMIT", _DOCS_LIST_LIMIT))


def _docs_max_file_size() -> int:
    return max(1, _docs_env_int("DOCS_MAX_FILE_SIZE", _DOCS_MAX_FILE_SIZE))


def _docs_rel_parts(target: Path, base: Path) -> tuple[str, ...]:
    rel = target.relative_to(base)
    return tuple(part for part in rel.parts if part not in {"", "."})


def _docs_rel_path(target: Path, base: Path) -> str:
    rel = target.relative_to(base)
    if str(rel) == ".":
        return ""
    return rel.as_posix()


def _docs_has_traversal(raw_path: str) -> bool:
    raw = (raw_path or "").replace("\\", "/")
    return "\x00" in raw or any(part == ".." for part in raw.split("/"))


def _docs_is_sensitive_file(path: Path) -> bool:
    name = path.name.lower()
    return (
        name in _DOCS_SENSITIVE_FILES
        or name.startswith(".env.")
        or any(name.endswith(suffix) for suffix in _DOCS_SENSITIVE_SUFFIXES)
    )


def _docs_has_blocked_part(parts: tuple[str, ...], *, for_file: bool = False) -> bool:
    for index, part in enumerate(parts):
        if part in {"", "."}:
            continue
        lower = part.lower()
        if lower in _DOCS_EXCLUDED_DIRS:
            return True
        if part.startswith(".") and not (index == 0 and part in _DOCS_DOTDIR_ALLOWLIST):
            return True
    return for_file and bool(parts) and _docs_is_sensitive_file(Path(parts[-1]))


def _resolve_docs_target(path: str) -> tuple[Path | None, Path, JSONResponse | None]:
    base = _docs_root()
    raw_path = (path or "").strip()
    if _docs_has_traversal(raw_path):
        return None, base, JSONResponse({"error": "路径越界"}, 403)

    if raw_path in {"", "/"}:
        candidate = base
    else:
        candidate = Path(raw_path) if raw_path.startswith("/") else base / raw_path
    try:
        target = candidate.resolve()
    except OSError:
        return None, base, JSONResponse({"error": "路径无效"}, 400)

    if not (target == base or target.is_relative_to(base)):
        return None, base, JSONResponse({"error": "路径越界"}, 403)

    parts = _docs_rel_parts(target, base)
    if _docs_has_blocked_part(parts, for_file=target.is_file()):
        return None, base, JSONResponse({"error": "路径被排除"}, 403)

    return target, base, None


def _docs_breadcrumb(target: Path, base: Path) -> list[dict[str, str]]:
    breadcrumb = [{"name": str(base), "path": ""}]
    current = Path()
    for part in _docs_rel_parts(target, base):
        current /= part
        breadcrumb.append({"name": part, "path": current.as_posix()})
    return breadcrumb


def _docs_item_excluded(item: Path, base: Path) -> bool:
    try:
        resolved = item.resolve()
    except OSError:
        return True
    if not (resolved == base or resolved.is_relative_to(base)):
        return True
    try:
        parts = _docs_rel_parts(resolved, base)
    except ValueError:
        return True
    return _docs_has_blocked_part(parts, for_file=item.is_file()) or (
        item.is_file() and _docs_is_sensitive_file(item)
    )


@app.get("/api/docs/list")
async def docs_list(path: str = Query("", description="子目录")):
    """列出 DOCS_ROOT 下的文件和目录"""
    target, base, error = _resolve_docs_target(path)
    if error is not None:
        return error
    assert target is not None
    if not target.exists() or not target.is_dir():
        return JSONResponse({"error": "目录不存在"}, 404)

    dirs = []
    regular_files = []
    returned = 0
    limit = _docs_limit()

    try:
        for item in target.iterdir():
            if returned >= limit:
                break
            try:
                if _docs_item_excluded(item, base):
                    continue
                if item.is_dir():
                    dirs.append({"name": item.name, "type": "dir", "path": _docs_rel_path(item.resolve(), base)})
                    returned += 1
                elif item.is_file():
                    stat = item.stat()
                    regular_files.append({
                        "name": item.name,
                        "type": "file",
                        "path": _docs_rel_path(item.resolve(), base),
                        "size": stat.st_size,
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        "mtime_sort": stat.st_mtime,
                    })
                    returned += 1
            except OSError:
                logger.warning("failed to inspect docs item=%s", item, exc_info=True)
    except OSError:
        logger.exception("failed to list docs path=%s", path)
        return JSONResponse({"error": "list_failed"}, 500)

    # 目录按名称排序，文件按修改时间降序
    dirs.sort(key=lambda d: d["name"])
    regular_files.sort(key=lambda f: f["mtime_sort"], reverse=True)
    for f in regular_files:
        del f["mtime_sort"]
    files = dirs + regular_files

    return {
        "path": _docs_rel_path(target, base) or "/",
        "breadcrumb": _docs_breadcrumb(target, base),
        "files": files,
        "count": len(files),
    }

@app.get("/api/docs/read")
async def docs_read(path: str = Query(..., description="文件相对路径")):
    """读取 DOCS_ROOT 下的文本文件内容"""
    target, base, error = _resolve_docs_target(path)
    if error is not None:
        return error
    assert target is not None
    if not target.exists() or not target.is_file():
        return JSONResponse({"error": "文件不存在"}, 404)
    if _docs_is_sensitive_file(target):
        return JSONResponse({"error": "敏感文件禁止读取"}, 403)

    try:
        stat = target.stat()
        max_size = _docs_max_file_size()
        if stat.st_size > max_size:
            return JSONResponse({"error": f"文件过大，最大支持 {max_size} bytes"}, 413)
        content = target.read_text(encoding="utf-8")
        return {
            "path": _docs_rel_path(target, base),
            "name": target.name,
            "content": content,
            "size": stat.st_size,
        }
    except UnicodeDecodeError:
        return JSONResponse({"error": "仅支持 UTF-8 文本文件"}, 400)
    except OSError:
        logger.exception("failed to read docs file path=%s", path)
        return JSONResponse({"error": "read_failed"}, 500)

# ─── fin-data 反向代理 + 静态资源 ──────────────────────────
# 设计：fin-data 服务（:8000）退役自身的 /static 与 / 入口后，dashboard 成为
# 唯一 web entry。这里做两件事：
#
#   1. /api/findata/{path:path} 反代 → http://localhost:8000/{path}
#      自动注入 X-Fin-Data-Token（从 .env 加载，systemd EnvironmentFile 提供），
#      浏览器永远拿不到 fin-data token——比"在 / HTML 模板里 inject token"
#      更安全。
#
#   2. /static/findata 直接服务 fin-data 前端文件（在 dashboard 仓内副本）。
#      其中 reports/ 子目录走 mount 指向 fin-data 的产物目录（默认
#      services/fin_data/reports/，可通过 FIN_DATA_REPORTS_DIR env 覆盖）。
#      fin-data / 外部脚本是 writer，dashboard 进程仅作 reader——这是两个
#      包之间唯一一条隐式 contract，env 化是为了让 fin-data 哪天换路径 /
#      搬机器都不需要 dashboard 跟改代码。
FIN_DATA_TOKEN = os.getenv("FIN_DATA_TOKEN", "").strip().strip("'\"")
# 同机部署兜底：env 没显式给的话，直接读 fin-data 的 token 文件。这样
# systemd unit 不用再写 FIN_DATA_TOKEN=...，dashboard 重启 / fin-data 重新
# 生成 token 都不需要二次同步。文件在 root 私有目录（mode 0600），可读
# 即代表本进程本来就和 fin-data 共享同一信任域。
if not FIN_DATA_TOKEN:
    _fdt_path = Path(os.getenv(
        "FIN_DATA_TOKEN_FILE",
        os.path.expanduser("~/.fin-data/token"),
    ))
    try:
        if _fdt_path.is_file():
            FIN_DATA_TOKEN = _fdt_path.read_text().strip()
    except OSError:
        pass


def _read_env_value(path: Path, key: str) -> str:
    """Read one value from a dotenv file without executing its contents."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    prefix = f"{key}="
    export_prefix = f"export {key}="
    for raw in lines:
        line = raw.strip()
        if line.startswith(export_prefix):
            value = line[len(export_prefix) :]
        elif line.startswith(prefix):
            value = line[len(prefix) :]
        else:
            continue
        return value.strip().strip("'\"")
    return ""


_FIN_DATA_ENV_FILE = Path(
    os.getenv(
        "FIN_DATA_ENV_FILE",
        str(Path(__file__).resolve().parents[2] / "services" / "fin_data" / ".env"),
    )
).expanduser()
FIN_DATA_ADMIN_PASSWORD = (
    os.getenv("FIN_DATA_ADMIN_PASSWORD", "").strip().strip("'\"")
    or _read_env_value(_FIN_DATA_ENV_FILE, "FIN_DATA_ADMIN_PASSWORD")
)
_FINDATA_ADMIN_HEADER_PATHS = frozenset(
    {
        "/api/findata/api/v1/admin/stats/usage",
        "/api/findata/api/v1/cron/monitor",
    }
)
_FINDATA_ADMIN_HEADER_PATTERNS = (
    re.compile(r"/api/findata/api/v1/cron/monitor/\d+/logs"),
)


def _findata_admin_header_path(path: str) -> bool:
    """只读 GET 路径：管理密码由服务端代带，浏览器拿不到。"""
    clean = path.rstrip("/")
    return clean in _FINDATA_ADMIN_HEADER_PATHS or any(
        p.fullmatch(clean) for p in _FINDATA_ADMIN_HEADER_PATTERNS
    )

# 跳过的 hop-by-hop headers + Content-Length（FastAPI/Starlette 自己算）+
# 浏览器带来的 X-Forwarded-* / X-Real-IP / Forwarded：必须剥掉。
# 不能把「看起来像 127.0.0.1」留给 fin-data 的本机旁路：dashboard 自己连的是
# 127.0.0.1:8000，若抹掉转发头，公网用户会被当成直连本机而跳过 token。
# 鉴权靠下面注入的 X-Fin-Data-Token；同时用本进程看到的 client.host 重写
# X-Forwarded-For，让 fin-data 把这次调用识别成反代请求。
_HOP_HEADERS = {
    "host", "connection", "keep-alive", "transfer-encoding", "te",
    "trailer", "upgrade", "proxy-authorization", "proxy-authenticate",
    "content-length", "content-encoding",
    "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host",
    "x-forwarded-port", "x-real-ip", "forwarded",
}

_findata_client: httpx.AsyncClient | None = None
_PROXY_IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS"}
_PROXY_RETRY_STATUSES = {502, 503, 504, 554}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _proxy_timeout(prefix: str, read_default: float) -> httpx.Timeout:
    return httpx.Timeout(
        read_default,
        connect=_env_float(f"{prefix}_CONNECT_TIMEOUT", 2.0),
        read=_env_float(f"{prefix}_READ_TIMEOUT", read_default),
        write=_env_float(f"{prefix}_WRITE_TIMEOUT", 10.0),
        pool=_env_float(f"{prefix}_POOL_TIMEOUT", 2.0),
    )


def _proxy_limits() -> httpx.Limits:
    return httpx.Limits(
        max_connections=_env_int("DASHBOARD_PROXY_MAX_CONNECTIONS", 200),
        max_keepalive_connections=_env_int("DASHBOARD_PROXY_MAX_KEEPALIVE", 50),
        keepalive_expiry=_env_float("DASHBOARD_PROXY_KEEPALIVE_EXPIRY", 30.0),
    )


_FINDATA_PROXY_TIMEOUT = _proxy_timeout("DASHBOARD_FINDATA_PROXY", 45.0)
_RESONANCE_PROXY_TIMEOUT = _proxy_timeout("DASHBOARD_RESONANCE_PROXY", 30.0)
_IFUND_PROXY_TIMEOUT = _proxy_timeout("DASHBOARD_IFUND_PROXY", 300.0)
_PROXY_MAX_RETRIES = max(0, _env_int("DASHBOARD_PROXY_MAX_RETRIES", 2))
_PROXY_RETRY_DELAY_SECONDS = max(
    0.0, _env_float("DASHBOARD_PROXY_RETRY_DELAY_SECONDS", 0.25)
)


async def _proxy_request(
    client: httpx.AsyncClient,
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    content: bytes | None,
) -> httpx.Response:
    method_upper = method.upper()
    attempts = 1 + (_PROXY_MAX_RETRIES if method_upper in _PROXY_IDEMPOTENT_METHODS else 0)
    last_error: httpx.RequestError | None = None

    for attempt in range(attempts):
        try:
            resp = await client.request(
                method=method,
                url=url,
                headers=headers,
                content=content,
            )
        except httpx.RequestError as e:
            last_error = e
            if attempt + 1 < attempts:
                await asyncio.sleep(_PROXY_RETRY_DELAY_SECONDS * (attempt + 1))
                continue
            raise

        if (
            resp.status_code in _PROXY_RETRY_STATUSES
            and attempt + 1 < attempts
            and method_upper in _PROXY_IDEMPOTENT_METHODS
        ):
            await resp.aread()
            await resp.aclose()
            await asyncio.sleep(_PROXY_RETRY_DELAY_SECONDS * (attempt + 1))
            continue
        return resp

    if last_error is not None:
        raise last_error
    raise httpx.RequestError("proxy request failed without response", request=None)


def _proxy_upstream_path(prefix: str, path: str, query: str) -> str:
    prefix = "/" + prefix.strip("/") if prefix else ""
    clean_path = path.lstrip("/")
    upstream = f"{prefix}/{clean_path}" if clean_path else (prefix or "/")
    if query:
        upstream += "?" + query
    return upstream


def _forward_headers(request: Request, *, fin_data: bool) -> dict[str, str]:
    headers = {
        k: v for k, v in request.headers.items()
        if k.lower() not in _HOP_HEADERS and k.lower() != HEADER_NAME.lower()
    }
    if fin_data:
        # Replace, never forward, the browser's forwarding headers. A present
        # X-Forwarded-For forces fin-data to require its token even when the
        # TCP peer is loopback. "unknown" covers a missing ASGI client so the
        # header is still present.
        observed = ""
        if request.client and request.client.host:
            observed = request.client.host.strip()
        headers["X-Forwarded-For"] = observed or "unknown"
        if FIN_DATA_TOKEN:
            headers["X-Fin-Data-Token"] = FIN_DATA_TOKEN
    if (
        fin_data
        and FIN_DATA_ADMIN_PASSWORD
        and request.method.upper() == "GET"
        and _findata_admin_header_path(request.url.path)
    ):
        headers["X-Admin-Password"] = FIN_DATA_ADMIN_PASSWORD
    return headers


def _response_headers(upstream_resp: httpx.Response) -> dict[str, str]:
    return {
        k: v for k, v in upstream_resp.headers.items()
        if k.lower() not in _HOP_HEADERS
    }


async def _forward_proxy(
    client: httpx.AsyncClient,
    request: Request,
    *,
    upstream: str,
    service: str,
    fin_data: bool = False,
) -> Response:
    body = await request.body()
    started = asyncio.get_running_loop().time()
    try:
        upstream_resp = await _proxy_request(
            client,
            method=request.method,
            url=upstream,
            headers=_forward_headers(request, fin_data=fin_data),
            content=body if body else None,
        )
    except httpx.RequestError as e:
        elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
        logger.warning(
            "proxy request failed service=%s method=%s path=%s upstream_path=%s elapsed_ms=%s error_type=%s",
            service,
            request.method,
            request.url.path,
            upstream.split("?", 1)[0],
            elapsed_ms,
            type(e).__name__,
        )
        return JSONResponse({"error": f"{service}_upstream_unreachable"}, 502)

    elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
    logger.info(
        "proxy response service=%s method=%s path=%s upstream_path=%s status=%s elapsed_ms=%s",
        service,
        request.method,
        request.url.path,
        upstream.split("?", 1)[0],
        upstream_resp.status_code,
        elapsed_ms,
    )
    return Response(
        content=upstream_resp.content,
        status_code=upstream_resp.status_code,
        headers=_response_headers(upstream_resp),
        media_type=upstream_resp.headers.get("content-type"),
    )

@app.on_event("startup")
async def _findata_proxy_startup():
    global _findata_client
    _findata_client = httpx.AsyncClient(
        base_url=FIN_DATA_URL,
        timeout=_FINDATA_PROXY_TIMEOUT,
        limits=_proxy_limits(),
        # 关键：fin-data 升级 HTTP/1.1 走 keep-alive，连接池避免每请求建连。
        # 显式连接池 + pool timeout 避免突发并发时排队到默认超时再冒 502。
    )

@app.on_event("shutdown")
async def _findata_proxy_shutdown():
    global _findata_client
    if _findata_client is not None:
        await _findata_client.aclose()
        _findata_client = None


@app.api_route(
    "/api/findata/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def findata_proxy(path: str, request: Request):
    """转发到 :8000，自动注入 X-Fin-Data-Token；body / query / headers 透传。"""
    if _findata_client is None:
        return JSONResponse({"error": "proxy_not_ready"}, 503)

    return await _forward_proxy(
        _findata_client,
        request,
        upstream=_proxy_upstream_path("", path, request.url.query),
        service="findata",
        fin_data=True,
    )



# ─── Resonance 代理 ────────────────────────────────────────
# /resonance/* + /api/etf/* /api/signals/* 等 → http://localhost:8002
# Resonance 后端（8002）有完整原生 API + React SPA。
_RESONANCE_URL = RESONANCE_URL
_RESONANCE_API_PREFIXES = (
    "etf/",
    "etfs/",
    "signals/",
    "resonance/",
    "sentiment/",
    "realtime/",
    "calendar/",
    "data/",
    "supply/",
    "portfolio/",
)
_RESONANCE_API_EXACT = {"stats", "health"}
_resonance_client: "httpx.AsyncClient | None" = None


def _is_resonance_api_path(path: str) -> bool:
    return path in _RESONANCE_API_EXACT or path.startswith(_RESONANCE_API_PREFIXES)

@app.on_event("startup")
async def _resonance_proxy_startup():
    global _resonance_client
    _resonance_client = httpx.AsyncClient(
        base_url=_RESONANCE_URL,
        timeout=_RESONANCE_PROXY_TIMEOUT,
        limits=_proxy_limits(),
    )

@app.on_event("shutdown")
async def _resonance_proxy_stop():
    global _resonance_client
    if _resonance_client is not None:
        await _resonance_client.aclose()
        _resonance_client = None

# ─── 兜底 API 代理（所有未匹配的 /api/* → fin-data）──────
# 放在最后，作为 fallback。Dashboard 自身 /api/findata 优先匹配。
@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def api_fallback_proxy(path: str, request: Request):
    """未匹配的 /api/* 转发：Resonance 路径 → 8002，其他 → fin-data 8000"""
    # 跳过 Dashboard 自身的路径
    if path.startswith("findata/"):
        return JSONResponse({"detail": "Not Found"}, 404)
    # Resonance API 路径 → Resonance 后端（8002）
    is_resonance_api = _is_resonance_api_path(path)
    if is_resonance_api:
        client = _resonance_client
    else:
        client = _findata_client
    if client is None:
        return JSONResponse({"error": "proxy_not_ready"}, 503)
    return await _forward_proxy(
        client,
        request,
        upstream=_proxy_upstream_path("api", path, request.url.query),
        service="resonance" if is_resonance_api else "findata",
        fin_data=not is_resonance_api,
    )


# ─── Resonance 前端直通 ───────────────────────────────────
# /resonance/{path} → http://localhost:8002/resonance/{path}
# 让 Dashboard 用户可以直接访问 Resonance 后端服务的 React SPA。
@app.api_route(
    "/resonance",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
@app.api_route(
    "/resonance/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def resonance_frontend_proxy(request: Request, path: str = ""):
    """代理到 Resonance 后端（8002）的 SPA + API"""
    if _resonance_client is None:
        return JSONResponse({"error": "proxy_not_ready"}, 503)
    return await _forward_proxy(
        _resonance_client,
        request,
        upstream=_proxy_upstream_path("resonance", path, request.url.query),
        service="resonance",
    )


# ─── iFund 前端与 API 直通 ───────────────────────────────
# 浏览器统一访问 /ifund/*；Dashboard 去掉 /ifund 前缀后转发给 :8003。
# 例如 /ifund/api/auth/login -> iFund /api/auth/login，
#      /ifund/assets/app.js   -> iFund /assets/app.js。
_ifund_client: "httpx.AsyncClient | None" = None


@app.on_event("startup")
async def _ifund_proxy_startup():
    global _ifund_client
    _ifund_client = httpx.AsyncClient(
        base_url=IFUND_URL,
        timeout=_IFUND_PROXY_TIMEOUT,
        limits=_proxy_limits(),
    )


@app.on_event("shutdown")
async def _ifund_proxy_stop():
    global _ifund_client
    if _ifund_client is not None:
        await _ifund_client.aclose()
        _ifund_client = None


@app.api_route(
    "/ifund",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
@app.api_route(
    "/ifund/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def ifund_proxy(request: Request, path: str = ""):
    """代理 iFund SPA、静态资源和 API，并保留其独立 JWT 认证。"""
    if _ifund_client is None:
        return JSONResponse({"error": "ifund_upstream_unreachable"}, 503)
    return await _forward_proxy(
        _ifund_client,
        request,
        upstream=_proxy_upstream_path("", path, request.url.query),
        service="ifund",
    )


# ─── Mount static ────────────────────────────────────────
# 顺序敏感：更具体的 prefix（/static/findata/reports）必须先 mount，否则会被
# 后挂的 /static 同名前缀拦截。
#
# reports 目录走 FIN_DATA_REPORTS_DIR env 解耦：systemd unit 会显式提供路径，
# 让 dashboard 不再硬编码 monorepo 内部路径。env 缺省时按 monorepo 当前布局
# 兜底（开发态直接 `python server.py` 也能工作），走相对路径而不是绝对路径
# 是为了让 git clone 到别处也能跑。
_default_reports_dir = (
    Path(__file__).parent.parent.parent / "services" / "fin_data" / "reports"
).resolve()
_findata_reports_dir = Path(
    os.getenv("FIN_DATA_REPORTS_DIR", str(_default_reports_dir))
).resolve()
if _findata_reports_dir.exists():
    app.mount(
        "/static/findata/reports",
        StaticFiles(directory=str(_findata_reports_dir)),
        name="findata-reports",
    )

static_dir = Path(__file__).parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="info")
