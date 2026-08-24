"""/api/v1/composite/gold-vol-index

伦敦金波动率指数（GVZ）。默认已实现波动率代理；可选 chain_json 走完整 CBOE 方差复制。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query

from core.gold_vol_index import build_gold_vol_index

router = APIRouter()


@router.get("/gold-vol-index")
async def gold_vol_index(
    chain_json: str | None = Query(None, description="urlencoded JSON 期权链，有则走 full_gvz"),
    window: int = Query(30, ge=2, le=252),
) -> dict[str, Any]:
    """伦敦金 GVZ：默认 realized_proxy；?chain_json= 走完整算法。

    build 内含阻塞 httpx（实时现货补尾），必须 to_thread 避免阻塞 event loop。
    """
    return await asyncio.to_thread(build_gold_vol_index, window=window, chain_json=chain_json)
