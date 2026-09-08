# -*- coding: utf-8 -*-
"""Creator 规划：生成自由任务 prompt + 按创建期建议组装任务包。

供另一 lane 的 run_build 调用。接口稳定：
- generate_prompt(task_row) -> str          # 失败抛异常
- plan_task_package(task_row) -> dict       # 永不抛；{planned, reason, package_path}
"""
from __future__ import annotations

import json
import logging
import os
import py_compile
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from . import config
from .data_plan import normalize_data_plan
from .execution_profile import project_execution_profile
from .time_semantics import display_timezone

logger = logging.getLogger(__name__)

TEMPLATE_DIR = config.SERVICE_DIR / "templates" / "task_scripts"

# 仅供创建时建议默认 pipeline；运行时不按 task_type 查此表。
TYPE_SPECS: dict[str, dict[str, Any]] = {
    "W2_WATCH_REASON": {
        "pipeline": [],
        "judge": None,
        "allowed_params": [
            "symbol",
            "symbols",
            "market",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "W4_PORTFOLIO_REVIEW": {
        "pipeline": [],
        "judge": None,
        "allowed_params": [
            "symbols",
            "weights",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "F1_EPS": {
        "pipeline": [],
        "judge": None,
        "allowed_params": [
            "symbol",
            "symbols",
            "market",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "W3_CONDITION": {
        "pipeline": ["fetch_quote.py", "compute_threshold.py"],
        "judge": None,
        "allowed_params": [
            "symbol",
            "market",
            "field",
            "operator",
            "threshold",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "W1_WATCH_TIME": {
        "pipeline": ["fetch_quote.py", "compute_event.py"],
        "judge": "judge.py",
        "allowed_params": [
            "symbol",
            "market",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "W5_INDUSTRY_CHAIN": {
        "pipeline": ["fetch_industry.py", "compute_threshold.py"],
        "judge": None,
        "allowed_params": [
            "symbol",
            "symbols",
            "threshold",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "W6_SCHEDULED_REPORT": {
        "pipeline": ["fetch_multi.py", "render_report.py"],
        "judge": None,
        "allowed_params": [
            "symbol",
            "symbols",
            "market",
            "interval",
            "ai_explain_on_fail",
        ],
    },
    "F1_FUND_PREVIEW": {
        "pipeline": [
            "fetch_watchlist_funds.py",
            "fetch_fund_profiles.py",
            "fetch_market_quotes.py",
            "compute_exposure.py",
            "render_report.py",
        ],
        "judge": None,
        "full_holdings": False,
        "allowed_params": [
            "user_id",
            "symbols",
            "full_holdings",
            "weight_mode",
            "weights",
            "skip_session_check",
            "ai_explain_on_fail",
        ],
    },
    "F2_EST_ALERT": {
        "pipeline": ["fetch_estimates.py", "compute_alert.py"],
        "judge": None,
        "allowed_params": [
            "user_id",
            "symbols",
            "port_threshold",
            "fund_threshold",
            "cooldown_minutes",
            "skip_session_check",
            "ai_explain_on_fail",
        ],
    },
    "F3_LOOKTHROUGH": {
        "pipeline": [
            "fetch_watchlist_funds.py",
            "fetch_fund_profiles.py",
            "compute_concentration.py",
            "compute_overlap.py",
            "compute_style_drift.py",
            "render_report.py",
        ],
        "judge": None,
        "full_holdings": True,
        "allowed_params": [
            "user_id",
            "symbols",
            "full_holdings",
            "weight_mode",
            "weights",
            "skip_session_check",
            "ai_explain_on_fail",
        ],
    },
}

FUND_SCRIPT_TYPES = frozenset(
    {"F1_FUND_PREVIEW", "F2_EST_ALERT", "F3_LOOKTHROUGH"}
)

EXTRACT_HINT = (
    "从下列自动化任务信息中抽取监控参数并规划执行期预取数据。只输出一行 JSON（不要 markdown 围栏），字段固定为："
    '{"symbol":"标的代码或null","market":"A|HK|US或null","field":"last",'
    '"operator":"below|above或null","threshold":数字或null,"interval":"周期或null",'
    '"data_plan":{"financials":true/false,"research":true/false,"news":true/false,'
    '"moneyflow":true/false,"kline":{"enabled":true/false,"window":"60d"}}}。'
    "规则：market 按代码推断（A股 .SZ/.SH/6 位=A，港股 .HK/5 位=HK，美股字母=US）；"
    "field 默认 last；「跌破/低于」=below，「涨过/高于」=above；"
    "data_plan 仅按任务内容开启必需类别；定时综合报告默认开启 financials/research/news；"
    "抽不出的参数字段填 null，不要编造 threshold。\n"
)


def _symbols_of(task: Mapping[str, Any]) -> list[str]:
    raw = task.get("symbols")
    if isinstance(raw, list):
        return [str(s).strip() for s in raw if str(s).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return [raw.strip()] if raw.strip() else []
        if isinstance(parsed, list):
            return [str(s).strip() for s in parsed if str(s).strip()]
        if parsed:
            return [str(parsed).strip()]
    return []


def _notify_label(task: Mapping[str, Any]) -> str:
    raw = task.get("notify_channel")
    text = str(raw).strip() if raw is not None else ""
    return text or "未指定"


def _assemble_need(task: Mapping[str, Any]) -> str:
    from .automation_creator import assemble_user_need

    need = assemble_user_need(task)
    channel = _notify_label(task)
    return (
        f"{need}"
        "建议用目标、标的、参数、完成判据简洁说明任务；这些是写作引导，不是格式约束。\n"
        "尽量只保留任务独有的事件、对象、阈值、频率、通知和完成条件。\n"
        "请写明通知渠道：wechat|feishu|dingtalk|email|qq|未指定。\n"
        f"本任务指定通知渠道：{channel}。\n"
    )


def _with_notify(text: str, task: Mapping[str, Any]) -> str:
    body = str(text or "").strip()
    if "通知渠道" in body or "推送渠道" in body:
        return body
    note = f"- **通知渠道**：{_notify_label(task)}"
    marker = "## 汇报指引"
    if marker in body:
        before, after = body.split(marker, 1)
        return before.rstrip() + "\n" + note + "\n\n" + marker + after
    return body.rstrip() + "\n" + note


def _build_started_ref(
    task: Mapping[str, Any], build_started_at: Optional[str] = None
) -> str:
    """取构建开始时间作为计费引用基准；独立调用时用纳秒时间戳兜底。"""
    raw = build_started_at or task.get("build_started_at")
    text = str(raw).strip() if raw is not None else ""
    return text or str(time.time_ns())


def generate_prompt(
    task_row: Mapping[str, Any],
    template_prompt: Optional[str] = None,
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
    return_metadata: bool = False,
) -> str | dict[str, Any]:
    """生成双层 Markdown prompt；可同时返回 Creator 的机读 TaskDraft。"""
    from .automation import render_task_prompt
    from .automation_creator import (
        canonicalize_task_draft,
        compile_task_prompt,
        fallback_task_draft,
        invoke_creator_with_retry,
        wrap_agent_prompt_markdown,
    )
    from .automation_runner import charge_llm_result
    from .creator_observability import record_creator_quality

    hint = (template_prompt or "").strip() or str(
        (task_row or {}).get("template_prompt") or ""
    ).strip()
    if hint:
        text = render_task_prompt(
            str((task_row or {}).get("task_type") or ""),
            name=str((task_row or {}).get("name") or ""),
            description=str((task_row or {}).get("description") or ""),
            symbols=_symbols_of(task_row or {}),
            template=hint,
        )
        text = _with_notify(wrap_agent_prompt_markdown(text, task_row), task_row)
        if return_metadata:
            return {"prompt": text, "task_draft": fallback_task_draft(task_row)}
        return text

    need = _assemble_need(task_row or {})
    uid = user_id if user_id is not None else (task_row or {}).get("user_id")
    request_ref = (
        f"build:{task_row.get('id') or 'unknown'}:"
        f"{_build_started_ref(task_row, build_started_at)}:prompt"
    )
    result = invoke_creator_with_retry(need, user_id=uid)
    if not result.get("ok"):
        record_creator_quality(
            result=result,
            draft=None,
            fallback_hit=False,
            source="build",
            task_id=task_row.get("id"),
            user_id=uid,
            task_type=task_row.get("task_type"),
            request_ref=request_ref,
            outcome="llm_call_failed",
        )
        raise RuntimeError(result.get("error") or "creator 生成 prompt 失败")
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        record_creator_quality(
            result=result,
            draft=None,
            fallback_hit=False,
            source="build",
            task_id=task_row.get("id"),
            user_id=uid,
            task_type=task_row.get("task_type"),
            request_ref=request_ref,
            outcome="empty_output",
        )
        raise RuntimeError("creator 未产出有效 prompt")
    try:
        charge_llm_result(
            user_id if user_id is not None else task_row.get("user_id"),
            result,
            need,
            ref_id=request_ref,
        )
    except Exception:
        logger.exception(
            "charge build prompt points failed task_id=%s user_id=%s",
            task_row.get("id"),
            task_row.get("user_id"),
        )
    draft = canonicalize_task_draft(answer)
    fallback_hit = False
    objective = draft.get("objective") if isinstance(draft, Mapping) else None
    if not isinstance(objective, Mapping) or objective.get("value") is None:
        contract_errors = [
            item
            for item in (draft.get("unresolved") or [])
            if isinstance(item, Mapping) and item.get("field") == "$"
        ]
        draft = fallback_task_draft(task_row)
        fallback_hit = True
        draft["unresolved"] = [
            *contract_errors,
            *list(draft.get("unresolved") or []),
        ][:128]
    record_creator_quality(
        result=result,
        draft=draft,
        fallback_hit=fallback_hit,
        source="build",
        task_id=task_row.get("id"),
        user_id=uid,
        task_type=task_row.get("task_type"),
        request_ref=request_ref,
        outcome="fallback" if fallback_hit else "completed",
    )
    text = _with_notify(compile_task_prompt(draft, task_row), task_row)
    if return_metadata:
        return {"prompt": text, "task_draft": draft}
    return text


def plan_task_package(
    task_row: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    """组装任务包。异常统一捕获为 planned=False；是否 active 由 run_build 按政策决定。"""
    try:
        return _plan_task_package(
            task_row or {}, build_started_at=build_started_at, user_id=user_id
        )
    except Exception as exc:
        logger.warning("plan_task_package failed: %s", exc, exc_info=True)
        return {"planned": False, "reason": str(exc), "package_path": None}


def sync_task_package_symbols(task_id: int, symbols: list[str]) -> bool:
    """Keep a built task package aligned after the user confirms its universe."""
    path = config.tasks_root() / str(int(task_id)) / "task.json"
    if not path.is_file():
        return False
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("task.json 必须是 JSON 对象")
    normalized = [str(item).strip() for item in symbols if str(item).strip()]
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    params = dict(params)
    params["symbols"] = normalized
    payload["params"] = params

    raw_plan = (
        dict(payload.get("data_plan"))
        if isinstance(payload.get("data_plan"), Mapping)
        else {}
    )
    quotes = (
        dict(raw_plan.get("quotes"))
        if isinstance(raw_plan.get("quotes"), Mapping)
        else {}
    )
    quotes["symbols"] = normalized
    raw_plan["quotes"] = quotes
    payload["data_plan"] = normalize_data_plan(
        raw_plan,
        task={**payload, "symbols": normalized},
        params=params,
    )
    universe = (
        dict(payload.get("universe"))
        if isinstance(payload.get("universe"), Mapping)
        else {}
    )
    universe.update({"mode": "snapshot", "symbols": normalized})
    universe.setdefault("filters", {})
    payload["universe"] = universe
    task_draft = payload.get("task_draft")
    if isinstance(task_draft, dict):
        task_draft["universe"] = dict(universe)
        task_draft["data_plan"] = payload["data_plan"]

    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return True


def _unplanned(reason: str) -> dict:
    return {"planned": False, "reason": reason, "package_path": None}


def _package_allowed_params(
    task: Mapping[str, Any],
    spec: Mapping[str, Any],
) -> list[str]:
    from .automation_policy import declared_param_keys

    return sorted(declared_param_keys(task, spec))


def _plan_task_package(
    task: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    task_id = task.get("id")
    if task_id is None or str(task_id).strip() == "":
        return _unplanned("missing_task_id")
    try:
        task_id = int(task_id)
    except (TypeError, ValueError):
        return _unplanned("invalid_task_id")
    dest = config.tasks_root() / str(task_id)
    if dest.exists():
        # 重建只覆盖当前数字 task_id 的目录，不触碰 tasks_root 下其他任务。
        shutil.rmtree(dest)

    task_type = str(task.get("task_type") or "").strip()
    spec = TYPE_SPECS.get(task_type) or {"pipeline": [], "judge": None}

    if task_type in FUND_SCRIPT_TYPES:
        params = _fund_task_params(task, spec, user_id=user_id)
        suggested_data_plan = None
    elif task_type in TYPE_SPECS:
        params, suggested_data_plan = _extract_params_and_data_plan(
            task,
            build_started_at=build_started_at,
            user_id=user_id,
        )
        # UI / @auto 已确认的参数优先于创建期 LLM 抽取，禁止显式值被覆盖。
        params.update(_provided_params(task))
    else:
        params = _provided_params(task)
        suggested_data_plan = None
    data_plan = normalize_data_plan(
        (
            task.get("data_plan")
            if isinstance(task.get("data_plan"), Mapping)
            else suggested_data_plan
        ),
        task=task,
        params=params,
    )

    dest.mkdir(parents=True, exist_ok=False)
    try:
        scripts_dir = dest / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        copied = _copy_scripts(spec["pipeline"], scripts_dir)
        from .automation_policy import TYPE_SPECTRUM

        allowed_params = _package_allowed_params(task, spec)
        pkg = {
            "schema_version": 2,
            "name": str(task.get("name") or "").strip() or "未命名任务",
            "task_type": task_type,
            "prompt_format": "markdown",
            "agent_prompt_markdown": str(task.get("prompt") or "").strip(),
            "run_context": {
                "binding": "per_run",
                "timezone": str(task.get("timezone") or "Asia/Shanghai"),
                "run_date": "{{run_date}}",
                "window_start": "{{window_start}}",
                "window_end": "{{window_end}}",
            },
            "pipeline": list(spec["pipeline"]),
            "data_plan": data_plan,
            "judge": spec.get("judge"),
            "needs_harness": True,
            "harness_role": "executor",
            "retry": 1,
            "params": params,
            "allowed_params": allowed_params,
            "parameter_schema": {"allowed_params": allowed_params},
            "notify": {
                "enabled": True,
                "channel": _notify_label(task),
            },
            "classification": {
                "type": task_type,
                "display_name": (
                    TYPE_SPECTRUM.get(task_type, {}).get("display_name")
                    or task_type
                ),
            },
            "script_sources": {
                name: f"templates/task_scripts/{name}" for name in copied
            },
            "package_version": 2,
        }
        semantic_contract = {
            key: task.get(key)
            for key in (
                "source",
                "template_id",
                "plugin",
                "plan_type",
                "lifecycle_schema_version",
                "completion_policy",
                "conditions",
                "universe",
                "required_dimensions",
                "optional_dimensions",
                "metrics",
                "output_contract",
                "parameter_schema",
            )
            if task.get(key) is not None
        }
        semantic_contract.update(project_execution_profile(task))
        if semantic_contract:
            pkg.update(semantic_contract)
            pkg["task_draft"] = {
                "schema_version": 1,
                **semantic_contract,
                "params": params,
                "data_plan": data_plan,
            }
            pkg["completion_criteria"] = {
                "required_dimensions": semantic_contract.get(
                    "required_dimensions", []
                ),
                "optional_dimensions": semantic_contract.get(
                    "optional_dimensions", []
                ),
                "output_contract": semantic_contract.get("output_contract", {}),
            }
        creator_task_draft = task.get("creator_task_draft")
        if isinstance(creator_task_draft, Mapping):
            pkg["creator_task_draft"] = dict(creator_task_draft)
        if task.get("completion_criteria") and not isinstance(
            task.get("completion_criteria"), Mapping
        ):
            pkg["completion_criteria"] = task.get("completion_criteria")
        if task.get("data_requirements"):
            pkg["data_requirements"] = task.get("data_requirements")
        (dest / "task.json").write_text(
            json.dumps(pkg, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (dest / "README.md").write_text(
            _readme_text(task, pkg, copied), encoding="utf-8"
        )
        _py_compile_package(dest)
        symbol = params.get("symbol")
        if symbol is not None and str(symbol).strip():
            dry = _dry_run_fetches(
                dest,
                spec["pipeline"],
                params,
                task_id,
                data_plan=data_plan,
            )
            if not dry.get("ok"):
                logger.warning(
                    "task package dry-run failed but build continues task_id=%s: %s",
                    task_id,
                    dry.get("error") or "dry-run 失败",
                )
        return {"planned": True, "reason": None, "package_path": str(dest)}
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
def _fund_task_params(
    task: Mapping[str, Any],
    spec: Mapping[str, Any],
    user_id: Optional[int] = None,
) -> dict:
    """F1/F2/F3：用户参数优先，仅补脚本运行所需的默认值。"""
    uid = user_id if user_id is not None else task.get("user_id")
    try:
        uid = int(uid) if uid is not None and str(uid).strip() != "" else None
    except (TypeError, ValueError):
        uid = None
    params = _provided_params(task)
    params.setdefault("user_id", uid)
    params.setdefault("port_threshold", 1.5)
    params.setdefault("fund_threshold", 2.0)
    params.setdefault("cooldown_minutes", 120)
    params.setdefault("full_holdings", bool(spec.get("full_holdings")))
    params.setdefault("weight_mode", "equal")
    if params.get("user_id") is not None:
        try:
            params["user_id"] = int(params["user_id"])
        except (TypeError, ValueError):
            pass
    return params


def _provided_params(task: Mapping[str, Any]) -> dict:
    """读取用户显式 params；无/非法值按空参数处理，不阻断构建。"""
    raw = task.get("params")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    return dict(raw) if isinstance(raw, dict) else {}


def _extract_params(
    task: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    params, _data_plan = _extract_params_and_data_plan(
        task,
        build_started_at=build_started_at,
        user_id=user_id,
    )
    return params


def _extract_params_and_data_plan(
    task: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> tuple[dict, dict | None]:
    from .automation_runner import charge_llm_result, invoke_agent

    payload = {
        "name": task.get("name"),
        "description": task.get("description"),
        "task_type": task.get("task_type"),
        "symbols": _symbols_of(task),
        "prompt": (task.get("prompt") or "")[:2000],
        "schedule_value": task.get("schedule_value"),
    }
    ask = EXTRACT_HINT + json.dumps(payload, ensure_ascii=False)
    uid = user_id if user_id is not None else task.get("user_id")
    result = invoke_agent(ask, role="creator", user_id=uid)
    raw = ""
    if result.get("ok"):
        raw = str(result.get("answer") or "")
        if raw:
            try:
                charge_llm_result(
                    user_id if user_id is not None else task.get("user_id"),
                    result,
                    ask,
                    ref_id=(
                        f"build:{task.get('id') or 'unknown'}:"
                        f"{_build_started_ref(task, build_started_at)}:params"
                    ),
                )
            except Exception:
                logger.exception(
                    "charge build params points failed task_id=%s user_id=%s",
                    task.get("id"),
                    task.get("user_id"),
                )
    parsed = _parse_params_json(raw)
    if parsed is None:
        return {}, None
    suggested = parsed.get("data_plan")
    return (
        _normalize_params(parsed, task),
        dict(suggested) if isinstance(suggested, Mapping) else None,
    )


def _parse_params_json(text: str) -> Optional[dict]:
    if not text:
        return None
    blob = text.strip()
    if blob.startswith("```"):
        lines = blob.splitlines()
        inner = [ln for ln in lines[1:] if not ln.strip().startswith("```")]
        blob = "\n".join(inner).strip()
    for candidate in (blob, *_json_objects(blob)):
        try:
            obj = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _json_objects(text: str) -> list[str]:
    out: list[str] = []
    start = text.find("{")
    while start >= 0:
        depth = 0
        for i, ch in enumerate(text[start:], start):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    out.append(text[start : i + 1])
                    start = text.find("{", i + 1)
                    break
        else:
            break
    return out


def infer_market(symbol: str) -> str:
    s = (symbol or "").strip()
    low = s.lower()
    upper = s.upper()
    if low.startswith("hk") or upper.endswith(".HK"):
        return "HK"
    if upper.endswith((".SZ", ".SH", ".BJ")) or low.startswith(("sh", "sz", "bj")):
        return "A"
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 5 or (len(digits) == 5 and upper.endswith(".HK")):
        return "HK"
    if len(digits) == 6:
        return "A"
    letters = "".join(ch for ch in s if ch.isalpha())
    if letters and not digits:
        return "US"
    if letters and low.startswith("us"):
        return "US"
    if letters:
        return "US"
    return "A"


def _normalize_params(raw: Mapping[str, Any], task: Mapping[str, Any]) -> dict:
    symbol = raw.get("symbol")
    if symbol is None or not str(symbol).strip():
        symbols = _symbols_of(task)
        symbol = symbols[0] if symbols else None
    symbol = str(symbol).strip() if symbol is not None and str(symbol).strip() else None
    market = raw.get("market")
    if (market is None or not str(market).strip()) and symbol:
        market = infer_market(symbol)
    market = (
        str(market).strip().upper()
        if market is not None and str(market).strip()
        else None
    )
    if market in {"CN", "INDEX"}:
        market = "A"
    field = str(raw.get("field") or "last").strip() or "last"
    operator = raw.get("operator")
    operator = (
        str(operator).strip().lower()
        if operator is not None and str(operator).strip()
        else "below"
    )
    if operator in {"lt", "<"}:
        operator = "below"
    if operator in {"gt", ">"}:
        operator = "above"
    threshold = raw.get("threshold")
    if threshold is not None and threshold != "":
        try:
            threshold = float(threshold)
        except (TypeError, ValueError):
            threshold = None
    else:
        threshold = None
    interval = raw.get("interval")
    if interval is None or not str(interval).strip():
        interval = task.get("schedule_value")
    interval = (
        str(interval).strip()
        if interval is not None and str(interval).strip()
        else None
    )
    symbols = _symbols_of(task)
    if symbol and symbol not in symbols:
        symbols = [symbol] + [s for s in symbols if s != symbol]
    params: dict[str, Any] = {
        "symbol": symbol,
        "market": market,
        "field": field,
        "operator": operator,
        "threshold": threshold,
        "interval": interval,
    }
    if symbols:
        params["symbols"] = symbols
    for key in ("trigger_words", "window_start", "window_end", "event"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or value.strip()):
            params[key] = value
    if "trigger_words" not in params:
        words = _scan_trigger_words(
            " ".join(
                [
                    str(task.get("name") or ""),
                    str(task.get("description") or ""),
                    str(task.get("prompt") or ""),
                ]
            )
        )
        if words:
            params["trigger_words"] = words
    return params


_TRIGGER_LEXICON = (
    "财报",
    "年报",
    "季报",
    "业绩",
    "发布会",
    "新品",
    "上市",
    "停牌",
    "复牌",
    "分红",
    "解禁",
    "回购",
    "增持",
    "减持",
)


def _scan_trigger_words(text: str) -> list[str]:
    return [w for w in _TRIGGER_LEXICON if w in (text or "")]


def _copy_scripts(pipeline: list[str], dest: Path) -> list[str]:
    copied: list[str] = []
    need_common = False
    for name in pipeline:
        src = TEMPLATE_DIR / Path(name).name
        if not src.is_file():
            raise FileNotFoundError(f"missing_template:{src.name}")
        target = dest / src.name
        shutil.copy2(src, target)
        copied.append(src.name)
        body = target.read_text(encoding="utf-8")
        if "import _common" in body or "from _common" in body:
            need_common = True
    common = TEMPLATE_DIR / "_common.py"
    if need_common and common.is_file():
        shutil.copy2(common, dest / "_common.py")
        copied.append("_common.py")
    return copied


def _readme_text(task: Mapping[str, Any], pkg: dict, copied: list[str]) -> str:
    name = pkg.get("name") or task.get("name") or "任务"
    pipeline = " → ".join(pkg.get("pipeline") or [])
    params = json.dumps(pkg.get("params") or {}, ensure_ascii=False, indent=2)
    data_plan = json.dumps(pkg.get("data_plan") or {}, ensure_ascii=False, indent=2)
    files = ", ".join(copied)
    return (
        f"# {name}\n\n"
        f"- task_type: `{task.get('task_type')}`\n"
        f"- pipeline: `{pipeline}`\n"
        f"- needs_harness: `{pkg.get('needs_harness')}`\n"
        f"- scripts: {files}\n\n"
        f"## params\n\n```json\n{params}\n```\n\n"
        f"## data_plan\n\n```json\n{data_plan}\n```\n"
    )


def _py_compile_package(dest: Path) -> None:
    scripts = dest / "scripts"
    if not scripts.is_dir():
        return
    for path in sorted(scripts.glob("*.py")):
        py_compile.compile(str(path), doraise=True)


def _dry_run_fetches(
    dest: Path,
    pipeline: list[str],
    params: dict,
    task_id: Any,
    *,
    data_plan: Mapping[str, Any] | None = None,
) -> dict:
    scripts_dir = dest / "scripts"
    for name in pipeline:
        if not str(name).startswith("fetch_"):
            continue
        script = scripts_dir / Path(name).name
        if not script.is_file():
            script = TEMPLATE_DIR / Path(name).name
        result = _dry_run_fetch(script, params, task_id, data_plan=data_plan)
        if not result.get("ok"):
            return result
    return {"ok": True}


def _dry_run_fetch(
    script_path: Path | str,
    params: dict,
    task_id: Any,
    *,
    data_plan: Mapping[str, Any] | None = None,
) -> dict:
    """试跑 fetch 脚本（真实数据源，无副作用）。失败返回 {ok:False,error}。"""
    today = datetime.now(display_timezone()).strftime("%Y-%m-%d")
    env = os.environ.copy()
    service = str(config.SERVICE_DIR)
    app_dir = str(config.SERVICE_DIR / "app")
    env["PYTHONPATH"] = os.pathsep.join(
        [service, app_dir, env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    env["MYFUND_TASK_PARAMS"] = json.dumps(params, ensure_ascii=False)
    env["MYFUND_DATA_PLAN"] = json.dumps(data_plan or {}, ensure_ascii=False)
    argv = [
        sys.executable,
        str(script_path),
        "--task-id",
        str(task_id),
        "--date",
        today,
        "--dry-run",
    ]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "dry-run 超时"}
    except Exception as exc:
        return {"ok": False, "error": f"dry-run 异常: {exc}"}
    line = ""
    for raw in reversed((proc.stdout or "").splitlines()):
        if raw.strip().startswith("{"):
            line = raw.strip()
            break
    parsed: Optional[dict] = None
    if line:
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                parsed = obj
        except (ValueError, TypeError):
            parsed = None
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or (parsed or {}).get("error") or f"exit={proc.returncode}"
        return {"ok": False, "error": str(err)}
    if parsed is None:
        return {"ok": False, "error": "dry-run 无效 JSON"}
    if not parsed.get("ok"):
        return {"ok": False, "error": str(parsed.get("error") or "dry-run 失败")}
    return {"ok": True}
