"""Tushare 路由的对外品牌前缀：``/api/v1/findata`` + 兼容 ``/api/v1/tushare``。

Tushare 是第三方品牌。数据中心公共 HTTP 前缀用 ``findata``；旧前缀过渡期
双挂同一组 handler，不改读源、sole-writer 或业务实现。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

TUSHARE_API_PREFIX = "/api/v1/tushare"
FINDATA_API_PREFIX = "/api/v1/findata"


def branded_path_aliases(path: str) -> tuple[str, ...]:
    """一条 tushare / findata 路径对应的双前缀；其它路径原样返回。"""
    if path.startswith(TUSHARE_API_PREFIX):
        return (path, FINDATA_API_PREFIX + path[len(TUSHARE_API_PREFIX) :])
    if path.startswith(FINDATA_API_PREFIX):
        return (TUSHARE_API_PREFIX + path[len(FINDATA_API_PREFIX) :], path)
    return (path,)


def findata_path(tushare_path: str) -> str:
    """把 ``/api/v1/tushare/...`` 换成公共前缀；其它路径不变。"""
    if tushare_path.startswith(TUSHARE_API_PREFIX):
        return FINDATA_API_PREFIX + tushare_path[len(TUSHARE_API_PREFIX) :]
    return tushare_path


def _full_route_path(router: APIRouter, route: APIRoute) -> str:
    path = route.path or ""
    if path.startswith(TUSHARE_API_PREFIX):
        return path
    prefix = router.prefix or ""
    if not path.startswith("/"):
        path = f"/{path}" if path else ""
    return f"{prefix.rstrip('/')}{path}"


def findata_alias_router(router: APIRouter) -> APIRouter:
    """复制 ``/api/v1/tushare*`` 路由到 ``/api/v1/findata*``，共用 endpoint。"""
    alias = APIRouter()
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        source = _full_route_path(router, route)
        if not source.startswith(TUSHARE_API_PREFIX):
            continue
        methods = sorted(
            method for method in (route.methods or set()) if method not in {"HEAD"}
        )
        if not methods:
            continue
        target = findata_path(source)
        kwargs: dict[str, Any] = {
            "methods": methods,
            "response_model": route.response_model,
            "status_code": route.status_code,
            "tags": list(route.tags or []),
            "dependencies": list(route.dependencies or []),
            "summary": route.summary,
            "description": route.description,
            "response_description": route.response_description,
            "responses": route.responses,
            "deprecated": route.deprecated,
            "name": f"{route.name}__findata" if route.name else None,
            "operation_id": (
                f"{route.unique_id}__findata"
                if getattr(route, "unique_id", None)
                else None
            ),
            "include_in_schema": route.include_in_schema,
            "response_class": route.response_class,
            "callbacks": route.callbacks,
            "openapi_extra": route.openapi_extra,
        }
        alias.add_api_route(target, route.endpoint, **kwargs)
    return alias


def include_tushare_router(app: FastAPI, router: APIRouter) -> None:
    """先挂原 ``/api/v1/tushare`` 路由，再挂同一 handler 的 findata 别名。"""
    app.include_router(router)
    alias = findata_alias_router(router)
    if alias.routes:
        app.include_router(alias)
