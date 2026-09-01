# -*- coding: utf-8 -*-
"""行情数据快照：落盘完整 JSON，执行 agent 只收文件路径。

调度器 / 预取脚本调用 write_snapshot 拉全量后落盘；
executor 提示词通过 build_snapshot_injection 只注入路径；
agent 用 read_snapshot_file 工具按需读取。不做 compact 截断。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_TZ_SH = timezone(timedelta(hours=8))
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_DEFAULT_MAX_CHARS = 16000
_MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024

INJECTION_GUIDE = (
    "有快照以快照为主，请优先用 read_snapshot_file 读取。"
    "快照缺少或策略仍需要的字段，再用只读行情/基本面工具补取，便于分析；"
    "不要重复拉取快照已有的同类数据。"
)


class SnapshotError(ValueError):
    """快照读写或参数错误。"""


class SnapshotPathError(SnapshotError):
    """路径越界或 token 非法。"""


def snapshots_root() -> Path:
    """快照根目录：环境变量 MYFUND_SNAPSHOTS_ROOT 优先，否则 data/snapshots。"""
    override = (os.getenv("MYFUND_SNAPSHOTS_ROOT") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path(__file__).resolve().parent.parent / "data" / "snapshots").resolve()


def _safe_token(name: str, value: Any) -> str:
    text = str(value).strip()
    if (
        not text
        or text in {".", ".."}
        or ".." in text
        or not _SAFE_TOKEN.fullmatch(text)
    ):
        raise SnapshotPathError(f"非法 {name}: {value!r}")
    return text


def _assert_under_root(path: Path) -> Path:
    root = snapshots_root()
    raw = Path(path)
    if raw.is_absolute():
        candidates = [raw]
    else:
        candidates = [Path.cwd() / raw, root / raw]
    last_exc: Exception | None = None
    for cand in candidates:
        resolved = cand.resolve()
        try:
            resolved.relative_to(root)
            return resolved
        except ValueError as exc:
            last_exc = exc
            continue
    raise SnapshotPathError(f"路径必须位于 {root} 下") from last_exc


def resolve_snapshot_path(task_id: Any, run_id: Any, kind: Any) -> Path:
    """data/snapshots/{task_id}/{run_id}/{kind}.json"""
    dest = (
        snapshots_root()
        / _safe_token("task_id", task_id)
        / _safe_token("run_id", run_id)
        / f"{_safe_token('kind', kind)}.json"
    )
    return _assert_under_root(dest)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat(timespec="seconds")
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    raise TypeError(f"无法序列化 {type(obj).__name__}")


def write_snapshot(task_id: Any, run_id: Any, kind: Any, payload: Any) -> Path:
    """原子写入快照（tmp + rename），返回最终路径。"""
    dest = resolve_snapshot_path(task_id, run_id, kind)
    dest.parent.mkdir(parents=True, exist_ok=True)
    envelope = {
        "task_id": _safe_token("task_id", task_id),
        "run_id": _safe_token("run_id", run_id),
        "kind": _safe_token("kind", kind),
        "written_at": datetime.now(_TZ_SH).isoformat(timespec="seconds"),
        "payload": payload,
    }
    text = json.dumps(envelope, ensure_ascii=False, default=_json_default)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.stem}.",
        suffix=".tmp",
        dir=str(dest.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return dest


def read_snapshot(path: str | Path) -> dict:
    """读取快照 dict；路径必须落在 data/snapshots 下。"""
    resolved = _assert_under_root(Path(path))
    if not resolved.is_file():
        raise FileNotFoundError(f"快照不存在: {resolved}")
    size = resolved.stat().st_size
    if size > _MAX_SNAPSHOT_BYTES:
        raise SnapshotError(
            f"快照过大（{size} 字节，上限 {_MAX_SNAPSHOT_BYTES}），拒绝整文件读入"
        )
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SnapshotError("快照根节点必须是 JSON 对象")
    return data


def list_task_snapshots(task_id: Any, run_id: Any | None = None) -> list[Path]:
    """列出某任务（可选某 run）下的 *.json 快照，按路径排序。"""
    root = snapshots_root()
    task_dir = _assert_under_root(root / _safe_token("task_id", task_id))
    if run_id is not None and str(run_id).strip():
        scan = _assert_under_root(task_dir / _safe_token("run_id", run_id))
        if not scan.is_dir():
            return []
        candidates = scan.glob("*.json")
    else:
        if not task_dir.is_dir():
            return []
        candidates = task_dir.rglob("*.json")
    out = []
    for item in candidates:
        if item.name.startswith("."):
            continue
        try:
            out.append(_assert_under_root(item))
        except SnapshotPathError:
            continue
    return sorted(out)


def _task_id_of(task: dict | None) -> str:
    if not isinstance(task, dict):
        return ""
    for key in ("id", "task_id"):
        raw = task.get(key)
        if raw is not None and str(raw).strip():
            return str(raw).strip()
    return ""


def _run_id_of(task: dict | None) -> str:
    if not isinstance(task, dict):
        return ""
    raw = task.get("run_id")
    if raw is None or str(raw).strip() == "":
        return ""
    return str(raw).strip()


def build_snapshot_injection(task: dict | None) -> str:
    """给 executor 提示词的「数据文件说明」。无 task_id 时返回空串。"""
    task_id = _task_id_of(task)
    if not task_id:
        return ""
    try:
        _safe_token("task_id", task_id)
    except SnapshotPathError:
        return ""
    run_id = _run_id_of(task)
    try:
        files = list_task_snapshots(task_id, run_id or None)
    except SnapshotPathError:
        files = []
    lines = [
        "【预取数据快照】",
        INJECTION_GUIDE,
        "读取方式：调用工具 read_snapshot_file，参数 path 填下列绝对路径"
        "（也可传 task_id + run_id + kind）。",
        "文件可能较大：用 max_chars 控制返回长度（默认 16000）；"
        "若返回含「已截断」提示，再调大 max_chars 或按字段筛选，不要改调 kline_a_daily。",
    ]
    if files:
        lines.append("本任务可用快照：")
        for path in files:
            kind = path.stem
            lines.append(f"- kind={kind}  path={path}")
    else:
        lines.append("当前任务目录下尚无快照文件。")
        if run_id:
            try:
                expected = resolve_snapshot_path(task_id, run_id, "kline_daily")
                lines.append(f"约定路径（若稍后写入）：{expected}")
            except SnapshotPathError:
                pass
    return "\n".join(lines)


def cleanup_snapshots(task_id: Any, keep_days: int = 7) -> dict:
    """删除某任务下超过 keep_days 的快照；keep_days=0 清空。返回统计。"""
    if keep_days < 0:
        raise ValueError("keep_days 不能为负数")
    root = snapshots_root()
    task_dir = _assert_under_root(root / _safe_token("task_id", task_id))
    deleted = 0
    kept = 0
    if not task_dir.is_dir():
        return {
            "task_id": str(task_id).strip(),
            "keep_days": keep_days,
            "deleted": 0,
            "kept": 0,
            "root": str(task_dir),
        }
    cutoff = datetime.now(_TZ_SH).timestamp() - keep_days * 86400
    for path in list(task_dir.rglob("*")):
        if not path.is_file():
            continue
        try:
            safe = _assert_under_root(path)
        except SnapshotPathError:
            continue
        if keep_days == 0 or safe.stat().st_mtime < cutoff:
            safe.unlink(missing_ok=True)
            deleted += 1
        else:
            kept += 1
    for directory in sorted(task_dir.rglob("*"), reverse=True):
        if directory.is_dir():
            try:
                directory.rmdir()
            except OSError:
                pass
    if keep_days == 0:
        try:
            task_dir.rmdir()
        except OSError:
            pass
    return {
        "task_id": str(task_id).strip(),
        "keep_days": keep_days,
        "deleted": deleted,
        "kept": kept,
        "root": str(task_dir),
    }


def format_snapshot_for_agent(data: dict, max_chars: int = _DEFAULT_MAX_CHARS) -> str:
    """整份 JSON（ensure_ascii=False）；超长则截断并附加明确提示。不做 compact。"""
    if max_chars < 64:
        max_chars = 64
    text = json.dumps(data, ensure_ascii=False, default=_json_default)
    if len(text) <= max_chars:
        return text
    note = (
        f"\n…(已截断，原长{len(text)}字，已返回前{max_chars}字。"
        "请调大 max_chars 或按字段筛选后重读，不要改调行情接口。)"
    )
    body_budget = max_chars - len(note)
    if body_budget < 32:
        return (text[:32] + note)[: max_chars + len(note)]
    return text[:body_budget] + note
