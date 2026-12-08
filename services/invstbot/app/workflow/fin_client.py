"""工作流节点对 fin-data 的最小 HTTP 客户端。

材料节点（``nodes/data_api.py``、``nodes/data_factor.py`` 的全市场筛选）都经由这里
请求，测试只需在本模块打桩（``patch("app.workflow.fin_client.get_json")``）。调用方
必须已经用 ``fin_policy`` 校验过路径；这里不再做策略判断。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .. import config
from ..open_cutover import try_read

DEFAULT_TIMEOUT_SEC = 120.0


async def post_json(
    path: str,
    body: dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    query: dict[str, Any] | None = None,
) -> Any:
    """待金融库纳入：开放库没有写入、筛选或模拟盘接口，临时仍提交 fin-data。"""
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
    """对得上的数据集走开放库。没有对应数据集时临时仍读 fin-data（待金融库纳入）。"""
    query = params or {}
    opened = await asyncio.to_thread(try_read, path, query)
    if opened is not None:
        return opened
    url = f"{config.FIN_DATA_BASE_URL}{path}"
    async with httpx.AsyncClient(timeout=timeout or None) as client:
        response = await client.get(url, params=query or None)
        response.raise_for_status()
        return response.json()
