"""工作流节点对 fin-data 的最小 HTTP 客户端。

材料节点（``nodes/data_api.py``、``nodes/data_factor.py`` 的全市场筛选）都经由这里
请求，测试只需在本模块打桩（``patch("app.workflow.fin_client.get_json")``）。调用方
必须已经用 ``fin_policy`` 校验过路径；这里不再做策略判断。
"""

from __future__ import annotations

from typing import Any

import httpx

from .. import config

DEFAULT_TIMEOUT_SEC = 120.0


async def post_json(
    path: str,
    body: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    query: dict[str, Any] | None = None,
) -> Any:
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    async with httpx.AsyncClient(timeout=timeout or None) as client:
        kwargs = {"params": query} if query else {}
        response = await client.post(url, json=body, **kwargs)
        response.raise_for_status()
        return response.json()


async def get_json(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> Any:
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    async with httpx.AsyncClient(timeout=timeout or None) as client:
        response = await client.get(url, params=params or None)
        response.raise_for_status()
        return response.json()
