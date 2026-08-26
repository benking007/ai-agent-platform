# -*- coding: utf-8 -*-
"""自选列表（第一期核心）：stock / fund 两类，按 (user_id, type, symbol) 去重。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .auth import get_current_user
from .db import get_conn

router = APIRouter(prefix="/watchlist", tags=["watchlist"])


class WatchlistIn(BaseModel):
    type: str = Field(pattern="^(stock|fund)$")
    symbol: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=128)
    market: Optional[str] = Field(default=None, max_length=16)


@router.get("")
def list_watchlist(
    type: Optional[str] = Query(default=None, pattern="^(stock|fund)$"),
    user: dict = Depends(get_current_user),
):
    """查询自选列表；type 可选（stock|fund），不传返回全部。"""
    sql = (
        "SELECT id, type, symbol, name, market, created_at "
        "FROM watchlist_item WHERE user_id = ?"
    )
    args = [user["id"]]
    if type is not None:
        sql += " AND type = ?"
        args.append(type)
    sql += " ORDER BY created_at DESC, id DESC"
    with get_conn() as conn:
        rows = conn.execute(sql, args).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("", status_code=201)
def add_watchlist(body: WatchlistIn, user: dict = Depends(get_current_user)):
    """添加自选（按 user+type+symbol 去重，重复返回 409）。"""
    symbol = body.symbol.strip()
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM watchlist_item WHERE user_id = ? AND type = ? AND symbol = ?",
            (user["id"], body.type, symbol),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="该标的已在自选列表中")
        cur = conn.execute(
            "INSERT INTO watchlist_item (user_id, type, symbol, name, market) "
            "VALUES (?, ?, ?, ?, ?)",
            (user["id"], body.type, symbol, body.name.strip(), body.market),
        )
        item_id = cur.lastrowid
    return {
        "id": item_id,
        "type": body.type,
        "symbol": symbol,
        "name": body.name.strip(),
        "market": body.market,
    }


@router.delete("/{item_id}", status_code=204)
def delete_watchlist(item_id: int, user: dict = Depends(get_current_user)):
    """删除自选（仅限本人条目，否则 404）。"""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM watchlist_item WHERE id = ? AND user_id = ?",
            (item_id, user["id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="自选条目不存在")
    return None
