# -*- coding: utf-8 -*-
"""自选分组 / 条目 / 本地搜索 / 行情缓存。"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .asset_identity import get_asset_identity_resolver
from .auth import get_current_user
from .background_tasks import BackgroundTaskRejected, spawn_background_task
from .db import get_conn, quote_cache_has_as_of, table_columns
from .market_time import normalize_quote_as_of
from .quotes import is_stale, refresh_quotes_for_items
from .service_role import current_role
from .tasksdk.ifund_client import IfundClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/watchlist", tags=["watchlist"])
search_router = APIRouter(tags=["search"])

_DEFAULT_GROUP_NAME = "默认"
_ITEM_TYPES = ("stock", "hk", "us", "fund", "metal")
_INLINE_REFRESH_SECONDS = 8.0


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class GroupPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    is_default: Optional[bool] = None


class WatchlistIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=128)
    type: str = Field(pattern="^(stock|hk|us|fund|metal)$")
    market: Optional[str] = Field(default=None, max_length=16)
    exchange: Optional[str] = Field(default=None, max_length=16)
    group_id: Optional[int] = None


def _group_dict(row, item_count: int | None = None) -> dict:
    data = {
        "id": row["id"],
        "name": row["name"],
        "is_default": bool(row["is_default"]),
        "item_count": (
            item_count
            if item_count is not None
            else int(row["item_count"] if "item_count" in row.keys() else 0)
        ),
    }
    return data


def _item_dict(row) -> dict:
    return {
        "id": row["id"],
        "symbol": row["symbol"],
        "name": row["name"],
        "type": row["type"],
        "market": row["market"],
        "exchange": row["exchange"] if "exchange" in row.keys() else None,
        "group_id": row["group_id"],
    }


def _group_item_count(conn, group_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM watchlist_item WHERE group_id = ?", (group_id,)
    ).fetchone()
    return int(row["n"] if row else 0)


def ensure_default_group(conn, user_id: int) -> dict:
    row = conn.execute(
        "SELECT id, name, is_default FROM watchlist_group "
        "WHERE user_id = ? AND is_default = 1",
        (user_id,),
    ).fetchone()
    if row:
        return dict(row)
    # 已有组但无默认：把 sort 最小的升为默认
    any_row = conn.execute(
        "SELECT id, name, is_default FROM watchlist_group "
        "WHERE user_id = ? ORDER BY sort, id LIMIT 1",
        (user_id,),
    ).fetchone()
    if any_row:
        conn.execute(
            "UPDATE watchlist_group SET is_default = 1 WHERE id = ? AND user_id = ?",
            (any_row["id"], user_id),
        )
        return {"id": any_row["id"], "name": any_row["name"], "is_default": 1}
    try:
        cur = conn.execute(
            "INSERT INTO watchlist_group (user_id, name, is_default, sort) VALUES (?, ?, 1, 0)",
            (user_id, _DEFAULT_GROUP_NAME),
        )
        return {"id": cur.lastrowid, "name": _DEFAULT_GROUP_NAME, "is_default": 1}
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT id, name, is_default FROM watchlist_group "
            "WHERE user_id = ? AND is_default = 1",
            (user_id,),
        ).fetchone()
        if row:
            return dict(row)
        raise


def _get_owned_group(conn, user_id: int, group_id: int):
    row = conn.execute(
        "SELECT id, name, is_default, sort FROM watchlist_group "
        "WHERE id = ? AND user_id = ?",
        (group_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="分组不存在")
    return row


def _catalog_matches(conn, symbol: str, type_: str | None = None) -> list:
    candidates = get_asset_identity_resolver().lookup_tokens(symbol)
    if not candidates:
        return []
    params = list(candidates)
    columns = table_columns(conn, "security_catalog")
    extra = ", instrument_type" if "instrument_type" in columns else ""
    sql = (
        f"SELECT id, code, name, type, market, exchange{extra} FROM security_catalog "
        f"WHERE lower(code) IN ({','.join('?' for _ in params)})"
    )
    args: list = [c.lower() for c in params]
    if type_:
        sql += " AND type = ?"
        args.append(type_)
    sql += " ORDER BY id"
    return list(conn.execute(sql, args).fetchall())


def _catalog_lookup(conn, symbol: str, type_: str | None = None):
    """Compatibility helper for tests and older internal callers."""
    rows = _catalog_matches(conn, symbol, type_)
    return rows[0] if rows else None


@router.get("/groups")
def list_groups(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        ensure_default_group(conn, user["id"])
        rows = conn.execute(
            """
            SELECT g.id, g.name, g.is_default,
                   (SELECT COUNT(*) FROM watchlist_item i WHERE i.group_id = g.id) AS item_count
            FROM watchlist_group g
            WHERE g.user_id = ?
            ORDER BY g.is_default DESC, g.sort, g.id
            """,
            (user["id"],),
        ).fetchall()
    return {"groups": [_group_dict(r) for r in rows]}


@router.post("/groups", status_code=201)
def create_group(body: GroupCreate, user: dict = Depends(get_current_user)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="name 不能为空")
    with get_conn() as conn:
        ensure_default_group(conn, user["id"])
        exists = conn.execute(
            "SELECT id FROM watchlist_group WHERE user_id = ? AND name = ?",
            (user["id"], name),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="分组名称已存在")
        sort_row = conn.execute(
            "SELECT COALESCE(MAX(sort), 0) AS s FROM watchlist_group WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        try:
            cur = conn.execute(
                "INSERT INTO watchlist_group (user_id, name, is_default, sort) "
                "VALUES (?, ?, 0, ?)",
                (user["id"], name, int(sort_row["s"]) + 1),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="分组名称已存在")
        gid = cur.lastrowid
        row = conn.execute(
            "SELECT id, name, is_default FROM watchlist_group WHERE id = ?", (gid,)
        ).fetchone()
    return _group_dict(row, item_count=0)


@router.patch("/groups/{group_id}")
def patch_group(
    group_id: int, body: GroupPatch, user: dict = Depends(get_current_user)
):
    if body.name is None and body.is_default is None:
        raise HTTPException(status_code=400, detail="至少提供 name 或 is_default")
    with get_conn() as conn:
        row = _get_owned_group(conn, user["id"], group_id)
        if body.name is not None:
            name = body.name.strip()
            if not name:
                raise HTTPException(status_code=400, detail="name 不能为空")
            dup = conn.execute(
                "SELECT id FROM watchlist_group WHERE user_id = ? AND name = ? AND id != ?",
                (user["id"], name, group_id),
            ).fetchone()
            if dup:
                raise HTTPException(status_code=409, detail="分组名称已存在")
            try:
                conn.execute(
                    "UPDATE watchlist_group SET name = ? WHERE id = ? AND user_id = ?",
                    (name, group_id, user["id"]),
                )
            except sqlite3.IntegrityError:
                raise HTTPException(status_code=409, detail="分组名称已存在")
        if body.is_default is True:
            conn.execute(
                "UPDATE watchlist_group SET is_default = 0 WHERE user_id = ?",
                (user["id"],),
            )
            conn.execute(
                "UPDATE watchlist_group SET is_default = 1 WHERE id = ? AND user_id = ?",
                (group_id, user["id"]),
            )
        elif body.is_default is False and row["is_default"]:
            raise HTTPException(status_code=400, detail="至少保留一个默认分组")
        updated = conn.execute(
            """
            SELECT g.id, g.name, g.is_default,
                   (SELECT COUNT(*) FROM watchlist_item i WHERE i.group_id = g.id) AS item_count
            FROM watchlist_group g WHERE g.id = ?
            """,
            (group_id,),
        ).fetchone()
    return _group_dict(updated)


@router.delete("/groups/{group_id}", status_code=204)
def delete_group(group_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        row = _get_owned_group(conn, user["id"], group_id)
        if row["is_default"]:
            raise HTTPException(status_code=403, detail="默认分组不可删除")
        item_ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM watchlist_item WHERE group_id = ? AND user_id = ?",
                (group_id, user["id"]),
            ).fetchall()
        ]
        if item_ids:
            placeholders = ",".join("?" * len(item_ids))
            conn.execute(
                f"DELETE FROM quote_cache WHERE item_id IN ({placeholders})", item_ids
            )
            conn.execute(
                "DELETE FROM quote_cache WHERE symbol IN "
                "(SELECT symbol FROM watchlist_item WHERE group_id = ?) "
                "AND symbol NOT IN (SELECT symbol FROM watchlist_item WHERE group_id != ?)",
                (group_id, group_id),
            )
            conn.execute(
                "DELETE FROM watchlist_item WHERE group_id = ? AND user_id = ?",
                (group_id, user["id"]),
            )
        conn.execute(
            "DELETE FROM watchlist_group WHERE id = ? AND user_id = ?",
            (group_id, user["id"]),
        )
    return None


def _read_quote_rows(conn, user_id: int, group_id: int, item_types: list[str]) -> list:
    type_filter = ""
    if item_types:
        type_filter = f" AND wi.type IN ({','.join('?' for _ in item_types)})"
    as_of_col = "qc.as_of" if quote_cache_has_as_of(conn) else "NULL AS as_of"
    return conn.execute(
        f"""
        SELECT wi.id, wi.symbol, wi.name, wi.type, wi.market, wi.exchange, wi.group_id,
               qc.price, qc.change, qc.change_pct, qc.market_cap,
               qc.day_high, qc.day_low, qc.high_52w, qc.low_52w,
               {as_of_col}, qc.updated_at
        FROM watchlist_item wi
        LEFT JOIN quote_cache qc ON qc.symbol = wi.symbol
        WHERE wi.user_id = ? AND wi.group_id = ?{type_filter}
        ORDER BY wi.id
        """,
        (user_id, group_id, *item_types),
    ).fetchall()


def _quotes_payload(rows) -> dict:
    payload_items = []
    latest = None
    refresh_src = []
    for r in rows:
        if r["updated_at"] and (latest is None or r["updated_at"] > latest):
            latest = r["updated_at"]
        raw_as_of = r["as_of"] if "as_of" in r.keys() else None
        payload_items.append(
            {
                "id": r["id"],
                "symbol": r["symbol"],
                "name": r["name"],
                "price": r["price"],
                "change": r["change"],
                "change_pct": r["change_pct"],
                "market_cap": r["market_cap"],
                "day_high": r["day_high"],
                "day_low": r["day_low"],
                "high_52w": r["high_52w"],
                "low_52w": r["low_52w"],
                "as_of": normalize_quote_as_of(raw_as_of) if raw_as_of else None,
                "updated_at": r["updated_at"],
            }
        )
        if is_stale(r["updated_at"]):
            refresh_src.append(dict(r))
    return {"updated_at": latest, "items": payload_items, "refresh": refresh_src}


@router.get("/quotes")
async def list_quotes(
    group_id: Optional[int] = Query(default=None),
    type: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    item_types = [item.strip() for item in (type or "").split(",") if item.strip()]
    with get_conn() as conn:
        if group_id is None:
            group = ensure_default_group(conn, user["id"])
            group_id = group["id"]
        else:
            _get_owned_group(conn, user["id"], group_id)
        rows = _read_quote_rows(conn, user["id"], group_id, item_types)
    payload = _quotes_payload(rows)

    # The split API role has no supervisor for in-process background work, and a
    # never-quoted row would otherwise stay empty until the next poll.
    inline = current_role() == "api" or any(
        r["updated_at"] is None for r in payload["refresh"]
    )
    if payload["refresh"] and inline:
        try:
            await asyncio.wait_for(
                refresh_quotes_for_items(payload["refresh"], with_52w=False, dedupe=False),
                timeout=_INLINE_REFRESH_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - 行情失败时返回已缓存行
            logger.warning("watchlist inline quote refresh failed: %s", exc)
        with get_conn() as conn:
            rows = _read_quote_rows(conn, user["id"], group_id, item_types)
        payload = _quotes_payload(rows)
    elif payload["refresh"]:
        try:
            spawn_background_task(
                refresh_quotes_for_items(payload["refresh"], with_52w=True, rate_limit_52w=True),
                name=f"watchlist-quotes-refresh-{user['id']}-{group_id}",
            )
        except BackgroundTaskRejected:
            pass
    stale = bool(rows) and bool(payload["refresh"])
    return {"updated_at": payload["updated_at"], "stale": stale, "items": payload["items"]}


@router.get("")
def list_watchlist(
    group_id: Optional[int] = Query(default=None),
    type: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    item_types = [item.strip() for item in (type or "").split(",") if item.strip()]
    type_filter = ""
    if item_types:
        type_filter = f" AND wi.type IN ({','.join('?' for _ in item_types)})"
    with get_conn() as conn:
        if group_id is None:
            g = ensure_default_group(conn, user["id"])
            group_id = g["id"]
        group_row = _get_owned_group(conn, user["id"], group_id)
        count = _group_item_count(conn, group_id)
        rows = conn.execute(
            "SELECT wi.id, wi.symbol, wi.name, wi.type, wi.market, wi.exchange, "
            "wi.group_id FROM watchlist_item wi "
            "WHERE wi.user_id = ? AND wi.group_id = ?"
            f"{type_filter} ORDER BY wi.id",
            (user["id"], group_id, *item_types),
        ).fetchall()
    return {
        "group": _group_dict(group_row, item_count=count),
        "items": [_item_dict(r) for r in rows],
    }


@router.post("", status_code=201)
def add_watchlist(body: WatchlistIn, user: dict = Depends(get_current_user)):
    symbol = body.symbol.strip()
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    if body.type not in _ITEM_TYPES:
        raise HTTPException(
            status_code=400, detail="type 仅支持 stock|hk|us|fund|metal"
        )
    name = (body.name or "").strip()
    resolver = get_asset_identity_resolver()
    with get_conn() as conn:
        catalog_rows = _catalog_matches(conn, symbol, body.type)
        if not catalog_rows and body.type != "fund":
            catalog_rows = _catalog_matches(conn, symbol, None)
        declared_market = body.market
        if not declared_market and body.type in {"hk", "us"}:
            declared_market = body.type.upper()
        # stock/hk/us 是目录家族，不是粗类。只有基金和金属才把 type 当成 asset_kind。
        if body.type == "stock":
            asset_kind = "equity"
        elif body.type in {"fund", "metal"}:
            asset_kind = body.type
        else:
            asset_kind = None
        resolution = resolver.resolve(
            symbol,
            market=declared_market,
            exchange=body.exchange,
            asset_kind=asset_kind,
            records=(dict(row) for row in catalog_rows),
        )
        identity = resolution.open_listing()
        if identity is None:
            if resolution.ambiguous:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "标的身份存在歧义或与声明冲突",
                        "ambiguous": True,
                        "reason": resolution.reason,
                        "candidates": [
                            candidate.as_dict() for candidate in resolution.candidates
                        ],
                    },
                )
            raise HTTPException(status_code=400, detail="symbol 无法识别")
        symbol = identity.normalized_code
        market = identity.market
        exchange = identity.exchange
        name = identity.name or name
        if not name and len(catalog_rows) == 1:
            name = catalog_rows[0]["name"]
        if group_id := body.group_id:
            _get_owned_group(conn, user["id"], group_id)
        else:
            group_id = ensure_default_group(conn, user["id"])["id"]
        exists = conn.execute(
            "SELECT id FROM watchlist_item WHERE user_id = ? AND symbol = ?",
            (user["id"], symbol),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="该标的已在自选列表中")
        try:
            cur = conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user["id"], body.type, symbol, name, market, exchange, group_id),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="该标的已在自选列表中")
        item_id = cur.lastrowid
        row = conn.execute(
            "SELECT id, symbol, name, type, market, exchange, group_id "
            "FROM watchlist_item WHERE id = ?",
            (item_id,),
        ).fetchone()
    return _item_dict(row)


@router.delete("/{item_id}", status_code=204)
def delete_watchlist(item_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, symbol FROM watchlist_item WHERE id = ? AND user_id = ?",
            (item_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="自选条目不存在")
        conn.execute("DELETE FROM quote_cache WHERE item_id = ?", (item_id,))
        others = conn.execute(
            "SELECT 1 FROM watchlist_item WHERE symbol = ? AND id != ?",
            (row["symbol"], item_id),
        ).fetchone()
        if others is None:
            conn.execute("DELETE FROM quote_cache WHERE symbol = ?", (row["symbol"],))
        conn.execute(
            "DELETE FROM watchlist_item WHERE id = ? AND user_id = ?",
            (item_id, user["id"]),
        )
    return None


@search_router.get("/search/local")
def search_local(
    q: str = Query(..., min_length=1, max_length=64),
    limit: int = Query(10, ge=1, le=50),
    item_type: Optional[str] = Query(default=None, alias="type"),
    user: dict = Depends(get_current_user),
):
    """搜索证券目录；type=fund 走 iFund（场外/基金 tab），其余含场内 ETF。"""
    raw = q.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="q 不能为空")
    if (item_type or "").lower() == "fund":
        try:
            payload = IfundClient().list_funds(skip=0, limit=limit, keyword=raw)
        except Exception:  # noqa: BLE001
            return {"items": []}
        if isinstance(payload, dict):
            rows = payload.get("items")
            if not isinstance(rows, list):
                data = payload.get("data")
                rows = data.get("items") if isinstance(data, dict) else []
        elif isinstance(payload, list):
            rows = payload
        else:
            rows = []
        items = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            code = str(
                row.get("code") or row.get("fund_code") or row.get("ts_code") or ""
            ).strip()
            if "." in code:
                code = code.split(".", 1)[0]
            if not code:
                continue
            items.append(
                {
                    "code": code,
                    "name": row.get("name") or row.get("fund_name") or "",
                    "type": "fund",
                    "market": None,
                    "exchange": None,
                }
            )
        return {"items": items}
    like = f"%{raw.lower()}%"
    prefix = f"{raw.lower()}%"
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT code, name, type, market, exchange
            FROM security_catalog
            WHERE (kw LIKE ? OR lower(code) LIKE ? OR lower(name) LIKE ?)
            ORDER BY
                CASE WHEN lower(code) LIKE ? THEN 0 ELSE 1 END,
                CASE WHEN lower(name) LIKE ? THEN 0 ELSE 1 END,
                code
            LIMIT ?
            """,
            (like, like, like, prefix, like, limit),
        ).fetchall()
    return {
        "items": [
            {
                "code": r["code"],
                "name": r["name"],
                "type": r["type"],
                "market": r["market"],
                "exchange": r["exchange"],
            }
            for r in rows
        ]
    }
