"""
Session 管理 API — 支持 opencode（SQLite）与 claude-code（~/.claude/projects/<dir>/<uuid>.jsonl）。

通过 ?source=opencode|claude 切换数据源。默认 opencode 保持向后兼容。
"""

import glob
import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from api.common import internal_error, is_safe_name

router = APIRouter(prefix="/api/sessions", tags=["sessions"])
logger = logging.getLogger("dashboard.sessions")

OPENCODE_DB = Path("/root/.local/share/opencode/opencode.db")
CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
CODEX_SESSIONS = Path.home() / ".codex" / "sessions"


# ============================================================================
# OpenCode (SQLite) — 原实现保持不变
# ============================================================================

def _oc_db():
    conn = sqlite3.connect(str(OPENCODE_DB))
    conn.row_factory = sqlite3.Row
    return conn


def _oc_stats() -> dict[str, Any]:
    if not OPENCODE_DB.exists():
        return {"total": 0, "active": 0, "archived": 0, "daily": {}, "agentCounts": {}}

    conn = _oc_db()
    try:
        total = conn.execute("SELECT COUNT(*) FROM session").fetchone()[0]
        active = conn.execute("SELECT COUNT(*) FROM session WHERE time_archived IS NULL").fetchone()[0]
        archived = total - active

        rows = conn.execute("""
            SELECT date(time_created/1000, 'unixepoch', 'localtime') as day, COUNT(*) as cnt
            FROM session
            WHERE time_created > (cast(strftime('%s', 'now') as integer) - 86400*7) * 1000
            GROUP BY day ORDER BY day
        """).fetchall()
        daily = {r["day"]: r["cnt"] for r in rows}

        agent_rows = conn.execute("""
            SELECT se.data, COUNT(*) as cnt
            FROM session_entry se
            JOIN session s ON s.id = se.session_id
            WHERE se.type = 'agent' AND s.time_archived IS NULL
            GROUP BY se.data
        """).fetchall()
        agent_counts: dict[str, int] = {}
        for r in agent_rows:
            try:
                agent = json.loads(r["data"]).get("name", "unknown")
            except Exception:
                agent = "unknown"
            agent_counts[agent] = agent_counts.get(agent, 0) + r["cnt"]

        return {
            "total": total,
            "active": active,
            "archived": archived,
            "daily": daily,
            "agentCounts": agent_counts,
        }
    finally:
        conn.close()


def _oc_list(limit: int, offset: int) -> dict[str, Any]:
    if not OPENCODE_DB.exists():
        return {"sessions": [], "total": 0}

    conn = _oc_db()
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM session WHERE time_archived IS NULL"
        ).fetchone()[0]

        rows = conn.execute("""
            SELECT s.id, s.title, s.time_created, s.time_updated, s.time_compacting,
                   s.parent_id, s.directory, s.workspace_id,
                   (SELECT COUNT(*) FROM message WHERE session_id = s.id) as msg_count
            FROM session s
            WHERE s.time_archived IS NULL
            ORDER BY s.time_updated DESC
            LIMIT ? OFFSET ?
        """, (limit, offset)).fetchall()

        sessions = []
        now = datetime.now()
        for r in rows:
            created = datetime.fromtimestamp(r["time_created"] / 1000) if r["time_created"] else now
            updated = datetime.fromtimestamp(r["time_updated"] / 1000) if r["time_updated"] else created
            age_hours = (now - updated).total_seconds() / 3600
            removable = r["parent_id"] is None and age_hours > 24

            sessions.append({
                "id": r["id"],
                "title": r["title"] or "(untitled)",
                "created": created.isoformat(),
                "updated": updated.isoformat(),
                "msgCount": r["msg_count"],
                "isChild": r["parent_id"] is not None,
                "parentId": r["parent_id"],
                "directory": r["directory"],
                "ageHours": round(age_hours, 1),
                "removable": removable,
            })

        return {"sessions": sessions, "total": total}
    finally:
        conn.close()


