# -*- coding: utf-8 -*-
"""Creator 规划：生成四段式 prompt + 按模板组装任务包。

供另一 lane 的 run_build 调用。接口稳定：
- generate_prompt(task_row) -> str          # 失败抛异常
- plan_task_package(task_row) -> dict       # 永不抛；{planned, reason, package_path}
  有 TYPE_SPECS 的类型 planned=False 时 run_build 不得 active。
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

logger = logging.getLogger(__name__)

TEMPLATE_DIR = config.SERVICE_DIR / "templates" / "task_scripts"

HARNESS_ONLY_TYPES = frozenset({"W2_WATCH_REASON", "W4_PORTFOLIO_REVIEW"})

TYPE_SPECS: dict[str, dict[str, Any]] = {
    "W3_CONDITION": {
        "pipeline": ["fetch_quote.py", "compute_threshold.py"],
        "judge": None,
        "needs_harness": False,
        "require": ("symbol", "threshold"),
    },
    "W1_WATCH_TIME": {
        "pipeline": ["fetch_quote.py", "compute_event.py"],
        "judge": "judge.py",
        "needs_harness": True,
        "require": ("symbol",),
    },
    "W5_INDUSTRY_CHAIN": {
        "pipeline": ["fetch_industry.py", "compute_threshold.py"],
        "judge": None,
        "needs_harness": False,
        "require": ("symbol",),
    },
    "W6_SCHEDULED_REPORT": {
        "pipeline": ["fetch_multi.py", "render_report.py"],
        "judge": None,
        "needs_harness": True,
        "require": ("symbol",),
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
        "needs_harness": True,
        "require": ("user_id",),
        "timeout_sec": 180,
        "full_holdings": False,
    },
    "F2_EST_ALERT": {
        "pipeline": ["fetch_estimates.py", "compute_alert.py"],
        "judge": None,
        "needs_harness": True,
        "require": ("user_id",),
        "timeout_sec": 90,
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
        "needs_harness": True,
        "require": ("user_id",),
        "timeout_sec": 180,
        "full_holdings": True,
    },
}

FUND_SCRIPT_TYPES = frozenset(
    {"F1_FUND_PREVIEW", "F2_EST_ALERT", "F3_LOOKTHROUGH"}
)

FOUR_HEADINGS = ("## 目标", "## 任务内容", "## 自检方式", "## 输出约束")

EXTRACT_HINT = (
    "从下列自动化任务信息中抽取监控参数。只输出一行 JSON（不要 markdown 围栏），字段固定为："
    '{"symbol":"标的代码或null","market":"A|HK|US或null","field":"last",'
    '"operator":"below|above或null","threshold":数字或null,"interval":"周期或null"}。'
    "规则：market 按代码推断（A股 .SZ/.SH/6 位=A，港股 .HK/5 位=HK，美股字母=US）；"
    "field 默认 last；「跌破/低于」=below，「涨过/高于」=above；"
    "抽不出的字段填 null，不要编造 threshold。\n"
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
        "输出必须是四段式 Markdown：## 目标 / ## 任务内容 / ## 自检方式 / ## 输出约束。\n"
        "任务内容聚焦规则与信号判断，信任 fin-data / 调度器数据，不得要求执行 agent 手工验算行情或逐日加总。\n"
        "在「输出约束」中写明通知渠道提示，格式：「通知渠道：wechat|feishu|dingtalk|email|qq|未指定」。\n"
        f"本任务指定通知渠道：{channel}。\n"
    )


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
) -> str:
    """生成四段式 prompt。template_prompt 非空则渲染模板、不调 LLM。失败抛异常。"""
    from .automation import render_task_prompt
    from .automation_creator import extract_four_sections
    from .automation_runner import charge_llm_result, invoke_agent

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
        if "通知渠道" not in text and "推送渠道" not in text:
            text = text.rstrip() + f"\n- 通知渠道：{_notify_label(task_row)}\n"
        return text

    need = _assemble_need(task_row or {})
    uid = user_id if user_id is not None else (task_row or {}).get("user_id")
    result = invoke_agent(need, backend="flash", role="creator", user_id=uid)
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "creator 生成 prompt 失败")
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("creator 未产出有效 prompt")
    try:
        charge_llm_result(
            user_id if user_id is not None else task_row.get("user_id"),
            result,
            need,
            ref_id=(
                f"build:{task_row.get('id') or 'unknown'}:"
                f"{_build_started_ref(task_row, build_started_at)}:prompt"
            ),
        )
    except Exception:
        logger.exception(
            "charge build prompt points failed task_id=%s user_id=%s",
            task_row.get("id"),
            task_row.get("user_id"),
        )
    text = extract_four_sections(answer) or answer.strip()
    has_hashes = all(h in text for h in FOUR_HEADINGS)
    has_titles = all(h[3:] in text for h in FOUR_HEADINGS)
    if not (has_hashes or has_titles):
        logger.warning(
            "creator 输出缺少四段标题，降级本地模板 task_id=%s",
            (task_row or {}).get("id"),
        )
        text = render_task_prompt(
            str((task_row or {}).get("task_type") or ""),
            name=str((task_row or {}).get("name") or ""),
            description=str((task_row or {}).get("description") or ""),
            symbols=_symbols_of(task_row or {}),
        )
        if not (text and text.strip()):
            raise RuntimeError("creator 输出缺少四段标题")
    if "通知渠道" not in text and "推送渠道" not in text:
        text = text.rstrip() + f"\n- 通知渠道：{_notify_label(task_row)}\n"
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


def _unplanned(reason: str) -> dict:
    return {"planned": False, "reason": reason, "package_path": None}


def _plan_task_package(
    task: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    task_id = task.get("id")
    if task_id is None or str(task_id).strip() == "":
        return _unplanned("missing_task_id")
    dest = config.tasks_root() / str(task_id)
    if dest.exists():
        return _unplanned("exists")

    task_type = str(task.get("task_type") or "").strip()
    if task_type in HARNESS_ONLY_TYPES:
        return _unplanned("harness")
    spec = TYPE_SPECS.get(task_type)
    if spec is None:
        return _unplanned("no_template")

    if task_type in FUND_SCRIPT_TYPES:
        params = _fund_task_params(task, spec, user_id=user_id)
    else:
        params = _extract_params(
            task,
            build_started_at=build_started_at,
            user_id=user_id,
        )
    missing = [k for k in spec["require"] if not _has_value(params.get(k))]
    if missing:
        return _unplanned("missing_params:" + ",".join(missing))

    dest.mkdir(parents=True, exist_ok=False)
    try:
        scripts_dir = dest / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        copied = _copy_scripts(spec["pipeline"], scripts_dir)
        from .automation_policy import spectrum_for_type

        pkg = {
            "name": str(task.get("name") or "").strip() or "未命名任务",
            "pipeline": list(spec["pipeline"]),
            "judge": spec.get("judge"),
            "needs_harness": bool(spec.get("needs_harness")),
            "harness_role": "executor",
            "timeout_sec": int(spec.get("timeout_sec") or 60),
            "retry": 1,
            "on_no_trigger": "silent",
            "params": params,
            "spectrum": spectrum_for_type(task_type),
            "package_version": 1,
        }
        (dest / "task.json").write_text(
            json.dumps(pkg, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (dest / "README.md").write_text(
            _readme_text(task, pkg, copied), encoding="utf-8"
        )
        _py_compile_package(dest)
        if _has_value(params.get("symbol")):
            dry = _dry_run_fetches(dest, spec["pipeline"], params, task_id)
            if not dry.get("ok"):
                raise RuntimeError(dry.get("error") or "dry-run 失败")
        return {"planned": True, "reason": None, "package_path": str(dest)}
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


def _fund_task_params(
    task: Mapping[str, Any],
    spec: Mapping[str, Any],
    user_id: Optional[int] = None,
) -> dict:
    """F1/F2/F3：复制预置脚本并注入 user_id，不走 creator LLM 抽参。"""
    uid = user_id if user_id is not None else task.get("user_id")
    try:
        uid = int(uid) if uid is not None and str(uid).strip() != "" else None
    except (TypeError, ValueError):
        uid = None
    params: dict[str, Any] = {
        "user_id": uid,
        "port_threshold": 1.5,
        "fund_threshold": 2.0,
        "cooldown_minutes": 120,
        "full_holdings": bool(spec.get("full_holdings")),
        "weight_mode": "equal",
    }
    raw = task.get("params")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    if isinstance(raw, dict):
        for key in (
            "port_threshold",
            "fund_threshold",
            "cooldown_minutes",
            "weights",
            "full_holdings",
            "skip_session_check",
        ):
            if key in raw:
                params[key] = raw[key]
        if raw.get("user_id") is not None:
            try:
                params["user_id"] = int(raw["user_id"])
            except (TypeError, ValueError):
                pass
    return params


def _extract_params(
    task: Mapping[str, Any],
    build_started_at: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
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
    result = invoke_agent(ask, backend="flash", role="creator", user_id=uid)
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
        return {}
    return _normalize_params(parsed, task)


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
    if not _has_value(symbol):
        symbols = _symbols_of(task)
        symbol = symbols[0] if symbols else None
    symbol = str(symbol).strip() if _has_value(symbol) else None
    market = raw.get("market")
    if not _has_value(market) and symbol:
        market = infer_market(symbol)
    market = str(market).strip().upper() if _has_value(market) else None
    if market in {"CN", "INDEX"}:
        market = "A"
    field = str(raw.get("field") or "last").strip() or "last"
    operator = raw.get("operator")
    operator = str(operator).strip().lower() if _has_value(operator) else "below"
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
    if not _has_value(interval):
        interval = task.get("schedule_value")
    interval = str(interval).strip() if _has_value(interval) else None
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
        if _has_value(raw.get(key)):
            params[key] = raw[key]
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
    files = ", ".join(copied)
    return (
        f"# {name}\n\n"
        f"- task_type: `{task.get('task_type')}`\n"
        f"- pipeline: `{pipeline}`\n"
        f"- needs_harness: `{pkg.get('needs_harness')}`\n"
        f"- scripts: {files}\n\n"
        f"## params\n\n```json\n{params}\n```\n"
    )


def _py_compile_package(dest: Path) -> None:
    scripts = dest / "scripts"
    if not scripts.is_dir():
        return
    for path in sorted(scripts.glob("*.py")):
        py_compile.compile(str(path), doraise=True)


def _dry_run_fetches(
    dest: Path, pipeline: list[str], params: dict, task_id: Any
) -> dict:
    scripts_dir = dest / "scripts"
    for name in pipeline:
        if not str(name).startswith("fetch_"):
            continue
        script = scripts_dir / Path(name).name
        if not script.is_file():
            script = TEMPLATE_DIR / Path(name).name
        result = _dry_run_fetch(script, params, task_id)
        if not result.get("ok"):
            return result
    return {"ok": True}


def _dry_run_fetch(script_path: Path | str, params: dict, task_id: Any) -> dict:
    """试跑 fetch 脚本（真实数据源，无副作用）。失败返回 {ok:False,error}。"""
    today = datetime.now().strftime("%Y-%m-%d")
    env = os.environ.copy()
    service = str(config.SERVICE_DIR)
    app_dir = str(config.SERVICE_DIR / "app")
    env["PYTHONPATH"] = os.pathsep.join(
        [service, app_dir, env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    env["MYFUND_TASK_PARAMS"] = json.dumps(params, ensure_ascii=False)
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
