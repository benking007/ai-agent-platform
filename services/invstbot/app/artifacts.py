# -*- coding: utf-8 -*-
"""产物文档：按用户固定目录落盘 + 树/读/下载（需 JWT）。

目录：{config.ARTIFACTS_ROOT}/{user_id}/artifacts/
用途：自动化/报告的产物文档经 POST /api/artifacts（或 write_artifact）落盘，
调度实现时调用本模块，本轮只落地契约。

- POST /api/artifacts              写入（ext 白名单、文件名安全、重名追加）
- GET  /api/artifacts/tree         递归目录树（深 ≤4、单层 ≤200）
- GET  /api/artifacts/read?path=   文本 content；图片 {isBinary:true}
- GET  /api/artifacts/file?path=   FileResponse（inline；Bearer 或产物短签名）
"""
from __future__ import annotations

import atexit
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import config
from .auth import get_artifact_file_user, get_current_user
from .time_semantics import display_timezone

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])

ALLOWED_EXTS = frozenset(
    {
        "md",
        "markdown",
        "txt",
        "json",
        "csv",
        "html",
        "htm",
        "js",
        "ts",
        "py",
        "css",
        "png",
        "jpg",
        "jpeg",
        "webp",
    }
)
TEXT_EXTS = frozenset(
    {"md", "markdown", "txt", "json", "csv", "html", "htm", "js", "ts", "py", "css"}
)
IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp"})
ANALYSIS_DIR = "analyses"
ANALYSIS_KIND = "analysis"
AUTOMATION_KIND = "automation"
MAX_READ_BYTES = 2 * 1024 * 1024
MAX_TREE_DEPTH = 4
MAX_TREE_ITEMS = 200
MAX_NAME_LEN = 200

_MEDIA = {
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "htm": "text/html; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "ts": "text/plain; charset=utf-8",
    "py": "text/plain; charset=utf-8",
    "css": "text/css; charset=utf-8",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}

_UNSAFE_NAME = re.compile(r"[\x00/\\]")


class ArtifactIn(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME_LEN)
    content: str = ""
    ext: str | None = None


def user_artifacts_dir(user_id: int) -> Path:
    """每用户产物目录，首次访问自动创建。"""
    dest = Path(config.ARTIFACTS_ROOT) / str(int(user_id)) / "artifacts"
    dest.mkdir(parents=True, exist_ok=True)
    return dest.resolve()


def _normalize_ext(ext: str | None) -> str:
    value = (ext or "md").strip().lower().lstrip(".")
    if value not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的扩展名")
    return value


def sanitize_stem(name: str, ext: str) -> str:
    """os.path.basename + 拒绝 .. / 路径分隔符；去掉与 ext 重复的后缀。"""
    raw = (name or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="文件名不能为空")
    if _UNSAFE_NAME.search(raw) or ".." in raw:
        raise HTTPException(status_code=400, detail="非法文件名")
    base = os.path.basename(raw)
    if not base or base != raw or base in {".", ".."} or ".." in base:
        raise HTTPException(status_code=400, detail="非法文件名")
    stem = base
    suffix = f".{ext}"
    if stem.lower().endswith(suffix):
        stem = stem[: -len(suffix)]
    stem = stem.strip() or "artifact"
    if len(stem) > MAX_NAME_LEN:
        stem = stem[:MAX_NAME_LEN]
    return stem


def unique_dest(root: Path, stem: str, ext: str) -> Path:
    """重名先追加 (1)，仍冲突再追加时间戳。"""
    dest = root / f"{stem}.{ext}"
    if not dest.exists():
        return dest
    dest = root / f"{stem} (1).{ext}"
    if not dest.exists():
        return dest
    ts = datetime.now(display_timezone()).strftime("%Y%m%d%H%M%S")
    return root / f"{stem}_{ts}.{ext}"


def _artifact_kind(rel: str) -> str:
    """按写入来源目录标注产物；根目录及其他目录保持自动化兼容语义。"""
    top_level = str(rel or "").replace("\\", "/").split("/", 1)[0]
    return ANALYSIS_KIND if top_level == ANALYSIS_DIR else AUTOMATION_KIND


