"""Account-owned micro research apps, isolated runs and immutable green releases.

Only server-side workers may set run/test/billing fields. HTTP clients never
provide workspace paths, package bytes or test results at the publish boundary.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from time import time
from typing import Any

from fastapi import HTTPException

from . import config
from .db import _is_mysql_conn, get_conn, table_columns, transaction_scope
from .micro_research_config import MicroResearchLimits, get_micro_research_limits
from .micro_research_state import RUN_STATUSES, app_phase, assert_transition, failure_code, run_phase
from .time_semantics import format_utc_iso, format_utc_storage, parse_timestamp, utc_now

MAX_APPS = 50
MAX_ACTIVE_RUNS = 2
MAX_PACKAGE_BYTES = 1024 * 1024
MAX_APP_RELEASE_BYTES = 5 * 1024 * 1024
RUN_LEASE_GRACE_SECONDS = 120
QUEUED_ADMISSION_LEASE_SECONDS = 120
CONTROL_QUEUE_LEASE_SECONDS = 24 * 60 * 60
PUBLIC_APP_RATE_LIMIT = 60
PUBLIC_TOTAL_RATE_LIMIT = 3000
VERSION_HISTORY_MAX_PAGE_SIZE = 50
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
    from .service_role import current_role
    if current_role() != "combined":
        if (not all(table_columns(conn,name) for name in TABLES)
                or "published_version" not in table_columns(conn,"micro_research_app")
                or "public_info" not in table_columns(conn,"micro_research_session")):
            raise HTTPException(503,"应用服务暂时不可用，请稍后重试")
        return
    if not all(table_columns(conn, name) for name in TABLES):
        for statement in statements(mysql=_is_mysql_conn(conn)):
            conn.execute(statement)
    if "published_version" not in table_columns(conn, "micro_research_app"):
        # Old latest_version was public. Migrate once; never turn subsequently
        # saved private drafts public during an ordinary schema check.
        try:
            conn.execute("ALTER TABLE micro_research_app ADD COLUMN published_version INTEGER NOT NULL DEFAULT -1")
        except Exception:
            if "published_version" not in table_columns(conn, "micro_research_app"):
                raise
    # MySQL DDL commits implicitly. The sentinel survives a crash between the
    # ALTER and backfill, and concurrent readers can finish this idempotently.
    if conn.execute("SELECT id FROM micro_research_app WHERE published_version<0 LIMIT 1").fetchone():
        conn.execute("UPDATE micro_research_app SET published_version=latest_version WHERE published_version<0")
    if "public_info" not in table_columns(conn, "micro_research_session"):
        try:
            conn.execute("ALTER TABLE micro_research_session ADD COLUMN public_info VARCHAR(2000) NOT NULL DEFAULT '{}'")
        except Exception:
            if "public_info" not in table_columns(conn, "micro_research_session"):
                raise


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
    from .micro_research_session import session_recovery_info
    with get_conn() as conn:
        result["recovery"] = session_recovery_info(conn, row)
    result["lifecycle"] = run_phase(result)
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
    candidate = conn.execute("SELECT * FROM micro_research_run WHERE app_id=? AND user_id=? AND status='passed' "
                             "ORDER BY CASE WHEN id=? THEN 0 ELSE 1 END,created_at DESC,id DESC LIMIT 1",
                             (row["id"], row["user_id"], row["latest_run_id"])).fetchone()
    return {"id": row["id"], "app_id": row["id"], "title": row["title"], "summary": row["summary"],
            "prompt": row["prompt"], "bot_id": row["bot_id"], "status": status,
            "phase": app_phase(int(row["latest_version"]), int(row["published_version"]), latest),
            "latest_version": int(row["latest_version"]), "published_version": int(row["published_version"]), "latest_run": latest,
            "candidate_run": _run_info(candidate) if candidate else None,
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
        if bot_id is not None:
            from .mybot_internal import internal_actor
            if internal_actor(conn,bot_id):raise HTTPException(404,'机器人不存在')
        conn.execute("INSERT INTO micro_research_app(id,user_id,bot_id,title,prompt,summary,created_at,updated_at,published_version) VALUES(?,?,?,?,?,?,?,?,0)",
                     (app_id, uid, bot_id, title, prompt, "", now, now))
        return _app_info(conn, _own(conn, uid, app_id))


_MODEL_MANIFEST_KEYS = ("schema_version", "title", "summary", "entry", "layout", "permissions")
_RELEASE_FILES = ("index.html", "manifest.json")


class ReleaseStorageFull(ValueError):
    pass


def _model_manifest(manifest: dict) -> dict:
    return {key: manifest[key] for key in _MODEL_MANIFEST_KEYS if key in manifest}


def _release_bytes_used(conn, app_id: str, *, exclude_run_id: str | None = None) -> int:
    sizes = ("OCTET_LENGTH(html) + OCTET_LENGTH(manifest)" if _is_mysql_conn(conn)
             else "LENGTH(CAST(html AS BLOB)) + LENGTH(CAST(manifest AS BLOB))")
    saved = int(conn.execute(
        f"SELECT COALESCE(SUM({sizes}),0) FROM micro_research_version WHERE app_id=?", (app_id,),
    ).fetchone()[0])
    clause, params = (" AND run_id<>?", (app_id, exclude_run_id)) if exclude_run_id else ("", (app_id,))
    return saved + int(conn.execute(f"SELECT COALESCE(SUM({sizes}),0) FROM micro_research_candidate WHERE app_id=?" + clause, params).fetchone()[0])


def _release_manifest(conn, app, package: dict, *, exclude_run_id: str | None = None) -> str:
    html, manifest = package["html"], package["manifest"]
    if len(html.encode("utf-8")) + len(_json(manifest).encode("utf-8")) > MAX_PACKAGE_BYTES:
        raise ValueError("package too large")
    # Only server-owned runtime metadata accompanies the validated manifest.
    public_manifest = _model_manifest(manifest)
    public_manifest.update({"app_id": app["id"], "version": _next_version(conn, app["id"])})
    encoded = _json(public_manifest)
    if _release_bytes_used(conn, app["id"], exclude_run_id=exclude_run_id) + len(html.encode("utf-8")) + len(encoded.encode("utf-8")) > MAX_APP_RELEASE_BYTES:
        raise ReleaseStorageFull()
    return encoded


def _next_version(conn, app_id: str) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(version),0) FROM micro_research_version WHERE app_id=?", (app_id,)).fetchone()[0]) + 1


def _acceptance_gate(run, report: dict) -> None:
    progress = _decode(run["progress"], [])
    meta = progress[0] if isinstance(progress, list) and progress and isinstance(progress[0], dict) else {}
    base = meta.get("base_acceptance")
    if meta.get("quality_version") in {1, 2} or report.get("requirements") is not None or report.get("acceptance_suite") is not None or base is not None:
        from .micro_research_requirements import validate_acceptance_report
        validate_acceptance_report(report, base_acceptance=base)


def _green_report_gate(report: dict, fingerprint: str) -> None:
    if not isinstance(report, dict) or report.get("status") != "passed" or report.get("fingerprint") != fingerprint:
        raise ValueError("self_test_not_green_for_current_artifact")
    for key in ("test", "visual_qa"):
        check = report.get(key)
        if not isinstance(check, dict) or check.get("ok") is not True or check.get("fingerprint") != fingerprint:
            raise ValueError("self_test_not_green_for_current_artifact:" + key)


def _visual_review_gate(run, report: dict, fingerprint: str, html: str) -> None:
    progress = _decode(run["progress"], [])
    meta = progress[0] if isinstance(progress, list) and progress and isinstance(progress[0], dict) else {}
    quality = meta.get("quality")
    if isinstance(quality, dict) and quality.get("vision_mode") == "required":
        from .micro_research_vision import validate_visual_review_report
        validate_visual_review_report(report.get("visual_review"), fingerprint=fingerprint, html=html)


def _legacy_candidate(run) -> dict:
    """Read pre-migration passed workspaces once using their original gates."""
    from .micro_research_tools import MicroWorkspace
    try:
        workspace = MicroWorkspace(Path(run["workspace"]), run_id=run["id"])
        green = workspace.assert_green(_decode(run["self_test"], {}))
        package = workspace.read_package()
        if package["fingerprint"] != run["artifact_hash"] or green["fingerprint"] != package["fingerprint"]:
            raise ValueError("tested artifact changed")
        return {"html": package["html"], "manifest": _json(_model_manifest(package["manifest"])),
                "artifact_hash": package["fingerprint"]}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise HTTPException(409, "候选文件已变更或自测尚未通过，请重新自测") from exc


def _candidate(conn, uid: int, app_id: str, run_id: str):
    run = _run(conn, uid, app_id, run_id)
    if run["status"] != "passed":
        raise HTTPException(409, "只能预览通过自测的候选")
    candidate = conn.execute("SELECT * FROM micro_research_candidate WHERE run_id=? AND app_id=? AND user_id=?",
                             (run_id, app_id, uid)).fetchone()
    if candidate is None:
        candidate = _legacy_candidate(run)
    report = _decode(run["self_test"], {})
    if (report.get("status") != "passed" or report.get("fingerprint") != candidate["artifact_hash"]
            or candidate["artifact_hash"] != run["artifact_hash"]):
        raise HTTPException(409, "候选自测证据不匹配")
    for key in ("test", "visual_qa"):
        check = report.get(key, {})
        if check.get("ok") is not True or check.get("fingerprint") != candidate["artifact_hash"]:
            raise HTTPException(409, "候选自测尚未通过")
    try:
        _acceptance_gate(run, report)
        _visual_review_gate(run, report, candidate["artifact_hash"], candidate["html"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(409, "候选业务验收尚未通过") from exc
    return run, candidate


def _row_get(row, key, default=None):
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _failure_baseline(run) -> dict | None:
    """A failed self-test may seed the next run. It is not a green candidate."""
    if run is None or _row_get(run, "status") == "passed":
        return None
    if _row_get(run, "error") not in {"self_test_failed", "generation_no_progress"}:
        return None
    report = _decode(_row_get(run, "self_test"), {})
    seed = report.get("continuation") if isinstance(report, dict) else None
    if not isinstance(seed, dict) or seed.get("kind") != "failure_baseline" or seed.get("passed") is not False:
        return None
    files = seed.get("files")
    if not isinstance(files, dict) or set(files) != {"index.html", "manifest.json"}:
        return None
    if not all(isinstance(files[name], str) and files[name] for name in ("index.html", "manifest.json")):
        return None
    return seed


def _newest_failure_baseline(conn, uid: int, app_id: str):
    """An earlier validating package, for an explicit continue only.

    Walks recent failures and may skip the newest one. A prompt resubmit
    must not use this: without restart, only the latest failure's own
    baseline may be loaded.
    """
    rows = conn.execute(
        "SELECT * FROM micro_research_run WHERE app_id=? AND user_id=? AND status='failed' "
        "ORDER BY created_at DESC, id DESC LIMIT 8",
        (app_id, uid),
    ).fetchall()
    for row in rows:
        seed = _failure_baseline(row)
        if seed:
            return row, seed
    return None, None


def _materialize_failure_package(root, files: dict[str, str]) -> None:
    """Leave the two validated files readable in the run workspace."""
    import os
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise OSError("failure_workspace_unavailable")
    temporary_paths = []
    try:
        for name in ("index.html", "manifest.json"):
            target = root / name
            if target.is_symlink():
                raise OSError("failure_workspace_unavailable")
            temporary = root / f".{name}.draft-write"
            temporary.write_text(files[name], encoding="utf-8")
            temporary_paths.append(temporary)
            os.replace(temporary, target)
            temporary_paths.remove(temporary)
    except Exception:
        for temporary in temporary_paths:
            try:
                if temporary.is_file() and not temporary.is_symlink():
                    temporary.unlink()
            except OSError:
                pass
        raise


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
    files = {
        "manifest.json": json.dumps(_model_manifest(manifest), ensure_ascii=False, separators=(",", ":")),
        "index.html": html,
    }
    try:
        validate_package(files)
    except (MicroPolicyError, TypeError, ValueError):
        raise HTTPException(409, "已保存版本无法继续修改，请重新生成") from None
    return files


def create_run(uid: int, app_id: str, prompt: str | None = None, *, instruction: str | None = None,
               queued_for_control: bool = False,
               base_run_id: str | None = None, base_version: int | None = None,
               source_hints: list | None = None, restart: bool = False,
               attachments: list | None = None) -> dict:
    _ensure()
    if prompt is not None and instruction is not None:
        raise HTTPException(422, "请只提交生成提示词或修改要求")
    continuing = instruction is not None
    if restart and continuing:
        raise HTTPException(422, "重新生成不能同时继续修改")
    if (base_run_id is not None and base_version is not None) or ((base_run_id is not None or base_version is not None) and not continuing):
        raise HTTPException(422, "修改来源必须唯一且只能用于继续修改")
    # Config reads may fall back when an optional settings table is absent.
    # Resolve them before opening the run's transaction, then freeze this run.
    limits = get_micro_research_limits()
    from .micro_research_quality_config import get_micro_research_quality
    quality = get_micro_research_quality()
    with transaction_scope() as conn:
        # The user lock bounds concurrent generations across different apps.
        conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        app = _own(conn, uid, app_id, lock=True)
        if conn.execute("SELECT id FROM micro_research_run WHERE app_id=? AND status IN ('queued','running') LIMIT 1"+_lock(conn), (app_id,)).fetchone():
            raise HTTPException(409, "这个应用正在生成，请稍候")
        if _release_bytes_used(conn, app_id) >= MAX_APP_RELEASE_BYTES:
            raise HTTPException(413, "这个应用的版本存储已达上限，请新建应用")
        active=conn.execute("SELECT id FROM micro_research_run WHERE user_id=? AND status IN ('queued','running') LIMIT ?"+_lock(conn),(uid,MAX_ACTIVE_RUNS)).fetchall()
        if len(active)>=MAX_ACTIVE_RUNS:
            raise HTTPException(429, "最多同时生成两个应用，请稍候")
        since = format_utc_storage(utc_now() - timedelta(hours=1))
        recent=conn.execute("SELECT id FROM micro_research_run WHERE user_id=? AND created_at>=? LIMIT 20"+_lock(conn),(uid,since)).fetchall()
        if len(recent)>=20:
            raise HTTPException(429, "生成请求较多，请稍后重试")
        seed = None
        selected_version = 0
        source_run = None
        source_candidate = None
        failure_baseline = None
        if continuing:
            if not isinstance(instruction, str):
                raise HTTPException(422, "请输入 8000 字以内的修改要求")
            text = instruction.strip()
            if not 1 <= len(text) <= 8000:
                raise HTTPException(422, "请输入 8000 字以内的修改要求")
            if base_run_id is not None:
                source_run = _run(conn, uid, app_id, base_run_id)
            elif base_version is None and app["latest_run_id"]:
                latest = _run(conn, uid, app_id, app["latest_run_id"])
                if latest["status"] == "passed" or _failure_baseline(latest):
                    source_run = latest
                elif latest["status"] == "failed":
                    older, _older_seed = _newest_failure_baseline(conn, uid, app_id)
                    if older is not None:
                        source_run = older
            if source_run is not None:
                failure_baseline = None if source_run["status"] == "passed" else _failure_baseline(source_run)
                if source_run["status"] == "passed":
                    source_run, source_candidate = _candidate(conn, uid, app_id, source_run["id"])
                    seed = _continue_package(source_candidate["html"], source_candidate["manifest"])
                elif failure_baseline is not None:
                    seed = _continue_package(failure_baseline["files"]["index.html"], failure_baseline["files"]["manifest.json"])
                else:
                    raise HTTPException(409, "只能继续修改通过自测的候选")
            else:
                selected_version = base_version if base_version is not None else int(app["latest_version"])
                saved = conn.execute("SELECT * FROM micro_research_version WHERE app_id=? AND version=?",
                                     (app_id, selected_version)).fetchone()
                if saved is None:
                    raise HTTPException(409, "请先生成通过自测的候选或保存草稿，再继续修改")
                source_run = _run(conn, uid, app_id, saved["run_id"])
                seed = _continue_package(saved["html"], saved["manifest"])
        else:
            text = (prompt if prompt is not None else app["prompt"]).strip()
            if not 1 <= len(text) <= 8000:
                raise HTTPException(422, "请输入 8000 字以内的需求")
            # Without restart, only the latest failure can seed this run.
            # Its own failure_baseline is edited in place, including when the
            # sentence changes. If that run kept no page, start empty and do
            # not reuse an earlier draft. restart=true is the only explicit
            # empty workspace. A passed or published latest run is unchanged.
            if not restart and app["latest_run_id"]:
                latest = _run(conn, uid, app_id, app["latest_run_id"])
                if latest["status"] == "failed":
                    matched_seed = _failure_baseline(latest)
                    if matched_seed is not None:
                        source_run = latest
                        failure_baseline = matched_seed
                        seed = _continue_package(matched_seed["files"]["index.html"], matched_seed["files"]["manifest.json"])
                        continuing = True
        head = {"stage": "prepare", "message": "准备继续修改" if continuing else "准备生成", "limits": limits.to_dict(), "quality_version": 2, "quality": quality}
        if continuing:
            head["mode"] = "continue"
            head['base_artifact_hash']=source_run['artifact_hash']
            if failure_baseline is not None and seed is not None:
                from .micro_research_validation import package_fingerprint
                head['base_artifact_hash'] = package_fingerprint(seed)
            if selected_version:
                head["base_version"] = selected_version
            else:
                head["base_run_id"] = source_run["id"]
            source_report = _decode(source_run["self_test"], {})
            if failure_baseline is not None:
                head["failure_baseline"] = True
                head["gaps"] = list(failure_baseline.get("gaps") or [])
                if isinstance(failure_baseline.get("requirements"), dict):
                    source_report = {**source_report, "requirements": failure_baseline["requirements"]}
                if isinstance(failure_baseline.get("acceptance_suite"), dict):
                    source_report = {**source_report, "acceptance_suite": failure_baseline["acceptance_suite"]}
            if isinstance(source_report.get("requirements"), dict):
                head["requirements"] = source_report["requirements"]
            suite = source_report.get("acceptance_suite") or source_report.get("business_acceptance", {}).get("suite")
            if isinstance(suite, dict):
                head["base_acceptance"] = suite
        if source_hints:
            from .micro_research_sources import normalize_source_hints
            hints = normalize_source_hints(source_hints)
            if hints:
                head["source_hints"] = hints
        if attachments:
            # Ids only. The model request resolves them back to the owned upload.
            head["attachments"] = [{"id": str(item["id"]), "kind": "image", "name": str(item.get("name") or "")[:256]} for item in attachments]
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
            conn.execute("DELETE FROM micro_research_session WHERE run_id=? AND app_id=? AND user_id=?", (item["id"], app_id, uid))
        workspace.mkdir(parents=True, exist_ok=False, mode=0o700)
        if seed is not None:
            from .micro_research_tools import MicroWorkspace
            try:
                MicroWorkspace(workspace, run_id=rid).install_saved_package(seed)
            except (OSError, RuntimeError, ValueError) as exc:
                _remove_workspace(uid, app_id, rid)
                raise HTTPException(409, "已保存版本无法继续修改，请重新生成") from exc
        # The in-process worker should claim promptly. Give the full snapshotted
        # generation window only after a worker has actually started.
        lease = format_utc_storage(utc_now() + timedelta(seconds=(
            CONTROL_QUEUE_LEASE_SECONDS if queued_for_control else QUEUED_ADMISSION_LEASE_SECONDS)))
        if queued_for_control:
            # Queue waiting is distinct from the active generation budget. A
            # Control worker starts the ordinary generation lease on claim.
            head["queue_expires_at"] = lease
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
        result=_run_info(_run(conn, uid, app_id, run_id))
        from .mybot_internal import native_micro_accounting
        native=native_micro_accounting(conn,run_id)
        if native:result.update(native)
        return result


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
        assert_transition(run["status"], "running")
        limits = run_limits({"progress": run["progress"]})
        now = utc_now()
        lease = format_utc_storage(now + timedelta(seconds=limits.max_seconds + RUN_LEASE_GRACE_SECONDS))
        return conn.execute("UPDATE micro_research_run SET status='running',updated_at=?,lease_expires_at=? WHERE id=? AND app_id=? AND user_id=? AND status='queued'",
                            (format_utc_storage(now), lease, run_id, app_id, uid)).rowcount == 1


def run_is_active(uid: int, app_id: str, run_id: str) -> bool:
    """Polling fence for a worker; never disclose another owner's run state."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT r.id FROM micro_research_run r JOIN micro_research_app a ON a.id=r.app_id "
            "WHERE r.id=? AND r.app_id=? AND r.user_id=? AND a.user_id=? "
            "AND a.deleted_at IS NULL AND r.status='running'", (run_id, app_id, uid, uid),
        ).fetchone() is not None