def _oc_detail(session_id: str) -> dict[str, Any] | JSONResponse:
    if not OPENCODE_DB.exists():
        return JSONResponse({"error": "数据库不存在"}, 404)

    conn = _oc_db()
    try:
        row = conn.execute(
            "SELECT * FROM session WHERE id = ?", (session_id,)
        ).fetchone()
        if not row:
            return JSONResponse({"error": "Session 不存在"}, 404)

        msg_count = conn.execute(
            "SELECT COUNT(*) FROM message WHERE session_id = ?", (session_id,)
        ).fetchone()[0]

        return {
            "id": row["id"],
            "title": row["title"] or "(untitled)",
            "created": datetime.fromtimestamp(row["time_created"] / 1000).isoformat() if row["time_created"] else None,
            "updated": datetime.fromtimestamp(row["time_updated"] / 1000).isoformat() if row["time_updated"] else None,
            "archived": datetime.fromtimestamp(row["time_archived"] / 1000).isoformat() if row["time_archived"] else None,
            "msgCount": msg_count,
            "parentId": row["parent_id"],
            "directory": row["directory"],
        }
    finally:
        conn.close()


def _oc_messages(session_id: str, limit: int) -> dict[str, Any] | JSONResponse:
    if not OPENCODE_DB.exists():
        return JSONResponse({"error": "数据库不存在"}, 404)

    conn = _oc_db()
    try:
        # 取最近 N 条消息（按 time_created 倒序），再正向显示
        msg_rows = conn.execute(
            """
            SELECT id, time_created, data FROM message
            WHERE session_id = ?
            ORDER BY time_created DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
        msg_rows = list(reversed(msg_rows))
        if not msg_rows:
            return {"messages": [], "total": 0}

        ids = [r["id"] for r in msg_rows]
        placeholders = ",".join(["?"] * len(ids))
        part_rows = conn.execute(
            f"""
            SELECT message_id, time_created, data FROM part
            WHERE message_id IN ({placeholders})
            ORDER BY time_created
            """,
            ids,
        ).fetchall()
        parts_by_msg: dict[str, list[dict[str, Any]]] = {}
        for pr in part_rows:
            try:
                pdata = json.loads(pr["data"])
            except Exception:
                continue
            parts_by_msg.setdefault(pr["message_id"], []).append(pdata)

        total = conn.execute(
            "SELECT COUNT(*) FROM message WHERE session_id = ?", (session_id,)
        ).fetchone()[0]

        messages = []
        for r in msg_rows:
            try:
                mdata = json.loads(r["data"])
            except Exception:
                mdata = {}
            role = mdata.get("role") or "unknown"
            agent = mdata.get("agent") or mdata.get("mode")
            text_chunks: list[str] = []
            tool_calls: list[str] = []
            for p in parts_by_msg.get(r["id"], []):
                pt = p.get("type")
                if pt == "text":
                    t = p.get("text")
                    if isinstance(t, str) and t.strip():
                        text_chunks.append(t)
                elif pt == "reasoning":
                    t = p.get("text")
                    if isinstance(t, str) and t.strip():
                        text_chunks.append(f"[思考] {t}")
                elif pt in ("tool", "tool-call", "tool-invocation"):
                    name = p.get("tool") or p.get("name") or p.get("toolName") or "?"
                    tool_calls.append(name)
                elif pt == "tool-result":
                    name = p.get("tool") or p.get("name") or p.get("toolName") or "?"
                    tool_calls.append(f"{name}→")
            content = "\n\n".join(text_chunks).strip()
            if not content and tool_calls:
                content = "[工具] " + ", ".join(tool_calls)
            ts = (
                datetime.fromtimestamp(r["time_created"] / 1000).isoformat()
                if r["time_created"]
                else None
            )
            messages.append(
                {
                    "id": r["id"],
                    "role": role,
                    "agent": agent,
                    "timestamp": ts,
                    "content": content,
                    "toolCalls": tool_calls if tool_calls else None,
                }
            )
        return {"messages": messages, "total": total, "returned": len(messages)}
    finally:
        conn.close()


def _oc_archive(session_id: str) -> dict[str, Any] | JSONResponse:
    if not OPENCODE_DB.exists():
        return JSONResponse({"error": "数据库不存在"}, 404)

    conn = _oc_db()
    try:
        now_ms = int(datetime.now().timestamp() * 1000)
        conn.execute(
            "UPDATE session SET time_archived = ? WHERE id = ? AND time_archived IS NULL",
            (now_ms, session_id),
        )
        conn.commit()
        if conn.total_changes:
            return {"ok": True, "id": session_id}
        return JSONResponse({"error": "Session 不存在或已归档"}, 404)
    finally:
        conn.close()


# ============================================================================
# Claude Code (~/.claude/projects/<dir>/<uuid>.jsonl)
# ============================================================================

# 直接打开 jsonl 解析在文件多/大时会变慢；按 (path, mtime, size) 缓存解析结果。
_CLAUDE_META_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CLAUDE_META_CACHE_MAX = 1000

# 项目目录名是 cwd 的特殊编码：/ 和其它分隔符会被替成 -。多数路径可逆地拿回 cwd。
def _decode_project_dir(name: str) -> str:
    # name 形如 "-root-workspace-agim" → "/root/workspace/agim"
    # name 形如 "-tmp" → "/tmp"
    # name "-" → "/"
    if not name.startswith("-"):
        return name
    return "/" + name[1:].replace("-", "/")


def _claude_read_meta(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {"title": None, "cwd": None, "msgCount": 0}

    key = (str(path), int(st.st_mtime_ns), st.st_size)
    cached = _CLAUDE_META_CACHE.get(key)
    if cached is not None:
        return cached

    title: str | None = None
    cwd: str | None = None
    msg_count = 0
    first_user_excerpt: str | None = None

    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                t = e.get("type")
                if t == "ai-title":
                    # 后写的 ai-title 覆盖前面的（会话改名时）
                    candidate = e.get("aiTitle") or e.get("title")
                    if isinstance(candidate, str) and candidate.strip():
                        title = candidate.strip()
                elif t == "summary":
                    # claude 旧版的 summary 事件
                    if not title:
                        s = e.get("summary")
                        if isinstance(s, str) and s.strip():
                            title = s.strip()
                elif t == "user":
                    msg_count += 1
                    if cwd is None:
                        v = e.get("cwd")
                        if isinstance(v, str):
                            cwd = v
                    if first_user_excerpt is None:
                        msg = e.get("message") or {}
                        content = msg.get("content")
                        text = ""
                        if isinstance(content, str):
                            text = content
                        elif isinstance(content, list):
                            parts = []
                            for c in content:
                                if isinstance(c, dict) and isinstance(c.get("text"), str):
                                    parts.append(c["text"])
                            text = " ".join(parts)
                        text = text.strip()
                        if text:
                            first_user_excerpt = text[:60]
                elif t == "assistant" and cwd is None:
                    v = e.get("cwd")
                    if isinstance(v, str):
                        cwd = v
    except OSError:
        pass

    if not title and first_user_excerpt:
        title = first_user_excerpt

    meta = {"title": title, "cwd": cwd, "msgCount": msg_count}

    if len(_CLAUDE_META_CACHE) >= _CLAUDE_META_CACHE_MAX:
        # FIFO 简单淘汰
        for k in list(_CLAUDE_META_CACHE.keys())[: _CLAUDE_META_CACHE_MAX // 4]:
            _CLAUDE_META_CACHE.pop(k, None)
    _CLAUDE_META_CACHE[key] = meta
    return meta


def _claude_iter_files() -> list[Path]:
    if not CLAUDE_PROJECTS.exists():
        return []
    files: list[Path] = []
    try:
        project_dirs = list(CLAUDE_PROJECTS.iterdir())
    except OSError:
        return []
    for project_dir in project_dirs:
        if not project_dir.is_dir():
            continue
        try:
            for f in project_dir.glob("*.jsonl"):
                if f.is_file():
                    files.append(f)
        except OSError:
            continue
    return files


def _claude_stats() -> dict[str, Any]:
    files = _claude_iter_files()
    if not files:
        return {"total": 0, "active": 0, "archived": 0, "daily": {}, "agentCounts": {}}

    now = datetime.now()
    seven_days_ago = now.timestamp() - 7 * 86400
    daily: dict[str, int] = {}
    for f in files:
        try:
            ctime = f.stat().st_ctime
        except OSError:
            continue
        if ctime >= seven_days_ago:
            day = datetime.fromtimestamp(ctime).strftime("%Y-%m-%d")
            daily[day] = daily.get(day, 0) + 1

    total = len(files)
    return {
        "total": total,
        "active": total,
        "archived": 0,
        "daily": daily,
        "agentCounts": {"claude-code": total},
    }


def _claude_list(limit: int, offset: int) -> dict[str, Any]:
    files = _claude_iter_files()
    if not files:
        return {"sessions": [], "total": 0}

    # 先按 mtime 排序（廉价），再对窗口内的少量文件解析 JSON 取标题/消息数
    entries: list[tuple[float, Path]] = []
    for f in files:
        try:
            entries.append((f.stat().st_mtime, f))
        except OSError:
            continue
    entries.sort(key=lambda x: x[0], reverse=True)
    total = len(entries)
    window = entries[offset : offset + limit]

    sessions = []
    now = datetime.now()
    for mtime, path in window:
        try:
            stat = path.stat()
        except OSError:
            continue
        meta = _claude_read_meta(path)
        created = datetime.fromtimestamp(stat.st_ctime)
        updated = datetime.fromtimestamp(mtime)
        age_hours = (now - updated).total_seconds() / 3600

        directory = meta.get("cwd") or _decode_project_dir(path.parent.name)

        sessions.append({
            "id": path.stem,
            "title": meta.get("title") or "(untitled)",
            "created": created.isoformat(),
            "updated": updated.isoformat(),
            "msgCount": meta.get("msgCount", 0),
            "isChild": False,
            "parentId": None,
            "directory": directory,
            "ageHours": round(age_hours, 1),
            "removable": age_hours > 24,
        })

    return {"sessions": sessions, "total": total}


def _claude_find(session_id: str) -> Path | None:
    if not CLAUDE_PROJECTS.exists():
        return None
    if not is_safe_name(session_id):
        return None
    # session id 是 UUID，文件名唯一；遍历所有 project dir 查找
    try:
        project_dirs = list(CLAUDE_PROJECTS.iterdir())
    except OSError:
        return None
    for project_dir in project_dirs:
        if not project_dir.is_dir():
            continue
        candidate = project_dir / f"{session_id}.jsonl"
        if candidate.is_file():
            return candidate
    return None


def _claude_detail(session_id: str) -> dict[str, Any] | JSONResponse:
    path = _claude_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)

    try:
        stat = path.stat()
    except OSError:
        return JSONResponse({"error": "无法读取 session 文件"}, 500)

    meta = _claude_read_meta(path)
    return {
        "id": session_id,
        "title": meta.get("title") or "(untitled)",
        "created": datetime.fromtimestamp(stat.st_ctime).isoformat(),
        "updated": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "archived": None,
        "msgCount": meta.get("msgCount", 0),
        "parentId": None,
        "directory": meta.get("cwd") or _decode_project_dir(path.parent.name),
    }


def _claude_extract_text(content: Any) -> tuple[str, list[str]]:
    """从 claude jsonl 的 message.content 抽取可读文本与工具调用名。"""
    text_chunks: list[str] = []
    tool_calls: list[str] = []
    if isinstance(content, str):
        if content.strip():
            text_chunks.append(content)
    elif isinstance(content, list):
        for c in content:
            if not isinstance(c, dict):
                continue
            ct = c.get("type")
            if ct == "text":
                t = c.get("text")
                if isinstance(t, str) and t.strip():
                    text_chunks.append(t)
            elif ct == "thinking":
                t = c.get("thinking")
                if isinstance(t, str) and t.strip():
                    text_chunks.append(f"[思考] {t}")
            elif ct == "tool_use":
                name = c.get("name") or "?"
                tool_calls.append(name)
            elif ct == "tool_result":
                inner = c.get("content")
                if isinstance(inner, str) and inner.strip():
                    text_chunks.append(f"[工具结果] {inner}")
                elif isinstance(inner, list):
                    for x in inner:
                        if isinstance(x, dict) and isinstance(x.get("text"), str) and x["text"].strip():
                            text_chunks.append(f"[工具结果] {x['text']}")
    return "\n\n".join(text_chunks).strip(), tool_calls


def _claude_messages(session_id: str, limit: int) -> dict[str, Any] | JSONResponse:
    path = _claude_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)

    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                t = e.get("type")
                if t not in ("user", "assistant"):
                    continue
                msg = e.get("message") or {}
                role = msg.get("role") or t
                content_raw = msg.get("content")
                content, tool_calls = _claude_extract_text(content_raw)
                if not content and not tool_calls:
                    # 纯空消息（比如只有未识别 part），跳过避免噪声
                    continue
                if not content and tool_calls:
                    content = "[工具] " + ", ".join(tool_calls)
                entries.append(
                    {
                        "id": e.get("uuid") or e.get("requestId") or "",
                        "role": role,
                        "agent": "claude-code",
                        "timestamp": e.get("timestamp"),
                        "content": content,
                        "toolCalls": tool_calls if tool_calls else None,
                    }
                )
    except OSError as ex:
        return internal_error(logger, "failed to read claude session id=%s", session_id, error=ex)

    total = len(entries)
    if limit > 0 and total > limit:
        entries = entries[-limit:]
    return {"messages": entries, "total": total, "returned": len(entries)}


def _claude_archive(session_id: str) -> dict[str, Any] | JSONResponse:
    """对 claude，"归档" = 把 jsonl 移到同目录下的 .archived/ 子目录。
    可以手工 mv 回来恢复，磁盘上不立即丢失。"""
    path = _claude_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)
    archive_dir = path.parent / ".archived"
    try:
        archive_dir.mkdir(exist_ok=True)
        target = archive_dir / path.name
        # 如果目标已存在则加时间戳后缀
        if target.exists():
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = archive_dir / f"{path.stem}.{ts}.jsonl"
        path.rename(target)
        return {"ok": True, "id": session_id}
    except OSError as e:
        return internal_error(logger, "failed to archive claude session id=%s", session_id, error=e)


# ============================================================================
# Codex (~/.codex/sessions/<YYYY>/<MM>/<DD>/rollout-<ISO>-<UUID>.jsonl)
# ============================================================================
#
# 一行 JSON 一条事件，类型集：
#   - session_meta (1, 第一行)：payload.id (UUID) / payload.cwd / payload.timestamp
#   - turn_context (1)
#   - response_item (n)：payload.type=message, payload.role∈{developer,user,assistant},
#                        payload.content[].{type=input_text|output_text, text}
#   - event_msg (n)：payload.type∈{task_started, user_message, agent_message,
#                    token_count, task_complete}，包总览数据
#
# 我们把 response_item.payload 中 role∈{user,assistant} 的 message 视作"消息"，
# developer role 是系统注入的 permissions/AGENTS.md，跳过。

_CODEX_META_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CODEX_META_CACHE_MAX = 1000


def _codex_extract_text(content: Any) -> tuple[str, list[str]]:
    """从 codex response_item.payload.content 抽出文本与工具调用名。

    codex 的 content 是 list[{type, text}]，常见 type：
        input_text   用户/系统输入
        output_text  模型输出
    工具调用本会话样本里没出现；保留接口以便将来扩展。
    """
    text_chunks: list[str] = []
    tool_calls: list[str] = []
    if isinstance(content, str):
        if content.strip():
            text_chunks.append(content)
    elif isinstance(content, list):
        for c in content:
            if not isinstance(c, dict):
                continue
            t = c.get("type")
            if t in ("input_text", "output_text"):
                v = c.get("text")
                if isinstance(v, str) and v.strip():
                    text_chunks.append(v)
            elif t == "tool_use":  # defensive — codex 0.128 未见此型，但语义对得上
                name = c.get("name") or "?"
                tool_calls.append(name)
    return "\n\n".join(text_chunks).strip(), tool_calls


def _looks_like_system_user_msg(text: str) -> bool:
    """codex 把 AGENTS.md / permissions / environment_context 也包成 user
    role 注入。这些文本以 "<" 或 "# AGENTS.md" 开头，title 选取时跳过。"""
    t = text.lstrip()
    if not t:
        return True
    if t.startswith("<") or t.startswith("# AGENTS.md") or t.startswith("# AGENT.md"):
        return True
    return False


def _codex_read_meta(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {"id": None, "title": None, "cwd": None, "msgCount": 0,
                "sandbox": None, "approval": None, "model": None}

    key = (str(path), int(st.st_mtime_ns), st.st_size)
    cached = _CODEX_META_CACHE.get(key)
    if cached is not None:
        return cached

    sid: str | None = None
    cwd: str | None = None
    msg_count = 0
    title: str | None = None
    sandbox: str | None = None     # workspace-write | read-only | danger-full-access
    approval: str | None = None    # never | untrusted | on-failure | …
    model: str | None = None       # e.g. gpt-5.5

    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                t = e.get("type")
                payload = e.get("payload") or {}
                if t == "session_meta":
                    if not sid:
                        v = payload.get("id")
                        if isinstance(v, str):
                            sid = v
                    if cwd is None:
                        v = payload.get("cwd")
                        if isinstance(v, str):
                            cwd = v
                elif t == "turn_context":
                    # turn_context appears once after session_meta and carries
                    # sandbox_policy / approval_policy / model. Subsequent
                    # turn_context lines may exist if config changed mid-session;
                    # we keep the first one we see (typical case is single).
                    if sandbox is None:
                        sp = payload.get("sandbox_policy")
                        if isinstance(sp, dict):
                            v = sp.get("type")
                            if isinstance(v, str):
                                sandbox = v
                        elif isinstance(sp, str):
                            sandbox = sp
                    if approval is None:
                        v = payload.get("approval_policy")
                        if isinstance(v, str):
                            approval = v
                    if model is None:
                        v = payload.get("model")
                        if isinstance(v, str):
                            model = v
                    if cwd is None:
                        v = payload.get("cwd")
                        if isinstance(v, str):
                            cwd = v
                elif t == "response_item" and payload.get("type") == "message":
                    role = payload.get("role")
                    if role not in ("user", "assistant"):
                        continue
                    text, _ = _codex_extract_text(payload.get("content"))
                    if not text:
                        continue
                    if role == "user" and _looks_like_system_user_msg(text):
                        # 跳过系统注入的 user-role 消息（permissions / AGENTS.md /
                        # environment_context），不计入 msgCount，也不取作 title。
                        continue
                    msg_count += 1
                    if title is None and role == "user":
                        title = text[:60]
    except OSError:
        pass

    meta = {
        "id": sid, "title": title, "cwd": cwd, "msgCount": msg_count,
        "sandbox": sandbox, "approval": approval, "model": model,
    }

    if len(_CODEX_META_CACHE) >= _CODEX_META_CACHE_MAX:
        for k in list(_CODEX_META_CACHE.keys())[: _CODEX_META_CACHE_MAX // 4]:
            _CODEX_META_CACHE.pop(k, None)
    _CODEX_META_CACHE[key] = meta
    return meta


def _codex_iter_files() -> list[Path]:
    """递归找 ~/.codex/sessions/**/*.jsonl 。codex 按 YYYY/MM/DD 分目录。"""
    if not CODEX_SESSIONS.exists():
        return []
    files: list[Path] = []
    try:
        files = [
            p for p in CODEX_SESSIONS.rglob("*.jsonl")
            if p.is_file() and ".archived" not in p.parts
        ]
    except OSError:
        return []
    return files


def _codex_stats() -> dict[str, Any]:
    files = _codex_iter_files()
    if not files:
        return {"total": 0, "active": 0, "archived": 0, "daily": {}, "agentCounts": {}}
    seven_days_ago = datetime.now().timestamp() - 7 * 86400
    daily: dict[str, int] = {}
    for f in files:
        try:
            ctime = f.stat().st_ctime
        except OSError:
            continue
        if ctime >= seven_days_ago:
            day = datetime.fromtimestamp(ctime).strftime("%Y-%m-%d")
            daily[day] = daily.get(day, 0) + 1
    total = len(files)
    return {
        "total": total,
        "active": total,
        "archived": 0,
        "daily": daily,
        "agentCounts": {"codex": total},
    }


def _agim_stats() -> dict[str, int]:
    """统计 agim 会话（~/.agim/sessions/*.json）和 bgjob。"""
    agim_dir = Path.home() / ".agim"
    sessions_dir = agim_dir / "sessions"
    bgjobs_dir = agim_dir / "bgjobs"

    sessions = 0
    if sessions_dir.is_dir():
        try:
            sessions = len([p for p in sessions_dir.glob("*.json") if p.is_file()])
        except OSError:
            sessions = 0

    bgjobs = 0
    idx = bgjobs_dir / "index.json"
    if idx.is_file():
        try:
            jobs = (json.loads(idx.read_text()) or {}).get("jobs", [])
            bgjobs = len(jobs) if isinstance(jobs, (list, dict)) else 0
        except Exception:
            bgjobs = 0

    return {"sessions": sessions, "bgjobs": bgjobs}


def _bgjob_index_count(idx: Path) -> int:
    if not idx.is_file():
        return 0
    try:
        with idx.open("r", encoding="utf-8") as f:
            jobs = (json.load(f) or {}).get("jobs", [])
        return len(jobs) if isinstance(jobs, (list, dict)) else 0
    except Exception:
        return 0


def _pi_stats() -> dict[str, int]:
    """统计 pi 会话（~/.pi/agent/sessions/--root--/*.jsonl）和 bgjob。"""
    pi_dir = Path.home() / ".pi"
    sessions_dir = pi_dir / "agent" / "sessions" / "--root--"

    sessions = 0
    if sessions_dir.is_dir():
        try:
            sessions = len([
                p for p in glob.glob(os.path.join(str(sessions_dir), "*.jsonl"))
                if os.path.isfile(p)
            ])
        except OSError:
            sessions = 0

    bgjobs = _bgjob_index_count(pi_dir / "bgjobs" / "index.json")
    return {"sessions": sessions, "bgjobs": bgjobs}


def _cursor_stats() -> dict[str, int]:
    """统计 cursor 会话（~/.cursor/projects/*/agent-transcripts/*/*.jsonl）和 bgjob。"""
    cursor_dir = Path.home() / ".cursor"
    projects_dir = cursor_dir / "projects"

    sessions = 0
    if projects_dir.is_dir():
        try:
            sessions = len([
                p for p in projects_dir.rglob("agent-transcripts/*/*.jsonl")
                if p.is_file()
            ])
        except OSError:
            sessions = 0

    bgjobs = _bgjob_index_count(cursor_dir / "bgjobs" / "index.json")
    return {"sessions": sessions, "bgjobs": bgjobs}


