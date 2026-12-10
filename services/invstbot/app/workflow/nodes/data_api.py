"""数据接口节点（``data_api``）：spec 装配、保存期路径约束、运行期绑定与取数。

请求策略与模板绑定见 ``app.workflow.fin_policy``（ADR-0002）；这里负责把节点 spec
变成一次（或带推断重试的两次）fin-data 请求，并把结果压成注入提示词的材料行。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ...asset_identity import resolve_asset_identity
from ...fin_data_param_contract import param_contract_error
from ...factor_insight import (
    is_precious_dated_request_miss,
    precious_metal_factors_path,
    precious_payload_as_of,
)
from .. import fin_client
from .. import fin_policy as _fin_policy
from ..open_reads import legacy_fin_path, workflow_open_payload
from .base import (
    MaterialOutcome,
    NodeHandler,
    as_text,
    extract_ts_code,
    join_material_lines,
    raise_if_cancelled,
    run_coro,
    truncate_material,
)
from .data_factor import fetch_fail_reason

MATERIAL_PREFIX = "以下是工作流数据接口节点先行执行的优先采纳材料（请优先基于这些材料成稿，可按提示词补充调研）："
SYSTEM_EXTRA = "优先采纳用户消息中的数据接口材料，缺失处可补充调研，但不得忽略或虚构数据接口材料中的数值"
ALL_FAILED = "数据接口材料未能取得"
MATERIAL_LIMIT = 2000
MUST_REACH_PROMPT = "数据接口节点必须连接到提示词节点"
TRAVERSAL_ERROR = "数据接口 endpoint 含路径穿越或非法字符（..、//、空白、?、#）"


# ---------------------------------------------------------------- spec 装配


def data_api_spec(node: Mapping[str, Any]) -> dict[str, Any]:
    data = node.get("data") or {}
    key = as_text(data.get("apiKey"))
    label = as_text(data.get("apiLabel")) or key or str(node.get("id") or "data_api")
    endpoint = as_text(data.get("endpoint"))
    legacy = as_text(data.get("legacyEndpoint"))
    raw_params = data.get("params")
    params = dict(raw_params) if isinstance(raw_params, dict) else {}
    method = as_text(data.get("method")).upper() or "GET"
    if method not in {"GET", "POST"}:
        method = "GET"
    spec: dict[str, Any] = {
        "apiKey": key,
        "label": label,
        "endpoint": endpoint,
        "params": params,
        "method": method,
    }
    if legacy:
        spec["legacyEndpoint"] = legacy
    return spec


# ---------------------------------------------------------------- 路径解析与参数


def resolve_fin_path(
    spec: dict[str, Any], params: dict[str, Any] | None = None
) -> _fin_policy.BoundPath | None:
    """按 endpoint → legacyEndpoint 顺序找第一条能过策略的路径；模板段先用 params 绑定。

    返回 ``BoundPath``：``ok`` 为真表示可请求；``missing``/``invalid`` 非空表示模板段
    缺实参或实参非法（调用方决定推断或降级）；返回 None 表示没有任何候选路径可用。
    """
    method = str(spec.get("method") or "GET").upper()
    source = params if isinstance(params, dict) else spec.get("params")
    unbound: _fin_policy.BoundPath | None = None
    for candidate in (spec.get("endpoint"), spec.get("legacyEndpoint")):
        text = as_text(candidate)
        if not text:
            continue
        bound = _fin_policy.bind_fin_path_template(text, source)
        if not bound.ok:
            # 模板形状可绑定、只是缺实参：记住第一条，交给调用方推断。
            if (
                unbound is None
                and _fin_policy.fin_request_runnable_violation(text, method) is None
            ):
                unbound = bound
            continue
        if _fin_policy.fin_request_policy_violation(bound.path, method) is None:
            return bound
    return unbound


def safe_fin_path(spec: dict[str, Any]) -> str:
    bound = resolve_fin_path(spec)
    return bound.path if bound is not None and bound.ok else ""


def query_params(params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        name = str(key)
        if isinstance(value, (dict, list)):
            out[name] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            out[name] = value
    return out


def compact_api_payload(payload: Any, limit: int = MATERIAL_LIMIT) -> str:
    try:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        text = str(payload)
    return truncate_material(text, limit)


def failure_line(spec: dict, reason: str) -> str:
    label = spec.get("label") or spec.get("apiKey") or "未知"
    return f"数据接口 {label} 取数失败：{reason}"


def format_success(
    spec: dict,
    payload: Any,
    *,
    as_of_note: str = "",
    inferred: dict | None = None,
    path: str | None = None,
) -> str:
    label = str(spec.get("label") or spec.get("apiKey") or "数据接口")
    if path is None:
        path = safe_fin_path(spec) or spec.get("endpoint") or ""
    prefix = f"数据接口 {label}"
    if path:
        prefix = f"{prefix}（{path}）"
    if inferred:
        note = "、".join(f"{key}={value}" for key, value in sorted(inferred.items()))
        prefix = f"{prefix}；参数由运行时推断：{note}"
    text = f"{prefix}：{compact_api_payload(payload)}"
    if as_of_note:
        text = f"{text}；数据截至 {as_of_note}"
    return truncate_material(text, MATERIAL_LIMIT)


def params_without_date(params: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in params.items() if str(key).casefold() != "date"
    }


def missing_params(exc: BaseException | None) -> dict[str, str]:
    """只识别显式的 query/path 缺参校验错误（FastAPI v1/v2 两种形状）。"""
    if not isinstance(exc, httpx.HTTPStatusError):
        return {}
    if exc.response.status_code not in {400, 422}:
        return {}
    try:
        payload = exc.response.json()
    except ValueError:
        return {}
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(detail, list):
        return {}
    missing = {}
    for item in detail:
        if not isinstance(item, dict):
            continue
        loc = item.get("loc")
        if (
            isinstance(loc, (list, tuple))
            and len(loc) == 2
            and loc[0] in ("query", "path")
            and isinstance(loc[1], str)
            and loc[1]
            and (
                item.get("type") in ("missing", "value_error.missing")
                or (
                    not item.get("type")
                    and str(item.get("msg", "")).casefold() == "field required"
                )
            )
        ):
            missing[loc[1]] = loc[0]
    return missing


def infer_params(
    missing: dict[str, str],
    params: dict[str, Any],
    objective: str,
    *,
    allow_path: bool = False,
) -> dict[str, str]:
    """按契约 ``data_api.path_param_inference`` 的名字表推断缺失参数。

    ``allow_path`` 仅在本地绑定模板段时为真：fin-data 对具体路径报的 loc=path 缺失
    没有可替换的槽位，仍旧交给分析阶段处理。
    """
    inferred = {}
    for name, location in sorted(missing.items()):
        value = params.get(name)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            continue
        if location != "query" and not (allow_path and location == "path"):
            continue
        if name in _fin_policy.SECURITY_PARAM_NAMES:
            target = extract_ts_code(objective)
            if target and name == "ts_code":
                # 只有 ts_code 要求交易所后缀；其他别名保持原样。
                target = resolve_asset_identity(
                    target, asset_kind="equity", market="CN"
                ).output("ts_code")
            if target:
                inferred[name] = target
        elif name in _fin_policy.DATE_PARAM_NAMES:
            from ...market_time import market_timezone

            path_hint = str(params.get("_path") or "")
            inferred_market = (
                "US"
                if "/us/" in path_hint or "us-tycr" in path_hint or "us-trycr" in path_hint
                else "HK" if "/hk/" in path_hint else "CN"
            )
            inferred[name] = datetime.now(market_timezone(inferred_market)).strftime("%Y%m%d")
    return inferred


def _blank_param(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def uninferable_required_params(
    path: str, params: dict[str, Any], objective: str
) -> dict[str, str]:
    """目录里必填、且运行时无法从任务目标补上的参数。

    能推断的证券/日期仍走原有 422 重试，避免改变可补齐路径的请求次数。
    补不上的（p_get 的 name、watchlist-calendar 的 codes）直接不打上游。
    """
    present = {
        key: value for key, value in params.items() if not _blank_param(value)
    }
    contract = param_contract_error(path, present)
    if not isinstance(contract, dict):
        return {}
    missing = contract.get("missing")
    if not isinstance(missing, list) or not missing:
        return {}
    missing_map = {str(name): "query" for name in missing if str(name).strip()}
    if not missing_map:
        return {}
    inferred = infer_params(missing_map, present, objective)
    return {name: loc for name, loc in missing_map.items() if name not in inferred}


def missing_line(
    spec: dict, missing: dict[str, str], *, path: str | None = None
) -> str:
    label = spec.get("label") or spec.get("apiKey") or "未知"
    method = str(spec.get("method") or "GET").upper()
    names = "、".join(sorted(missing))
    shown = safe_fin_path(spec) if path is None else path
    return (
        f"接口 {label}（{method} {shown}）缺少必填参数：{names}；"
        "本次未注入材料。若该数据对结论必要，请在分析阶段自行调用 "
        "fin_data_query 获取（参数按任务上下文决定）"
    )


def bind_path(
    spec: dict, raw_params: dict[str, Any], objective: str
) -> tuple[_fin_policy.BoundPath | None, dict[str, str], str | None]:
    """把节点 endpoint 解析为可请求路径：模板段先用 params 绑定，缺失则推断。

    返回 ``(bound, inferred, failure_line)``：``failure_line`` 非空即降级为一行材料说明。
    """
    bound = resolve_fin_path(spec, raw_params)
    if bound is None:
        return None, {}, failure_line(spec, "未指定或非法接口路径")
    if bound.ok:
        return bound, {}, None
    if bound.invalid:
        names = "、".join(bound.invalid)
        return None, {}, failure_line(spec, f"路径参数值非法：{names}")
    inferred = infer_params(
        dict.fromkeys(bound.missing, "path"), raw_params, objective, allow_path=True
    )
    still_missing = [name for name in bound.missing if name not in inferred]
    if still_missing:
        return (
            None,
            {},
            missing_line(
                spec, dict.fromkeys(still_missing, "path"), path=bound.template
            ),
        )
    rebound = resolve_fin_path(spec, {**raw_params, **inferred})
    if rebound is None or not rebound.ok:
        return None, {}, failure_line(spec, "未指定或非法接口路径")
    return rebound, inferred, None


# ---------------------------------------------------------------- 取数


def _fetch(
    method: str,
    path: str,
    raw_params: dict[str, Any],
    query: dict[str, Any],
    timeout: float,
) -> Any:
    if method == "POST":
        coro: Any = fin_client.post_json(path, raw_params, timeout=timeout)
    else:
        opened = workflow_open_payload(path, raw_params)
        if opened is not None:

            async def _opened_payload() -> Any:
                return opened

            coro = _opened_payload()
        else:
            coro = fin_client.get_json(legacy_fin_path(path) or path, query, timeout=timeout)
    if timeout > 0:
        coro = asyncio.wait_for(coro, timeout=timeout)
    return run_coro(coro)


def collect_one(
    spec: dict[str, Any],
    objective: str,
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    timeout: float,
) -> MaterialOutcome:
    """单个数据接口节点：绑定路径 → 请求 → 缺参推断重试 → 贵金属最新日重试 → 材料行。"""
    started = time.monotonic()

    def failed(
        line: str, reason: str, *, payload: Any = None, path: str | None = None
    ) -> MaterialOutcome:
        return MaterialOutcome(
            spec=spec,
            line=line,
            ok=False,
            reason=reason,
            payload=payload,
            path=path,
            duration_ms=round((time.monotonic() - started) * 1000, 3),
        )

    def succeeded(
        line: str,
        payload: Any,
        *,
        path: str,
        inferred: dict[str, Any],
        as_of: str | None = None,
    ) -> MaterialOutcome:
        return MaterialOutcome(
            spec=spec,
            line=line,
            ok=True,
            payload=payload,
            path=path,
            inferred=dict(inferred),
            as_of=as_of,
            duration_ms=round((time.monotonic() - started) * 1000, 3),
        )

    if time.monotonic() >= deadline:
        return failed(failure_line(spec, "超出墙钟超时"), "超出墙钟超时")
    node_params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
    bound, path_inferred, bind_failure = bind_path(spec, node_params, objective)
    if bind_failure is not None or bound is None:
        line = bind_failure or failure_line(spec, "未指定或非法接口路径")
        return failed(line, "路径绑定失败")
    path = bound.path
    # 绑定进路径的参数不再进查询串/请求体；推断出的路径实参一并记入材料说明。
    raw_params = _fin_policy.query_params_without_bound(
        {**node_params, **path_inferred}, bound.bound
    )
    method = str(spec.get("method") or "GET").upper()
    query = query_params(raw_params)
    blocked = uninferable_required_params(path, raw_params, objective)
    if blocked:
        return failed(
            missing_line(spec, blocked, path=path), "缺少必填参数", path=path
        )
    payload = None
    fetch_error: BaseException | None = None
    try:
        payload = _fetch(method, path, raw_params, query, timeout)
    except Exception as exc:  # noqa: BLE001 - degrade, never block the writer
        fetch_error = exc
    missing = missing_params(fetch_error)
    if missing:
        inferred = infer_params(missing, raw_params, objective)
        raise_if_cancelled(cancel_event)
        if inferred and time.monotonic() < deadline:
            merged = {**raw_params, **inferred}
            try:
                if method == "POST":
                    # 校验错误 loc=query 的参数必须留在 URL，而不是 JSON 请求体。
                    retry = fin_client.post_json(
                        path, raw_params, query=query_params(merged), timeout=timeout
                    )
                    if timeout > 0:
                        retry = asyncio.wait_for(retry, timeout=timeout)
                    payload = run_coro(retry)
                else:
                    payload = _fetch(
                        "GET", path, merged, query_params(merged), timeout
                    )
            except Exception as exc:  # noqa: BLE001 - hand unresolved data to analysis
                missing.update(missing_params(exc))
                payload = None
            if payload is not None:
                all_inferred = {**path_inferred, **inferred}
                return succeeded(
                    format_success(spec, payload, inferred=all_inferred, path=path),
                    payload,
                    path=path,
                    inferred=all_inferred,
                )
        # 不再级联进独立的贵金属最新日重试。
        return failed(missing_line(spec, missing, path=path), "缺少必填参数", path=path)
    dated_metal = (
        method != "POST" and precious_metal_factors_path(path) and query.get("date")
    )
    first_error = (
        "" if fetch_error is None else (str(fetch_error) or type(fetch_error).__name__)
    )
    if dated_metal and is_precious_dated_request_miss(
        error=first_error,
        payload=payload,
        factor_key=str(query.get("factor") or ""),
        exc=fetch_error,
    ):
        try:
            retry = fin_client.get_json(
                path, params_without_date(query), timeout=timeout
            )
            if timeout > 0:
                retry = asyncio.wait_for(retry, timeout=timeout)
            payload = run_coro(retry)
            fetch_error = None
        except Exception as exc:  # noqa: BLE001 - still degrade, never block
            fetch_error = exc
            payload = None
        else:
            if is_precious_dated_request_miss(
                payload=payload, factor_key=str(query.get("factor") or "")
            ):
                fetch_error = fetch_error or RuntimeError("无该日因子数据")
            else:
                as_of = precious_payload_as_of(payload)
                return succeeded(
                    format_success(
                        spec,
                        payload,
                        as_of_note=as_of or "最新可用日",
                        inferred=path_inferred,
                        path=path,
                    ),
                    payload,
                    path=path,
                    inferred=path_inferred,
                    as_of=as_of or None,
                )
    if fetch_error is not None:
        reason = fetch_fail_reason(fetch_error)
        return failed(failure_line(spec, reason), reason, path=path)
    if payload is None:
        return failed(failure_line(spec, "返回无效"), "返回无效", path=path)
    return succeeded(
        format_success(spec, payload, inferred=path_inferred, path=path),
        payload,
        path=path,
        inferred=path_inferred,
    )


def collect_outcomes(
    api_nodes: list[dict[str, Any]],
    objective: str = "",
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> list[MaterialOutcome]:
    if not api_nodes:
        return []
    timeout = float(tool_timeout_sec or 0)
    outcomes: list[MaterialOutcome] = []
    for spec in api_nodes:
        raise_if_cancelled(cancel_event)
        outcomes.append(
            collect_one(
                spec,
                objective,
                cancel_event=cancel_event,
                deadline=deadline,
                timeout=timeout,
            )
        )
    return outcomes


def join_materials(outcomes: list[MaterialOutcome]) -> str | None:
    return join_material_lines(outcomes, ALL_FAILED)


def collect_materials(
    api_nodes: list[dict[str, Any]],
    objective: str = "",
    *,
    cancel_event: threading.Event | None,
    deadline: float,
    tool_timeout_sec: float,
) -> str | None:
    """旧签名：直接返回注入提示词的材料文本。"""
    return join_materials(
        collect_outcomes(
            api_nodes,
            objective,
            cancel_event=cancel_event,
            deadline=deadline,
            tool_timeout_sec=tool_timeout_sec,
        )
    )


class DataApiHandler(NodeHandler):
    type = "data_api"
    material_prefix = MATERIAL_PREFIX
    material_system_extra = SYSTEM_EXTRA
    material_order = 20

    def validate_node(self, node: Mapping[str, Any]) -> None:
        # 保存期即拒绝的形状：目录里任何合法端点都不含这些字符。
        for key in ("endpoint", "legacyEndpoint"):
            if _fin_policy.fin_path_has_traversal(as_text(node["data"].get(key))):
                raise ValueError(TRAVERSAL_ERROR)

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        if not graph.reaches(node["id"], graph.ids_of_type("prompt")):
            raise ValueError(MUST_REACH_PROMPT)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return data_api_spec(node)

    def collect(self, specs, objective, *, cancel_event, deadline, tool_timeout_sec):
        return collect_outcomes(
            specs,
            objective,
            cancel_event=cancel_event,
            deadline=deadline,
            tool_timeout_sec=tool_timeout_sec,
        )

    def join(self, outcomes):
        return join_materials(outcomes)


HANDLER = DataApiHandler()
