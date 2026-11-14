"""Tools exposed to bots. Handlers take identity from the trusted context only."""
from __future__ import annotations

import asyncio
from typing import Any

from invstbot_toolbus import ToolContext, ToolRegistry, object_schema

from .market import UnknownSymbol, normalize_symbol

_SYMBOL = {"type": "string", "minLength": 1, "maxLength": 32}


def _user_id(ctx: ToolContext) -> int:
    if not ctx.identity.user_id:
        raise PermissionError("this tool needs a signed-in user")
    return int(ctx.identity.user_id)


def build_registry() -> ToolRegistry:
    registry = ToolRegistry()

    @registry.tool(
        "instrument_search",
        "Search instruments by symbol or name. Returns symbol, name, kind and currency.",
        object_schema({"query": {"type": "string", "maxLength": 64},
                       "limit": {"type": "integer", "minimum": 1, "maximum": 20}}, ["query"]),
    )
    async def instrument_search(args: dict[str, Any], ctx: ToolContext) -> Any:
        return await ctx.services["market"].search(args["query"], args.get("limit", 8))

    @registry.tool(
        "market_quote",
        "Latest price, previous close and daily change for one instrument symbol.",
        object_schema({"symbol": _SYMBOL}, ["symbol"]),
    )
    async def market_quote(args: dict[str, Any], ctx: ToolContext) -> Any:
        try:
            return await ctx.services["market"].quote(args["symbol"])
        except UnknownSymbol as exc:
            return {"error": str(exc), "hint": "use instrument_search to find a valid symbol"}

    @registry.tool(
        "market_history",
        "Daily closing prices for one instrument over the last N days (2-120).",
        object_schema({"symbol": _SYMBOL, "days": {"type": "integer", "minimum": 2, "maximum": 120}},
                      ["symbol"]),
    )
    async def market_history(args: dict[str, Any], ctx: ToolContext) -> Any:
        try:
            points = await ctx.services["market"].history(args["symbol"], args.get("days", 20))
        except UnknownSymbol as exc:
            return {"error": str(exc)}
        closes = [p["close"] for p in points]
        return {
            "symbol": normalize_symbol(args["symbol"]),
            "points": points,
            "summary": {
                "first": closes[0], "last": closes[-1], "high": max(closes), "low": min(closes),
                "change_pct": round((closes[-1] / closes[0] - 1) * 100, 2),
            },
        }

    @registry.tool("watchlist_list", "List the user's watchlist symbols with latest quotes.")
    async def watchlist_list(args: dict[str, Any], ctx: ToolContext) -> Any:
        store, market = ctx.services["store"], ctx.services["market"]
        symbols = await asyncio.to_thread(store.watchlist, _user_id(ctx))
        quotes = []
        for symbol in symbols:
            try:
                quotes.append(await market.quote(symbol))
            except UnknownSymbol:
                quotes.append({"symbol": symbol, "error": "no data"})
        return {"symbols": symbols, "quotes": quotes}

    @registry.tool(
        "watchlist_add",
        "Add an instrument symbol to the user's watchlist.",
        object_schema({"symbol": _SYMBOL}, ["symbol"]),
        access="write",
        credential_scope="user",
    )
    async def watchlist_add(args: dict[str, Any], ctx: ToolContext) -> Any:
        symbol = normalize_symbol(args["symbol"])
        try:
            await ctx.services["market"].quote(symbol)
        except UnknownSymbol:
            return {"ok": False, "error": f"unknown symbol: {symbol}"}
        added = await asyncio.to_thread(ctx.services["store"].watch_add, _user_id(ctx), symbol)
        return {"ok": True, "symbol": symbol, "already_present": not added}

    @registry.tool(
        "watchlist_remove",
        "Remove an instrument symbol from the user's watchlist.",
        object_schema({"symbol": _SYMBOL}, ["symbol"]),
        access="write",
        credential_scope="user",
    )
    async def watchlist_remove(args: dict[str, Any], ctx: ToolContext) -> Any:
        symbol = normalize_symbol(args["symbol"])
        removed = await asyncio.to_thread(ctx.services["store"].watch_remove, _user_id(ctx), symbol)
        return {"ok": removed, "symbol": symbol}

    return registry
