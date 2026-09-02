# -*- coding: utf-8 -*-
"""自动化单次运行目录与 manifest 契约。

目录固定为 ``data/workspaces/<user>/automation/<task>/<run>/``，其中保存：
``manifest.json``、``inputs/*.json``、``derived/*.json`` 与
``final/report.md``。Agent 只接收 manifest 路径和不超过 2KB 的摘要，完整
数据通过绑定当前 run 根目录的 ``read_run_file`` 工具按需读取。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from . import config

_TZ_SH = timezone(timedelta(hours=8))
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")
MANIFEST_SUMMARY_MAX_CHARS = 2048
RUN_FILE_MAX_BYTES = 20 * 1024 * 1024
RUN_FILE_DEFAULT_CHARS = 16000


class RunWorkspaceError(ValueError):
    """运行目录或文件契约错误。"""


class RunWorkspacePathError(RunWorkspaceError):
    """运行文件路径越界。"""


def _safe_token(name: str, value: Any) -> str:
    text = str(value).strip()
    if (
        not text
        or text in {".", ".."}
        or ".." in text
        or not _SAFE_TOKEN_RE.fullmatch(text)
    ):
        raise RunWorkspacePathError(f"非法 {name}: {value!r}")
    return text


def _safe_stem(value: Any) -> str:
    raw = Path(str(value or "stage")).stem
    cleaned = _SAFE_STEM_RE.sub("_", raw).strip("._")
    return (cleaned or "stage")[:80]


def _now_text() -> str:
    return datetime.now(_TZ_SH).isoformat(timespec="seconds")


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def automation_workspace_root() -> Path:
    """所有自动化 run 的用户级父目录。"""
    return Path(config.ARTIFACTS_ROOT).expanduser().resolve()


def run_workspace_path(user_id: Any, task_id: Any, run_id: Any) -> Path:
    user = _safe_token("user_id", user_id)
    task = _safe_token("task_id", task_id)
    run = _safe_token("run_id", run_id)
    root = automation_workspace_root()
    path = (root / user / "automation" / task / run).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise RunWorkspacePathError("运行目录越界") from exc
    return path


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _write_json(path: Path, payload: Any) -> None:
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default)
        + "\n",
    )


def _public_task_definition(task_definition: dict | None) -> dict:
    source = task_definition if isinstance(task_definition, dict) else {}
    return {
        str(key): value
        for key, value in source.items()
        if not str(key).startswith("_")
        and str(key) not in {"api_key", "password", "token", "secret"}
    }


def create_run_workspace(
    user_id: Any,
    task_id: Any,
    run_id: Any,
    *,
    task_definition: dict | None = None,
    config_snapshot: dict | None = None,
) -> Path:
    """创建目录与 schema v2 manifest；重复调用保持已有阶段记录。"""
    root = run_workspace_path(user_id, task_id, run_id)
    for part in ("inputs", "derived", "final"):
        (root / part).mkdir(parents=True, exist_ok=True)
    path = root / "manifest.json"
    if path.is_file():
        manifest = read_manifest(root)
    else:
        manifest = {
            "schema_version": 2,
            "user_id": int(user_id),
            "task_id": str(task_id),
            "run_id": str(run_id),
            "created_at": _now_text(),
            "workspace": str(root),
            "task_definition": _public_task_definition(task_definition),
            "config": dict(config_snapshot or {}),
            "files": {"inputs": [], "derived": [], "final": []},
            "stages": [],
            "judge": None,
            "final": None,
        }
    if task_definition:
        manifest["task_definition"] = _public_task_definition(task_definition)
    if config_snapshot:
        manifest["config"] = dict(config_snapshot)
    _write_json(path, manifest)
    return root


def resolve_run_file(run_root: str | Path, path: str | Path) -> Path:
    """解析当前 run 内文件；绝对/相对路径都必须落在该 run 根目录。"""
    root = Path(run_root).expanduser().resolve()
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise RunWorkspacePathError(f"路径必须位于当前运行目录 {root} 下") from exc
    return resolved


def read_manifest(run_root: str | Path) -> dict:
    path = resolve_run_file(run_root, "manifest.json")
    if not path.is_file():
        raise FileNotFoundError(f"manifest 不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RunWorkspaceError("manifest 根节点必须是 JSON 对象")
    return data


def _manifest_file_entry(root: Path, path: Path, **extra: Any) -> dict:
    entry = {
        "path": str(path.relative_to(root)),
        "size": path.stat().st_size,
    }
    entry.update({key: value for key, value in extra.items() if value is not None})
    return entry


def _append_unique_file(manifest: dict, bucket: str, entry: dict) -> None:
    files = manifest.setdefault("files", {}).setdefault(bucket, [])
    rel = entry.get("path")
    files[:] = [item for item in files if item.get("path") != rel]
    files.append(entry)


def _existing_paths(payload: Any) -> Iterable[Path]:
    """从脚本 JSON 中提取确实存在的文件路径，最多 64 个。"""
    found: list[Path] = []

    def walk(value: Any) -> None:
        if len(found) >= 64:
            return
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
            return
        if not isinstance(value, str) or len(value) > 4096:
            return
        candidate = Path(value).expanduser()
        if candidate.is_absolute() and candidate.is_file():
            resolved = candidate.resolve()
            if resolved not in found:
                found.append(resolved)

    walk(payload)
    return found


def record_stage_output(
    run_root: str | Path,
    *,
    index: int,
    stage: str,
    result: dict,
    input_stage: bool,
) -> Path:
    """把脚本 stdout JSON 与其引用文件写入 manifest。"""
    root = Path(run_root).resolve()
    bucket = "inputs" if input_stage else "derived"
    stem = f"{max(0, int(index)):02d}_{_safe_stem(stage)}"
    output = resolve_run_file(root, f"{bucket}/{stem}.json")
    _write_json(
        output,
        {
            "stage": str(stage),
            "recorded_at": _now_text(),
            "stdout_json": result.get("stdout_json") or result,
            "runner_result": result,
        },
    )
    manifest = read_manifest(root)
    entry = _manifest_file_entry(
        root, output, stage=str(stage), source="script_stdout_json"
    )
    _append_unique_file(manifest, bucket, entry)
    captured: list[str] = []
    for number, source in enumerate(_existing_paths(result), 1):
        suffix = source.suffix[:16]
        try:
            source.relative_to(root / bucket)
            dest = source
        except ValueError:
            dest = resolve_run_file(
                root,
                f"{bucket}/{stem}_file_{number:02d}_{_safe_stem(source.name)}{suffix}",
            )
            if source != dest:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
        file_entry = _manifest_file_entry(
            root,
            dest,
            stage=str(stage),
            source="script_file",
            original_path=str(source),
        )
        _append_unique_file(manifest, bucket, file_entry)
        captured.append(file_entry["path"])
    manifest.setdefault("stages", []).append(
        {
            "index": int(index),
            "name": str(stage),
            "ok": bool(result.get("ok")),
            "output": entry["path"],
            "files": captured,
            "recorded_at": _now_text(),
        }
    )
    _write_json(root / "manifest.json", manifest)
    return output


def import_input_file(
    run_root: str | Path,
    source: str | Path,
    *,
    label: str = "input",
) -> Path:
    """把旧快照/兼容产物复制进 inputs 并登记。"""
    root = Path(run_root).resolve()
    src = Path(source).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(str(src))
    dest = resolve_run_file(
        root,
        f"inputs/{_safe_stem(label)}_{_safe_stem(src.name)}{src.suffix[:16]}",
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src != dest:
        shutil.copy2(src, dest)
    manifest = read_manifest(root)
    _append_unique_file(
        manifest,
        "inputs",
        _manifest_file_entry(
            root, dest, source=str(label), original_path=str(src)
        ),
    )
    _write_json(root / "manifest.json", manifest)
    return dest


def record_judge_result(run_root: str | Path, result: dict) -> Path:
    root = Path(run_root).resolve()
    normalized = {
        "continue": bool(result.get("continue")),
        "reason": str(result.get("reason") or ""),
        "evidence": result.get("evidence"),
    }
    dest = resolve_run_file(root, "derived/judge.json")
    _write_json(dest, normalized)
    manifest = read_manifest(root)
    manifest["judge"] = {**normalized, "path": "derived/judge.json"}
    _append_unique_file(
        manifest,
        "derived",
        _manifest_file_entry(root, dest, stage="judge", source="judge_result"),
    )
    _write_json(root / "manifest.json", manifest)
    return dest


def record_tool_output(
    run_root: str | Path,
    *,
    sequence: int,
    tool_name: str,
    content: str,
) -> dict[str, Any]:
    """Persist one large executor tool result and register it in the run manifest."""
    root = Path(run_root).resolve()
    relative = (
        f"derived/tool_outputs/{max(1, int(sequence)):04d}_"
        f"{_safe_stem(tool_name)}.json"
    )
    dest = resolve_run_file(root, relative)
    raw = str(content or "")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = {"content": raw}
    _write_json(dest, payload)
    manifest = read_manifest(root)
    entry = _manifest_file_entry(
        root,
        dest,
        stage="executor_tool",
        source="tool_result",
        tool=str(tool_name or "unknown"),
        sequence=max(1, int(sequence)),
        chars=len(raw),
    )
    _append_unique_file(manifest, "derived", entry)
    _write_json(root / "manifest.json", manifest)
    return entry


def write_run_report(run_root: str | Path, content: str) -> Path:
    root = Path(run_root).resolve()
    dest = resolve_run_file(root, "final/report.md")
    _atomic_write_text(dest, str(content or ""))
    manifest = read_manifest(root)
    entry = _manifest_file_entry(root, dest, source="final_gate")
    _append_unique_file(manifest, "final", entry)
    manifest["final"] = {**entry, "written_at": _now_text()}
    _write_json(root / "manifest.json", manifest)
    return dest


def manifest_summary(run_root: str | Path) -> str:
    manifest = read_manifest(run_root)
    summary = {
        "task_id": manifest.get("task_id"),
        "run_id": manifest.get("run_id"),
        "data_plan": (manifest.get("task_definition") or {}).get("data_plan"),
        "inputs": [x.get("path") for x in manifest.get("files", {}).get("inputs", [])],
        "derived": [x.get("path") for x in manifest.get("files", {}).get("derived", [])],
        "stages": [
            {
                "name": item.get("name"),
                "ok": item.get("ok"),
                "output": item.get("output"),
            }
            for item in manifest.get("stages", [])
        ],
        "judge": manifest.get("judge"),
    }
    text = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MANIFEST_SUMMARY_MAX_CHARS:
        return text
    note = "…[摘要已截断，请读取 manifest 获取完整索引]"
    return text[: MANIFEST_SUMMARY_MAX_CHARS - len(note)] + note


def build_run_injection(run_root: str | Path) -> str:
    root = Path(run_root).resolve()
    manifest = resolve_run_file(root, "manifest.json")
    return (
        "【本次运行数据】\n"
        f"manifest: {manifest}\n"
        f"摘要（不超过 {MANIFEST_SUMMARY_MAX_CHARS} 字）：{manifest_summary(root)}\n"
        "优先使用 inputs/ 下已按 data_plan 预取的数据；仅当数据缺失或已过期时才临时调用取数工具。\n"
        "完整数据请调用 read_run_file，path 只能填写 manifest 或其中列出的当前 run 文件；"
        "不要要求把整段 JSON 再粘贴进提示词。"
    )


def read_run_file(
    run_root: str | Path,
    path: str | Path,
    *,
    max_chars: int = RUN_FILE_DEFAULT_CHARS,
) -> str:
    resolved = resolve_run_file(run_root, path)
    if not resolved.is_file():
        raise FileNotFoundError(f"运行文件不存在: {resolved}")
    size = resolved.stat().st_size
    if size > RUN_FILE_MAX_BYTES:
        raise RunWorkspaceError(
            f"运行文件过大（{size} 字节，上限 {RUN_FILE_MAX_BYTES}）"
        )
    limit = max(256, min(int(max_chars), 200000))
    text = resolved.read_text(encoding="utf-8", errors="replace")
    if len(text) <= limit:
        return text
    note = f"\n…[已截断，原长 {len(text)} 字；可调大 max_chars 后重读]"
    return text[: max(0, limit - len(note))] + note