def _codex_list(limit: int, offset: int) -> dict[str, Any]:
    files = _codex_iter_files()
    if not files:
        return {"sessions": [], "total": 0}
    entries: list[tuple[float, Path]] = []
    for f in files:
        try:
            entries.append((f.stat().st_mtime, f))
        except OSError:
            continue
    entries.sort(key=lambda x: x[0], reverse=True)
    total = len(entries)
    window = entries[offset : offset + limit]

    sessions = []
    now = datetime.now()
    for mtime, path in window:
        try:
            stat = path.stat()
        except OSError:
            continue
        meta = _codex_read_meta(path)
        created = datetime.fromtimestamp(stat.st_ctime)
        updated = datetime.fromtimestamp(mtime)
        age_hours = (now - updated).total_seconds() / 3600
        sessions.append({
            "id": meta.get("id") or path.stem,
            "title": meta.get("title") or "(untitled)",
            "created": created.isoformat(),
            "updated": updated.isoformat(),
            "msgCount": meta.get("msgCount", 0),
            "isChild": False,
            "parentId": None,
            "directory": meta.get("cwd") or "",
            "ageHours": round(age_hours, 1),
            "removable": age_hours > 24,
            "sandbox": meta.get("sandbox"),
            "approval": meta.get("approval"),
            "model": meta.get("model"),
        })
    return {"sessions": sessions, "total": total}