def update_run(uid: int, app_id: str, run_id: str, *, worker=None, **fields) -> dict:
    if not fields or set(fields) - _RUN_FIELDS:
        raise ValueError("unsupported run fields")
    if "status" in fields and fields["status"] not in RUN_STATUSES:
        raise ValueError("invalid run status")
    if fields.get("error") is not None:
        fields["error"] = failure_code(fields["error"])
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        from .micro_research_session import assert_worker
        session = assert_worker(conn, run, worker)
        if session is not None and "usage" in fields:
            fields["usage"] = _decode(session["state"], {})["usage"]
        if run["status"] in {"stopped", "discarded", "saved", "published"}:
            raise HTTPException(409, "生成记录已完成")
        if run["status"] in {"passed", "failed"} and "status" in fields and fields["status"] != run["status"]:
            raise HTTPException(409, "生成记录已完成")
        if "status" in fields:
            assert_transition(run["status"], fields["status"])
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
               artifact_hash=None, error=None, usage=None, billing=None, worker=None) -> dict:
    if status not in {"passed", "failed"}:
        raise ValueError("finish status must be passed or failed")
    fields = {"status": status, "self_test": self_test or {}, "artifact_hash": artifact_hash, "error": error}
    if usage is not None:
        fields["usage"] = usage
    if billing is not None:
        fields["billing"] = billing
    return update_run(uid, app_id, run_id, worker=worker, **fields)


