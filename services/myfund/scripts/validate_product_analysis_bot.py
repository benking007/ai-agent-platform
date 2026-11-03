#!/usr/bin/env python3
"""Bounded, isolated Bot acceptance harness for public stock-analysis data.

Default: inspect configuration and report not_run/blocked; no HTTP, app bootstrap,
or user DB connection. Explicit --model-db opens only that SQLite read-only.
--run explicitly enables provider calls, using only two registered
read tools and a supplied local fin-data service. No app startup, user records,
billing, notifications, schedules, or model-generated actions are executed.

Example (on a machine with an existing authorized provider key):
  python scripts/validate_product_analysis_bot.py --fin-data-base-url http://127.0.0.1:8000
  python scripts/validate_product_analysis_bot.py --run --case 600570 \
    --fin-data-base-url http://127.0.0.1:8000 --output /tmp/product-analysis-bot.json

DEEPSEEK_API_KEY is an explicit harness credential source, not an assertion that
the application's model-table client reads this variable. Secrets are never
printed. Optional --env-file loads only this harness's named credential fields.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from typing import Any
from urllib.parse import urlsplit

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

ALLOWED_TOOLS = frozenset({"product_analysis", "product_analysis_section"})
ALLOWED_PATHS = frozenset({"/api/v1/composite/product-analysis", "/api/v1/composite/product-analysis/section"})
MONITOR_PATH = "/api/v1/composite/product-analysis/monitor"
PROMPTS = {
    "600570": "请简要分析 A 股 600570，说明当前可验证的经营与估值要点，以及关键数据缺口。",
    "600036": "请分析 A 股 600036 的基本面，重点解释盈利质量与估值适用性，说明证据日期和缺失信息。",
    "002155": "请分析 A 股 002155 的主要风险；区分已验证事实、待验证问题与数据缺口，不作交易操作。",
}
SYSTEM = (
    "你是股票研究 Bot。先调用 product_analysis，按问题选择 focus；必要时用 product_analysis_section 续查。"
    "仅允许本轮挂载的两个只读工具，不发消息、不创建任务、不执行其他操作。"
    "工具提供数据而不生成报告。保留日期、币种、单位、缺项、局部覆盖与语义限制；"
    "不得把未命中、空值或未覆盖当作零或事实不存在。"
    "若身份歧义应说明待确认身份。基于已取回证据回答，禁止补造数字。"
    "答案用简洁中文，并明确列出本次数据缺口；不透露内部接口或数据供应商。"
)


@dataclass(frozen=True)
class Limits:
    max_tool_rounds: int = 4
    max_tools: int = 8
    max_response_tokens: int = 2048
    max_output_tokens: int = 8192
    max_input_tokens: int = 60000
    timeout_seconds: float = 90

    def __post_init__(self):
        for name, ceiling in (("max_tool_rounds", 4), ("max_tools", 8), ("max_response_tokens", 4096),
                              ("max_output_tokens", 16384), ("max_input_tokens", 120000)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
                raise ValueError(f"invalid bounded limit: {name}")
        if not 1 <= self.timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be 1–120")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _endpoint(base: str, *, local: bool = False) -> str:
    parsed = urlsplit(base)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise ValueError("endpoint must be an HTTP(S) base URL without credentials/query/fragment")
    if local and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("fin-data must be an explicitly supplied loopback service")
    if not local and parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("remote model endpoints must use HTTPS")
    return base.rstrip("/")


def _read_env_file(path: str | None, key_name: str) -> None:
    if not path:
        return
    allowed = {key_name, "FIN_DATA_TOKEN", "FIN_DATA_TOKEN_FILE", "MYFUND_KEY_ENC_KEY", "PRODUCT_ANALYSIS_VALIDATION_MODEL_BASE_URL",
               "PRODUCT_ANALYSIS_VALIDATION_MODEL_BACKEND"}
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        raw = raw.strip().removeprefix("export ")
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        name, value = raw.split("=", 1)
        name, value = name.strip(), value.strip()
        if name not in allowed or name in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ[name] = value  # Plain assignments only; never source/eval a file.


def model_config(args) -> dict:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", args.api_key_env):
        raise ValueError("api-key-env must name an environment variable")
    config = json.loads((SERVICE_DIR / "model_defaults.json").read_text(encoding="utf-8"))
    rows = [*config.get("mybot", {}).get("models", []), *config.get("models", [])]
    row = next((dict(row) for row in rows if row.get("key") == args.model), None)
    if args.model_db:
        path = Path(args.model_db).resolve()
        if not path.is_file():
            raise ValueError("explicit read-only model SQLite does not exist")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            selected = conn.execute("SELECT * FROM model WHERE `key`=? LIMIT 1", (args.model,)).fetchone()
        if selected is None or not selected["enabled"]:
            raise ValueError("selected model missing or disabled in read-only SQLite")
        allowed_fields = {"key", "backend", "provider", "catalog", "base_url", "api_key", "timeout_sec", "max_tokens",
                          "temperature", "top_p", "seed", "extra_config", "thinking_level", "step_reflect", "enabled"}
        row = {key: selected[key] for key in selected.keys() if key in allowed_fields}
        stored = str(row.get("api_key") or "")
        if stored.startswith("enc:v1:"):
            os.environ["MYFUND_DISABLE_DOTENV"] = "1"
            os.environ["DB_ENGINE"] = "sqlite"
            from app.secret_store import decrypt_secret
            stored = decrypt_secret(stored)
        row["api_key"] = stored
    if row is None:
        raise ValueError("model alias is not in the reviewed local model catalogue")
    row["base_url"] = _endpoint(args.model_base_url or os.getenv("PRODUCT_ANALYSIS_VALIDATION_MODEL_BASE_URL") or row["base_url"])
    row["backend"] = args.model_backend or os.getenv("PRODUCT_ANALYSIS_VALIDATION_MODEL_BACKEND") or row["backend"]
    if not args.model_db:
        row["api_key"] = os.getenv(args.api_key_env, "").strip()
    return row


def preflight(args) -> tuple[dict, dict]:
    """No HTTP/app bootstrap/user DB. Explicit model SQLite is read-only."""
    _read_env_file(args.env_file, args.api_key_env)
    row = model_config(args)
    base = _endpoint(args.fin_data_base_url, local=True) if args.fin_data_base_url else None
    missing = []
    if not row["api_key"]:
        missing.append("model_api_key_not_configured")
    if not base:
        missing.append("local_fin_data_url_not_supplied")
    return {"status": "blocked" if missing else "not_run", "ready_for_run": not missing,
            "live_requests_made": False, "model": {"key": row["key"], "backend": row["backend"],
            "endpoint": row["base_url"] + "/chat/completions", "api_key_env": args.api_key_env,
            "api_key_configured": bool(row["api_key"]), "credential_source": "explicit_readonly_model_sqlite" if args.model_db else "explicit_key_environment"}, "fin_data_base_url": base,
            "service_reachable": "not_checked", "reason_codes": missing, "usage": None,
            "allowed_tools": sorted(ALLOWED_TOOLS)}, row


def reported_usage(raw: Any) -> dict:
    """Only provider-reported counters. Missing counters stay unknown, not zero."""
    raw = raw if isinstance(raw, dict) else {}
    def counter(*keys):
        for key in keys:
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None
    def safe_fields(value):
        return {key: (safe_fields(item) if isinstance(item, dict) else item) for key, item in value.items()
                if (key.endswith("_tokens") or key.endswith("_tokens_details") or key in {"promptTokens", "completionTokens", "totalTokens"})
                and (isinstance(item, dict) or (isinstance(item, int) and not isinstance(item, bool) and item >= 0))}
    safe = safe_fields(raw)
    return {"reported": bool(safe), "input_tokens": counter("prompt_tokens", "input_tokens", "promptTokens"),
            "output_tokens": counter("completion_tokens", "output_tokens", "completionTokens"),
            "total_tokens": counter("total_tokens", "totalTokens"), "provider_usage": safe or None}


def _gaps(payload: Any) -> dict:
    if not isinstance(payload, dict):
        return {"error": "invalid_tool_json"}
    modules = payload.get("modules") or {}
    if isinstance(payload.get("data"), dict):
        modules = {str(payload.get("section") or "section"): payload["data"]}
    return {"status": payload.get("status"), "missing_modules": payload.get("missing_modules", []),
            "error": payload.get("error"), "reason_code": payload.get("reason_code"),
            "modules": {name: {key: value.get(key) for key in ("status", "as_of", "stale", "missing", "limitations", "omitted", "continuation")}
                        for name, value in modules.items() if isinstance(value, dict)}}


async def run_case(case: str, schemas: list[dict], model_call, tool_call, *, limits: Limits | None = None) -> dict:
    """Independent protocol loop; callbacks are injectable for offline tests."""
    limits = limits or Limits()
    if case not in PROMPTS:
        raise ValueError("only the three reviewed stock prompts may run")
    if {entry["function"]["name"] for entry in schemas} != ALLOWED_TOOLS:
        raise ValueError("harness tool schemas must exactly match the read whitelist")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": PROMPTS[case]}]
    result = {"case": case, "prompt": PROMPTS[case], "status": "running", "model_rounds": [],
              "tool_calls": [], "data_gaps": [], "answer": None, "usage": None}
    known_in = known_out = unknown_out_reservation = 0
    complete_in = complete_out = True
    for turn in range(limits.max_tool_rounds + 1):
        remaining = limits.max_output_tokens - known_out - unknown_out_reservation
        if remaining <= 0 or known_in >= limits.max_input_tokens:
            result["status"] = "usage_budget_exhausted"
            break
        final = turn == limits.max_tool_rounds
        try:
            response = await asyncio.wait_for(model_call(messages, None if final else schemas,
                                                          min(limits.max_response_tokens, remaining)), limits.timeout_seconds)
        except Exception as exc:
            result.update(status="model_request_failed", error_type=type(exc).__name__)
            complete_in = complete_out = False
            unknown_out_reservation += min(limits.max_response_tokens, remaining)
            result["model_rounds"].append({"round": turn + 1, "status": "failed", "usage": reported_usage(None),
                                           "error_type": type(exc).__name__, "max_output_tokens_sent": min(limits.max_response_tokens, remaining)})
            break
        if not isinstance(response, dict):
            result.update(status="invalid_model_response")
            complete_in = complete_out = False
            break
        raw_usage = reported_usage(response.get("raw_usage"))
        for key in ("input_tokens", "output_tokens"):
            if raw_usage[key] is None:
                if key == "input_tokens": complete_in = False
                else: complete_out = False
        known_in += raw_usage["input_tokens"] or 0
        known_out += raw_usage["output_tokens"] or 0
        if raw_usage["output_tokens"] is None:
            unknown_out_reservation += min(limits.max_response_tokens, remaining)
        calls = response.get("tool_calls") or []
        if not isinstance(calls, list) or any(not isinstance(call, dict) or not isinstance(call.get("function"), dict) for call in calls):
            result["status"] = "invalid_model_tool_protocol"
            break
        round_info = {"round": turn + 1, "finish_reason": response.get("finish_reason"), "usage": raw_usage,
                      "tool_names": [(call.get("function") or {}).get("name") for call in calls],
                      "max_output_tokens_sent": min(limits.max_response_tokens, remaining)}
        result["model_rounds"].append(round_info)
        if not calls:
            result["answer"] = response.get("content") or None
            result["status"] = "answered" if result["answer"] and response.get("finish_reason") != "length" else "incomplete_answer"
            if result["status"] == "answered" and not result["tool_calls"]:
                result["status"] = "unverified_no_tool_evidence"
            break
        if final or len(calls) > 3 or len(result["tool_calls"]) + len(calls) > limits.max_tools:
            result["status"] = "tool_budget_exhausted"
            break
        if known_out + unknown_out_reservation >= limits.max_output_tokens or known_in >= limits.max_input_tokens:
            result["status"] = "usage_budget_exhausted"
            break
        forbidden = [call["function"].get("name") for call in calls if call["function"].get("name") not in ALLOWED_TOOLS]
        if forbidden:
            result.update(status="unapproved_tool_requested", blocked_tool=forbidden[0])
            break
        assistant = {"role": "assistant", "content": response.get("content") or None, "tool_calls": calls}
        if "reasoning_content" in response:
            assistant["reasoning_content"] = response["reasoning_content"]
        messages.append(assistant)
        for call in calls:
            name = (call.get("function") or {}).get("name")
            if name not in ALLOWED_TOOLS:
                result.update(status="unapproved_tool_requested", blocked_tool=name)
                break
            arguments, started = {}, time.monotonic()
            try:
                arguments = json.loads(call["function"].get("arguments") or "{}")
                if not isinstance(arguments, dict):
                    raise ValueError("arguments must be an object")
                text = await asyncio.wait_for(tool_call(name, arguments), limits.timeout_seconds)
                payload = json.loads(text)
            except Exception as exc:
                text = _json({"status": "error", "error": "validation_tool_failed", "error_type": type(exc).__name__})
                payload = json.loads(text)
            gap = _gaps(payload)
            result["tool_calls"].append({"round": turn + 1, "name": name, "arguments": arguments,
                                         "result": payload, "latency_ms": round((time.monotonic() - started) * 1000, 2)})
            result["data_gaps"].append(gap)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        if result["status"] != "running":
            break
    result["usage"] = {"input_tokens": known_in if complete_in and result["model_rounds"] else None,
                       "output_tokens": known_out if complete_out and result["model_rounds"] else None,
                       "known_input_tokens_sum": known_in, "known_output_tokens_sum": known_out,
                       "unknown_output_budget_reservation": unknown_out_reservation,
                       "input_complete": complete_in and bool(result["model_rounds"]),
                       "output_complete": complete_out and bool(result["model_rounds"]), "estimated_tokens": None}
    return result


@contextmanager
def runtime_components():
    """Use registered schemas/handlers and existing LLM codecs, with DB forbidden."""
    # This process never opens app data. Avoid importing any deployment .env or
    # bootstrapping a production engine solely to load pure client/registry code.
    saved_environment = {key: os.environ.get(key) for key in ("MYFUND_DISABLE_DOTENV", "DB_ENGINE")}
    os.environ["MYFUND_DISABLE_DOTENV"] = "1"
    os.environ["DB_ENGINE"] = "sqlite"
    from app import db
    def denied(*args, **kwargs):
        raise RuntimeError("user database access is forbidden in validation harness")
    original_db = db.get_conn
    db.get_conn = denied
    try:
        from app import agent_tools, llm
        originals = (agent_tools.get_conn, llm.get_conn)
        agent_tools.get_conn = llm.get_conn = denied
        try:
            # openai_tools() schedules dynamic MCP registration. These fixed
            # schemas need no catalogue refresh, network discovery or bootstrap.
            schemas = [{"type": "function", "function": {"name": name, "description": agent_tools.TOOL_REGISTRY[name].description,
                        "parameters": deepcopy(agent_tools.TOOL_REGISTRY[name].schema["parameters"])}}
                       for name in sorted(ALLOWED_TOOLS)]
            yield agent_tools, llm, schemas
        finally:
            agent_tools.get_conn, llm.get_conn = originals
    finally:
        db.get_conn = original_db
        for key, value in saved_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


async def _http_json(client, method, url, **kwargs):
    async with client.stream(method, url, **kwargs) as response:
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"http_status_{response.status_code}")
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > 2 * 1024 * 1024:
                raise ValueError("validation_response_exceeds_two_megabytes")
            chunks.append(chunk)
        return json.loads(b"".join(chunks))


async def live_cases(args, row, *, limits=None):
    import httpx
    limits = limits or Limits(max_tool_rounds=args.max_tool_rounds, max_response_tokens=args.max_response_tokens,
                              max_output_tokens=args.max_output_tokens)
    base = _endpoint(args.fin_data_base_url, local=True)
    results = []
    with runtime_components() as (at, llm, schemas):
        from app.fin_data_token import fin_data_headers
        async with httpx.AsyncClient(timeout=limits.timeout_seconds, follow_redirects=False) as client:
            # Probe only the local cache monitor: no stock/module fetches and no
            # model spend until the intended API family is actually reachable.
            try:
                monitor = await _http_json(client, "GET", base + MONITOR_PATH, headers=fin_data_headers())
                if not isinstance(monitor, dict) or monitor.get("schema_version") != "product-analysis-v1":
                    raise ValueError("unexpected_product_analysis_monitor_contract")
                service_check = {"reachable": True, "status": monitor.get("status"), "schema_version": monitor["schema_version"]}
            except Exception as exc:
                return [{"case": case, "status": "blocked", "reason_code": "fin_data_preflight_failed",
                         "error_type": type(exc).__name__, "service_preflight": {"reachable": False},
                         "model_rounds": [], "tool_calls": [], "answer": None, "usage": None}
                        for case in args.case or list(PROMPTS)]
            async def model_call(messages, tools, max_tokens):
                body = llm._build_body(row, messages, stream=False, tools=tools, temperature=None,
                                       max_tokens=max_tokens, role="invest")
                # Explicitly omit extra_config tools if finalization disables them.
                if tools is None:
                    body.pop("tools", None)
                    body["tool_choice"] = "none"
                raw = await _http_json(client, "POST", row["base_url"] + "/chat/completions", json=body,
                                       headers={"Authorization": "Bearer " + row["api_key"], "Content-Type": "application/json"})
                response = llm._unify_response(raw, row)
                response["raw_usage"] = raw.get("usage")
                return response
            async def fin_get(path, params):
                if path not in ALLOWED_PATHS:
                    raise ValueError("fin-data path outside harness whitelist")
                return await _http_json(client, "GET", base + path, params=params, headers=fin_data_headers())
            async def tool_call(name, arguments):
                if name not in ALLOWED_TOOLS:
                    raise ValueError("tool outside harness whitelist")
                return await at.invoke_tool(name, arguments, context={"surface": "isolated_product_analysis_validation", "_agent_role": "invest"})
            original_get = at._fin_get
            at._fin_get = fin_get
            try:
                for case in args.case or list(PROMPTS):
                    result = await run_case(case, schemas, model_call, tool_call, limits=limits)
                    result["service_preflight"] = service_check
                    results.append(result)
            finally:
                at._fin_get = original_get
    return results


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--run", action="store_true", help="Explicitly enable bounded provider/model requests")
    result.add_argument("--case", action="append", choices=list(PROMPTS), help="At most the three reviewed cases")
    result.add_argument("--fin-data-base-url")
    result.add_argument("--model", default="mybot_flash")
    result.add_argument("--model-db", help="Explicit read-only SQLite containing a model table; never auto-connects MySQL")
    result.add_argument("--model-base-url")
    result.add_argument("--model-backend")
    result.add_argument("--api-key-env", default="DEEPSEEK_API_KEY")
    result.add_argument("--env-file", help="Read only named harness credential fields, never execute/source the file")
    result.add_argument("--max-tool-rounds", type=int, default=4)
    result.add_argument("--max-response-tokens", type=int, default=2048)
    result.add_argument("--max-output-tokens", type=int, default=8192)
    result.add_argument("--output", help="Local JSON artifact; no credentials or hidden reasoning are persisted")
    return result


def write_report(path_value, text):
    """Publish a complete local artifact atomically with owner-only access."""
    path = Path(path_value)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".product-analysis-validation-",
                                         dir=path.parent, delete=False) as handle:
            temp_path = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main(argv=None):
    args = parser().parse_args(argv)
    live_started = False
    try:
        if args.case and (len(args.case) > 3 or len(set(args.case)) != len(args.case)):
            raise ValueError("at most three distinct reviewed prompts may run")
        limits = Limits(max_tool_rounds=args.max_tool_rounds, max_response_tokens=args.max_response_tokens,
                        max_output_tokens=args.max_output_tokens)
        check, row = preflight(args)
        output = {"preflight": check, "results": [], "live_requests_made": False, "live_model_requests_made": False}
        if args.run and check["ready_for_run"]:
            live_started = True
            output["live_requests_made"] = True
            output["results"] = asyncio.run(live_cases(args, row, limits=limits))
            output["live_model_requests_made"] = any(result["model_rounds"] for result in output["results"])
            output["preflight"]["service_reachable"] = all(result["service_preflight"]["reachable"] for result in output["results"])
            output["status"] = "completed" if all(result["status"] == "answered" for result in output["results"]) else (
                "blocked" if not output["preflight"]["service_reachable"] else "incomplete")
        else:
            output["status"] = check["status"]
    except Exception as exc:
        # Paths/env values/provider text may carry secrets; expose only a type.
        output = {"status": "blocked", "error_type": type(exc).__name__, "usage": None,
                  "live_requests_made": live_started, "live_model_requests_made": None if live_started else False}
    text = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        try:
            write_report(args.output, text)
        except OSError as exc:
            print(_json({"status": "blocked", "error_type": type(exc).__name__, "reason_code": "report_write_failed", "usage": None}))
            return 2
    print(text)
    return 0 if output["status"] in {"not_run", "completed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