# id (UUID) 嵌在文件名中：rollout-<ISO>-<UUID>.jsonl —— 末尾 36 字符。
_CODEX_FNAME_RE = re.compile(r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
_CODEX_SESSION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _codex_find(session_id: str) -> Path | None:
    if not CODEX_SESSIONS.exists():
        return None
    sid = session_id.strip().lower()
    if not _CODEX_SESSION_ID_RE.fullmatch(sid):
        return None
    # 文件名包含 UUID — 直接 grep 文件名比逐个解析 session_meta 快得多。
    for path in _codex_iter_files():
        m = _CODEX_FNAME_RE.search(path.name)
        if m and m.group(1) == sid:
            return path
    return None


def _codex_detail(session_id: str) -> dict[str, Any] | JSONResponse:
    path = _codex_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)
    try:
        stat = path.stat()
    except OSError:
        return JSONResponse({"error": "无法读取 session 文件"}, 500)
    meta = _codex_read_meta(path)
    return {
        "id": session_id,
        "title": meta.get("title") or "(untitled)",
        "created": datetime.fromtimestamp(stat.st_ctime).isoformat(),
        "updated": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        "archived": None,
        "msgCount": meta.get("msgCount", 0),
        "parentId": None,
        "directory": meta.get("cwd") or "",
        "sandbox": meta.get("sandbox"),
        "approval": meta.get("approval"),
        "model": meta.get("model"),
    }