def complete_run_with_billing(uid: int, app_id: str, run_id: str, finalize_billing,
                             *, self_test: dict, package: dict, usage=None, worker=None,_harness_native=False) -> dict:
    """Commit the successful debit and its publishable state in one unit of work.

    The callback is trusted synchronous DB code, not model or network work. All
    schema/config preparation must happen before entering this function. Nested
    get_conn/transaction_scope users borrow this transaction and may not commit.
    A cancelled/stale worker cannot debit or turn a failed run green afterward.
    """
    _ensure()
    with transaction_scope() as conn:
        lock=(' LOCK IN SHARE MODE' if _is_mysql_conn(conn) else '') if _harness_native else _lock(conn)
        conn.execute("SELECT id FROM user WHERE id=?" + lock, (uid,)).fetchone()
        app = _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        from .micro_research_session import assert_worker
        session = assert_worker(conn, run, worker)
        if run["status"] != "running" or app["latest_run_id"] != run_id:
            raise HTTPException(409, "生成记录已完成或被替换")
        if _harness_native:
            from .mybot_internal import native_micro_accounting
            actual=native_micro_accounting(conn,run_id)
            if not actual or actual['usage']!=usage:raise ValueError('native_model_usage_not_final')
        # Same app lock and byte accounting as save_run. Once passed, a new
        # generation cannot move the draft pointer until the owner saves it.
        _release_manifest(conn, app, package)
        _green_report_gate(self_test, package["fingerprint"])
        _acceptance_gate(run, self_test)
        _visual_review_gate(run, self_test, package["fingerprint"], package["html"])
        if session is not None and not _harness_native:
            state = _decode(session["state"], {})
            if state.get("inflight") or state.get("usage") != usage:
                raise ValueError("coding_session_usage_not_final")
            from .micro_research_session import _budget
            reserved = _budget(state)
            limits = run_limits({"progress": run["progress"]})
            if (sum(state["usage"][key] + reserved[key] for key in ("input_tokens", "output_tokens")) > limits.max_total_tokens
                    or state["usage"]["output_tokens"] + reserved["output_tokens"] > limits.max_output_tokens):
                raise ValueError("coding_session_budget_exceeded")
        billing = finalize_billing()
        if not isinstance(billing, dict):
            raise ValueError("billing finalizer must return a mapping")
        conn.execute("INSERT INTO micro_research_candidate(run_id,app_id,user_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                     (run_id, app_id, uid, package["html"], _json(_model_manifest(package["manifest"])),
                      package["fingerprint"], format_utc_storage()))
        finish_run(uid, app_id, run_id, "passed", self_test=self_test,
                   artifact_hash=package["fingerprint"], usage=usage, billing=billing, worker=worker)
        from .micro_research_session import purge_terminal_session
        purge_terminal_session(conn, run_id, "passed")
        return _run_info(_run(conn, uid, app_id, run_id), private=True)


