# pylint: disable=missing-function-docstring,too-many-locals,broad-exception-caught
# pylint: disable=import-outside-toplevel
"""任务脚本化通用调度：读 task.json → 跑 pipeline → 按命中/harness 决策。

脚本协议：`python script.py --task-id N --date YYYY-MM-DD`，stdout 一行 JSON
`{ok, data|error}`，stderr 为日志。不持有并发锁（由 run_automation_task 外层持有）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config
from .artifacts import write_artifact  # 兼容旧测试/外部 patch；统一管线不再调用
from .asset_identity import resolve_asset_identity
from .automation_feedback import combine_feedback_context, load_task_feedback_context
from .automation_prompt_context import (
    build_execution_context,
    enrich_execution_context,
    extract_user_feedback,
    load_previous_run_context,
)
from .data_plan import normalize_data_plan
from .execution_profile import EXECUTION_PROFILE_FIELD, resolve_execution_profile
from .html_report import prepare_persisted_report
from .report_quality import (
    apply_news_freshness_notice,
    apply_warning_policy,
    assess_news_report_freshness,
    evaluate_report_quality_safely,
    failed_quality_result,
    is_full_context_quality,
    load_previous_quality_results,
    load_report_quality,
)
from .run_workspace import (
    build_run_injection,
    create_run_workspace,
    import_input_file,
    read_manifest,
    record_judge_result,
    record_report_quality,
    record_stage_output,
    write_run_report,
)
from .script_subprocess import (
    BLOCKED_SCRIPT_ENV,
    INHERITED_SCRIPT_ENV,
    kill_process_group,
    sanitize_script_env,
    script_base_env,
    script_subprocess_env,
)
from .strategy_contract import build_strategy_snapshot
from .strategy_platform import portfolio_snapshot_for_run
from .time_semantics import display_timezone
from .validation_contracts import report_artifact_relpath

logger = logging.getLogger(__name__)


def _record_automation_routing_shadow(
    task: Mapping[str, Any],
    package: Mapping[str, Any],
    *,
    run_id: Any,
    task_id: Any,
    trigger: str,
    user_id: int,
) -> None:
    """Compare the resolved execution kind in a log-only shadow side path."""

    try:
        from .intent_classifier import (
            execution_kind_intent,
            resolve_routing_entities,
            run_routing_shadow,
        )

        profile = package.get(EXECUTION_PROFILE_FIELD)
        execution_kind = (
            str(profile.get("execution_kind") or "").strip()
            if isinstance(profile, Mapping)
            else ""
        )
        existing_intent = execution_kind_intent(profile) or "asset_analysis"
        original_text = str(
            task.get("prompt") or task.get("description") or task.get("name") or ""
        )

        def _write_log(payload: dict[str, Any]) -> None:
            decision = payload["routing_decision"]
            event = {
                "kind": "routing_shadow",
                "surface": "automation",
                "run_id": run_id,
                "session_id": None,
                "task_id": task_id,
                "trigger": trigger,
                "intent": decision["intent"],
                "reason_code": decision["primary_reason_code"],
                "existing_intent": payload["existing_intent"],
                "intent_differs": payload["intent_differs"],
                "routing_shadow": payload,
            }
            logger.info(
                "routing_shadow %s",
                json.dumps(event, ensure_ascii=False, separators=(",", ":")),
            )

        run_routing_shadow(
            original_text,
            existing_decision={
                "execution_kind": execution_kind or None,
                "runtime_path": "legacy_unified",
            },
            existing_intent=existing_intent,
            execution_profile=profile,
            entity_adapter=lambda: resolve_routing_entities(
                original_text,
                symbols=task.get("symbols"),
                user_id=user_id,
            ),
            metadata={
                "run_id": run_id,
                "session_id": None,
                "task_id": task_id,
                "trigger": trigger,
            },
            event_sink=_write_log,
            log=logger,
        )
    except Exception as exc:  # noqa: BLE001 - shadow must never escape
        logger.warning(
            "routing shadow failed stage=automation_boundary error=%s",
            str(exc)[:300] or exc.__class__.__name__,
        )


def _run_policy_value(
    snapshot: Mapping[str, Any], key: str, legacy_default: Any
) -> Any:
    if key in snapshot:
        return snapshot[key]
    logger.warning(
        "automation config snapshot missing %s; using legacy default %r",
        key,
        legacy_default,
    )
    return legacy_default


# 管道脚本超时：统一执行侧配置，不随构建物（task.json）固化。
# 与 model 表 timeout_sec（300）对齐，避免任务级 60s 旧默认截断长报告管线。
DEFAULT_TIMEOUT_SEC = 300
DEFAULT_RETRY = 1
EXECUTION_PACKAGE_MAX_FILES = 256
EXECUTION_PACKAGE_MAX_BYTES = 16 * 1024 * 1024
FALLBACK_QUOTE_TIMEOUT_SEC = 8
# 数据阶段：脚本名含这些关键词则允许行情备用源降级
_DATA_STAGE_KEYWORDS = ("fetch", "quote", "market", "data", "snapshot")
_TENCENT_QT_URL = "https://qt.gtimg.cn/q="
_QT_LINE_RE = re.compile(r'v_([^=\s]+)="([^"]*)"')
# 环境白名单与子进程入口统一在 script_subprocess；这里保留旧名供既有引用/测试。
_BLOCKED_SCRIPT_ENV = BLOCKED_SCRIPT_ENV
_INHERITED_SCRIPT_ENV = INHERITED_SCRIPT_ENV
_sanitize_script_env = sanitize_script_env
_script_base_env = script_base_env


def _invoke_orchestrated_with_fallback(
    *,
    orchestrator,
    invoke,
    task: dict,
    pkg: dict,
    run_root: Path,
    prompt: str,
    user_id: int,
    context: dict,
    role: str,
    tools_allowlist: list[str],
) -> tuple[dict, str]:
    """Invoke orchestration and fail closed; the legacy name is API compatibility only."""
    fallback_warning = ""
    try:
        result = orchestrator(
            task,
            pkg,
            run_root,
            prompt,
            user_id,
            context,
            invoke=invoke,
        )
        if not isinstance(result, dict):
            raise TypeError("orchestrator 返回非对象")
    except asyncio.CancelledError:
        logger.warning("automation orchestrator cancelled; refusing legacy fallback")
        fallback_warning = "编排层取消，已阻止旧路径回退"[:500]
        result = {
            "ok": False,
            "answer": "",
            "error": fallback_warning,
            "warning": fallback_warning,
            "final_action": "fail",
            "orchestration": {"state": "cancelled_closed"},
        }
    except Exception as exc:
        logger.exception("automation orchestrator failed; refusing legacy fallback")
        fallback_warning = f"编排层异常，已阻止旧路径回退：{exc}"[:500]
        result = {
            "ok": False,
            "answer": "",
            "error": fallback_warning,
            "warning": fallback_warning,
            "final_action": "fail",
            "orchestration": {"state": "failed_closed"},
        }
    return result, fallback_warning


def _agent_stage_context(
    run_root: str | Path,
    task_id: Any,
    run_id: Any = None,
    cancel_event: threading.Event | None = None,
    prompt_context: Mapping[str, Any] | None = None,
) -> dict:
    """为 executor + 可选 distill 建立一个共享的 Agent 阶段硬 deadline。"""
    from .automation_runner import automation_config_snapshot

    automation_snapshot = automation_config_snapshot()
    wall_sec = max(0.001, float(automation_snapshot.get("wall_timeout_sec") or 0))
    context = {
        "_run_workspace": str(run_root),
        "_automation_deadline_monotonic": time.monotonic() + wall_sec,
        "_cancel_event": cancel_event or threading.Event(),
        "task_id": task_id,
        "_automation_config": automation_snapshot,
    }
    if run_id is not None:
        context["run_id"] = run_id
    if (Path(run_root) / "manifest.json").is_file():
        context["_automation_output_contract"] = read_manifest(run_root).get(
            "output_contract"
        )
    if isinstance(prompt_context, Mapping):
        context["_automation_prompt_context"] = dict(prompt_context)
    return context


def build_run_context(
    task: Mapping[str, Any], pkg: Mapping[str, Any], started: datetime
) -> dict[str, str]:
    """Materialize the per-run date and current-day evidence window."""
    template = pkg.get("run_context")
    template = dict(template) if isinstance(template, Mapping) else {}
    timezone_name = str(
        template.get("timezone") or task.get("timezone") or "Asia/Shanghai"
    ).strip()
    try:
        timezone_value = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone_name = "Asia/Shanghai"
        timezone_value = ZoneInfo(timezone_name)
    localized = (
        started.replace(tzinfo=timezone_value)
        if started.tzinfo is None
        else started.astimezone(timezone_value)
    )
    window_start = localized.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "binding": "materialized",
        "timezone": timezone_name,
        "run_date": localized.date().isoformat(),
        "window_start": window_start.isoformat(timespec="seconds"),
        "window_end": localized.isoformat(timespec="seconds"),
    }


def _validate_or_distill_report(
    content: str,
    task_prompt: str,
    task_type: str,
    user_id: int,
    run_root: str | Path | None = None,
    context: dict | None = None,
    output_contract: Mapping[str, Any] | None = None,
    validation_policy: Mapping[str, Any] | None = None,
) -> tuple[str, str | None]:
    """脚本产物统一过 gate；无效 executor 输出只允许提炼一次。"""
    from .automation_runner import (
        INVALID_REPORT_ERROR,
        _distill_artifact,
        _is_valid_report,
        _strip_leading_process_text,
    )

    if validation_policy is None and isinstance(context, Mapping):
        automation_snapshot = context.get("_automation_config")
        if isinstance(automation_snapshot, Mapping):
            validation_policy = automation_snapshot.get("validation_contract")
    raw = _strip_leading_process_text(
        content,
        task_type,
        output_contract=output_contract,
        validation_policy=validation_policy,
    )
    if _is_valid_report(
        raw,
        task_type,
        output_contract=output_contract,
        validation_policy=validation_policy,
    ):
        return raw, None
    distill_context = dict(context or {})
    if run_root is not None:
        distill_context.setdefault("_run_workspace", str(run_root))
    distilled = _distill_artifact(
        raw,
        task_prompt,
        user_id,
        task_type=task_type,
        context=distill_context or None,
        output_contract=output_contract,
        validation_policy=validation_policy,
    )
    cleaned = _strip_leading_process_text(
        distilled,
        task_type,
        output_contract=output_contract,
        validation_policy=validation_policy,
    )
    if _is_valid_report(
        cleaned,
        task_type,
        output_contract=output_contract,
        validation_policy=validation_policy,
    ):
        return cleaned, None
    return "", INVALID_REPORT_ERROR


_INFRASTRUCTURE_FAILURE_MARKERS = (
    "database",
    "db ",
    "mysql",
    "no key",
    "api key",
    "unauthorized",
    "llm down",
    "timeout",
    "超时",
    "connection refused",
    "disk",
    "no space left",
    "read-only file system",
    "permission denied",
    "产物写入失败",
    "manifest 失败",
    "数据库",
    "磁盘",
)


def _is_infrastructure_failure(error: Any) -> bool:
    value = str(error or "").strip().lower()
    return bool(value) and any(
        marker in value for marker in _INFRASTRUCTURE_FAILURE_MARKERS
    )


def _contract_emergency_report(
    reason: Any, output_contract: Mapping[str, Any] | None = None
) -> str:
    detail = re.sub(r"\s+", " ", str(reason or "模型输出契约未满足")).strip()[:500]
    artifact_type = str((output_contract or {}).get("artifact_type") or "report")
    if artifact_type == "structured":
        return json.dumps(
            {
                "schema_version": 1,
                "status": "partial",
                "result": None,
                "gap": detail,
            },
            ensure_ascii=False,
        )
    if artifact_type == "table":
        return "字段 | 内容\n--- | ---\n状态 | partial\n缺口 | " + detail
    if artifact_type == "rule_output":
        return f"状态：无法判定；缺口：{detail}"
    return (
        "# 自动化分析报告（部分结果）\n\n"
        "## 结论\n\n"
        "本次执行已完成可用步骤，但模型输出未满足最终报告契约；系统未把过程文本或"
        "不可解析内容冒充结论，以下仅记录执行状态与缺口。\n\n"
        "## 已保留材料\n\n"
        "本次 run 的输入、阶段结果与可用工具证据已保留在运行目录，可供后续复核。\n\n"
        "## 数据缺口\n\n"
        f"- {detail or '最终报告契约未满足'}。\n"
        "- 当前没有足够的已验证结构化事实可安全形成完整结论。\n\n"
        "## 风险说明\n\n"
        "这是 emergency/partial 报告，不代表任务目标已完整达成，也不构成投资建议。"
    )


def tasks_root() -> Path:
    return Path(
        os.getenv("MYFUND_TASKS_ROOT", str(config.SERVICE_DIR / "data" / "tasks"))
    )


def template_scripts_dir() -> Path:
    return Path(
        os.getenv(
            "MYFUND_TASK_TEMPLATES",
            str(config.SERVICE_DIR / "templates" / "task_scripts"),
        )
    )


def load_task_package(task_id) -> dict | None:
    """读 task.json 并兼容忽略 v1 死字段；不存在或无法解析返回 None。

    schema v2 的执行字段为 pipeline / judge / needs_harness / harness_role /
    params / notify。v1 的 timeout_sec / max_iter / emit / on_no_trigger 不再
    影响运行预算或执行分支，但会记录在 ``_ignored_fields`` 便于观测。
    """
    path = tasks_root() / str(task_id) / "task.json"
    if not path.is_file():
        return None
    try:
        pkg = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, TypeError, OSError):
        return None
    if not isinstance(pkg, dict):
        return None
    ignored: dict[str, Any] = {}
    for key in ("timeout_sec", "max_iter", "emit", "on_no_trigger"):
        if key in pkg:
            ignored[key] = pkg.pop(key)
    pkg["_ignored_fields"] = ignored
    pkg["_schema_version"] = int(pkg.get("schema_version") or 1)
    pkg["_dir"] = str(path.parent)
    pkg["_id"] = task_id
    return pkg


def _parse_mapping(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _notify_enabled_flag(raw: Any) -> bool | None:
    """显式 notify.enabled → bool；未配置返回 None。"""
    if isinstance(raw, dict) and "enabled" in raw:
        return raw.get("enabled") not in (False, 0, "0", "false", "False")
    return None


def _task_notify_channel(task: dict | None) -> str:
    if not isinstance(task, dict):
        return ""
    return str(task.get("notify_channel") or "").strip()


def _explicit_notify_config(task: dict | None) -> dict | None:
    """任务显式 notify：task.notify / params.notify / definition.notify。"""
    if not isinstance(task, dict):
        return None
    definition = _parse_mapping(task.get("definition"))
    params = _parse_mapping(task.get("params"))
    if not params:
        params = _parse_mapping(definition.get("params"))
    for raw in (
        task.get("notify"),
        params.get("notify"),
        definition.get("notify"),
    ):
        if isinstance(raw, dict) and "enabled" in raw:
            return dict(raw)
    return None


def _inherited_notify(task: dict | None) -> dict:
    """合成 definition 的 notify 兜底：显式 enabled 优先，否则仅在指定渠道时开启。"""
    notify = _explicit_notify_config(task)
    if notify is not None:
        return notify
    channel = _task_notify_channel(task)
    inherited: dict[str, Any] = {"enabled": bool(channel)}
    if channel:
        inherited["channel"] = channel
    return inherited


def task_definition_for_run(task_id: Any, task: dict, pkg: dict | None) -> dict:
    """磁盘包优先；无包任务生成空 pipeline 定义并进入同一执行管线。"""
    # ExecutionProfileV1 follows the immutable projection chain without
    # rewriting it: definition snapshot -> strategy revision -> disk package.
    execution_profile = resolve_execution_profile(task, pkg)
    if isinstance(pkg, dict):
        definition = dict(pkg)
        if task.get("_strategy_revision_bound"):
            # The package remains the compiled executable asset, but all
            # declarative fields present in the published revision win over
            # stale task/package copies. Its schema version describes a
            # different (domain) contract, so keep the package schema here.
            revision_definition = _parse_mapping(task.get("definition"))
            definition.update(
                {
                    key: value
                    for key, value in revision_definition.items()
                    if key != "schema_version"
                }
            )
        definition.pop(EXECUTION_PROFILE_FIELD, None)
        if execution_profile:
            definition[EXECUTION_PROFILE_FIELD] = execution_profile
        params = definition.get("params")
        if not isinstance(params, dict):
            params = {}
        definition["data_plan"] = normalize_data_plan(
            definition.get("data_plan")
            if isinstance(definition.get("data_plan"), dict)
            else None,
            task=task,
            params=params,
        )
        return definition
    params = _parse_mapping(task.get("params") if isinstance(task, dict) else None)
    # 合成 definition 只做兜底，必须继承任务显式 notify / notify_channel。
    # 不得因「无磁盘包」把 enabled 翻成 true，以免盖过 DB params.notify=false。
    notify = _inherited_notify(task)
    definition = {
        "schema_version": 2,
        "name": str(task.get("name") or "").strip() or "未命名任务",
        "task_type": str(task.get("task_type") or ""),
        "pipeline": [],
        "judge": None,
        "needs_harness": True,
        "harness_role": "executor",
        "params": params,
        "notify": notify,
        "_dir": "",
        "_id": task_id,
        "_synthetic": True,
        "_ignored_fields": {},
        "_schema_version": 2,
    }
    if task.get("_strategy_revision_bound"):
        revision_definition = _parse_mapping(task.get("definition"))
        definition.update(
            {
                key: value
                for key, value in revision_definition.items()
                if key != "schema_version"
            }
        )
    if execution_profile:
        definition[EXECUTION_PROFILE_FIELD] = execution_profile
    definition["data_plan"] = normalize_data_plan(None, task=task, params=params)
    return definition


def execution_asset_manifest(pkg: dict | None) -> list[dict[str, Any]]:
    """Hash executable package files so a run identifies the code it used."""
    if not isinstance(pkg, dict) or not str(pkg.get("_dir") or "").strip():
        return []
    package_root = Path(str(pkg["_dir"])).expanduser().resolve()
    scripts_root = (package_root / "scripts").resolve()
    if not scripts_root.is_dir():
        return []
    assets: list[dict[str, Any]] = []
    for path in sorted(scripts_root.rglob("*.py")):
        if (
            len(assets) >= EXECUTION_PACKAGE_MAX_FILES
            or not path.is_file()
            or path.is_symlink()
        ):
            continue
        resolved = path.resolve()
        try:
            relative = resolved.relative_to(package_root)
        except ValueError:
            continue
        digest = hashlib.sha256()
        with resolved.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        assets.append(
            {
                "path": relative.as_posix(),
                "sha256": digest.hexdigest(),
                "size": resolved.stat().st_size,
            }
        )
    return assets


def freeze_execution_package(pkg: dict | None, run_root: str | Path) -> dict:
    """Copy executable scripts into the run before hashing and executing them."""
    package = dict(pkg or {})
    if not str(package.get("_dir") or "").strip():
        return package
    source_root = Path(str(package["_dir"])).expanduser().resolve()
    source_scripts = (source_root / "scripts").resolve()
    if not source_scripts.is_dir():
        return package

    inputs_root = Path(run_root).expanduser().resolve() / "inputs"
    inputs_root.mkdir(parents=True, exist_ok=True)
    frozen_root = inputs_root / "execution_package"
    if not frozen_root.is_dir():
        staging = Path(
            tempfile.mkdtemp(prefix=".execution-package-", dir=str(inputs_root))
        )
        try:
            staging_scripts = staging / "scripts"
            total_bytes = 0
            file_count = 0
            for source in sorted(source_scripts.rglob("*.py")):
                if source.is_symlink():
                    raise ValueError("任务脚本包不允许包含符号链接")
                if not source.is_file():
                    continue
                file_count += 1
                total_bytes += source.stat().st_size
                if file_count > EXECUTION_PACKAGE_MAX_FILES:
                    raise ValueError("任务脚本包文件数量超过限制")
                if total_bytes > EXECUTION_PACKAGE_MAX_BYTES:
                    raise ValueError("任务脚本包体积超过限制")
                relative = source.resolve().relative_to(source_scripts)
                target = staging_scripts / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            raw_pipeline = package.get("pipeline")
            required_scripts = (
                list(raw_pipeline) if isinstance(raw_pipeline, list) else []
            )
            judge = package.get("judge")
            if isinstance(judge, str) and judge.strip():
                required_scripts.append(judge)
            elif isinstance(judge, dict):
                required_scripts.append(judge.get("script") or judge.get("stage"))
            for raw_name in required_scripts:
                name = Path(str(raw_name or "")).name
                if not name or name in {".", ".."}:
                    continue
                target = staging_scripts / name
                if target.is_file():
                    continue
                fallback = template_scripts_dir() / name
                if not fallback.is_file() or fallback.is_symlink():
                    continue
                file_count += 1
                total_bytes += fallback.stat().st_size
                if file_count > EXECUTION_PACKAGE_MAX_FILES:
                    raise ValueError("任务脚本包文件数量超过限制")
                if total_bytes > EXECUTION_PACKAGE_MAX_BYTES:
                    raise ValueError("任务脚本包体积超过限制")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fallback, target)
            try:
                os.replace(staging, frozen_root)
                staging = None
            except OSError:
                # Another recovery path may have atomically installed the same
                # run-local package first.  The manifest comparison below will
                # still reject a mismatched task definition.
                if not frozen_root.is_dir():
                    raise
        finally:
            if staging is not None and staging.exists():
                shutil.rmtree(staging)
    package["_dir"] = str(frozen_root)
    package["_frozen_execution_package"] = True
    return package


def notify_enabled(task: dict | None, pkg: dict | None) -> bool:
    """任务显式配置（DB params / task.notify / 真实任务包）优先。

    合成 definition 只作兜底且已继承任务配置。无显式配置时：真实磁盘包保持
    schema v2 存量默认 true；无磁盘包 / 合成路径默认 false。
    """
    sources: list[Any] = []
    if isinstance(task, dict):
        definition = _parse_mapping(task.get("definition"))
        params = _parse_mapping(task.get("params"))
        if not params:
            params = _parse_mapping(definition.get("params"))
        sources.extend(
            (task.get("notify"), params.get("notify"), definition.get("notify"))
        )
    real_pkg = isinstance(pkg, dict) and not pkg.get("_synthetic")
    if isinstance(pkg, dict):
        sources.append(pkg.get("notify"))
    for raw in sources:
        flag = _notify_enabled_flag(raw)
        if flag is not None:
            return flag
    # notify_channel 非空是显式要推送；NULL 保持历史「未指定渠道」语义，不因此开启。
    if _task_notify_channel(task):
        return True
    return bool(real_pkg)


def resolve_script(pkg: dict, stage: str) -> Path:
    name = Path(str(stage or "")).name
    if not name or name in {".", ".."}:
        return Path(str(pkg.get("_dir") or ".")) / "scripts" / "_missing.py"
    pkg_dir = Path(str(pkg.get("_dir") or tasks_root() / str(pkg.get("_id") or "")))
    cand = pkg_dir / "scripts" / name
    if cand.is_file():
        return cand
    if pkg.get("_frozen_execution_package"):
        return cand
    tmpl = template_scripts_dir() / name
    if tmpl.is_file():
        return tmpl
    return cand


def _parse_script_json(stdout: str) -> dict | None:
    if not stdout:
        return None
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _script_argv(script_path: str, args: Any) -> tuple[list[str], int, int, dict]:
    timeout_sec = DEFAULT_TIMEOUT_SEC
    retry = DEFAULT_RETRY
    extra_env: dict[str, str] = {}
    argv = [sys.executable, str(script_path)]
    if isinstance(args, dict):
        # 只接受 runner 注入的内部预算；task.json timeout_sec 仍是死字段。
        runtime_timeout = args.get("_runtime_timeout_sec")
        if runtime_timeout is not None:
            timeout_sec = max(1, int(float(runtime_timeout)))
        retry = int(args.get("retry") if args.get("retry") is not None else retry)
        env = args.get("env") or {}
        if isinstance(env, dict):
            extra_env = {str(k): str(v) for k, v in env.items()}
        if "_workflow_params" in args:
            argv.extend(
                [
                    "--task-id",
                    str(args.get("task_id", "")),
                    "--params",
                    json.dumps(args["_workflow_params"], ensure_ascii=False),
                ]
            )
            return argv, timeout_sec, retry, extra_env
        argv.extend(
            [
                "--task-id",
                str(args.get("task_id", "")),
                "--date",
                str(args.get("date", "")),
            ]
        )
    elif isinstance(args, (list, tuple)):
        argv.extend(str(x) for x in args)
    return argv, timeout_sec, retry, extra_env


def run_script(script_path, args) -> dict:
    """subprocess 跑脚本；成功返回 {ok, data}，失败返回 {ok: False, error}。"""
    from .service_role import require_execution
    require_execution()
    argv, timeout_sec, retry, extra_env = _script_argv(script_path, args)
    env = script_subprocess_env(extra_env, script_path=script_path)

    attempts = 1 + max(0, int(retry))
    last_error = "脚本失败"
    last_stdout_json: dict | None = None
    cancel_event = args.get("_cancel_event") if isinstance(args, dict) else None
    for _ in range(attempts):
        if isinstance(args, dict) and args.get("_runtime_deadline") is not None:
            remaining = args["_runtime_deadline"] - time.monotonic()
            if remaining < 1:
                last_error = "脚本超时：哨兵预算耗尽"
                break
            timeout_sec = min(timeout_sec, max(1, int(remaining)))
        try:
            if cancel_event is None:
                proc = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env=env,
                    check=False,
                )
            else:
                if cancel_event.is_set():
                    raise asyncio.CancelledError("自动化脚本已取消")
                with subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    start_new_session=(os.name == "posix"),
                ) as child:
                    deadline = time.monotonic() + timeout_sec
                    try:
                        while True:
                            if cancel_event.is_set():
                                raise asyncio.CancelledError("自动化脚本已取消")
                            remaining = deadline - time.monotonic()
                            try:
                                stdout, stderr = child.communicate(
                                    timeout=max(0, min(0.05, remaining))
                                )
                                break
                            except subprocess.TimeoutExpired:
                                if remaining <= 0:
                                    raise
                    except BaseException:
                        # Descendants can inherit the stdout/stderr pipes; killing
                        # only the parent would leave communicate() blocked.
                        kill_process_group(child)
                        raise
                    proc = subprocess.CompletedProcess(
                        argv, child.returncode, stdout, stderr
                    )
        except subprocess.TimeoutExpired:
            last_error = f"脚本超时（{timeout_sec}s）"
            logger.warning(
                "run_script timeout path=%s timeout=%s", script_path, timeout_sec
            )
            continue
        except Exception as exc:
            last_error = f"脚本异常: {exc}"
            logger.exception("run_script exception path=%s", script_path)
            continue

        stderr = (proc.stderr or "").strip()
        if stderr:
            logger.info("script stderr path=%s\n%s", script_path, stderr)

        if proc.returncode != 0:
            last_error = (
                stderr or (proc.stdout or "").strip() or f"exit={proc.returncode}"
            )
            continue

        if isinstance(args, dict) and "_workflow_params" in args:
            try:
                lines = (proc.stdout or "").strip().splitlines()
                parsed = json.loads(lines[0]) if len(lines) == 1 else None
                json.dumps(parsed, allow_nan=False)
                if (
                    not isinstance(parsed, dict)
                    or not isinstance(parsed.get("ok"), bool)
                    or parsed["ok"]
                    and "data" not in parsed
                ):
                    parsed = None
            except ValueError:
                parsed = None
        else:
            parsed = _parse_script_json(proc.stdout or "")
        if parsed is None:
            last_error = "无效 JSON"
            continue
        last_stdout_json = parsed
        if not parsed.get("ok"):
            last_error = str(parsed.get("error") or "脚本返回失败")
            continue
        data = parsed.get("data")
        if data is None and not (isinstance(args, dict) and "_workflow_params" in args):
            data = {k: v for k, v in parsed.items() if k not in ("ok", "error")}
        return {"ok": True, "data": data, "stdout_json": parsed}

    out = {"ok": False, "error": last_error}
    if last_stdout_json is not None:
        out["stdout_json"] = last_stdout_json
    return out


def _write_last_output(pkg_dir: str, snapshot: dict) -> None:
    if not pkg_dir:
        return
    dest = Path(pkg_dir) / ".last_output.json"
    try:
        dest.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        logger.exception("write .last_output.json failed dir=%s", pkg_dir)


# Linux 单条环境变量上限 MAX_ARG_STRLEN = 128 KiB，超出时 execve 直接 E2BIG。
# 留一半余量：snapshot 超过阈值就只落盘，环境变量留空让脚本改读文件。
SNAPSHOT_ENV_MAX_BYTES = 64 * 1024


def snapshot_env(
    snapshot: dict, pkg_dir: str, run_root: str | Path | None = None
) -> dict[str, str]:
    """把 stage 间累积的 snapshot 交给脚本子进程。

    小于阈值时沿用 ``MYFUND_TASK_SNAPSHOT`` 环境变量（与旧脚本完全兼容）；
    超过阈值时写到 ``<pkg_dir>/.last_output.json``（任务包内旧版 ``_common.py``
    的 ``load_snapshot()`` 本就优先读它并用 env 覆盖，env 为空即等价于读文件），
    同时以 ``MYFUND_TASK_SNAPSHOT_FILE`` 指向该文件供新脚本直接读取。
    没有磁盘包目录时退回写到 run 工作区。
    """
    text = json.dumps(snapshot, ensure_ascii=False)
    if len(text.encode("utf-8")) <= SNAPSHOT_ENV_MAX_BYTES:
        return {"MYFUND_TASK_SNAPSHOT": text}
    if pkg_dir:
        dest = Path(pkg_dir) / ".last_output.json"
    elif run_root:
        dest = Path(run_root) / "snapshot.json"
    else:
        logger.warning(
            "snapshot %d bytes exceeds env limit and no directory to spill; "
            "passing empty snapshot",
            len(text),
        )
        return {"MYFUND_TASK_SNAPSHOT": ""}
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        logger.exception("spill snapshot to file failed path=%s", dest)
        return {"MYFUND_TASK_SNAPSHOT": ""}
    logger.info(
        "snapshot %d bytes exceeds %d; passed via file %s",
        len(text),
        SNAPSHOT_ENV_MAX_BYTES,
        dest,
    )
    return {"MYFUND_TASK_SNAPSHOT": "", "MYFUND_TASK_SNAPSHOT_FILE": str(dest)}


def _merge_snapshot(snapshot: dict, data: Any, stage: str) -> None:
    if isinstance(data, dict):
        snapshot.update(data)
    else:
        snapshot[Path(str(stage)).stem] = data


def _is_data_stage(stage: str) -> bool:
    """stage 名含 fetch/quote/market/data/snapshot 视为数据阶段（不区分大小写）。"""
    name = str(stage or "").lower()
    return any(key in name for key in _DATA_STAGE_KEYWORDS)


def _param_symbols(params: dict) -> list:
    """从 params.symbols 取出代码列表；缺失或空则返回 []。"""
    raw = (params or {}).get("symbols")
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
        return [part.strip() for part in text.split(",") if part.strip()]
    return []


def _guess_quote_market(symbol: str, market: str | None) -> str:
    """Resolve the legacy A / HK / US market labels through the shared rules."""
    identity = resolve_asset_identity(symbol, market=market, asset_kind="equity")
    return {"CN": "A", "HK": "HK", "US": "US"}.get(identity.market or "", "A")


def _a_share_qt_code(body: str) -> str:
    """A-share Tencent identifier, retained as a compatibility wrapper."""
    identity = resolve_asset_identity(body, market="CN", asset_kind="equity")
    return identity.output("realtime")


def _prefixed_qt_code(symbol: str) -> str:
    """Normalize an explicitly qualified Tencent identifier."""
    identity = resolve_asset_identity(symbol, asset_kind="equity")
    return identity.output("realtime") if identity.reason == "explicit" else ""


def _tencent_qt_code(symbol: str, market: str | None) -> str:
    """腾讯 qt 前缀：A 股 sh/sz（北交 bj）、港股 hk、美股 us。"""
    identity = resolve_asset_identity(symbol, market=market, asset_kind="equity")
    return identity.output("realtime")


def _parse_tencent_qt_body(text: str, code_to_symbol: dict) -> dict:
    """解析 qt.gtimg.cn 文本行为 {code: {price, name, change_pct}}。"""
    out: dict = {}
    for match in _QT_LINE_RE.finditer(text or ""):
        qt_code = match.group(1)
        fields = match.group(2).split("~")
        if len(fields) < 4:
            continue
        name = fields[1] if len(fields) > 1 else ""
        try:
            price = float(fields[3])
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        change_pct = None
        if len(fields) > 32:
            try:
                change_pct = float(fields[32])
            except (TypeError, ValueError):
                change_pct = None
        if change_pct is None and len(fields) > 4:
            try:
                prev = float(fields[4])
            except (TypeError, ValueError):
                prev = 0.0
            if prev:
                change_pct = round((price - prev) / prev * 100.0, 4)
        key = code_to_symbol.get(qt_code, qt_code)
        out[key] = {"price": price, "name": name, "change_pct": change_pct}
    return out


def _fetch_fallback_quotes(symbols: list, market: str | None) -> dict:
    """腾讯 qt 直连兜底行情（无需 key）；失败返回空 dict。"""
    code_to_symbol: dict[str, str] = {}
    codes: list[str] = []
    for raw in symbols or []:
        sym = str(raw).strip()
        if not sym:
            continue
        code = _tencent_qt_code(sym, market)
        if not code or code in code_to_symbol:
            continue
        code_to_symbol[code] = sym
        codes.append(code)
    if not codes:
        return {}
    url = _TENCENT_QT_URL + ",".join(codes)
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 myfund-fallback"}
        )
        with urllib.request.urlopen(req, timeout=FALLBACK_QUOTE_TIMEOUT_SEC) as resp:
            raw = resp.read()
        text = (
            raw.decode("gbk", errors="replace") if isinstance(raw, bytes) else str(raw)
        )
    except Exception as exc:  # noqa: BLE001 - preserve the legacy failure boundary
        logger.warning("fallback quotes failed url=%s err=%s", url, exc)
        return {}
    parsed = _parse_tencent_qt_body(text, code_to_symbol)
    if not parsed:
        logger.warning("fallback quotes empty parse url=%s", url)
    return parsed


def _executor_allowlist(pkg: dict | None, task: dict | None) -> list:
    from .automation_policy import executor_tools_for, resolve_spectrum

    spec = resolve_spectrum(pkg, task)
    return executor_tools_for(has_snapshot=True, fetch=spec.get("fetch"))


def _parse_judge_result(answer: str) -> dict | None:
    if not answer or not isinstance(answer, str):
        return None
    parsed = _parse_script_json(answer)
    if parsed is None:
        idx = answer.find("{")
        if idx >= 0:
            try:
                parsed = json.loads(answer[idx : answer.rfind("}") + 1])
            except (ValueError, TypeError):
                parsed = None
    if isinstance(parsed, dict) and "continue" in parsed:
        return {
            "continue": bool(parsed.get("continue")),
            "reason": str(parsed.get("reason") or ""),
            "evidence": parsed.get("evidence"),
        }
    # v1 judge 输出兼容：hit 等价于 continue。
    if isinstance(parsed, dict) and "hit" in parsed:
        return {
            "continue": bool(parsed.get("hit")),
            "reason": str(parsed.get("reason") or "legacy hit"),
            "evidence": {"hit": bool(parsed.get("hit"))},
        }
    return None


def _judge_result_from_payload(payload: Any) -> dict | None:
    """从脚本输出/累计快照中读取 v2 continue 或兼容 v1 hit。"""
    if isinstance(payload, str):
        return _parse_judge_result(payload)
    if not isinstance(payload, dict):
        return None
    if "continue" in payload:
        return {
            "continue": bool(payload.get("continue")),
            "reason": str(payload.get("reason") or "judge continue flag"),
            "evidence": payload.get("evidence"),
        }
    if "hit" in payload:
        return {
            "continue": bool(payload.get("hit")),
            "reason": str(
                payload.get("reason") or payload.get("detail") or "legacy hit flag"
            ),
            "evidence": {
                "hit": bool(payload.get("hit")),
                **(
                    {"detail": payload.get("detail")}
                    if payload.get("detail") is not None
                    else {}
                ),
            },
        }
    for key in ("data", "stdout_json"):
        parsed = _judge_result_from_payload(payload.get(key))
        if parsed is not None:
            return parsed
    return None


def _compose_script_error_prompt(  # pylint: disable=import-outside-toplevel
    task: dict,
    extra_prompt: str | None,
    stage: str,
    error: str,
    run_injection: str,
) -> str:
    """compose_final_prompt + 错误说明 + 当前 run manifest 路径。"""
    from .automation_runner import compose_final_prompt

    prompt = compose_final_prompt(task)
    extra = (extra_prompt or "").strip()
    if extra:
        prompt = f"{prompt}\n\n{extra}"
    return (
        f"{prompt}\n\n"
        "## 调度器脚本执行错误说明\n"
        f"- stage: {stage}\n"
        f"- error: {error}\n\n"
        f"{run_injection}"
    )


def _run_executor_after_script_error(  # pylint: disable=too-many-arguments,too-many-locals,import-outside-toplevel
    *,
    task: dict,
    extra_prompt: str | None,
    pkg: dict,
    run_root: str | Path,
    stage: str,
    error: str,
    uid: int,
) -> dict:
    """脚本失败后走 executor：成功返回 {ok, content, result, prompt}，失败返回 {ok, error}。"""
    from .automation_runner import _summarize_error, invoke_agent

    prompt = _compose_script_error_prompt(
        task, extra_prompt, stage, error, build_run_injection(run_root)
    )
    role = str(pkg.get("harness_role") or "executor")
    agent_context = _agent_stage_context(run_root, task.get("id"))
    result = invoke_agent(
        prompt,
        role=role,
        user_id=uid,
        context=agent_context,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if not (result.get("ok") and result.get("answer")):
        return {
            "ok": False,
            "error": _summarize_error(str(result.get("error") or "无 answer")),
            "result": result,
        }
    raw_content = str(result["answer"])
    from .automation_orchestrator import _compile_output_contract

    output_contract = _compile_output_contract(task, pkg, prompt)
    content, report_error = _validate_or_distill_report(
        raw_content,
        prompt,
        str(task.get("task_type") or ""),
        uid,
        run_root,
        context=agent_context,
        output_contract=output_contract,
    )
    if report_error:
        return {
            "ok": False,
            "error": report_error,
            "result": result,
        }
    return {
        "ok": True,
        "content": content,
        "charge_answer": raw_content,
        "result": result,
        "prompt": prompt,
    }


def _compose_judge_error_prompt(
    task: dict,
    extra_prompt: str | None,
    judge_error: str,
    judge_raw: str,
    run_injection: str,
) -> str:
    """compose_final_prompt + 条件判定执行失败说明（error / 判定原文）。"""
    from .automation_runner import compose_final_prompt

    prompt = compose_final_prompt(task)
    extra = (extra_prompt or "").strip()
    if extra:
        prompt = f"{prompt}\n\n{extra}"
    raw = (judge_raw or "").strip() or "(空)"
    return (
        f"{prompt}\n\n"
        "## 条件判定执行失败说明\n"
        "判定阶段未能得到有效命中结果，请基于已有快照产出报告，并说明判定缺失。\n"
        f"- error: {judge_error}\n"
        f"- 判定原文:\n{raw}\n\n"
        f"{run_injection}"
    )


def _run_executor_after_judge_error(  # pylint: disable=too-many-arguments
    *,
    task: dict,
    extra_prompt: str | None,
    pkg: dict,
    run_root: str | Path,
    judge_error: str,
    judge_raw: str,
    uid: int,
) -> dict:
    """judge 失败后走 executor：成功返回 {ok, content, result, prompt}。"""
    from .automation_runner import _summarize_error, invoke_agent

    prompt = _compose_judge_error_prompt(
        task,
        extra_prompt,
        judge_error,
        judge_raw,
        build_run_injection(run_root),
    )
    role = str(pkg.get("harness_role") or "executor")
    agent_context = _agent_stage_context(run_root, task.get("id"))
    result = invoke_agent(
        prompt,
        role=role,
        user_id=uid,
        context=agent_context,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if not (result.get("ok") and result.get("answer")):
        return {
            "ok": False,
            "error": _summarize_error(str(result.get("error") or "无 answer")),
            "result": result,
        }
    raw_content = str(result["answer"])
    from .automation_orchestrator import _compile_output_contract

    output_contract = _compile_output_contract(task, pkg, prompt)
    content, report_error = _validate_or_distill_report(
        raw_content,
        prompt,
        str(task.get("task_type") or ""),
        uid,
        run_root,
        context=agent_context,
        output_contract=output_contract,
    )
    if report_error:
        return {
            "ok": False,
            "error": report_error,
            "result": result,
        }
    return {
        "ok": True,
        "content": content,
        "charge_answer": raw_content,
        "result": result,
        "prompt": prompt,
    }


# LLM 修复脚本只允许这些顶层 import；禁止 subprocess / socket / ctypes 等。
_SCRIPT_IMPORT_ALLOW = frozenset(
    {
        "argparse",
        "json",
        "os",
        "sys",
        "re",
        "math",
        "datetime",
        "time",
        "decimal",
        "collections",
        "functools",
        "itertools",
        "logging",
        "pathlib",
        "typing",
        "copy",
        "statistics",
        "tasksdk",
    }
)
_SCRIPT_BANNED_NAMES = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "exit",
        "quit",
        "breakpoint",
    }
)


def validate_fixed_script(source: str) -> str | None:
    """写回前校验：能 compile，且 import / 危险调用在白名单内。失败返回错误文案。"""
    import ast
    import py_compile
    import tempfile

    raw = (source or "").strip()
    if not raw:
        return "脚本为空"
    try:
        tree = ast.parse(raw)
    except SyntaxError as exc:
        return f"脚本语法错误: {exc}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = (alias.name or "").split(".", 1)[0]
                if root not in _SCRIPT_IMPORT_ALLOW:
                    return f"不允许的 import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if root and root not in _SCRIPT_IMPORT_ALLOW:
                return f"不允许的 import: {mod}"
        elif isinstance(node, ast.Name) and node.id in _SCRIPT_BANNED_NAMES:
            return f"不允许的调用: {node.id}"
        elif isinstance(node, ast.Attribute) and node.attr in {
            "system",
            "popen",
            "execv",
            "execl",
            "spawn",
        }:
            return f"不允许的属性: {node.attr}"
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=True) as tmp:
            tmp.write(raw if raw.endswith("\n") else raw + "\n")
            tmp.flush()
            py_compile.compile(tmp.name, doraise=True)
    except py_compile.PyCompileError as exc:
        return f"脚本无法编译: {exc}"
    except OSError as exc:
        return f"脚本校验失败: {exc}"
    return None


def _strip_script_fence(text: str) -> str:
    """去掉 LLM 可能包的 markdown 代码围栏。"""
    raw = (text or "").strip()
    if not raw.startswith("```"):
        return raw
    lines = raw.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _pick_script_to_fix(pkg: dict) -> Path | None:
    """优先 .last_output.json 的 stage，否则 pipeline 首个存在的脚本。"""
    pkg_dir = Path(str(pkg.get("_dir") or ""))
    scripts_dir = pkg_dir / "scripts"
    last = pkg_dir / ".last_output.json"
    stage = None
    if last.is_file():
        try:
            obj = json.loads(last.read_text(encoding="utf-8"))
            stage = obj.get("stage") if isinstance(obj, dict) else None
        except (ValueError, OSError):
            stage = None
    if stage:
        cand = scripts_dir / Path(str(stage)).name
        if cand.is_file():
            return cand
    pipeline = pkg.get("pipeline") or []
    if not isinstance(pipeline, list):
        pipeline = []
    for item in pipeline:
        cand = scripts_dir / Path(str(item)).name
        if cand.is_file():
            return cand
    if scripts_dir.is_dir():
        pys = sorted(p for p in scripts_dir.glob("*.py") if p.is_file())
        if pys:
            return pys[0]
    return None


def _collect_scripts_text(pkg: dict) -> str:
    """拼接 scripts/ 下 pipeline 脚本全文，供修复 LLM 使用。"""
    pkg_dir = Path(str(pkg.get("_dir") or ""))
    scripts_dir = pkg_dir / "scripts"
    pipeline = pkg.get("pipeline") or []
    if not isinstance(pipeline, list):
        pipeline = []
    parts: list[str] = []
    seen: set[str] = set()
    names = [Path(str(s)).name for s in pipeline] if pipeline else []
    if not names and scripts_dir.is_dir():
        names = [p.name for p in sorted(scripts_dir.glob("*.py"))]
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        path = scripts_dir / name
        if not path.is_file():
            continue
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            continue
        parts.append(f"# === {name} ===\n{body}")
    return "\n\n".join(parts)


def _allowed_template_scripts() -> set[str]:
    from .build_planner import TEMPLATE_DIR

    return {p.name for p in TEMPLATE_DIR.glob("*.py") if not p.name.startswith("_")}


def _parse_fix_payload(text: str) -> dict | None:
    raw = _strip_script_fence(text)
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except (ValueError, TypeError):
        pass
    start = raw.find("{")
    if start < 0:
        return None
    depth = 0
    for i, ch in enumerate(raw[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(raw[start : i + 1])
                except (ValueError, TypeError):
                    return None
                return obj if isinstance(obj, dict) else None
    return None


def _copy_template_scripts(scripts_dir: Path, names: list[str]) -> None:
    from .build_planner import TEMPLATE_DIR

    scripts_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        src = TEMPLATE_DIR / name
        if src.is_file():
            shutil.copy2(src, scripts_dir / name)


def fix_task_script(task_id: int, warning: str) -> dict:  # pylint: disable=import-outside-toplevel
    """根据预警用 LLM 只改 task.json 的 params / pipeline 引用，禁止写 .py。"""
    from .automation_policy import declared_param_keys, sanitize_fix_params
    from .automation_runner import invoke_agent
    from .build_planner import TEMPLATE_DIR

    pkg = load_task_package(task_id)
    if pkg is None:
        return {
            "fixed": False,
            "script": "",
            "backup": "",
            "error": "任务包不存在",
        }
    dest = Path(str(pkg.get("_dir") or ""))
    task_json = dest / "task.json"
    if not task_json.is_file():
        return {
            "fixed": False,
            "script": "",
            "backup": "",
            "error": "task.json 不存在",
        }
    current_params = pkg.get("params") if isinstance(pkg.get("params"), dict) else {}
    allowed_params = sorted(declared_param_keys(pkg))
    allowed = _allowed_template_scripts()
    prompt = (
        "你是任务参数修复器。根据调度器预警调整 task.json，"
        "只输出一行 JSON，不要 Markdown 围栏，不要 Python 源码。\n"
        '格式：{"params":{...},"pipeline":[...]}\n'
        f"params 只能使用任务包声明的键：{allowed_params}\n"
        f"pipeline 只能引用这些预置脚本：{sorted(allowed)}\n"
        "不要输出任何脚本正文。\n\n"
        f"【预警】\n{warning}\n\n"
        f"【当前 params】\n{json.dumps(current_params, ensure_ascii=False)}\n"
        f"【当前 pipeline】\n{json.dumps(pkg.get('pipeline') or [], ensure_ascii=False)}"
    )
    result = invoke_agent(prompt, role="creator", tools_allowlist=[])
    parsed = _parse_fix_payload(str(result.get("answer") or ""))
    if not parsed:
        return {
            "fixed": False,
            "script": "task.json",
            "backup": "",
            "error": "模型未产出可解析的 params JSON",
        }
    new_params = sanitize_fix_params(parsed.get("params"), current_params, package=pkg)
    new_pipeline = None
    raw_pipe = parsed.get("pipeline")
    if isinstance(raw_pipe, list) and raw_pipe:
        names = [Path(str(item)).name for item in raw_pipe if str(item).strip()]
        bad = [n for n in names if n not in allowed]
        if bad:
            return {
                "fixed": False,
                "script": "task.json",
                "backup": "",
                "error": f"含有非模板脚本: {','.join(bad)}",
            }
        new_pipeline = names
    ts = datetime.now(display_timezone()).strftime("%Y%m%d%H%M%S")
    backup = dest / f"task.json.bak.{ts}"
    shutil.copy2(task_json, backup)
    ver_dir = dest / "versions" / ts
    ver_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(task_json, ver_dir / "task.json")
    pkg["params"] = new_params
    if new_pipeline is not None:
        pkg["pipeline"] = new_pipeline
        _copy_template_scripts(dest / "scripts", new_pipeline)
        common = TEMPLATE_DIR / "_common.py"
        if common.is_file():
            shutil.copy2(common, dest / "scripts" / "_common.py")
        pkg["script_sources"] = {
            name: f"templates/task_scripts/{name}" for name in new_pipeline
        }
    pkg["schema_version"] = 2
    try:
        pkg["package_version"] = int(pkg.get("package_version") or 1) + 1
    except (TypeError, ValueError):
        pkg["package_version"] = 2
    writable = {k: v for k, v in pkg.items() if not str(k).startswith("_")}
    task_json.write_text(
        json.dumps(writable, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "fixed": True,
        "script": "task.json",
        "backup": str(backup),
        "params": new_params,
        "pipeline": pkg.get("pipeline"),
        "package_version": pkg.get("package_version"),
    }


def run_task_with_scripts(  # pylint: disable=too-many-locals,too-many-return-statements,too-many-branches,too-many-statements,import-outside-toplevel
    task_id: int,
    trigger: str,
    extra_prompt: str | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    started: datetime | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """统一管线：task definition → pipeline → judge → Task Agent → final gate。

    有/无磁盘 task.json 都走本函数；needs_harness 只作兼容元数据，不再决定
    是否调用 Agent。唯一 Agent 前短路是 judge.continue=false。
    """
    from .automation_runner import (
        INSUFFICIENT_POINTS_STATUS,
        INVALID_REPORT_ERROR,
        SILENT_STATUS,
        _finalize_run_safely,
        _insert_run,
        _is_valid_report,
        _load_task,
        _notify_run_result,
        _now_local,
        notify_insufficient_points_run,
        _now_text,
        _strip_leading_process_text,
        _summarize_error,
        _user_cancel_requested,
        automation_artifact_stem,
        automation_config_snapshot,
        charge_automation_run,
        compose_final_prompt,
        invoke_agent,
    )

    started = started or _now_local()
    started_at = _now_text(started)
    uid = int(user_id) if user_id is not None else 0
    task_name = None
    task = None
    output_path = None
    output_name = None
    error = None
    charge_result = None
    charge_prompt = ""
    charge_answer = ""
    current_run_id = run_id
    obs_tool_names: list = []
    obs_fetch_calls = 0
    obs_llm_round_ms: list = []
    obs_stage_failed: str | None = None
    obs_fallback_used = False
    obs_spectrum: dict | None = None
    obs_orchestration: dict = {}
    obs_usage_breakdown: dict = {}
    obs_usage_by_model: dict = {}
    obs_final_action: str | None = None
    obs_report_quality: dict = {}
    obs_outcome_status: str | None = None
    obs_freshness: dict = {}
    run_root: Path | None = None
    notify_allowed = True
    prompt_context: dict[str, Any] = {}
    run_config_snapshot = automation_config_snapshot()

    def _raise_if_cancelled(reason: str | None = None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError(reason or "自动化执行已取消")

    def _absorb_obs(result: dict | None) -> None:
        nonlocal obs_fetch_calls, obs_final_action, obs_report_quality, obs_freshness
        if not isinstance(result, dict):
            return
        obs_tool_names.extend(result.get("tool_names") or [])
        obs_fetch_calls += int(result.get("fetch_calls") or 0)
        obs_llm_round_ms.extend(result.get("llm_round_ms") or [])
        if isinstance(result.get("orchestration"), dict):
            obs_orchestration.update(result["orchestration"])
        if isinstance(result.get("agent_run"), dict):
            obs_orchestration["agent_run"] = dict(result["agent_run"])
        if isinstance(result.get("usage_breakdown"), dict):
            obs_usage_breakdown.update(result["usage_breakdown"])
        if isinstance(result.get("usage_by_model"), dict):
            obs_usage_by_model.update(result["usage_by_model"])
        if result.get("final_action"):
            obs_final_action = str(result["final_action"])
        if isinstance(result.get("report_quality"), dict):
            obs_report_quality = dict(result["report_quality"])
        if isinstance(result.get("freshness"), dict):
            obs_freshness = dict(result["freshness"])

    reserve_ref: str | None = None
    points_block = None

    def _finish(
        st: str,
        err: str | None,
        notify: bool,
        warn: str | None = None,
        *,
        pending_question: str | None = None,
        pending_choices: str | None = None,
        pending_proposal: str | None = None,
    ) -> dict:
        nonlocal current_run_id
        _raise_if_cancelled()
        if reserve_ref:
            from .points import release_run_reservation

            release_run_reservation(reserve_ref)
        quality_score = obs_report_quality.get("quality_score")
        if not isinstance(quality_score, (int, float)) or isinstance(
            quality_score, bool
        ):
            quality_score = None
        quality_band = str(obs_report_quality.get("band") or "").strip() or None
        if st in {"success", "partial"} and charge_result and charge_answer:
            try:
                charge_automation_run(
                    user_id=uid,
                    run_id=int(current_run_id or 0),
                    model_key=str(
                        charge_result.get("model") or run_config_snapshot.get("backend")
                    ),
                    usage=charge_result.get("usage"),
                    prompt=charge_prompt,
                    answer=charge_answer,
                    usage_by_model=charge_result.get("usage_by_model"),
                )
            except Exception as exc:
                logger.exception(
                    "script billing failed run_id=%s", current_run_id
                )
                extra = f"计费失败，待补扣：{exc}"
                warn = f"{warn}\n{extra}" if warn else extra
                if st == "success":
                    st = "partial"
            else:
                from .points import get_balance

                if get_balance(uid) < 0:
                    extra = "已超支入账"
                    warn = f"{warn}\n{extra}" if warn else extra
        finished_at = _now_text()
        current_run_id = _finalize_run_safely(
            current_run_id,
            task_id=int(task_id),
            user_id=uid,
            status=st,
            trigger=trigger,
            started_at=started_at,
            finished_at=finished_at,
            output_path=output_path,
            output_name=output_name,
            error=err,
            task_name=task_name,
            warning=warn,
            pending_question=pending_question,
            pending_choices=pending_choices,
            pending_proposal=pending_proposal,
            tool_names=obs_tool_names,
            fetch_calls=obs_fetch_calls,
            llm_round_ms=obs_llm_round_ms,
            track="unified",
            stage_failed=obs_stage_failed,
            fallback_used=obs_fallback_used,
            spectrum=obs_spectrum,
            orchestration=obs_orchestration,
            usage_breakdown=obs_usage_breakdown,
            usage_by_model=obs_usage_by_model,
            final_action=obs_final_action,
            outcome_status=obs_outcome_status,
            report_quality_score=quality_score,
            report_quality_band=quality_band,
        )
        if _user_cancel_requested(task_id):
            raise asyncio.CancelledError("用户终止")
        if (
            st == INSUFFICIENT_POINTS_STATUS
            and task is not None
            and points_block is not None
        ):
            # 不看任务的 notify 开关，也不走报告摘要（那会再调模型）。
            # 没有启用渠道时 notify_insufficient_points_run 自己跳过投递。
            notify_insufficient_points_run(
                task, current_run_id, points_block, when=started
            )
        elif notify and notify_allowed and st != SILENT_STATUS and task is not None:
            _notify_run_result(
                task,
                st,
                current_run_id,
                output_path,
                output_name,
                err,
                warning=warn,
                outcome_status=obs_outcome_status,
                report_quality_score=quality_score,
                report_quality_band=quality_band,
            )
        response = {
            "skipped": False,
            "run_id": current_run_id,
            "status": st,
            "output_name": output_name,
            "output_path": output_path,
            "error": err,
            "warning": warn,
            "outcome_status": obs_outcome_status,
            "report_quality_score": quality_score,
            "report_quality_band": quality_band,
            "freshness": obs_freshness,
            "manifest_path": str(run_root / "manifest.json") if run_root else None,
        }
        if isinstance(obs_orchestration.get("agent_run"), dict):
            response["agent_run"] = dict(obs_orchestration["agent_run"])
        return response

    task = _load_task(task_id)
    if task is None:
        error = "任务不存在"
        return _finish("failed", error, notify=False)
    _raise_if_cancelled()

    from .automation_policy import judge_timeout_for_emit, resolve_spectrum

    uid = int(task["user_id"])
    from .points import InsufficientPointsError, ensure_points_for_run

    reserve_ref = f"automation-task:{int(task_id)}"
    try:
        from .automation_runner import resolve_automation_backend

        ensure_points_for_run(
            uid,
            "automation",
            resolve_automation_backend(),
            hint={"task_id": int(task_id)},
            reserve=True,
            ref_id=reserve_ref,
        )
    except InsufficientPointsError as exc:
        points_block = exc
        obs_stage_failed = INSUFFICIENT_POINTS_STATUS
        logger.info(
            "script run blocked insufficient points task_id=%s user_id=%s error=%s",
            task_id,
            uid,
            exc,
        )
        return _finish(INSUFFICIENT_POINTS_STATUS, str(exc), notify=False)
    task_name = (task.get("name") or "").strip() or None
    if current_run_id is None:
        current_run_id = _insert_run(
            task_id=int(task_id),
            user_id=uid,
            status="running",
            trigger=trigger,
            started_at=started_at,
            finished_at=None,
            output_path=None,
            output_name=None,
            error=None,
            task_name=task_name,
        )
    pkg = task_definition_for_run(task_id, task, load_task_package(task_id))
    _record_automation_routing_shadow(
        task,
        pkg,
        run_id=current_run_id,
        task_id=task_id,
        trigger=trigger,
        user_id=uid,
    )
    pkg["run_context"] = build_run_context(task, pkg, started)
    notify_allowed = notify_enabled(task, pkg)
    obs_spectrum = resolve_spectrum(pkg, task)
    # v2 不再依赖已废止的顶层 emit，但确定性 compute/judge stage 继续沿用
    # silent_if_miss 的 30s 判定预算；该预算绝不传给 Task Agent。
    judge_stage_timeout = judge_timeout_for_emit(obs_spectrum.get("emit")) or 30.0
    from .run_workspace import run_workspace_path

    pkg = freeze_execution_package(
        pkg, run_workspace_path(uid, task_id, current_run_id)
    )
    from .automation_orchestrator import _compile_output_contract
    from .validation_contracts import validate_validation_contract

    task_contract_goal = str(
        task.get("prompt") or task.get("description") or task.get("name") or ""
    )
    resolved_output_contract = _compile_output_contract(task, pkg, task_contract_goal)
    validation_policy = validate_validation_contract(
        _run_policy_value(
            run_config_snapshot,
            "validation_contract",
            None,
        )
    )
    run_root = create_run_workspace(
        uid,
        task_id,
        current_run_id,
        task_definition=pkg,
        output_contract=resolved_output_contract,
        config_snapshot=run_config_snapshot,
        strategy_snapshot=build_strategy_snapshot(
            task,
            pkg,
            execution_assets=execution_asset_manifest(pkg),
            portfolio_snapshot=portfolio_snapshot_for_run(current_run_id, uid),
        ),
    )
    prompt_context = build_execution_context(
        run_context=pkg.get("run_context"),
        previous_run=load_previous_run_context(
            task_id=task_id,
            user_id=uid,
            current_run_id=current_run_id,
            current_run_root=run_root,
        ),
        user_feedback=combine_feedback_context(
            extract_user_feedback(task, pkg),
            load_task_feedback_context(task_id=task_id, user_id=uid),
        ),
    )
    pkg_dir = str(pkg.get("_dir") or "")
    # timeout 统一执行侧 DEFAULT_TIMEOUT_SEC（300），不读构建物 pkg.timeout_sec
    timeout_sec = DEFAULT_TIMEOUT_SEC
    retry = int(pkg.get("retry") if pkg.get("retry") is not None else DEFAULT_RETRY)
    params = dict(pkg.get("params")) if isinstance(pkg.get("params"), dict) else {}
    params["user_id"] = uid
    snapshot: dict = dict(params)
    today = str(pkg["run_context"]["run_date"])

    pipeline = pkg.get("pipeline") or []
    if not isinstance(pipeline, list):
        pipeline = []
    if not pipeline:
        from .automation_policy import orchestration_contract_ready

        contract = orchestration_contract_ready(task, pkg)
        if not contract.get("ok"):
            reasons = "；".join(str(item) for item in contract.get("reasons") or [])
            return _finish(
                "failed",
                reasons or "空 pipeline 缺少编排契约",
                notify=True,
            )
    try:
        from .automation_runner import renew_task_lease

        renew_task_lease(int(task_id))
    except Exception:
        logger.debug("task lease renew skipped task_id=%s", task_id, exc_info=True)
    run_warning: str | None = None

    def _record_reduced_context_quality(
        content: str,
        *,
        result: dict | None,
        prompt: str,
        warning: str | None,
    ) -> dict:
        """Persist full score if present, otherwise evaluate reduced context."""
        task_goal = str(
            (task or {}).get("prompt")
            or (task or {}).get("description")
            or prompt
            or ""
        )
        orchestration = (
            result.get("orchestration")
            if isinstance(result, dict)
            and isinstance(result.get("orchestration"), dict)
            else {}
        )
        unresolved_gaps = list(orchestration.get("unresolved_gaps") or [])
        finalization_method = str(
            orchestration.get("finalization_method")
            or (
                "scripts_runner_emergency"
                if obs_final_action == "finalize_partial"
                or "emergency/partial" in content
                else "scripts_runner_reduced"
            )
        )
        if not unresolved_gaps and finalization_method == "scripts_runner_emergency":
            unresolved_gaps = [{"description": str(warning or "报告降级为 partial")}]
        try:
            existing = load_report_quality(run_root)
            if is_full_context_quality(existing):
                quality = dict(existing or {})
            else:
                from .automation_orchestrator import _compile_required_dimensions

                required_dimensions = _compile_required_dimensions(
                    task or {}, pkg or {}, task_goal
                )
                quality = evaluate_report_quality_safely(
                    content,
                    task_goal,
                    required_dimensions,
                    resolved_output_contract,
                    {"reduced_snapshot": snapshot},
                    unresolved_gaps,
                    finalization_method,
                    warn_below=int(
                        _run_policy_value(run_config_snapshot, "quality_warn_below", 55)
                    ),
                    observe_below=int(
                        _run_policy_value(
                            run_config_snapshot, "quality_observe_below", 65
                        )
                    ),
                    dimension_limit=int(
                        validation_policy["report_quality"]["dimension_limit"]
                    ),
                    keyword_coverage_threshold=float(
                        validation_policy["report_quality"][
                            "keyword_coverage_threshold"
                        ]
                    ),
                )
                quality["evaluation_context"] = "reduced"
                quality = apply_warning_policy(
                    quality,
                    load_previous_quality_results(run_root, limit=5),
                )
        except Exception:
            logger.exception("advisory reduced-context quality preparation failed")
            quality = failed_quality_result(
                task_goal=task_goal,
                unresolved_gaps=unresolved_gaps,
                finalization_method=finalization_method,
            )
            quality["evaluation_context"] = "reduced"
        try:
            record_report_quality(
                run_root,
                quality,
                finalization_defaults={
                    "schema_version": 1,
                    "action": obs_final_action or "accept",
                    "method": finalization_method,
                    "warning": str(warning or ""),
                    "errors": [],
                    "unresolved_gaps": unresolved_gaps,
                },
            )
        except Exception:
            logger.exception("advisory reduced-context quality persistence failed")
        return quality

    def _complete_report(
        content: str,
        *,
        raw_content: str,
        result: dict | None,
        prompt: str,
        warning: str | None = None,
    ) -> dict:
        """统一 final gate 后按输出契约写最终产物并成功收尾。"""
        nonlocal charge_result, charge_prompt, charge_answer
        nonlocal output_name, output_path, error, obs_final_action
        nonlocal obs_report_quality, obs_outcome_status, obs_freshness
        content = _strip_leading_process_text(
            content,
            str((task or {}).get("task_type") or ""),
            output_contract=resolved_output_contract,
            validation_policy=validation_policy,
        )
        if not _is_valid_report(
            content,
            output_contract=resolved_output_contract,
            validation_policy=validation_policy,
        ):
            content = _contract_emergency_report(
                INVALID_REPORT_ERROR, resolved_output_contract
            )
            warning = (
                f"{warning}；{INVALID_REPORT_ERROR}"
                if warning
                else INVALID_REPORT_ERROR
            )
            obs_final_action = "finalize_partial"
            obs_outcome_status = "emergency"
        artifact_type = str(resolved_output_contract.get("artifact_type") or "report")
        obs_freshness = (
            assess_news_report_freshness(
                content,
                run_context=(
                    pkg.get("run_context")
                    if isinstance(pkg.get("run_context"), Mapping)
                    else {}
                ),
                task_context={
                    "name": (task or {}).get("name"),
                    "description": (task or {}).get("description"),
                    "task_type": (task or {}).get("task_type"),
                    "data_requirements": (pkg or {}).get("data_requirements"),
                    "completion_criteria": (pkg or {}).get("completion_criteria"),
                },
            )
            if artifact_type == "report"
            else {"requires_partial": False, "status": "not_applicable"}
        )
        if obs_freshness.get("requires_partial"):
            content = apply_news_freshness_notice(content, obs_freshness)
            freshness_warning = str(obs_freshness.get("warning") or "").strip()
            warning = (
                f"{warning}；{freshness_warning}"
                if warning and freshness_warning
                else freshness_warning or warning
            )
            obs_final_action = "finalize_partial"
        charge_result = result
        charge_prompt = prompt
        charge_answer = raw_content
        persisted = prepare_persisted_report(
            content,
            resolved_output_contract,
            title=task_name or "分析报告",
        )
        try:
            write_run_report(run_root, persisted)
            artifact = write_artifact(
                uid,
                automation_artifact_stem(task_name or "任务"),
                persisted,
                "json"
                if artifact_type == "structured"
                else Path(
                    report_artifact_relpath(resolved_output_contract)
                ).suffix.lstrip("."),
                task_id=int(task_id),
                run_id=int(current_run_id),
            )
            output_path = str(artifact["path"])
            output_name = str(artifact["name"])
        except Exception as exc:  # noqa: BLE001 - preserve the legacy failure boundary
            error = _summarize_error(f"产物写入失败: {exc}")
            return _finish("failed", error, notify=True)
        try:
            obs_report_quality = _record_reduced_context_quality(
                content,
                result=result,
                prompt=prompt,
                warning=warning,
            )
        except Exception:  # final safeguard: quality must not affect success
            logger.exception("advisory report quality boundary failed")
        orchestration = (
            result.get("orchestration")
            if isinstance(result, dict)
            and isinstance(result.get("orchestration"), dict)
            else {}
        )
        finalization_method = str(
            orchestration.get("finalization_method")
            or ("scripts_runner_emergency" if obs_outcome_status == "emergency" else "")
        )
        from .automation_runner import classify_report_outcome

        obs_outcome_status = classify_report_outcome(
            status="success",
            final_action=obs_final_action,
            finalization_method=finalization_method,
            quality_band=obs_report_quality.get("band"),
            quality_to_outcome=bool(
                _run_policy_value(run_config_snapshot, "quality_to_outcome", True)
            ),
        )
        if obs_outcome_status != "success":
            score = obs_report_quality.get("quality_score")
            detail = (
                "紧急成稿，非完整成功"
                if obs_outcome_status == "emergency"
                else f"报告质量降级为 {obs_report_quality.get('band') or 'partial'}"
            )
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                detail += f"（score={score:g}）"
            warning = f"{warning}；{detail}" if warning else detail
        # Advisory quality warnings remain outcome_status=partial without
        # changing the execution terminal. An explicit finalize_partial action
        # is different: persist it truthfully as a partial run.
        terminal_status = (
            "partial" if obs_final_action == "finalize_partial" else "success"
        )
        return _finish(terminal_status, None, notify=True, warn=warning)

    def _complete_contract_partial(
        reason: Any,
        *,
        raw_content: str = "",
        result: dict | None = None,
        prompt: str = "",
        warning: str | None = None,
    ) -> dict:
        nonlocal obs_final_action, obs_outcome_status
        detail = _summarize_error(str(reason or "模型输出契约未满足"))
        combined_warning = f"{warning}；{detail}" if warning else detail
        obs_final_action = "finalize_partial"
        obs_outcome_status = "emergency"
        return _complete_report(
            _contract_emergency_report(detail, resolved_output_contract),
            raw_content=raw_content,
            result=result,
            prompt=prompt,
            warning=combined_warning,
        )

    def _finish_from_executor(exec_out: dict, warning: str) -> dict:
        _absorb_obs(exec_out.get("result") if isinstance(exec_out, dict) else None)
        if not exec_out.get("ok"):
            executor_error = str(exec_out.get("error") or error or "执行失败")
            if _is_infrastructure_failure(executor_error):
                return _finish("failed", executor_error, notify=True)
            return _complete_contract_partial(
                executor_error,
                result=(exec_out.get("result") if isinstance(exec_out, dict) else None),
                warning=warning,
            )
        content = str(exec_out.get("content") or "").strip()
        return _complete_report(
            content,
            raw_content=str(exec_out.get("charge_answer") or content),
            result=exec_out.get("result"),
            prompt=str(exec_out.get("prompt") or ""),
            warning=warning,
        )

    # 无磁盘包（原纯 LLM 轨）仍可复用旧 snapshot 预取，但只把文件复制进
    # 当前 run inputs，提示词统一由 manifest 注入函数生成。
    if not pipeline:
        try:
            from .automation_runner import _try_snapshot_injection
            from .snapshot import list_task_snapshots

            _try_snapshot_injection(
                task, current_run_id, data_plan=pkg.get("data_plan")
            )
            for path in list_task_snapshots(task_id, current_run_id):
                import_input_file(run_root, path, label="legacy_snapshot")
        except Exception:
            logger.debug("legacy snapshot prefetch/import skipped", exc_info=True)

    for index, stage in enumerate(pipeline, 1):
        _raise_if_cancelled()
        script_path = resolve_script(pkg, str(stage))
        result = run_script(
            str(script_path),
            {
                "task_id": task_id,
                "date": today,
                "_cancel_event": cancel_event,
                "_runtime_timeout_sec": (
                    judge_stage_timeout
                    if judge_stage_timeout is not None
                    and not _is_data_stage(str(stage))
                    else timeout_sec
                ),
                "retry": retry,
                "env": {
                    "MYFUND_TASK_DIR": pkg_dir,
                    **snapshot_env(snapshot, pkg_dir, run_root),
                    "MYFUND_TASK_PARAMS": json.dumps(params, ensure_ascii=False),
                    "MYFUND_DATA_PLAN": json.dumps(
                        pkg.get("data_plan") or {}, ensure_ascii=False
                    ),
                    "MYFUND_RUN_WORKSPACE": str(run_root),
                },
            },
        )
        _raise_if_cancelled()
        try:
            record_stage_output(
                run_root,
                index=index,
                stage=str(stage),
                result=result,
                input_stage=_is_data_stage(str(stage)),
            )
        except Exception as exc:  # noqa: BLE001 - preserve the legacy failure boundary
            error = _summarize_error(f"阶段产物写入 manifest 失败: {exc}")
            obs_stage_failed = str(stage)
            return _finish("failed", error, notify=True)
        if not result.get("ok"):
            error = _summarize_error(str(result.get("error") or "脚本失败"))
            stage_name = str(stage)
            symbols = _param_symbols(params)
            tried_fallback = False
            fallback_quotes: dict = {}
            # 数据阶段失败：尝试腾讯 qt 备用源降级，成功则继续 pipeline
            if _is_data_stage(stage_name) and symbols:
                tried_fallback = True
                fallback_quotes = _fetch_fallback_quotes(symbols, params.get("market"))
            if fallback_quotes:
                snapshot["quotes_fallback"] = fallback_quotes
                snapshot["data_warning"] = (
                    f"{stage_name} 执行失败已降级备用源：{error[:200]}"
                )
                run_warning = snapshot["data_warning"]
                error = None
                _write_last_output(pkg_dir, snapshot)
                record_stage_output(
                    run_root,
                    index=index,
                    stage=f"{stage_name}:fallback",
                    result={"ok": True, "data": fallback_quotes},
                    input_stage=True,
                )
                continue
            _write_last_output(
                pkg_dir, {**snapshot, "error": error, "stage": stage_name}
            )
            legacy_failed = Path(pkg_dir) / ".last_output.json" if pkg_dir else None
            if legacy_failed is not None and legacy_failed.is_file():
                import_input_file(
                    run_root, legacy_failed, label="legacy_last_output_failed"
                )
            from .automation_policy import (
                ai_explain_on_fail,
                format_script_fail_error,
            )

            obs_stage_failed = stage_name
            obs_fallback_used = bool(tried_fallback)
            if tried_fallback:
                warning = f"{error}；备用源降级也失败"[:500]
            else:
                warning = (error or "")[:500]
            if ai_explain_on_fail(task, pkg):
                exec_out = _run_executor_after_script_error(
                    task=task,
                    extra_prompt=extra_prompt,
                    pkg=pkg,
                    run_root=run_root,
                    stage=stage_name,
                    error=error,
                    uid=uid,
                )
                return _finish_from_executor(exec_out, warning)
            error = format_script_fail_error(
                stage_name, error, fallback_tried=tried_fallback
            )
            return _finish("failed", error, notify=True)
        _merge_snapshot(snapshot, result.get("data"), str(stage))
        _write_last_output(pkg_dir, snapshot)

    _write_last_output(pkg_dir, snapshot)
    legacy_output = Path(pkg_dir) / ".last_output.json" if pkg_dir else None
    if legacy_output is not None and legacy_output.is_file():
        try:
            import_input_file(run_root, legacy_output, label="legacy_last_output")
        except Exception:
            logger.debug("import .last_output.json skipped", exc_info=True)

    judge_config = pkg.get("judge")
    judge_result: dict | None = None
    judge_raw = ""
    judge_executed = False
    if judge_config:
        # v2 judge 是 Agent 前的确定性 pipeline stage。配置可指向脚本；旧包常写
        # judge.py 但未复制该文件，此时兼容读取前序 compute stage 的 hit。
        judge_stage = ""
        if isinstance(judge_config, str):
            judge_stage = judge_config.strip()
        elif isinstance(judge_config, dict):
            judge_stage = str(
                judge_config.get("stage") or judge_config.get("script") or ""
            ).strip()
        judge_path = resolve_script(pkg, judge_stage) if judge_stage else None
        if judge_path is not None and judge_path.is_file():
            _raise_if_cancelled()
            judge_executed = True
            judge_exec = run_script(
                str(judge_path),
                {
                    "task_id": task_id,
                    "date": today,
                    "_cancel_event": cancel_event,
                    "_runtime_timeout_sec": judge_stage_timeout or timeout_sec,
                    "retry": retry,
                    "env": {
                        "MYFUND_TASK_DIR": pkg_dir,
                        **snapshot_env(snapshot, pkg_dir, run_root),
                        "MYFUND_TASK_PARAMS": json.dumps(params, ensure_ascii=False),
                        "MYFUND_DATA_PLAN": json.dumps(
                            pkg.get("data_plan") or {}, ensure_ascii=False
                        ),
                        "MYFUND_RUN_WORKSPACE": str(run_root),
                    },
                },
            )
            _raise_if_cancelled()
            record_stage_output(
                run_root,
                index=len(pipeline) + 1,
                stage=judge_stage,
                result=judge_exec,
                input_stage=False,
            )
            judge_raw = json.dumps(judge_exec, ensure_ascii=False, default=str)
            if judge_exec.get("ok"):
                _merge_snapshot(snapshot, judge_exec.get("data"), judge_stage)
                _write_last_output(pkg_dir, snapshot)
                judge_result = _judge_result_from_payload(judge_exec)
            else:
                error = _summarize_error(
                    str(judge_exec.get("error") or "judge stage 失败")
                )
        if judge_result is None and not error and not judge_executed:
            judge_result = _judge_result_from_payload(snapshot)
            judge_raw = judge_raw or json.dumps(
                snapshot, ensure_ascii=False, default=str
            )
    else:
        judge_result = _judge_result_from_payload(snapshot)

    if judge_result is None and judge_config:
        from .automation_policy import ai_explain_on_fail, format_failed_notify

        execution_error = error
        contract_error = error or _summarize_error(
            f"判定结果无法解析: {judge_raw[:200]}"
        )
        warning = (contract_error or "")[:500]
        obs_stage_failed = "judge"
        if ai_explain_on_fail(task, pkg):
            exec_out = _run_executor_after_judge_error(
                task=task,
                extra_prompt=extra_prompt,
                pkg=pkg,
                run_root=run_root,
                judge_error=contract_error,
                judge_raw=judge_raw,
                uid=uid,
            )
            return _finish_from_executor(exec_out, warning)
        if execution_error:
            return _finish("failed", format_failed_notify(execution_error), notify=True)
        return _complete_contract_partial(contract_error)
    if judge_result is None:
        judge_result = {
            "continue": True,
            "reason": "任务未配置前置条件，继续执行 Task Agent",
            "evidence": None,
        }

    record_judge_result(run_root, judge_result)
    if not judge_result["continue"]:
        return _finish(SILENT_STATUS, None, notify=False, warn=run_warning)

    # Pipeline data is already materialized in the current run.  Keep only a
    # bounded summary in the dynamic prompt layer; full payloads remain behind
    # read_run_file and the immutable manifest index.
    if pipeline:
        prompt_context = enrich_execution_context(
            prompt_context,
            current_data=snapshot,
        )

    prompt = compose_final_prompt(task, run_context=pkg.get("run_context"))
    extra = (extra_prompt or "").strip()
    if extra:
        prompt = f"{prompt}\n\n{extra}"
    prompt = f"{prompt}\n\n{build_run_injection(run_root)}"
    role = str(pkg.get("harness_role") or "executor")
    _raise_if_cancelled()
    agent_context = _agent_stage_context(
        run_root,
        task_id,
        current_run_id,
        cancel_event=cancel_event,
        prompt_context=prompt_context,
    )
    allowlist = _executor_allowlist(pkg, task)
    from .automation_orchestrator import run_orchestrated_agent_phase

    result, fallback_warning = _invoke_orchestrated_with_fallback(
        orchestrator=run_orchestrated_agent_phase,
        invoke=invoke_agent,
        task=task,
        pkg=pkg,
        run_root=run_root,
        prompt=prompt,
        user_id=uid,
        context=agent_context,
        role=role,
        tools_allowlist=allowlist,
    )
    _raise_if_cancelled(result.get("error"))
    if fallback_warning:
        run_warning = (
            f"{run_warning}；{fallback_warning}" if run_warning else fallback_warning
        )
    _absorb_obs(result)
    terminal_kind = str(result.get("terminal_kind") or "").strip()
    if terminal_kind == "unsupported":
        error_code = str(result.get("error_code") or terminal_kind).strip()
        typed_error = _summarize_error(
            f"{error_code}: {result.get('error') or terminal_kind}"
        )
        terminal_response = _finish("failed", typed_error, notify=True)
        terminal_response.update(
            {
                "terminal_kind": terminal_kind,
                "error_code": error_code,
                "retryable": bool(result.get("retryable")),
                "details": (
                    dict(result.get("details") or {})
                    if isinstance(result.get("details"), Mapping)
                    else {}
                ),
            }
        )
        return terminal_response
    if not (result.get("ok") and result.get("answer")):
        error = _summarize_error(str(result.get("error") or "无 answer"))
        if _is_infrastructure_failure(error):
            return _finish("failed", error, notify=True)
        return _complete_contract_partial(
            error,
            result=result,
            prompt=prompt,
        )
    raw_content = str(result["answer"])
    orchestration_warning = str(result.get("warning") or "").strip()
    if orchestration_warning:
        run_warning = (
            f"{run_warning}；{orchestration_warning}"
            if run_warning
            else orchestration_warning
        )
    # ask_user / proposal 是 Agent 的交互终态，不属于最终报告，也不走
    # distill/final gate。ask_user 优先，保持既有确认流程语义。
    from .automation_runner import extract_ask_user, extract_proposal

    pending_ask = extract_ask_user(raw_content)
    if pending_ask is not None:
        return _finish(
            "waiting_user",
            None,
            notify=False,
            pending_question=str(pending_ask.get("question") or ""),
            pending_choices=json.dumps(
                pending_ask.get("choices") or [], ensure_ascii=False
            ),
        )
    pending_task_proposal = extract_proposal(raw_content)
    if pending_task_proposal is not None:
        return _finish(
            "waiting_proposal",
            None,
            notify=False,
            pending_proposal=json.dumps(pending_task_proposal, ensure_ascii=False),
        )
    content, report_error = _validate_or_distill_report(
        raw_content,
        prompt,
        str(task.get("task_type") or ""),
        uid,
        run_root,
        context=agent_context,
        output_contract=resolved_output_contract,
        validation_policy=validation_policy,
    )
    if report_error:
        return _complete_contract_partial(
            report_error,
            raw_content=raw_content,
            result=result,
            prompt=prompt,
            warning=run_warning,
        )
    return _complete_report(
        content,
        raw_content=raw_content,
        result=result,
        prompt=prompt,
        warning=run_warning,
    )