def _codex_messages(session_id: str, limit: int) -> dict[str, Any] | JSONResponse:
    path = _codex_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)
    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("type") != "response_item":
                    continue
                payload = e.get("payload") or {}
                if payload.get("type") != "message":
                    continue
                role = payload.get("role")
                if role not in ("user", "assistant"):
                    continue
                content, tool_calls = _codex_extract_text(payload.get("content"))
                if not content and not tool_calls:
                    continue
                if role == "user" and _looks_like_system_user_msg(content):
                    continue
                if not content and tool_calls:
                    content = "[工具] " + ", ".join(tool_calls)
                entries.append({
                    "id": "",  # codex response_item 不带稳定 id，留空
                    "role": role,
                    "agent": "codex",
                    "timestamp": e.get("timestamp"),
                    "content": content,
                    "toolCalls": tool_calls if tool_calls else None,
                })
    except OSError as ex:
        return internal_error(logger, "failed to read codex session id=%s", session_id, error=ex)
    total = len(entries)
    if limit > 0 and total > limit:
        entries = entries[-limit:]
    return {"messages": entries, "total": total, "returned": len(entries)}


def _codex_archive(session_id: str) -> dict[str, Any] | JSONResponse:
    """codex 没有原生归档语义；把 jsonl 移到日期目录下的 .archived/ 子目录。"""
    path = _codex_find(session_id)
    if path is None:
        return JSONResponse({"error": "Session 不存在"}, 404)
    archive_dir = path.parent / ".archived"
    try:
        archive_dir.mkdir(exist_ok=True)
        target = archive_dir / path.name
        if target.exists():
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = archive_dir / f"{path.stem}.{ts}.jsonl"
        path.rename(target)
        return {"ok": True, "id": session_id}
    except OSError as e:
        return internal_error(logger, "failed to archive codex session id=%s", session_id, error=e)