def fail_run_with_billing(uid: int, app_id: str, run_id: str, finalize_billing,
                         *, error: str, self_test=None, usage=None,
                         only_if_expired: bool = False, worker=None) -> dict:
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
        if run["status"] in {"passed", "saved", "published", "discarded"}:
            return _run_info(run, private=True)
        if run["status"] == "stopped":
            if _decode(run["billing"], {}).get("status") == "refund_pending":
                billing = finalize_billing()
                if not isinstance(billing, dict):
                    raise ValueError("billing finalizer must return a mapping")
                conn.execute("UPDATE micro_research_run SET billing=?,updated_at=? WHERE id=?", (_json(billing), format_utc_storage(), run_id))
            return _run_info(_run(conn, uid, app_id, run_id), private=True)
        from .micro_research_session import assert_worker
        session = None
        if not only_if_expired:
            try:
                session = assert_worker(conn, run, worker, require_live=False)
            except HTTPException:
                return _run_info(run, private=True)  # a successor owns recovery
        if only_if_expired:
            now = utc_now()
            expired = (run["status"] in ACTIVE and (
                run["lease_expires_at"] < format_utc_storage(now) or (
                    run["status"] == "queued" and not any(
                        isinstance(item, dict) and item.get("queue_expires_at")
                        for item in _decode(run["progress"], [])) and run["created_at"] <
                    format_utc_storage(now - timedelta(seconds=QUEUED_ADMISSION_LEASE_SECONDS)))))
            pending = (run["status"] == "failed"
                       and _decode(run["billing"], {}).get("status") == "refund_pending")
            if not expired and not pending:
                return _run_info(run, private=True)
            session = conn.execute("SELECT * FROM micro_research_session WHERE run_id=?", (run_id,)).fetchone()
            if session is not None and session["deadline"] > format_utc_storage(now) and run["status"] == "running":
                return _run_info(run, private=True)  # expired worker, resumable run
        billing = finalize_billing()
        if not isinstance(billing, dict):
            raise ValueError("billing finalizer must return a mapping")
        assert_transition(run["status"], "failed")
        code = failure_code(error)
        report = self_test if isinstance(self_test, dict) else None
        seed = None
        # A draft that cannot be serialized must not be followed by wiping the
        # session copy. The run is still marked failed below.
        draft_persist_failed = False
        if code in {"self_test_failed", "generation_no_progress"} and session is not None:
            from .micro_research_recovery import continuation_baseline, with_continuation, workspace_package_files
            state = _decode(session["state"], {}) if "state" in session.keys() else {}
            workspace_state = state.get("workspace_state") if isinstance(state.get("workspace_state"), dict) else {}
            requirements = None
            if isinstance(report, dict) and isinstance(report.get("requirements"), dict):
                requirements = report["requirements"]
            elif isinstance(workspace_state.get("requirements"), dict):
                requirements = workspace_state["requirements"]
            else:
                progress = _decode(run["progress"], [])
                head = progress[0] if isinstance(progress, list) and progress and isinstance(progress[0], dict) else {}
                if isinstance(head.get("requirements"), dict):
                    requirements = head["requirements"]
            acceptance_suite = None
            if isinstance(report, dict) and isinstance(report.get("acceptance_suite"), dict):
                acceptance_suite = report["acceptance_suite"]
            elif isinstance(workspace_state.get("acceptance_suite"), dict):
                acceptance_suite = workspace_state["acceptance_suite"]
            # The worker directory is the write that may not have been
            # checkpointed yet. A partial or invalid directory falls through
            # to the last checkpoint, which is itself ignored when it does
            # not validate. Neither source is padded into a package.
            disk = workspace_package_files(session["workspace"])
            stored_row = conn.execute("SELECT files FROM micro_research_session WHERE run_id=?", (run_id,)).fetchone()
            stored = _decode(stored_row["files"] if stored_row is not None else {}, {})
            try:
                for candidate in (disk, stored):
                    drafted = continuation_baseline(files=candidate, report=report or {},
                                                    requirements=requirements, acceptance_suite=acceptance_suite)
                    if not drafted:
                        continue
                    report = with_continuation(report, drafted)
                    _json(report)
                    seed = drafted
                    break
            except (TypeError, ValueError, OSError):
                seed = None
                draft_persist_failed = True
                report = self_test if isinstance(self_test, dict) else None
        fields = {"status": "failed", "error": code, "billing": billing}
        if report is not None:
            fields["self_test"] = report
        if session is not None:
            fields["usage"] = _decode(session["state"], {})["usage"]
        elif usage is not None:
            fields["usage"] = usage
        # The app lock already fenced the worker (or authorized deadline recovery).
        # Terminal maintenance must not re-run the worker lease check.
        values = [_json(value) if key in _JSON_FIELDS else value for key, value in fields.items()]
        conn.execute("UPDATE micro_research_run SET " + ",".join(f"`{key}`=?" for key in fields) + ",updated_at=? WHERE id=?",
                     (*values, format_utc_storage(), run_id))
        if seed is not None and not draft_persist_failed:
            try:
                _materialize_failure_package(run["workspace"], seed["files"])
            except OSError:
                draft_persist_failed = True
        # Session file copies are cleared only after the failure draft is
        # stored. A failed draft write leaves those copies in place.
        if not draft_persist_failed:
            from .micro_research_session import purge_terminal_session
            purge_terminal_session(conn, run_id, "failed")
        return _run_info(_run(conn, uid, app_id, run_id), private=True)