# 进程退出时给在途的知识摄取线程一个有界的收尾窗口。它们是 daemon 线程，正在
# pymysql / httpx（libcrypto）里做原生 I/O 时被解释器终结会直接 segfault
# （tests.test_analysis_artifacts 曾以 1/3 概率在退出时崩溃）；DB 查询级的
# 摄取在这个窗口内能正常结束，超时的仍按 daemon 语义放弃，不阻塞退出。
KNOWLEDGE_INGEST_EXIT_GRACE_SEC = 5.0
_INGEST_THREADS: set[threading.Thread] = set()
_INGEST_THREADS_LOCK = threading.Lock()


def _join_ingest_threads_at_exit(
    timeout_sec: float = KNOWLEDGE_INGEST_EXIT_GRACE_SEC,
) -> None:
    with _INGEST_THREADS_LOCK:
        pending = [thread for thread in _INGEST_THREADS if thread.is_alive()]
    deadline = time.monotonic() + max(0.0, timeout_sec)
    for thread in pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        thread.join(timeout=remaining)


atexit.register(_join_ingest_threads_at_exit)


def _trigger_knowledge_ingest(
    user_id: int,
    rel_path: str,
    abs_path: Path,
    *,
    task_id: int | None = None,
    run_id: int | None = None,
) -> None:
    """Run Markdown knowledge extraction without delaying artifact persistence."""

    def worker() -> None:
        try:
            # Function-local import keeps the artifact module independent from the
            # knowledge route/import graph during application startup.
            from .knowledge import ingest_markdown_doc

            result = ingest_markdown_doc(
                user_id,
                rel_path,
                abs_path,
                task_id=task_id,
                run_id=run_id,
            )
            if result.get("status") == "failed":
                logger.warning(
                    "knowledge ingestion reported failure "
                    "user_id=%s rel_path=%s error=%s",
                    user_id,
                    rel_path,
                    result.get("error"),
                )
        except Exception:
            logger.warning(
                "knowledge ingestion trigger failed user_id=%s rel_path=%s",
                user_id,
                rel_path,
                exc_info=True,
            )
        finally:
            with _INGEST_THREADS_LOCK:
                _INGEST_THREADS.discard(threading.current_thread())

    thread = threading.Thread(
        target=worker,
        name=f"knowledge-ingest-{int(user_id)}",
        daemon=True,
    )
    with _INGEST_THREADS_LOCK:
        _INGEST_THREADS.add(thread)
    thread.start()


def write_artifact(
    user_id: int,
    name: str,
    content: str,
    ext: str | None = None,
    *,
    relative_dir: str | None = None,
    task_id: int | None = None,
    run_id: int | None = None,
) -> dict:
    """调度/报告落盘入口。

    默认仍写入 ``{user}/artifacts/{name}.{ext}``；内部调用可通过
    ``relative_dir`` 写入 artifacts 下的受控子目录，原有 API 契约不变。
    """
    ext_n = _normalize_ext(ext)
    stem = sanitize_stem(name, ext_n)
    root = user_artifacts_dir(user_id)
    target_dir = root
    rel_dir = ""
    if relative_dir:
        rel_dir = _safe_relpath(relative_dir)
        target_dir = (root / rel_dir).resolve()
        try:
            target_dir.relative_to(root)
        except ValueError:
            raise HTTPException(status_code=400, detail="路径越界") from None
        target_dir.mkdir(parents=True, exist_ok=True)
    dest = unique_dest(target_dir, stem, ext_n)
    data = (content or "").encode("utf-8")
    if len(data) > MAX_READ_BYTES:
        raise HTTPException(status_code=413, detail="产物超过 2MB 上限")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.", suffix=".tmp", dir=str(target_dir)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    stat = dest.stat()
    created = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
    rel_path = f"{rel_dir}/{dest.name}" if rel_dir else dest.name
    if ext_n in {"md", "markdown"}:
        try:
            artifacts_root = Path(config.ARTIFACTS_ROOT).expanduser().resolve()
            resolved_dest = dest.resolve()
            knowledge_rel_path = resolved_dest.relative_to(artifacts_root).as_posix()
            _trigger_knowledge_ingest(
                int(user_id),
                knowledge_rel_path,
                resolved_dest,
                task_id=task_id,
                run_id=run_id,
            )
        except Exception:
            logger.warning(
                "knowledge ingestion scheduling failed user_id=%s path=%s",
                user_id,
                dest,
                exc_info=True,
            )
    return {
        "path": rel_path,
        "name": dest.name,
        "ext": ext_n,
        "kind": _artifact_kind(rel_path),
        "size": stat.st_size,
        "created_at": created,
    }


