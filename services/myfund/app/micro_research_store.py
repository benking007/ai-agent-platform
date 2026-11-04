"""Account-owned micro research apps, isolated runs and immutable green releases.

Only server-side workers may set run/test/billing fields. HTTP clients never
provide workspace paths, package bytes or test results at the publish boundary.
"""
from __future__ import annotations

import json
import re
import secrets
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import config
from .db import _is_mysql_conn, get_conn, table_columns, transaction_scope
from .micro_research_config import MicroResearchLimits, get_micro_research_limits
from .time_semantics import format_utc_storage, utc_now

MAX_APPS = 50
MAX_ACTIVE_RUNS = 2
MAX_PACKAGE_BYTES = 1024 * 1024
MAX_APP_RELEASE_BYTES = 5 * 1024 * 1024
RUN_LEASE_GRACE_SECONDS = 120
# Runs created before budget snapshots keep the execution policy they started
# with. In particular, current admin settings must never expand an old run.
LEGACY_RUN_LIMITS = MicroResearchLimits(
    max_calls=24, max_repairs=3, max_seconds=600, max_total_tokens=180_000,
    max_output_tokens=48_000, max_context_chars=180_000,
    max_reply_tokens=16_000, max_tool_calls=12,
)
ACTIVE = ("queued", "running")
_ID = re.compile(r"^[a-f0-9]{32}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_JSON_FIELDS = {"progress", "usage", "billing", "self_test"}
_RUN_FIELDS = _JSON_FIELDS | {"status", "error", "artifact_hash"}


def ensure_micro_research_schema(conn) -> None:
    from .micro_research_schema import TABLES, statements
    if all(table_columns(conn, name) for name in TABLES):
        return
    for statement in statements(mysql=_is_mysql_conn(conn)):
        conn.execute(statement)


def _ensure() -> None:
    with get_conn() as conn:
        ensure_micro_research_schema(conn)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _decode(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def run_limits(run: dict) -> MicroResearchLimits:
    """Read a complete server-owned snapshot without consulting live config.

    Both raw database JSON and the decoded progress returned to a worker are
    accepted. Partial or invalid snapshots belong to the legacy policy: filling
    missing keys from today's defaults could silently increase an old budget.
    """
    progress = run.get("progress")
    if isinstance(progress, str):
        progress = _decode(progress, [])
    if not isinstance(progress, list) or not progress or not isinstance(progress[0], dict):
        return LEGACY_RUN_LIMITS
    metadata = progress[0]
    snapshot = metadata.get("limits")
    if (metadata.get("stage") != "prepare" or not isinstance(snapshot, dict)
            or set(snapshot) != set(LEGACY_RUN_LIMITS.to_dict())):
        return LEGACY_RUN_LIMITS
    try:
        return MicroResearchLimits.from_dict(snapshot)
    except (TypeError, ValueError, OverflowError):
        return LEGACY_RUN_LIMITS


def _workspace_base() -> Path:
    return Path(getattr(config, "MICRO_RESEARCH_DIR", config.SERVICE_DIR / "data" / "micro_research")).resolve()


def _remove_workspace(uid: int, app_id: str, run_id: str | None = None) -> None:
    """Only server-derived ids are ever handed to the recursive remover."""
    import shutil
    if not _ID.fullmatch(app_id) or (run_id is not None and not _ID.fullmatch(run_id)):
        return
    parent = _workspace_base() / str(int(uid)) / app_id
    target = parent / run_id if run_id else parent
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        # Reject replacement of an ancestor with a symlink, too.
        if target.resolve() != target:
            return
        shutil.rmtree(target)


def _lock(conn) -> str:
    return " FOR UPDATE" if _is_mysql_conn(conn) else ""


def _own(conn, uid: int, app_id: str, *, lock: bool = False):
    if not _ID.fullmatch(str(app_id)):
        raise HTTPException(404, "应用不存在")
    row = conn.execute(
        "SELECT * FROM micro_research_app WHERE id=? AND user_id=? AND deleted_at IS NULL"
        + (_lock(conn) if lock else ""), (app_id, uid),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "应用不存在")
    return row


def _run(conn, uid: int, app_id: str, run_id: str):
    row = conn.execute("SELECT * FROM micro_research_run WHERE id=? AND app_id=? AND user_id=?",
                       (run_id, app_id, uid)).fetchone()
    if row is None:
        raise HTTPException(404, "生成记录不存在")
    return row


def _run_info(row, *, private: bool = False) -> dict:
    result = {key: row[key] for key in ("id", "app_id", "status", "error", "created_at", "updated_at")}
    result["run_id"] = row["id"]
    for key in _JSON_FIELDS:
        result[key] = _decode(row[key], [] if key == "progress" else {})
    result["limits"] = run_limits(result).to_dict()
    if private:
        result.update({key: row[key] for key in ("user_id", "bot_id", "prompt", "workspace", "artifact_hash", "lease_expires_at")})
    return result


def _app_info(conn, row) -> dict:
    latest = None
    if row["latest_run_id"]:
        run = conn.execute("SELECT * FROM micro_research_run WHERE id=?", (row["latest_run_id"],)).fetchone()
        latest = _run_info(run) if run else None
    status = "ready" if row["latest_version"] else "draft"
    if latest and latest["status"] in ACTIVE:
        status = latest["status"]
    elif not row["latest_version"] and latest:
        status = latest["status"]
    return {"id": row["id"], "app_id": row["id"], "title": row["title"], "summary": row["summary"],
            "prompt": row["prompt"], "bot_id": row["bot_id"], "status": status,
            "latest_version": int(row["latest_version"]), "latest_run": latest,
            "share": _share_info(row["share_token"]) if row["share_token"] else None,
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def list_apps(uid: int) -> list[dict]:
    _ensure()
    with get_conn() as conn:
        return [_app_info(conn, row) for row in conn.execute(
            "SELECT * FROM micro_research_app WHERE user_id=? AND deleted_at IS NULL ORDER BY updated_at DESC LIMIT 50",
            (uid,),
        ).fetchall()]


def get_app(uid: int, app_id: str) -> dict:
    _ensure()
    with get_conn() as conn:
        return _app_info(conn, _own(conn, uid, app_id))


def create_app(uid: int, title: str, prompt: str, bot_id: int | None = None) -> dict:
    _ensure()
    title, prompt = title.strip(), prompt.strip()
    if not 1 <= len(title) <= 160 or not 1 <= len(prompt) <= 8000:
        raise HTTPException(422, "请输入应用名称及 8000 字以内的需求")
    now, app_id = format_utc_storage(), uuid.uuid4().hex
    with transaction_scope() as conn:
        owner = conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        if owner is None:
            raise HTTPException(401, "请重新登录")
        if conn.execute("SELECT COUNT(*) FROM micro_research_app WHERE user_id=? AND deleted_at IS NULL", (uid,)).fetchone()[0] >= MAX_APPS:
            raise HTTPException(429, "应用数量已达上限，请先删除不用的应用")
        if bot_id is not None and conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?", (bot_id, uid)).fetchone() is None:
            raise HTTPException(404, "机器人不存在")
        conn.execute("INSERT INTO micro_research_app(id,user_id,bot_id,title,prompt,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (app_id, uid, bot_id, title, prompt, "", now, now))
        return _app_info(conn, _own(conn, uid, app_id))


_MODEL_MANIFEST_KEYS = ("schema_version", "title", "summary", "entry", "layout", "permissions")


def _continue_package(html: Any, manifest_raw: Any) -> dict[str, str]:
    """Reduce a saved release to the two files a later coding session may edit."""
    from .micro_research_validation import MicroPolicyError, validate_package
    if not isinstance(html, str):
        raise HTTPException(409, "已保存版本无法继续修改，请重新生成")
    try:
        manifest = json.loads(manifest_raw) if isinstance(manifest_raw, str) else manifest_raw
    except (TypeError, ValueError):
        raise HTTPException(409, "已保存版本无法继续修改，请重新生成") from None
    if not isinstance(manifest, dict):
        raise HTTPException(409, "已保存版本无法继续修改，请重新生成")
    model_manifest = {key: manifest[key] for key in _MODEL_MANIFEST_KEYS if key in manifest}
    files = {
        "manifest.json": json.dumps(model_manifest, ensure_ascii=False, separators=(",", ":")),
        "index.html": html,
    }
    try:
        validate_package(files)
    except (MicroPolicyError, TypeError, ValueError):
        raise HTTPException(409, "已保存版本无法继续修改，请重新生成") from None
    return files


def create_run(uid: int, app_id: str, prompt: str | None = None, *, instruction: str | None = None) -> dict:
    _ensure()
    if prompt is not None and instruction is not None:
        raise HTTPException(422, "请只提交生成提示词或修改要求")
    continuing = instruction is not None
    # Config reads may fall back when an optional settings table is absent.
    # Resolve them before opening the run's transaction, then freeze this run.
    limits = get_micro_research_limits()
    with transaction_scope() as conn:
        # The user lock bounds concurrent generations across different apps.
        conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        app = _own(conn, uid, app_id, lock=True)
        if conn.execute("SELECT id FROM micro_research_run WHERE app_id=? AND status IN ('queued','running')", (app_id,)).fetchone():
            raise HTTPException(409, "这个应用正在生成，请稍候")
        if conn.execute("SELECT COUNT(*) FROM micro_research_run WHERE user_id=? AND status IN ('queued','running')", (uid,)).fetchone()[0] >= MAX_ACTIVE_RUNS:
            raise HTTPException(429, "最多同时生成两个应用，请稍候")
        since = format_utc_storage(utc_now() - timedelta(hours=1))
        if conn.execute("SELECT COUNT(*) FROM micro_research_run WHERE user_id=? AND created_at>=?", (uid, since)).fetchone()[0] >= 20:
            raise HTTPException(429, "生成请求较多，请稍后重试")
        seed = None
        base_version = 0
        if continuing:
            if not isinstance(instruction, str):
                raise HTTPException(422, "请输入 8000 字以内的修改要求")
            text = instruction.strip()
            if not 1 <= len(text) <= 8000:
                raise HTTPException(422, "请输入 8000 字以内的修改要求")
            base_version = int(app["latest_version"])
            if base_version <= 0:
                raise HTTPException(409, "请先保存通过自测的版本，再继续修改")
            saved = conn.execute(
                "SELECT html, manifest FROM micro_research_version WHERE app_id=? AND version=?",
                (app_id, base_version),
            ).fetchone()
            if saved is None:
                raise HTTPException(409, "已保存版本无法继续修改，请重新生成")
            seed = _continue_package(saved["html"], saved["manifest"])
        else:
            text = (prompt if prompt is not None else app["prompt"]).strip()
            if not 1 <= len(text) <= 8000:
                raise HTTPException(422, "请输入 8000 字以内的需求")
        head = {"stage": "prepare", "message": "准备继续修改" if continuing else "准备生成", "limits": limits.to_dict()}
        if continuing:
            head["mode"] = "continue"
            head["base_version"] = base_version
        progress = [head]
        rid, now = uuid.uuid4().hex, format_utc_storage()
        base = _workspace_base()
        workspace = base / str(uid) / app_id / rid
        if workspace.parent.resolve() != workspace.parent:
            raise HTTPException(409, "工作区不可用，请稍后重试")
        # Old complete workspaces are disposable; immutable published bytes live
        # in versions. Keep only eight recent drafts/test logs on disk per app.
        old = conn.execute("SELECT id FROM micro_research_run WHERE app_id=? AND status NOT IN ('queued','running') ORDER BY created_at DESC,id DESC LIMIT 1000 OFFSET 8", (app_id,)).fetchall()
        for item in old:
            _remove_workspace(uid, app_id, item["id"])
        workspace.mkdir(parents=True, exist_ok=False, mode=0o700)
        if seed is not None:
            from .micro_research_tools import MicroWorkspace
            try:
                MicroWorkspace(workspace, run_id=rid).install_saved_package(seed)
            except (OSError, RuntimeError, ValueError) as exc:
                _remove_workspace(uid, app_id, rid)
                raise HTTPException(409, "已保存版本无法继续修改，请重新生成") from exc
        lease = format_utc_storage(utc_now() + timedelta(seconds=limits.max_seconds + RUN_LEASE_GRACE_SECONDS))
        conn.execute("INSERT INTO micro_research_run(id,app_id,user_id,bot_id,prompt,workspace,status,progress,`usage`,billing,self_test,created_at,updated_at,lease_expires_at) VALUES(?,?,?,?,?,?,'queued',?,'{}','{}','{}',?,?,?)",
                     (rid, app_id, uid, app["bot_id"], text, str(workspace), _json(progress), now, now, lease))
        if continuing:
            # Keep the original brief. A follow-up instruction must not become
            # the only prompt a later from-scratch regenerate would see.
            conn.execute("UPDATE micro_research_app SET latest_run_id=?,updated_at=? WHERE id=?", (rid, now, app_id))
        else:
            conn.execute("UPDATE micro_research_app SET latest_run_id=?,prompt=?,updated_at=? WHERE id=?", (rid, text, now, app_id))
        return _run_info(_run(conn, uid, app_id, rid), private=True)


def get_run(uid: int, app_id: str, run_id: str) -> dict:
    _ensure()
    with get_conn() as conn:
        _own(conn, uid, app_id)
        return _run_info(_run(conn, uid, app_id, run_id))


def load_run_context(uid: int, app_id: str, run_id: str) -> dict:
    _ensure()
    with get_conn() as conn:
        app = _own(conn, uid, app_id)
        return {"app": _app_info(conn, app), "run": _run_info(_run(conn, uid, app_id, run_id), private=True)}


def claim_run(uid: int, app_id: str, run_id: str) -> bool:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        run = conn.execute("SELECT status,progress FROM micro_research_run WHERE id=? AND app_id=? AND user_id=?",
                           (run_id, app_id, uid)).fetchone()
        if run is None or run["status"] != "queued":
            return False
        limits = run_limits({"progress": run["progress"]})
        now = utc_now()
        lease = format_utc_storage(now + timedelta(seconds=limits.max_seconds + RUN_LEASE_GRACE_SECONDS))
        return conn.execute("UPDATE micro_research_run SET status='running',updated_at=?,lease_expires_at=? WHERE id=? AND app_id=? AND user_id=? AND status='queued'",
                            (format_utc_storage(now), lease, run_id, app_id, uid)).rowcount == 1


def update_run(uid: int, app_id: str, run_id: str, **fields) -> dict:
    if not fields or set(fields) - _RUN_FIELDS:
        raise ValueError("unsupported run fields")
    if "status" in fields and fields["status"] not in {"queued", "running", "passed", "failed", "published"}:
        raise ValueError("invalid run status")
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        if run["status"] in {"passed", "failed", "published"} and "status" in fields and fields["status"] != run["status"]:
            raise HTTPException(409, "生成记录已完成")
        values = []
        for key, value in fields.items():
            encoded = _json(value) if key in _JSON_FIELDS else value
            if isinstance(encoded, str) and len(encoded.encode("utf-8")) > 128 * 1024:
                raise ValueError("run metadata too large")
            values.append(encoded)
        now = format_utc_storage()
        conn.execute("UPDATE micro_research_run SET " + ",".join(f"`{key}`=?" for key in fields) + ",updated_at=? WHERE id=? AND app_id=? AND user_id=?",
                     (*values, now, run_id, app_id, uid))
        conn.execute("UPDATE micro_research_app SET updated_at=? WHERE id=?", (now, app_id))
        return _run_info(_run(conn, uid, app_id, run_id), private=True)


def finish_run(uid: int, app_id: str, run_id: str, status: str, *, self_test=None,
               artifact_hash=None, error=None, usage=None, billing=None) -> dict:
    if status not in {"passed", "failed"}:
        raise ValueError("finish status must be passed or failed")
    fields = {"status": status, "self_test": self_test or {}, "artifact_hash": artifact_hash, "error": error}
    if usage is not None:
        fields["usage"] = usage
    if billing is not None:
        fields["billing"] = billing
    return update_run(uid, app_id, run_id, **fields)


def complete_run_with_billing(uid: int, app_id: str, run_id: str, finalize_billing,
                             *, self_test: dict, artifact_hash: str, usage=None) -> dict:
    """Commit the successful debit and its publishable state in one unit of work.

    The callback is trusted synchronous DB code, not model or network work. All
    schema/config preparation must happen before entering this function. Nested
    get_conn/transaction_scope users borrow this transaction and may not commit.
    A cancelled/stale worker cannot debit or turn a failed run green afterward.
    """
    _ensure()
    with transaction_scope() as conn:
        conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        app = _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        if run["status"] != "running" or app["latest_run_id"] != run_id:
            raise HTTPException(409, "生成记录已完成或被替换")
        billing = finalize_billing()
        if not isinstance(billing, dict):
            raise ValueError("billing finalizer must return a mapping")
        return finish_run(uid, app_id, run_id, "passed", self_test=self_test,
                          artifact_hash=artifact_hash, usage=usage, billing=billing)


def fail_run_with_billing(uid: int, app_id: str, run_id: str, finalize_billing,
                         *, error: str, self_test=None, usage=None,
                         only_if_expired: bool = False) -> dict:
    """Atomically fence a failed run and settle/refund it, ignoring green runs.

    Re-read the status under the same app lock used by successful completion;
    a sweeper's previously observed status is never sufficient to issue money.
    Recovery also rechecks the current lease: a queued run may have been
    claimed with a full new execution window since the sweeper selected it.
    If the callback raises, the unit of work rolls back. Callers can retry this
    same interface with a pending-status callback to durably schedule recovery.
    """
    _ensure()
    with transaction_scope() as conn:
        conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        if run["status"] in {"passed", "published"}:
            return _run_info(run, private=True)
        if only_if_expired:
            expired = (run["status"] in ACTIVE
                       and run["lease_expires_at"] < format_utc_storage(utc_now()))
            pending = (run["status"] == "failed"
                       and _decode(run["billing"], {}).get("status") == "refund_pending")
            if not expired and not pending:
                return _run_info(run, private=True)
        billing = finalize_billing()
        if not isinstance(billing, dict):
            raise ValueError("billing finalizer must return a mapping")
        fields = {"status": "failed", "error": error, "billing": billing}
        if self_test is not None:
            fields["self_test"] = self_test
        if usage is not None:
            fields["usage"] = usage
        return update_run(uid, app_id, run_id, **fields)


def append_audit(uid: int, app_id: str, run_id: str | None, event: str, details=None) -> None:
    _ensure()
    encoded = _json(details or {})
    if len(encoded) > 16000:
        encoded = _json({"truncated": True})
    with get_conn() as conn:
        conn.execute("DELETE FROM micro_research_audit WHERE user_id=? AND created_at<?",
                     (uid, format_utc_storage(utc_now() - timedelta(days=7))))
        conn.execute("INSERT INTO micro_research_audit(id,app_id,user_id,run_id,event,details,created_at) VALUES(?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, app_id, uid, run_id, event[:64], encoded, format_utc_storage()))


def expired_run_contexts(now=None) -> list[dict]:
    _ensure()
    with get_conn() as conn:
        rows = conn.execute("SELECT r.id,r.app_id,r.user_id,r.status,r.billing FROM micro_research_run r JOIN micro_research_app a ON a.id=r.app_id WHERE ((r.status IN ('queued','running') AND r.lease_expires_at<?) OR (r.status='failed' AND r.billing LIKE '%refund_pending%')) AND a.deleted_at IS NULL LIMIT 100",
                            (format_utc_storage(now),)).fetchall()
        return [{"user_id": row["user_id"], "app_id": row["app_id"], "run_id": row["id"], "status": row["status"]}
                for row in rows if row["status"] != "failed" or _decode(row["billing"], {}).get("status") == "refund_pending"]


def save_run(uid: int, app_id: str, run_id: str) -> dict:
    from .micro_research_tools import MicroWorkspace
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        old = conn.execute("SELECT version FROM micro_research_version WHERE run_id=?", (run_id,)).fetchone()
        if old:
            return _app_info(conn, app)
        if run["status"] != "passed" or app["latest_run_id"] != run_id:
            raise HTTPException(409, "只能保存当前自测通过的版本")
        try:
            workspace = MicroWorkspace(Path(run["workspace"]), run_id=run_id)
            green = workspace.assert_green(_decode(run["self_test"], {}))
            fingerprint = green["fingerprint"]
            if fingerprint != run["artifact_hash"]:
                raise ValueError("tested artifact changed")
            package = workspace.read_package()
            html, manifest = package["html"], package["manifest"]
            # Only these exact tested in-memory bytes become the immutable release.
            if package["fingerprint"] != fingerprint:
                raise ValueError("artifact changed during publish")
            if len(html.encode("utf-8")) + len(_json(manifest).encode("utf-8")) > MAX_PACKAGE_BYTES:
                raise ValueError("package too large")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(409, "文件已变更或自测尚未通过，请重新自测") from exc
        version, now = int(app["latest_version"]) + 1, format_utc_storage()
        # Runtime metadata is generated by the server; never publish owner/prompt/billing.
        public_manifest = {key: manifest[key] for key in ("schema_version", "title", "summary", "entry", "layout", "permissions") if key in manifest}
        public_manifest.update({"app_id": app_id, "version": version})
        used = sum(len(row["html"].encode("utf-8")) + len(row["manifest"].encode("utf-8"))
                   for row in conn.execute("SELECT html,manifest FROM micro_research_version WHERE app_id=?", (app_id,)).fetchall())
        if used + len(html.encode("utf-8")) + len(_json(public_manifest).encode("utf-8")) > MAX_APP_RELEASE_BYTES:
            raise HTTPException(413, "这个应用的版本存储已达上限，请新建应用")
        conn.execute("INSERT INTO micro_research_version(id,app_id,version,run_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, app_id, version, run_id, html, _json(public_manifest), fingerprint, now))
        conn.execute("UPDATE micro_research_app SET latest_version=?,summary=?,updated_at=? WHERE id=?",
                     (version, str(manifest.get("summary", ""))[:500], now, app_id))
        conn.execute("UPDATE micro_research_run SET status='published',updated_at=? WHERE id=?", (now, run_id))
        return _app_info(conn, _own(conn, uid, app_id))


def _runtime(conn, app) -> dict:
    row = conn.execute("SELECT * FROM micro_research_version WHERE app_id=? AND version=?", (app["id"], app["latest_version"])).fetchone()
    if row is None:
        raise HTTPException(409, "这个应用尚未保存通过自测的版本")
    manifest = _decode(row["manifest"], {})
    return {"app_id": app["id"], "version": int(row["version"]), "title": manifest.get("title") or app["title"],
            "html": row["html"], "manifest": manifest}


def get_runtime(uid: int, app_id: str) -> dict:
    _ensure()
    with get_conn() as conn:
        return _runtime(conn, _own(conn, uid, app_id))


def _share_info(token: str) -> dict:
    return {"token": token, "share_path": f"/micro-share/{token}", "status": "active", "version_policy": "latest_green"}


def create_share(uid: int, app_id: str) -> dict:
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        _runtime(conn, app)
        token = app["share_token"] or secrets.token_urlsafe(32)
        conn.execute("UPDATE micro_research_app SET share_token=? WHERE id=?", (token, app_id))
        return _share_info(token)


def revoke_share(uid: int, app_id: str) -> None:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        conn.execute("UPDATE micro_research_app SET share_token=NULL WHERE id=?", (app_id,))


def public_runtime(token: str) -> dict:
    _ensure()
    if not _TOKEN.fullmatch(str(token)):
        raise HTTPException(404, "分享链接已失效")
    with get_conn() as conn:
        app = conn.execute("SELECT * FROM micro_research_app WHERE share_token=? AND deleted_at IS NULL", (token,)).fetchone()
        if app is None:
            raise HTTPException(404, "分享链接已失效")
        return _runtime(conn, app)


def audit_public_open(token: str) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT id,user_id,latest_version FROM micro_research_app WHERE share_token=? AND deleted_at IS NULL", (token,)).fetchone()
    if row is not None:
        append_audit(int(row["user_id"]), row["id"], None, "share_open", {"version": int(row["latest_version"])})


def delete_app(uid: int, app_id: str) -> None:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        if conn.execute("SELECT id FROM micro_research_run WHERE app_id=? AND status IN ('queued','running')", (app_id,)).fetchone():
            raise HTTPException(409, "生成中无法删除，请等待完成")
        refunds = conn.execute("SELECT billing FROM micro_research_run WHERE app_id=? AND status='failed' AND billing LIKE '%refund_pending%'", (app_id,)).fetchall()
        if any(_decode(row["billing"], {}).get("status") == "refund_pending" for row in refunds):
            raise HTTPException(409, "正在确认生成退款，请稍后删除")
        conn.execute("UPDATE micro_research_app SET deleted_at=?,share_token=NULL WHERE id=?", (format_utc_storage(), app_id))
        conn.execute("DELETE FROM micro_research_version WHERE app_id=?", (app_id,))
    _remove_workspace(uid, app_id)


def consume_data_budget(key: str, limit: int = 60) -> None:
    """A bounded row per account/share, shared by all API workers."""
    import hashlib
    import time
    _ensure()
    identifier, window = hashlib.sha256(key.encode()).hexdigest(), int(time.time()) // 60
    with transaction_scope() as conn:
        conn.execute("INSERT INTO micro_research_rate(id,window_start,request_count) VALUES(?,?,0) ON CONFLICT(id) DO NOTHING", (identifier, window))
        row = conn.execute("SELECT window_start,request_count FROM micro_research_rate WHERE id=?" + _lock(conn), (identifier,)).fetchone()
        count = int(row["request_count"]) if int(row["window_start"]) == window else 0
        if count >= limit:
            raise HTTPException(429, "数据刷新较频繁，请稍后重试")
        conn.execute("UPDATE micro_research_rate SET window_start=?,request_count=? WHERE id=?", (window, count + 1, identifier))