def stop_run(uid: int, app_id: str, run_id: str, finalize_billing) -> dict:
    """Compete with successful settlement under the same locks and transaction."""
    _ensure()
    with transaction_scope() as conn:
        conn.execute("SELECT id FROM user WHERE id=?" + _lock(conn), (uid,)).fetchone()
        _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        if run["status"] not in ACTIVE:
            return _run_info(run)
        assert_transition(run["status"], "stopped")
        billing = finalize_billing()
        if not isinstance(billing, dict):
            raise ValueError("billing finalizer must return a mapping")
        conn.execute("UPDATE micro_research_run SET status='stopped',error='generation_stopped',billing=?,updated_at=? WHERE id=?",
                     (_json(billing), format_utc_storage(), run_id))
        from .micro_research_session import purge_terminal_session
        purge_terminal_session(conn, run_id, "stopped")
        return _run_info(_run(conn, uid, app_id, run_id))


def discard_run(uid: int, app_id: str, run_id: str) -> dict:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        if run["status"] == "discarded":
            return _run_info(run)
        if run["status"] != "passed":
            raise HTTPException(409, "只能丢弃未保存的候选")
        assert_transition(run["status"], "discarded")
        conn.execute("DELETE FROM micro_research_candidate WHERE run_id=? AND app_id=? AND user_id=?", (run_id, app_id, uid))
        conn.execute("UPDATE micro_research_run SET status='discarded',updated_at=? WHERE id=?", (format_utc_storage(), run_id))
        return _run_info(_run(conn, uid, app_id, run_id))


