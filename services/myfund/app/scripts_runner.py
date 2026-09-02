# -*- coding: utf-8 -*-
# pylint: disable=missing-function-docstring,too-many-locals,broad-exception-caught
# pylint: disable=import-outside-toplevel
"""任务脚本化通用调度：读 task.json → 跑 pipeline → 按命中/harness 决策。

脚本协议：`python script.py --task-id N --date YYYY-MM-DD`，stdout 一行 JSON
`{ok, data|error}`，stderr 为日志。不持有并发锁（由 run_automation_task 外层持有）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import config
from .artifacts import write_artifact

logger = logging.getLogger(__name__)

# 管道脚本超时：统一执行侧配置，不随构建物（task.json）固化。
# 与 model 表 timeout_sec（300）对齐，避免任务级 60s 旧默认截断长报告管线。
DEFAULT_TIMEOUT_SEC = 300
DEFAULT_RETRY = 1
FALLBACK_QUOTE_TIMEOUT_SEC = 8
SNAPSHOT_HINT_PREFIX = "已提供数据快照(JSON)："
SNAPSHOT_HINT_SUFFIX = (
    "以快照为主；快照缺少或策略仍需要的字段再用只读工具补取，便于分析。"
    "不要重复拉取快照已有的同类数据"
)
# 数据阶段：脚本名含这些关键词则允许行情备用源降级
_DATA_STAGE_KEYWORDS = ("fetch", "quote", "market", "data", "snapshot")
_TENCENT_QT_URL = "https://qt.gtimg.cn/q="
_QT_LINE_RE = re.compile(r'v_([^=\s]+)="([^"]*)"')
# task.json args.env 不得覆盖解释器/动态链接搜索路径。
_BLOCKED_SCRIPT_ENV = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
    }
)


def _sanitize_script_env(extra_env: dict[str, str]) -> dict[str, str]:
    """丢掉会改写解释器/加载路径的键，其余透传给脚本子进程。"""
    return {
        str(key): str(value)
        for key, value in extra_env.items()
        if str(key).upper() not in _BLOCKED_SCRIPT_ENV
    }


def tasks_root() -> Path:
    return Path(os.getenv("MYFUND_TASKS_ROOT", str(config.SERVICE_DIR / "data" / "tasks")))


def template_scripts_dir() -> Path:
    return Path(
        os.getenv(
            "MYFUND_TASK_TEMPLATES",
            str(config.SERVICE_DIR / "templates" / "task_scripts"),
        )
    )


def load_task_package(task_id) -> Optional[dict]:
    """读 data/tasks/{id}/task.json；不存在或无法解析返回 None。"""
    path = tasks_root() / str(task_id) / "task.json"
    if not path.is_file():
        return None
    try:
        pkg = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, TypeError, OSError):
        return None
    if not isinstance(pkg, dict):
        return None
    pkg["_dir"] = str(path.parent)
    pkg["_id"] = task_id
    return pkg


def resolve_script(pkg: dict, stage: str) -> Path:
    name = Path(str(stage or "")).name
    if not name or name in {".", ".."}:
        return Path(str(pkg.get("_dir") or ".")) / "scripts" / "_missing.py"
    pkg_dir = Path(str(pkg.get("_dir") or tasks_root() / str(pkg.get("_id") or "")))
    cand = pkg_dir / "scripts" / name
    if cand.is_file():
        return cand
    tmpl = template_scripts_dir() / name
    if tmpl.is_file():
        return tmpl
    return cand


def _parse_script_json(stdout: str) -> Optional[dict]:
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
        # timeout 统一执行侧 DEFAULT_TIMEOUT_SEC，不读构建物 args 里的固化值
        retry = int(args.get("retry") if args.get("retry") is not None else retry)
        env = args.get("env") or {}
        if isinstance(env, dict):
            extra_env = {str(k): str(v) for k, v in env.items()}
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
    argv, timeout_sec, retry, extra_env = _script_argv(script_path, args)
    env = os.environ.copy()
    env.update(_sanitize_script_env(extra_env))
    service = str(config.SERVICE_DIR)
    app_dir = str(config.SERVICE_DIR / "app")
    # 固定服务 PYTHONPATH，禁止 task.json env 覆盖。
    env["PYTHONPATH"] = os.pathsep.join([service, app_dir])

    attempts = 1 + max(0, int(retry))
    last_error = "脚本失败"
    for _ in range(attempts):
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            last_error = f"脚本超时（{timeout_sec}s）"
            logger.warning("run_script timeout path=%s timeout=%s", script_path, timeout_sec)
            continue
        except Exception as exc:
            last_error = f"脚本异常: {exc}"
            logger.exception("run_script exception path=%s", script_path)
            continue

        stderr = (proc.stderr or "").strip()
        if stderr:
            logger.info("script stderr path=%s\n%s", script_path, stderr)

        if proc.returncode != 0:
            last_error = stderr or (proc.stdout or "").strip() or f"exit={proc.returncode}"
            continue

        parsed = _parse_script_json(proc.stdout or "")
        if parsed is None:
            last_error = "无效 JSON"
            continue
        if not parsed.get("ok"):
            last_error = str(parsed.get("error") or "脚本返回失败")
            continue
        data = parsed.get("data")
        if data is None:
            data = {k: v for k, v in parsed.items() if k not in ("ok", "error")}
        return {"ok": True, "data": data}

    return {"ok": False, "error": last_error}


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


def _guess_quote_market(symbol: str, market: Optional[str]) -> str:
    """优先用 market 参数，否则按代码形态猜 A / HK / US。"""
    raw = (market or "").strip().upper()
    alias = {"HK": "HK", "HKG": "HK", "US": "US", "USA": "US",
             "A": "A", "CN": "A", "ASHARE": "A", "CN-A": "A"}
    if raw in alias:
        return alias[raw]
    s = (symbol or "").strip()
    low = s.lower()
    guessed = "A"
    if low.startswith("hk") or low.endswith(".hk"):
        guessed = "HK"
    elif low.startswith("us") and len(low) > 2:
        guessed = "US"
    else:
        body = s.split(".", 1)[0]
        letters = "".join(ch for ch in body if ch.isalpha())
        digits = "".join(ch for ch in body if ch.isdigit())
        if letters and not digits:
            guessed = "US"
        elif len(digits) in (4, 5) and not letters:
            guessed = "HK"
    return guessed


def _a_share_qt_code(body: str) -> str:
    """6 位 A 股数字码 → sh/sz/bj 前缀。"""
    digits = "".join(ch for ch in body if ch.isdigit())
    if len(digits) >= 6:
        digits = digits[-6:]
    elif digits:
        digits = digits.zfill(6)
    else:
        return ""
    if digits[0] in "569":
        return f"sh{digits}"
    if digits[0] in "48":
        return f"bj{digits}"
    return f"sz{digits}"


def _prefixed_qt_code(symbol: str) -> str:
    """已带 sh/sz/bj/hk/us 前缀则规范化后返回，否则空串。"""
    s = (symbol or "").strip()
    low = s.lower()
    if low.startswith(("sh", "sz", "bj")):
        return low
    if low.startswith("hk"):
        digits = "".join(ch for ch in low[2:] if ch.isdigit())
        return f"hk{digits.zfill(5)}" if digits else low
    if low.startswith("us") and len(s) > 2:
        return "us" + s[2:]
    return ""


def _tencent_qt_code(symbol: str, market: Optional[str]) -> str:
    """腾讯 qt 前缀：A 股 sh/sz（北交 bj）、港股 hk、美股 us。"""
    s = (symbol or "").strip()
    if not s:
        return ""
    prefixed = _prefixed_qt_code(s)
    if prefixed:
        return prefixed
    mkt = _guess_quote_market(s, market)
    body = s.split(".", 1)[0]
    if mkt == "HK":
        digits = "".join(ch for ch in body if ch.isdigit())
        return f"hk{digits.zfill(5)}" if digits else ""
    if mkt == "US":
        ticker = body[2:] if body.lower().startswith("us") else body
        return f"us{ticker}"
    return _a_share_qt_code(body)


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


def _fetch_fallback_quotes(symbols: list, market: Optional[str]) -> dict:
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
        text = raw.decode("gbk", errors="replace") if isinstance(raw, bytes) else str(raw)
    except Exception as exc:
        logger.warning("fallback quotes failed url=%s err=%s", url, exc)
        return {}
    parsed = _parse_tencent_qt_body(text, code_to_symbol)
    if not parsed:
        logger.warning("fallback quotes empty parse url=%s", url)
    return parsed


def _snapshot_hint(snapshot: dict) -> str:
    blob = json.dumps(_trim_snapshot_for_llm(snapshot), ensure_ascii=False)
    return f"{SNAPSHOT_HINT_PREFIX}{blob}，{SNAPSHOT_HINT_SUFFIX}"


def _executor_allowlist(pkg: Optional[dict], task: Optional[dict]) -> list:
    from .automation_policy import executor_tools_for, resolve_spectrum

    spec = resolve_spectrum(pkg, task)
    return executor_tools_for(has_snapshot=True, fetch=spec.get("fetch"))


# 全持仓明细动辄上百条，直接注入会撑爆 executor 上下文、触发输出截断
# （finish=length + content 空 → 「无 answer」误判失败）。LLM 只看聚合结果
# 与前十大即可；明细由 compute_* 阶段消化，不需再传给模型。
_SNAPSHOT_HOLDINGS_KEEP = 20


def _trim_snapshot_for_llm(snapshot: dict) -> dict:
    """裁剪快照再注入 LLM：funds[].holdings 截断至前 N 条，其余原样。"""
    if not isinstance(snapshot, dict):
        return snapshot
    funds = snapshot.get("funds")
    if not isinstance(funds, list):
        return snapshot
    trimmed = []
    for fund in funds:
        if not isinstance(fund, dict):
            trimmed.append(fund)
            continue
        item = dict(fund)
        holdings = item.get("holdings")
        if isinstance(holdings, list) and len(holdings) > _SNAPSHOT_HOLDINGS_KEEP:
            item["holdings"] = holdings[:_SNAPSHOT_HOLDINGS_KEEP]
            item["holdings_trimmed"] = len(holdings)
        trimmed.append(item)
    out = dict(snapshot)
    out["funds"] = trimmed
    return out


def _parse_judge_hit(answer: str) -> Optional[bool]:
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
    if isinstance(parsed, dict) and "hit" in parsed:
        return bool(parsed.get("hit"))
    return None


def _render_template(task: dict, pkg: dict, snapshot: dict) -> str:
    name = (task.get("name") or "任务").strip() or "任务"
    detail = snapshot.get("detail") or "硬条件已命中"
    snap_json = json.dumps(snapshot, ensure_ascii=False, indent=2)
    tpl = (pkg.get("output_template") or "").strip()
    if tpl:
        mapping = {
            "task_name": name,
            "detail": detail,
            "snapshot_json": snap_json,
            **{k: v for k, v in snapshot.items() if isinstance(k, str)},
        }
        try:
            return tpl.format(**mapping)
        except (KeyError, ValueError, IndexError):
            pass
    return (
        f"# {name}\n\n"
        f"## 结论\n\n{detail}\n\n"
        f"硬条件已命中，本任务 `needs_harness=false`，由脚本快照直接拼装输出。\n\n"
        f"## 快照\n\n```json\n{snap_json}\n```\n"
    )


def _is_hard_condition(pkg: dict) -> bool:
    return not bool(pkg.get("needs_harness"))


def _read_last_output_text(pkg_dir: str) -> str:
    """读 .last_output.json 原文；缺失或读失败返回空串。"""
    if not pkg_dir:
        return ""
    path = Path(pkg_dir) / ".last_output.json"
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _compose_script_error_prompt(  # pylint: disable=import-outside-toplevel
    task: dict,
    extra_prompt: Optional[str],
    stage: str,
    error: str,
    snapshot_text: str,
) -> str:
    """compose_final_prompt + 调度器脚本执行错误说明（stage / error / 快照）。"""
    from .automation_runner import compose_final_prompt

    prompt = compose_final_prompt(task)
    extra = (extra_prompt or "").strip()
    if extra:
        prompt = f"{prompt}\n\n{extra}"
    snap = (snapshot_text or "").strip() or "{}"
    return (
        f"{prompt}\n\n"
        "## 调度器脚本执行错误说明\n"
        f"- stage: {stage}\n"
        f"- error: {error}\n"
        f"- 快照:\n{snap}"
    )


def _run_executor_after_script_error(  # pylint: disable=too-many-arguments,too-many-locals,import-outside-toplevel
    *,
    task: dict,
    extra_prompt: Optional[str],
    pkg: dict,
    pkg_dir: str,
    snapshot: dict,
    stage: str,
    error: str,
    uid: int,
) -> dict:
    """脚本失败后走 executor：成功返回 {ok, content, result, prompt}，失败返回 {ok, error}。"""
    from .automation_runner import _is_valid_output, _summarize_error, invoke_agent

    snapshot_text = _read_last_output_text(pkg_dir)
    if not snapshot_text:
        snapshot_text = json.dumps(
            {**snapshot, "error": error, "stage": stage},
            ensure_ascii=False,
            indent=2,
        )
    prompt = _compose_script_error_prompt(
        task, extra_prompt, stage, error, snapshot_text
    )
    role = str(pkg.get("harness_role") or "executor")
    result = invoke_agent(
        prompt,
        backend="flash",
        role=role,
        user_id=uid,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if not (result.get("ok") and result.get("answer")):
        return {
            "ok": False,
            "error": _summarize_error(str(result.get("error") or "无 answer")),
            "result": result,
        }
    content = str(result["answer"])
    if not _is_valid_output(content):
        return {
            "ok": False,
            "error": "执行未产出有效结论（数据链路超时或输出为过程占位说明），本次不推送成功摘要",
            "result": result,
        }
    return {"ok": True, "content": content, "result": result, "prompt": prompt}


def _compose_judge_error_prompt(
    task: dict,
    extra_prompt: Optional[str],
    judge_error: str,
    judge_raw: str,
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
        f"- 判定原文:\n{raw}"
    )


def _run_executor_after_judge_error(  # pylint: disable=too-many-arguments
    *,
    task: dict,
    extra_prompt: Optional[str],
    pkg: dict,
    snapshot: dict,
    judge_error: str,
    judge_raw: str,
    uid: int,
) -> dict:
    """judge 失败后走 executor：成功返回 {ok, content, result, prompt}。"""
    from .automation_runner import _is_valid_output, _summarize_error, invoke_agent

    prompt = _compose_judge_error_prompt(task, extra_prompt, judge_error, judge_raw)
    if snapshot:
        prompt = f"{prompt}\n\n{_snapshot_hint(snapshot)}"
    role = str(pkg.get("harness_role") or "executor")
    result = invoke_agent(
        prompt,
        backend="flash",
        role=role,
        user_id=uid,
        tools_allowlist=_executor_allowlist(pkg, task),
    )
    if not (result.get("ok") and result.get("answer")):
        return {
            "ok": False,
            "error": _summarize_error(str(result.get("error") or "无 answer")),
            "result": result,
        }
    content = str(result["answer"])
    if not _is_valid_output(content):
        return {
            "ok": False,
            "error": "执行未产出有效结论（数据链路超时或输出为过程占位说明），本次不推送成功摘要",
            "result": result,
        }
    return {"ok": True, "content": content, "result": result, "prompt": prompt}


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
        "app",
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


def _pick_script_to_fix(pkg: dict) -> Optional[Path]:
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


def _parse_fix_payload(text: str) -> Optional[dict]:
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
    from .automation_policy import sanitize_fix_params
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
    allowed = _allowed_template_scripts()
    prompt = (
        "你是任务参数修复器。根据调度器预警调整 task.json，"
        "只输出一行 JSON，不要 Markdown 围栏，不要 Python 源码。\n"
        '格式：{"params":{"symbol":"...","threshold":1.2},"pipeline":["fetch_quote.py"]}\n'
        f"pipeline 只能引用这些预置脚本：{sorted(allowed)}\n"
        "不要输出任何脚本正文。\n\n"
        f"【预警】\n{warning}\n\n"
        f"【当前 params】\n{json.dumps(current_params, ensure_ascii=False)}\n"
        f"【当前 pipeline】\n{json.dumps(pkg.get('pipeline') or [], ensure_ascii=False)}"
    )
    result = invoke_agent(
        prompt, backend="flash", role="creator", tools_allowlist=[]
    )
    parsed = _parse_fix_payload(str(result.get("answer") or ""))
    if not parsed:
        return {
            "fixed": False,
            "script": "task.json",
            "backup": "",
            "error": "模型未产出可解析的 params JSON",
        }
    new_params = sanitize_fix_params(parsed.get("params"), current_params)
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
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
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
    extra_prompt: Optional[str] = None,
    user_id: Optional[int] = None,
    run_id: Optional[int] = None,
    started: Optional[datetime] = None,
) -> dict:
    """跑任务包 pipeline 并按命中决策。不获取/释放并发锁。

    run_id/started 由 run_automation_task 在开跑时写入 running 行后传入；
    单独调用时回退为本地 _now_local + 收尾 insert。
    """
    from .automation_runner import (
        SILENT_STATUS,
        _finalize_run,
        _is_valid_output,
        _load_task,
        _now_local,
        _now_text,
        _notify_run_result,
        _safe_artifact_stem,
        _stamp,
        _summarize_error,
        charge_automation_run,
        charge_llm_result,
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
    status = "failed"
    charge_result = None
    charge_prompt = ""
    charge_answer = ""
    current_run_id = run_id
    obs_tool_names: list = []
    obs_fetch_calls = 0
    obs_llm_round_ms: list = []
    obs_stage_failed: Optional[str] = None
    obs_fallback_used = False
    obs_spectrum: Optional[dict] = None

    def _absorb_obs(result: Optional[dict]) -> None:
        nonlocal obs_fetch_calls
        if not isinstance(result, dict):
            return
        obs_tool_names.extend(result.get("tool_names") or [])
        obs_fetch_calls += int(result.get("fetch_calls") or 0)
        obs_llm_round_ms.extend(result.get("llm_round_ms") or [])

    def _finish(
        st: str, err: Optional[str], notify: bool, warn: Optional[str] = None
    ) -> dict:
        nonlocal current_run_id
        finished_at = _now_text()
        current_run_id = _finalize_run(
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
            tool_names=obs_tool_names,
            fetch_calls=obs_fetch_calls,
            llm_round_ms=obs_llm_round_ms,
            track="script",
            stage_failed=obs_stage_failed,
            fallback_used=obs_fallback_used,
            spectrum=obs_spectrum,
        )
        if st == "success" and charge_result and charge_answer:
            charge_automation_run(
                user_id=uid,
                run_id=current_run_id,
                model_key=str(charge_result.get("model") or "flash"),
                usage=charge_result.get("usage"),
                prompt=charge_prompt,
                answer=charge_answer,
            )
        if notify and task is not None:
            _notify_run_result(
                task, st, current_run_id, output_path, output_name, err, warning=warn
            )
        return {
            "skipped": False,
            "run_id": current_run_id,
            "status": st,
            "output_name": output_name,
            "output_path": output_path,
            "error": err,
            "warning": warn,
        }

    pkg = load_task_package(task_id)
    if pkg is None:
        error = "任务包不存在"
        return _finish("failed", error, notify=False)

    task = _load_task(task_id)
    if task is None:
        error = "任务不存在"
        return _finish("failed", error, notify=False)

    from .automation_policy import resolve_spectrum

    uid = int(task["user_id"])
    task_name = (task.get("name") or "").strip() or None
    obs_spectrum = resolve_spectrum(pkg, task)
    pkg_dir = str(pkg.get("_dir") or "")
    # timeout 统一执行侧 DEFAULT_TIMEOUT_SEC（300），不读构建物 pkg.timeout_sec
    timeout_sec = DEFAULT_TIMEOUT_SEC
    retry = int(pkg.get("retry") if pkg.get("retry") is not None else DEFAULT_RETRY)
    params = pkg.get("params") if isinstance(pkg.get("params"), dict) else {}
    snapshot: dict = dict(params)
    today = (started if isinstance(started, datetime) else _now_local()).strftime(
        "%Y-%m-%d"
    )

    pipeline = pkg.get("pipeline") or []
    if not isinstance(pipeline, list):
        pipeline = []
    run_warning: Optional[str] = None

    def _finish_from_executor(exec_out: dict, warning: str) -> dict:
        """预警流共用收尾：executor 成功则写产物 + success/warning。"""
        nonlocal charge_result, charge_prompt, charge_answer
        nonlocal output_name, output_path, error
        _absorb_obs(exec_out.get("result") if isinstance(exec_out, dict) else None)
        if not exec_out.get("ok"):
            return _finish(
                "failed",
                str(exec_out.get("error") or error or "执行失败"),
                notify=True,
            )
        charge_result = exec_out.get("result")
        charge_prompt = str(exec_out.get("prompt") or "")
        charge_answer = str(exec_out.get("content") or "")
        content = charge_answer
        stem = f"{_safe_artifact_stem(task.get('name') or '任务')}_{_stamp(started)}"
        try:
            art = write_artifact(uid, stem, content, "md")
            output_name = art.get("name") or f"{stem}.md"
            output_path = art.get("path") or output_name
        except Exception as exc:
            error = _summarize_error(f"产物写入失败: {exc}")
            return _finish("failed", error, notify=True)
        return _finish("success", None, notify=True, warn=warning)

    for stage in pipeline:
        script_path = resolve_script(pkg, str(stage))
        result = run_script(
            str(script_path),
            {
                "task_id": task_id,
                "date": today,
                "timeout_sec": timeout_sec,
                "retry": retry,
                "env": {
                    "MYFUND_TASK_DIR": pkg_dir,
                    "MYFUND_TASK_SNAPSHOT": json.dumps(snapshot, ensure_ascii=False),
                    "MYFUND_TASK_PARAMS": json.dumps(params, ensure_ascii=False),
                },
            },
        )
        if not result.get("ok"):
            error = _summarize_error(str(result.get("error") or "脚本失败"))
            stage_name = str(stage)
            symbols = _param_symbols(params)
            tried_fallback = False
            fallback_quotes: dict = {}
            # 数据阶段失败：尝试腾讯 qt 备用源降级，成功则继续 pipeline
            if _is_data_stage(stage_name) and symbols:
                tried_fallback = True
                fallback_quotes = _fetch_fallback_quotes(
                    symbols, params.get("market")
                )
            if fallback_quotes:
                snapshot["quotes_fallback"] = fallback_quotes
                snapshot["data_warning"] = (
                    f"{stage_name} 执行失败已降级备用源：{error[:200]}"
                )
                run_warning = snapshot["data_warning"]
                _write_last_output(pkg_dir, snapshot)
                continue
            _write_last_output(
                pkg_dir, {**snapshot, "error": error, "stage": stage_name}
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
                    pkg_dir=pkg_dir,
                    snapshot=snapshot,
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

    hit = bool(snapshot.get("hit"))
    if pkg.get("judge"):
        judge_prompt = (
            f"请根据数据快照判断条件是否命中。只输出一行 JSON："
            f'{{"hit": true/false, "reason": "..."}}\n\n'
            f"任务：{task.get('name') or ''}\n"
            f"说明：{task.get('description') or ''}\n\n"
            f"{_snapshot_hint(snapshot)}"
        )
        verdict = invoke_agent(judge_prompt, backend="flash", role="judge", user_id=uid)
        _absorb_obs(verdict)
        if verdict.get("ok") and verdict.get("answer"):
            try:
                judge_started_at = started_at or str(time.time())
                charge_llm_result(
                    uid,
                    verdict,
                    judge_prompt,
                    ref_id=f"judge:{task_id}:{judge_started_at}",
                )
            except Exception:
                logger.exception(
                    "charge judge points failed task_id=%s user_id=%s", task_id, uid
                )
        parsed_hit = (
            _parse_judge_hit(str(verdict.get("answer") or ""))
            if verdict.get("ok")
            else None
        )
        # judge 调用失败或判定无法解析：默认 failed；仅用户打开 ai_explain_on_fail 才召回 executor
        if not verdict.get("ok") or parsed_hit is None:
            from .automation_policy import ai_explain_on_fail, format_failed_notify

            judge_raw = str(verdict.get("answer") or "")
            if verdict.get("ok"):
                error = _summarize_error(
                    f"判定结果无法解析: {judge_raw[:200]}"
                )
            else:
                error = _summarize_error(str(verdict.get("error") or "judge 失败"))
            warning = (error or "")[:500]
            obs_stage_failed = "judge"
            if ai_explain_on_fail(task, pkg):
                exec_out = _run_executor_after_judge_error(
                    task=task,
                    extra_prompt=extra_prompt,
                    pkg=pkg,
                    snapshot=snapshot,
                    judge_error=error,
                    judge_raw=judge_raw,
                    uid=uid,
                )
                return _finish_from_executor(exec_out, warning)
            return _finish("failed", format_failed_notify(error), notify=True)
        if not parsed_hit:
            return _finish(SILENT_STATUS, None, notify=False, warn=run_warning)
        hit = True

    if not hit:
        return _finish(SILENT_STATUS, None, notify=False, warn=run_warning)

    if pkg.get("needs_harness"):
        prompt = compose_final_prompt(task)
        extra = (extra_prompt or "").strip()
        if extra:
            prompt = f"{prompt}\n\n{extra}"
        prompt = f"{prompt}\n\n{_snapshot_hint(snapshot)}"
        role = str(pkg.get("harness_role") or "executor")
        result = invoke_agent(
            prompt,
            backend="flash",
            role=role,
            user_id=uid,
            tools_allowlist=_executor_allowlist(pkg, task),
            emit=(obs_spectrum or {}).get("emit") or "harness_rewrite",
        )
        _absorb_obs(result)
        if not (result.get("ok") and result.get("answer")):
            error = _summarize_error(str(result.get("error") or "无 answer"))
            return _finish("failed", error, notify=True)
        content = str(result["answer"])
        if not _is_valid_output(content):
            error = "执行未产出有效结论（数据链路超时或输出为过程占位说明），本次不推送成功摘要"
            return _finish("failed", error, notify=True)
        charge_result = result
        charge_prompt = prompt
        charge_answer = content
    else:
        content = _render_template(task, pkg, snapshot)

    stem = f"{_safe_artifact_stem(task.get('name') or '任务')}_{_stamp(started)}"
    try:
        art = write_artifact(uid, stem, content, "md")
        output_name = art.get("name") or f"{stem}.md"
        output_path = art.get("path") or output_name
        status = "success"
    except Exception as exc:
        error = _summarize_error(f"产物写入失败: {exc}")
        return _finish("failed", error, notify=True)

    return _finish(status, None, notify=True, warn=run_warning)
