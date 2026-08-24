"""/api/v1/composite/gold-vol-index

伦敦金波动率指数（GVZ）。默认已实现波动率代理；可选 chain_json 走完整 CBOE 方差复制。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from core.gold_vol_index import build_gold_vol_index

router = APIRouter()


@router.get("/gold-vol-index")
async def gold_vol_index(
    chain_json: str | None = Query(None, description="urlencoded JSON 期权链，有则走 full_gvz"),
    window: int = Query(30, ge=2, le=252),
) -> dict[str, Any]:
    """伦敦金 GVZ：默认 realized_proxy；?chain_json= 走完整算法。"""
    return build_gold_vol_index(window=window, chain_json=chain_json)