def append_audit(uid: int, app_id: str, run_id: str | None, event: str, details=None, *, worker=None) -> None:
    _ensure()
    encoded = _json(details or {})
    if len(encoded) > 16000:
        encoded = _json({"truncated": True})
    scope = transaction_scope if run_id is not None else get_conn
    with scope() as conn:
        if run_id is not None:
            _own(conn, uid, app_id, lock=True)
            run = _run(conn, uid, app_id, run_id)
            from .micro_research_session import assert_worker
            assert_worker(conn, run, worker, include_state=False)
        conn.execute("DELETE FROM micro_research_audit WHERE user_id=? AND created_at<?",
                     (uid, format_utc_storage(utc_now() - timedelta(days=7))))
        conn.execute("INSERT INTO micro_research_audit(id,app_id,user_id,run_id,event,details,created_at) VALUES(?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, app_id, uid, run_id, event[:64], encoded, format_utc_storage()))


def expired_run_contexts(now=None) -> list[dict]:
    _ensure()
    now = utc_now() if now is None else now
    with get_conn() as conn:
        from .mybot_internal import legacy_micro_predicate
        rows = conn.execute(
            "SELECT r.id,r.app_id,r.user_id,r.status,r.billing FROM micro_research_run r "
            "JOIN micro_research_app a ON a.id=r.app_id WHERE a.deleted_at IS NULL AND ("
            "(r.status IN ('queued','running') AND r.lease_expires_at<?) "
            "OR (r.status='queued' AND r.created_at<? AND r.progress NOT LIKE '%\"queue_expires_at\"%') "
            "OR (r.status IN ('failed','stopped') AND r.billing LIKE '%refund_pending%')) AND "+legacy_micro_predicate(conn)+" LIMIT 100",
            (format_utc_storage(now),
             format_utc_storage(now - timedelta(seconds=QUEUED_ADMISSION_LEASE_SECONDS))),
        ).fetchall()
        return [{"user_id": row["user_id"], "app_id": row["app_id"], "run_id": row["id"], "status": row["status"]}
                for row in rows if row["status"] not in {"failed", "stopped"} or _decode(row["billing"], {}).get("status") == "refund_pending"]


def save_run(uid: int, app_id: str, run_id: str) -> dict:
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        run = _run(conn, uid, app_id, run_id)
        old = conn.execute("SELECT version FROM micro_research_version WHERE run_id=?", (run_id,)).fetchone()
        if old:
            return _app_info(conn, app)
        run, candidate = _candidate(conn, uid, app_id, run_id)
        html, manifest = candidate["html"], _decode(candidate["manifest"], {})
        fingerprint = candidate["artifact_hash"]
        package = {"html": html, "manifest": manifest, "fingerprint": fingerprint}
        try:
            public_manifest = _release_manifest(conn, app, package, exclude_run_id=run_id)
        except ReleaseStorageFull:
            raise HTTPException(413, "这个应用的版本存储已达上限，请新建应用") from None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(409, "文件已变更或自测尚未通过，请重新自测") from exc
        assert_transition(run["status"], "saved")
        version, now = _next_version(conn, app_id), format_utc_storage()
        conn.execute("INSERT INTO micro_research_version(id,app_id,version,run_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, app_id, version, run_id, html, public_manifest, fingerprint, now))
        conn.execute("UPDATE micro_research_app SET latest_version=?,summary=?,updated_at=? WHERE id=?",
                     (version, str(manifest.get("summary", ""))[:500], now, app_id))
        conn.execute("UPDATE micro_research_run SET status='saved',updated_at=? WHERE id=?", (now, run_id))
        conn.execute("DELETE FROM micro_research_candidate WHERE run_id=?", (run_id,))
        return _app_info(conn, _own(conn, uid, app_id))


def publish_version(uid: int, app_id: str, version: int) -> dict:
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        saved = conn.execute("SELECT * FROM micro_research_version WHERE app_id=? AND version=?", (app_id, version)).fetchone()
        if saved is None:
            raise HTTPException(404, "版本不存在")
        run = _run(conn, uid, app_id, saved["run_id"])
        try:
            if run["status"] not in {"saved", "published"} or saved["artifact_hash"] != run["artifact_hash"]:
                raise ValueError("saved_artifact_not_green")
            _green_report_gate(_decode(run["self_test"], {}), saved["artifact_hash"])
            _acceptance_gate(run, _decode(run["self_test"], {}))
            _visual_review_gate(run, _decode(run["self_test"], {}), saved["artifact_hash"], saved["html"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, "版本业务验收尚未通过") from exc
        now = format_utc_storage()
        conn.execute("UPDATE micro_research_app SET published_version=?,updated_at=? WHERE id=?", (version, now, app_id))
        conn.execute("UPDATE micro_research_run SET status='published',updated_at=? WHERE id=? AND status='saved'", (now, run["id"]))
        return _app_info(conn, _own(conn, uid, app_id))


def _history_manifest(raw):
    manifest = _decode(raw, None)
    return _model_manifest(manifest) if isinstance(manifest, dict) else raw


def _version_history_item(conn, app_id: str, row, binary: str) -> dict:
    version = int(row["version"])
    progress = _decode(row["progress"], [])
    events = [event for event in progress if isinstance(event, dict)] if isinstance(progress, list) else []
    prepare = next((event for event in events if event.get("stage") == "prepare"), {})
    kind, base_version = ("create" if version == 1 else "regenerate"), None
    if version > 1 and prepare.get("mode") == "continue":
        kind = "continue"
        base = prepare.get("base_version")
        base_version = base if type(base) is int and 1 <= base < version else version - 1

    report = next((event for event in reversed(events) if event.get("stage") == "edit_summary"), {})
    files = report.get("changed_files")
    if isinstance(files, list) and all(file in _RELEASE_FILES for file in files):
        changed = [file for file in _RELEASE_FILES if file in files]
    elif version == 1:
        changed = list(_RELEASE_FILES)
    else:
        # Old records predate edit summaries. Compare the immutable releases,
        # ignoring runtime-only manifest keys, without loading HTML into Python.
        comparison = row
        if base_version is not None and base_version != version - 1:
            comparison = conn.execute(
                f"SELECT CAST(v.html AS {binary}) <> CAST(p.html AS {binary}) AS html_changed, "
                "v.manifest,p.manifest AS previous_manifest FROM micro_research_version v "
                "JOIN micro_research_version p ON p.app_id=v.app_id AND p.version=? "
                "WHERE v.app_id=? AND v.version=?", (base_version, app_id, version),
            ).fetchone() or row
        changed = []
        if comparison["html_changed"]:
            changed.append("index.html")
        if _history_manifest(comparison["manifest"]) != _history_manifest(comparison["previous_manifest"]):
            changed.append("manifest.json")

    summary = report.get("summary")
    saved_at = parse_timestamp(row["saved_at"])
    return {"version": version, "base_version": base_version, "kind": kind,
            "instruction": row["instruction"], "saved_at": format_utc_iso(saved_at) if saved_at else row["saved_at"],
            "changed_files": changed,
            "summary": (summary.strip()[:1200] or None) if isinstance(summary, str) else None}


def list_version_history(uid: int, app_id: str, *, before_version: int | None = None, limit: int = 20) -> dict:
    """Owner-only cursor page of saved releases and their original instructions."""
    _ensure()
    limit = max(1, min(limit, VERSION_HISTORY_MAX_PAGE_SIZE))
    with get_conn() as conn:
        app = _own(conn, uid, app_id)
        before = int(app["latest_version"]) + 1
        if before_version is not None:
            before = min(before, before_version)
        binary = "BINARY" if _is_mysql_conn(conn) else "BLOB"
        rows = conn.execute(
            "SELECT v.version,v.created_at AS saved_at,r.prompt AS instruction,r.progress,"
            f"CAST(v.html AS {binary}) <> CAST(p.html AS {binary}) AS html_changed, "
            "v.manifest,p.manifest AS previous_manifest FROM micro_research_version v "
            "JOIN micro_research_run r ON r.id=v.run_id AND r.app_id=v.app_id AND r.user_id=? "
            "LEFT JOIN micro_research_version p ON p.app_id=v.app_id AND p.version=v.version-1 "
            "WHERE v.app_id=? AND v.version<? ORDER BY v.version DESC LIMIT ?",
            (uid, app_id, before, limit + 1),
        ).fetchall()
        items = [{**_version_history_item(conn, app_id, row, binary), "is_published": int(row["version"]) == int(app["published_version"])} for row in rows[:limit]]
    return {"items": items, "next_before_version": items[-1]["version"] if len(rows) > limit else None}


def _runtime(conn, app, version: int | None = None, *, public: bool = False) -> dict:
    selected = int(app["published_version"] if public else app["latest_version"]) if version is None else version
    row = conn.execute("SELECT * FROM micro_research_version WHERE app_id=? AND version=?", (app["id"], selected)).fetchone()
    if row is None:
        raise HTTPException(409, "这个应用尚未保存通过自测的版本")
    manifest = _decode(row["manifest"], {})
    return {"app_id": app["id"], "version": int(row["version"]), "title": manifest.get("title") or app["title"],
            "html": row["html"], "manifest": manifest,
            **({} if public else {"source": "version", "run_id": row["run_id"], "published": selected == int(app["published_version"])})}


def get_runtime(uid: int, app_id: str, version: int | None = None) -> dict:
    _ensure()
    with get_conn() as conn:
        return _runtime(conn, _own(conn, uid, app_id), version)


def get_candidate_runtime(uid: int, app_id: str, run_id: str) -> dict:
    _ensure()
    with get_conn() as conn:
        app = _own(conn, uid, app_id)
        run, candidate = _candidate(conn, uid, app_id, run_id)
        manifest = _decode(candidate["manifest"], {})
        return {"app_id": app_id, "run_id": run_id, "version": 0, "source": "candidate", "published": False,
                "title": manifest.get("title") or app["title"], "html": candidate["html"], "manifest": manifest}


def _share_info(token: str) -> dict:
    return {"token": token, "share_path": f"/micro-share/{token}", "status": "active", "version_policy": "published_version"}


def create_share(uid: int, app_id: str) -> dict:
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        _runtime(conn, app, public=True)
        token = app["share_token"] or secrets.token_urlsafe(32)
        conn.execute("UPDATE micro_research_app SET share_token=? WHERE id=?", (token, app_id))
        return _share_info(token)


def revoke_share(uid: int, app_id: str) -> None:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        conn.execute("UPDATE micro_research_app SET share_token=NULL WHERE id=?", (app_id,))


def _validate_share_token(token: str) -> None:
    if not _TOKEN.fullmatch(str(token)):
        raise HTTPException(404, "分享链接已失效")


def _public_app(conn, token: str):
    app = conn.execute("SELECT id,title,latest_version,published_version FROM micro_research_app WHERE share_token=? AND deleted_at IS NULL",
                       (token,)).fetchone()
    if app is None:
        raise HTTPException(404, "分享链接已失效")
    return app


@contextmanager
def _public_app_admission(token: str):
    _validate_share_token(token)
    _ensure()
    # Unknown tokens never enter a writer transaction. Recheck under the app
    # row lock in case the owner revoked or rotated the share in the meantime.
    with get_conn() as conn:
        app_id = _public_app(conn, token)["id"]
    with transaction_scope() as conn:
        app = conn.execute("SELECT id,title,latest_version,published_version,share_token FROM micro_research_app WHERE id=? AND deleted_at IS NULL"
                           + _lock(conn), (app_id,)).fetchone()
        if app is None or not secrets.compare_digest(app["share_token"] or "", token):
            raise HTTPException(404, "分享链接已失效")
        yield conn, app


def _public_app_rate_key(app_id: str, purpose: str) -> str:
    # Rotation and revocation of share tokens cannot reset either app bucket.
    return f"public-app:{app_id}:{purpose}"


def public_runtime(token: str, *, admit_open: bool = False) -> dict:
    if admit_open:
        with _public_app_admission(token) as (conn, app):
            _consume_public_budget(conn, app["id"], "open", "public-opens")
            return _runtime(conn, app, public=True)
    _validate_share_token(token)
    _ensure()
    with get_conn() as conn:
        return _runtime(conn, _public_app(conn, token), public=True)


def _require_data_permission(conn, app, permission: str, validate: Callable[[], None] | None, *, version: int | None = None, public: bool = False) -> None:
    selected = int(app["published_version"] if public else app["latest_version"]) if version is None else version
    row = conn.execute("SELECT manifest FROM micro_research_version WHERE app_id=? AND version=?",
                       (app["id"], selected)).fetchone()
    if row is None:
        raise HTTPException(409, "这个应用尚未保存通过自测的版本")
    if permission not in _decode(row["manifest"], {}).get("permissions", []):
        raise HTTPException(403, "这个应用未声明此项数据权限")
    if validate is not None:
        validate()


def admit_owner_data(uid: int, app_id: str, permission: str, *, validate: Callable[[], None] | None = None, version: int | None = None) -> None:
    _ensure()
    with transaction_scope() as conn:
        app = _own(conn, uid, app_id, lock=True)
        _require_data_permission(conn, app, permission, validate, version=version)
        _consume_rate_bucket(conn, f"owner:{uid}", 60, int(time()) // 60)


def admit_public_data(token: str, permission: str, *, validate: Callable[[], None] | None = None) -> None:
    with _public_app_admission(token) as (conn, app):
        _require_data_permission(conn, app, permission, validate, public=True)
        _consume_public_budget(conn, app["id"], "data", "public-global")


def audit_public_open(token: str) -> None:
    with get_conn() as conn:
        row = conn.execute("SELECT id,user_id,published_version FROM micro_research_app WHERE share_token=? AND deleted_at IS NULL", (token,)).fetchone()
    if row is not None:
        append_audit(int(row["user_id"]), row["id"], None, "share_open", {"version": int(row["published_version"])})


def admit_version_data(uid: int, app_id: str, version: int, permission: str, *, validate: Callable[[], None] | None = None) -> None:
    return admit_owner_data(uid, app_id, permission, validate=validate, version=version)


def admit_candidate_data(uid: int, app_id: str, run_id: str, permission: str, *, validate: Callable[[], None] | None = None) -> None:
    _ensure()
    with transaction_scope() as conn:
        _own(conn, uid, app_id, lock=True)
        _run_row, candidate = _candidate(conn, uid, app_id, run_id)
        if permission not in _decode(candidate["manifest"], {}).get("permissions", []):
            raise HTTPException(403, "候选未声明此项数据权限")
        if validate is not None:
            validate()
        _consume_rate_bucket(conn, f"owner:{uid}", 60, int(time()) // 60)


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
        conn.execute("DELETE FROM micro_research_candidate WHERE app_id=?", (app_id,))
        conn.execute("DELETE FROM micro_research_session WHERE app_id=? AND user_id=?", (app_id, uid))
        conn.execute("DELETE FROM micro_research_rate WHERE id IN (?,?)",
                     tuple(_rate_id(_public_app_rate_key(app_id, purpose)) for purpose in ("open", "data")))
    _remove_workspace(uid, app_id)


def _rate_id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _consume_rate_bucket(conn, key: str, limit: int, window: int) -> None:
    identifier = _rate_id(key)
    # A no-op upsert locks an existing MySQL row exclusively before the read.
    # INSERT IGNORE followed by FOR UPDATE can deadlock on lock upgrades.
    conn.execute("INSERT INTO micro_research_rate(id,window_start,request_count) VALUES(?,?,0) "
                 "ON CONFLICT(id) DO UPDATE SET request_count=micro_research_rate.request_count", (identifier, window))
    row = conn.execute("SELECT window_start,request_count FROM micro_research_rate WHERE id=?" + _lock(conn), (identifier,)).fetchone()
    previous_window = int(row["window_start"])
    count = int(row["request_count"]) if previous_window >= window else 0
    if count >= limit:
        raise HTTPException(429, "数据刷新较频繁，请稍后重试")
    conn.execute("UPDATE micro_research_rate SET window_start=?,request_count=? WHERE id=?",
                 (max(window, previous_window), count + 1, identifier))


def _consume_public_budget(conn, app_id: str, purpose: str, total_key: str) -> None:
    window = int(time()) // 60
    # The local bucket rejects floods before they reach the shared bucket.
    # A shared-limit rejection rolls back the local admission as well.
    _consume_rate_bucket(conn, _public_app_rate_key(app_id, purpose), PUBLIC_APP_RATE_LIMIT, window)
    _consume_rate_bucket(conn, total_key, PUBLIC_TOTAL_RATE_LIMIT, window)


def consume_data_budget(key: str, limit: int = 60) -> None:
    """Consume a single worker-shared bucket."""
    _ensure()
    with transaction_scope() as conn:
        _consume_rate_bucket(conn, key, limit, int(time()) // 60)


# Internal worker APIs are exported here alongside run lifecycle operations;
# the session module imports this store lazily to avoid a module cycle.
from .micro_research_session import (  # noqa: E402
    claim_coding_session, coding_session_is_active, coding_session_resumable,
    heartbeat_coding_session, checkpoint_coding_session, reserve_model_call,
    complete_model_call, recoverable_coding_sessions, release_coding_session,
)
