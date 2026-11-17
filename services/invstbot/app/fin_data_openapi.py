# -*- coding: utf-8 -*-
"""fin-data OpenAPI 参数契约：bounds/pattern/maxLength/enum 等约束的来源。

FIN_DATA_CATALOG.json 只声明参数名 / type / required / default，不含
maximum/minimum/pattern/maxLength/enum。这些约束由 fin-data 的 openapi.json
暴露。本模块负责按需拉取并本地缓存（TTL），失败时返回 None，调用方退回
required-only 行为，绝不因声明不可用而阻断正常调用。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from typing import Any

import httpx

from . import config
from .findata_http import branded_path_aliases

logger = logging.getLogger(__name__)

_OPENAPI_TTL_SECONDS = 3600.0
_OPENAPI_TIMEOUT_SECONDS = 5.0

_lock = threading.Lock()
_spec_cache: dict[str, Any] | None = None
# None 表示从未加载；不能用 0.0，time.monotonic() 在开机不久的主机上小于 TTL。
_spec_cache_ts: float | None = None
_spec_failed: bool = False


def _openapi_url() -> str:
    return f"{config.FIN_DATA_BASE_URL}/openapi.json"


def _reset_for_tests() -> None:
    """清空缓存，供测试注入/回退场景使用。"""
    global _spec_cache, _spec_cache_ts, _spec_failed
    with _lock:
        _spec_cache = None
        _spec_cache_ts = None
        _spec_failed = False


def _inject_spec_for_tests(spec: dict[str, Any] | None) -> None:
    """写入缓存（跳过网络），供预检单测注入 openapi 声明。"""
    global _spec_cache, _spec_cache_ts, _spec_failed
    with _lock:
        _spec_cache = spec
        _spec_cache_ts = time.monotonic()
        _spec_failed = spec is None


def _fetch_openapi_spec() -> dict[str, Any] | None:
    try:
        with httpx.Client(timeout=_OPENAPI_TIMEOUT_SECONDS) as client:
            resp = client.get(_openapi_url())
    except httpx.HTTPError:
        logger.debug("fin-data openapi.json fetch failed", exc_info=True)
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
        return None
    return data


def load_openapi_spec(force: bool = False) -> dict[str, Any] | None:
    """返回缓存的 fin-data openapi.json 规范；不可用时返回 None。

    TTL 内复用缓存；失败也按同一 TTL 记忆，避免每次调用都去打上游。
    """
    global _spec_cache, _spec_cache_ts, _spec_failed
    now = time.monotonic()
    with _lock:
        if (
            not force
            and _spec_cache_ts is not None
            and now - _spec_cache_ts < _OPENAPI_TTL_SECONDS
        ):
            return _spec_cache
    spec = _fetch_openapi_spec()
    with _lock:
        _spec_cache_ts = time.monotonic()
        _spec_failed = spec is None
        _spec_cache = spec
    return spec


def endpoint_query_parameters(
    path: str, spec: Mapping[str, Any] | None
) -> dict[str, dict[str, Any]] | None:
    """返回某 GET 端点的 query 参数契约 {name: info}；缺失时返回 None。

    info 键：required/type/maximum/minimum/maxLength/minLength/pattern/enum/
    default/description。路径带模板花括号或端点不在规范中时返回 None。
    """
    if spec is None or "{" in path or "}" in path:
        return None
    paths = spec.get("paths")
    if not isinstance(paths, Mapping):
        return None
    record = paths.get(path)
    if not isinstance(record, Mapping):
        for alias in branded_path_aliases(path):
            record = paths.get(alias)
            if isinstance(record, Mapping):
                break
    if not isinstance(record, Mapping):
        return None
    operation = record.get("get")
    if not isinstance(operation, Mapping):
        return None
    parameters = operation.get("parameters")
    if not isinstance(parameters, list):
        return None
    out: dict[str, dict[str, Any]] = {}
    for parameter in parameters:
        if not isinstance(parameter, Mapping):
            continue
        if parameter.get("in") != "query":
            continue
        name = parameter.get("name")
        if not isinstance(name, str) or not name:
            continue
        out[name] = _normalize_parameter(parameter)
    return out or None


def _normalize_parameter(parameter: Mapping[str, Any]) -> dict[str, Any]:
    schema = parameter.get("schema")
    if not isinstance(schema, Mapping):
        schema = {}
    # 可选参数常写成 anyOf: [{type: string}, {type: null}]，取非 null 分支。
    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        for branch in any_of:
            if isinstance(branch, Mapping) and branch.get("type") != "null":
                schema = branch
                break
    info: dict[str, Any] = {"required": bool(parameter.get("required"))}
    for key in (
        "type",
        "maximum",
        "minimum",
        "maxLength",
        "minLength",
        "pattern",
        "enum",
        "default",
        "description",
    ):
        if key in schema:
            info[key] = schema[key]
    return info