def _safe_relpath(rel: str) -> str:
    raw = (rel or "").strip().replace("\\", "/")
    if not raw:
        raise HTTPException(status_code=400, detail="path 不能为空")
    if raw.startswith("/") or raw.startswith("~"):
        raise HTTPException(status_code=400, detail="非法路径")
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." or ".." in p for p in parts):
        raise HTTPException(status_code=400, detail="非法路径")
    return "/".join(parts)


def resolve_user_file(user_id: int, rel: str) -> Path:
    """realpath 前缀校验：必须落在该用户 artifacts 目录内。"""
    rel_n = _safe_relpath(rel)
    root = user_artifacts_dir(user_id)
    candidate = (root / rel_n).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="路径越界")
    return candidate


def _ext_of(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


def _tree_nodes(dir_path: Path, rel: str, depth: int) -> list:
    if depth > MAX_TREE_DEPTH:
        return []
    try:
        entries = list(dir_path.iterdir())
    except OSError:
        return []
    def _sort_key(p: Path) -> tuple:
        try:
            mt = p.stat().st_mtime
        except OSError:
            mt = 0.0
        return (not p.is_dir(), -mt)

    entries.sort(key=_sort_key)
    nodes = []
    for idx, item in enumerate(entries):
        if idx >= MAX_TREE_ITEMS:
            break
        # 不跟随 artifacts 目录中的符号链接，避免树接口暴露目录外元数据。
        if item.is_symlink():
            continue
        child_rel = item.name if not rel else f"{rel}/{item.name}"
        try:
            st = item.stat()
        except OSError:
            continue
        node = {
            "name": item.name,
            "path": child_rel,
            "type": "dir" if item.is_dir() else "file",
            "ext": _ext_of(item) if item.is_file() else None,
            "kind": _artifact_kind(child_rel),
            "size": st.st_size if item.is_file() else 0,
            "mtime": st.st_mtime,
        }
        if item.is_dir():
            node["children"] = _tree_nodes(item, child_rel, depth + 1)
        nodes.append(node)
    return nodes


@router.post("")
def create_artifact(body: ArtifactIn, user: dict = Depends(get_current_user)):
    """自动化/报告产物落盘。"""
    return write_artifact(user["id"], body.name, body.content, body.ext)


@router.get("/tree")
def artifacts_tree(user: dict = Depends(get_current_user)):
    root = user_artifacts_dir(user["id"])
    return {"root": "artifacts", "children": _tree_nodes(root, "", 1)}


@router.get("/read")
def artifacts_read(
    path: str = Query(..., min_length=1),
    user: dict = Depends(get_current_user),
):
    dest = resolve_user_file(user["id"], path)
    if not dest.is_file():
        raise HTTPException(status_code=404, detail="产物不存在")
    ext = _ext_of(dest)
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的扩展名")
    size = dest.stat().st_size
    if size > MAX_READ_BYTES:
        raise HTTPException(status_code=413, detail="产物超过 2MB 上限")
    name = dest.name
    if ext in IMAGE_EXTS:
        return {
            "name": name,
            "ext": ext,
            "size": size,
            "content": None,
            "isBinary": True,
        }
    if ext not in TEXT_EXTS:
        return {
            "name": name,
            "ext": ext,
            "size": size,
            "content": None,
            "isBinary": True,
        }
    return {
        "name": name,
        "ext": ext,
        "size": size,
        "content": dest.read_text(encoding="utf-8", errors="replace"),
        "isBinary": False,
    }


@router.get("/file")
def artifacts_file(
    path: str = Query(..., min_length=1),
    user: dict = Depends(get_artifact_file_user),
):
    dest = resolve_user_file(user["id"], path)
    if not dest.is_file():
        raise HTTPException(status_code=404, detail="产物不存在")
    ext = _ext_of(dest)
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="不支持的扩展名")
    media = _MEDIA.get(ext, "text/plain; charset=utf-8")
    headers = {
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    if ext in {"html", "htm"}:
        # HTML 可能由模型生成。即便被直接打开，也禁止脚本、表单、顶层跳转和
        # 外部资源执行；保留内联样式与图片以兼容现有报告预览。
        headers["Content-Security-Policy"] = (
            "sandbox allow-same-origin; default-src 'none'; "
            "style-src 'unsafe-inline'; img-src data: https:; font-src data:; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        )
    return FileResponse(
        dest,
        media_type=media,
        filename=dest.name,
        content_disposition_type="inline",
        headers=headers,
    )