# ============================================================================
# Routes — 通过 ?source= 派发
# ============================================================================

def _is_claude(source: str) -> bool:
    return source.lower() in {"claude", "claude-code", "cc"}


def _is_codex(source: str) -> bool:
    return source.lower() in {"codex", "cx"}


@router.get("/stats")
async def session_stats(source: str = Query("opencode")):
    try:
        if _is_claude(source):
            return _claude_stats()
        if _is_codex(source):
            return _codex_stats()
        return _oc_stats()
    except Exception as e:
        return internal_error(logger, "failed to get session stats source=%s", source, error=e)


@router.get("/list")
async def session_list(
    source: str = Query("opencode"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    try:
        if _is_claude(source):
            return _claude_list(limit, offset)
        if _is_codex(source):
            return _codex_list(limit, offset)
        return _oc_list(limit, offset)
    except Exception as e:
        return internal_error(logger, "failed to list sessions source=%s", source, error=e)


@router.get("/{session_id}")
async def session_detail(session_id: str, source: str = Query("opencode")):
    try:
        if _is_claude(source):
            return _claude_detail(session_id)
        if _is_codex(source):
            return _codex_detail(session_id)
        return _oc_detail(session_id)
    except Exception as e:
        return internal_error(logger, "failed to get session detail source=%s id=%s", source, session_id, error=e)


@router.get("/{session_id}/messages")
async def session_messages(
    session_id: str,
    source: str = Query("opencode"),
    limit: int = Query(30, ge=1, le=200),
):
    try:
        if _is_claude(source):
            return _claude_messages(session_id, limit)
        if _is_codex(source):
            return _codex_messages(session_id, limit)
        return _oc_messages(session_id, limit)
    except Exception as e:
        return internal_error(logger, "failed to get session messages source=%s id=%s", source, session_id, error=e)


@router.delete("/{session_id}")
async def session_archive(session_id: str, source: str = Query("opencode")):
    try:
        if _is_claude(source):
            return _claude_archive(session_id)
        if _is_codex(source):
            return _codex_archive(session_id)
        return _oc_archive(session_id)
    except Exception as e:
        return internal_error(logger, "failed to archive session source=%s id=%s", source, session_id, error=e)
