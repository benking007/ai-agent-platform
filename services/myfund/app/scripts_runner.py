# -*- coding: utf-8 -*-
"""任务脚本化通用调度：读 task.json → 跑 pipeline → 按命中/harness 决策。

脚本协议：`python script.py --task-id N --date YYYY-MM-DD`，stdout 一行 JSON
`{ok, data|error}`，stderr 为日志。不持有并发锁（由 run_automation_task 外层持有）。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import config
from .artifacts import write_artifact

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SEC = 60
DEFAULT_RETRY = 1
SNAPSHOT_HINT_PREFIX = "已提供数据快照(JSON)："
SNAPSHOT_HINT_SUFFIX = "请基于快照分析，禁止重复抓取"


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
        timeout_sec = int(args.get("timeout_sec") or timeout_sec)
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
    service = str(config.SERVICE_DIR)
    app_dir = str(config.SERVICE_DIR / "app")
    env["PYTHONPATH"] = os.pathsep.join(
        [service, app_dir, env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    env.update(extra_env)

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


def _snapshot_hint(snapshot: dict) -> str:
    blob = json.dumps(_trim_snapshot_for_llm(snapshot), ensure_ascii=False)
    return f"{SNAPSHOT_HINT_PREFIX}{blob}，{SNAPSHOT_HINT_SUFFIX}"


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


def run_task_with_scripts(
    task_id: int,
    trigger: str,
    extra_prompt: Optional[str] = None,
    user_id: Optional[int] = None,
) -> dict:
    """跑任务包 pipeline 并按命中决策。不获取/释放并发锁。"""
    from .automation_runner import (
        _insert_run,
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

    started = _now_local()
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

    def _finish(st: str, err: Optional[str], notify: bool) -> dict:
        finished_at = _now_text()
        run_id = _insert_run(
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
        )
        if st == "success" and charge_result and charge_answer:
            charge_automation_run(
                user_id=uid,
                run_id=run_id,
                model_key=str(charge_result.get("model") or "flash"),
                usage=charge_result.get("usage"),
                prompt=charge_prompt,
                answer=charge_answer,
            )
        if notify and task is not None:
            _notify_run_result(
                task, st, run_id, output_path, output_name, err
            )
        return {
            "skipped": False,
            "run_id": run_id,
            "status": st,
            "output_name": output_name,
            "output_path": output_path,
            "error": err,
        }

    pkg = load_task_package(task_id)
    if pkg is None:
        error = "任务包不存在"
        return _finish("failed", error, notify=False)

    task = _load_task(task_id)
    if task is None:
        error = "任务不存在"
        return _finish("failed", error, notify=False)

    uid = int(task["user_id"])
    task_name = (task.get("name") or "").strip() or None
    pkg_dir = str(pkg.get("_dir") or "")
    timeout_sec = int(pkg.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
    retry = int(pkg.get("retry") if pkg.get("retry") is not None else DEFAULT_RETRY)
    params = pkg.get("params") if isinstance(pkg.get("params"), dict) else {}
    snapshot: dict = dict(params)
    today = (started if isinstance(started, datetime) else _now_local()).strftime(
        "%Y-%m-%d"
    )

    pipeline = pkg.get("pipeline") or []
    if not isinstance(pipeline, list):
        pipeline = []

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
            _write_last_output(pkg_dir, {**snapshot, "error": error, "stage": str(stage)})
            notify = not _is_hard_condition(pkg)
            return _finish("failed", error, notify=notify)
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
        if not verdict.get("ok"):
            error = _summarize_error(str(verdict.get("error") or "judge 失败"))
            notify = not _is_hard_condition(pkg)
            return _finish("failed", error, notify=notify)
        if verdict.get("answer"):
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
        parsed_hit = _parse_judge_hit(str(verdict.get("answer") or ""))
        if parsed_hit is None or not parsed_hit:
            return _finish("success", None, notify=False)
        hit = True

    if not hit:
        return _finish("success", None, notify=False)

    if pkg.get("needs_harness"):
        prompt = compose_final_prompt(task)
        extra = (extra_prompt or "").strip()
        if extra:
            prompt = f"{prompt}\n\n{extra}"
        prompt = f"{prompt}\n\n{_snapshot_hint(snapshot)}"
        role = str(pkg.get("harness_role") or "executor")
        result = invoke_agent(prompt, backend="flash", role=role, user_id=uid)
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

    return _finish(status, None, notify=True)
