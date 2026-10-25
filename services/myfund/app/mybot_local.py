# -*- coding: utf-8 -*-
"""mybot L1 本地工具面：行情 / 日线 / daily basic / 持仓 / 自选 / 短问答。

不打 ``ensure_points_for_run``，不创建 ExpertCall。身份只认调用方传入的 user_id。
未分类闲聊走小轮次 ``run_agent``（白名单工具），不是第二套专家栈。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .agent_tool_registry import invoke_tool
from .mybot_route import Market, RouteDecision

logger = logging.getLogger(__name__)

_ANSWER_SOFT_LIMIT = 8000
_NAME_STOP = frozenset(
    {
        "现在",
        "多少",
        "行情",
        "现价",
        "涨跌",
        "盘口",
        "日线",
        "估值",
        "市值",
        "换手",
        "持仓",
        "仓位",
        "自选",
        "看看",
        "查一下",
        "帮我",
        "怎么",
        "今天",
        "一下",
        "我们",
        "你们",
        "什么",
        "这个",
        "那个",
        "最新",
        "价格",
        "多少钱",
        "请帮",
        "请问",
        "能否",
        "可以",
        "大盘",
        "上证",
        "深成",
    }
)
# 目录为空时的常见别名，避免「茅台多少钱」无代码就升级专家。
_NAME_ALIASES: dict[str, tuple[str, Market]] = {
    "茅台": ("600519", "a"),
    "贵州茅台": ("600519", "a"),
    "五粮液": ("000858", "a"),
    "宁德时代": ("300750", "a"),
    "比亚迪": ("002594", "a"),
    "腾讯": ("00700", "hk"),
    "腾讯控股": ("00700", "hk"),
}

_QUOTE_TOOLS = {
    "a": "quote_a_realtime",
    "hk": "quote_hk_realtime",
    "us": "quote_us_realtime",
    "index": "quote_index_realtime",
}
_KLINE_TOOLS = {
    "a": "kline_a_daily",
    "hk": "kline_hk_daily",
}
_LIGHT_TOOLS = (
    "quote_a_realtime",
    "quote_hk_realtime",
    "quote_us_realtime",
    "quote_index_realtime",
    "kline_a_daily",
    "kline_hk_daily",
    "stock_daily_basic",
    "myfunds_quotes",
    "watchlist_list",
)
_LIGHT_MAX_ITER = 2
_LIGHT_FALLBACK = (
    "我在。查行情、持仓或自选直接说；深度研报、自动化策略或因子再说一声，我会请专家。"
)


async def execute_local_turn(
    decision: RouteDecision,
    *,
    user_id: int,
    bot_id: int,
    text: str,
    persona: str = "",
    bot_name: str = "",
) -> str:
    """解析标的 → 调白名单工具 → 格式化。失败也返回可读文本，不抛给专家。"""
    if decision.intent == "identity":
        return _format_identity(bot_name, persona)
    if decision.intent == "chat":
        return await _execute_light_chat(
            user_id=user_id,
            bot_id=bot_id,
            text=text,
            persona=persona,
            bot_name=bot_name,
        )

    context = {
        "user_id": int(user_id),
        "bot_id": int(bot_id),
        "surface": "mybot_local",
        "_agent_run": {"surface": "mybot_local"},
    }
    symbols = list(decision.symbols)
    market = decision.market
    if decision.intent in {"quote", "kline", "daily_basic"} and not symbols:
        symbols, market = await resolve_named_symbols(text, fallback_market=market)

    if decision.intent == "quote" and not symbols and (
        market == "index" or _wants_index(text)
    ):
        raw = await invoke_tool("quote_index_realtime", {}, context=context)
        return _format_local_answer("quote", raw, heading="指数行情")

    if decision.intent in {"quote", "kline", "daily_basic"} and not symbols:
        return (
            "告诉我代码就能查，例如 `600519`、`00700.HK` 或 `usAAPL`。"
            "深度分析、复盘或选股再说一声，我会请专家。"
        )

    tool, args = _pick_tool(decision.intent, symbols, market)
    if not tool:
        return "这个日常查询我这边还没接上，换个代码或改口请专家。"

    raw = await invoke_tool(tool, args, context=context)
    heading = {
        "quote": "行情",
        "kline": "日线",
        "daily_basic": "每日估值",
        "holdings": "持仓",
        "watchlist": "自选",
    }.get(decision.intent, "查询结果")
    return _format_local_answer(decision.intent, raw, heading=heading)


async def resolve_named_symbols(
    text: str, *, fallback_market: Market | None = None
) -> tuple[list[str], Market | None]:
    message = text or ""
    for name, (code, market) in _NAME_ALIASES.items():
        if name in message:
            return [code], market
    names = [
        token
        for token in re.findall(r"[\u4e00-\u9fff]+", message)
        if 2 <= len(token) <= 4 and token not in _NAME_STOP
    ]
    for name in names:
        rows = _search_master(name)
        if not rows:
            continue
        row = rows[0]
        code = str(row.get("symbol") or row.get("ts_code") or "").strip()
        market = _market_from_row(row) or fallback_market or "a"
        digits = re.sub(r"[^0-9A-Za-z]", "", code)
        if market == "a":
            digits = re.sub(r"[^0-9]", "", code)[-6:]
        elif market == "hk":
            digits = re.sub(r"[^0-9]", "", code).zfill(5)
        if digits:
            return [digits], market
    return [], fallback_market


def _search_master(name: str) -> list[dict[str, Any]]:
    try:
        from .security_master import search_security_master

        rows = search_security_master(name, 3)
    except Exception:  # noqa: BLE001 - 目录不可用时走别名/追问代码
        logger.info("mybot local name lookup skipped", exc_info=True)
        return []
    if not rows:
        return []
    return [row if isinstance(row, dict) else dict(row) for row in rows]


def _market_from_row(row: dict[str, Any]) -> Market | None:
    market = str(row.get("market") or "").strip().upper()
    if market in {"A", "CN", "SH", "SZ", "BJ"}:
        return "a"
    if market in {"HK", "HKEX"}:
        return "hk"
    if market in {"US", "NYSE", "NASDAQ"}:
        return "us"
    ts_code = str(row.get("ts_code") or "")
    if ts_code.endswith((".SH", ".SZ", ".BJ")):
        return "a"
    if ts_code.endswith(".HK"):
        return "hk"
    return None


def _wants_index(text: str) -> bool:
    lowered = (text or "").lower()
    return any(token in lowered for token in ("大盘", "上证", "深成", "创业板指", "指数行情"))


def _pick_tool(
    intent: str, symbols: list[str], market: Market | None
) -> tuple[str | None, dict[str, Any]]:
    joined = ",".join(symbols)
    if intent == "holdings":
        return "myfunds_quotes", {}
    if intent == "watchlist":
        return "watchlist_list", {}
    if intent == "quote":
        tool = _QUOTE_TOOLS.get(market or "a")
        if not tool:
            return None, {}
        return tool, {"symbol": joined}
    if intent == "kline":
        tool = _KLINE_TOOLS.get(market or "a")
        if not tool:
            return None, {}
        return tool, {"symbol": joined, "limit": 8}
    if intent == "daily_basic":
        if (market or "a") != "a":
            return None, {}
        return "stock_daily_basic", {"symbol": joined}
    return None, {}


async def _execute_light_chat(
    *,
    user_id: int,
    bot_id: int,
    text: str,
    persona: str,
    bot_name: str,
) -> str:
    """未分类日常：小轮次 invest 循环 + 工具白名单。失败也留在 Bot。"""
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    system_extra = (
        f"你是用户的 Bot「{title}」。用一两段短中文直接回答。"
        "可以查行情、持仓、自选。不要写研报，不要创建自动化，不要承诺收益。"
        "做不到就说明，并提示用户可以说「请专家」。"
    )
    if extra:
        system_extra = f"{system_extra}\n人设：{extra}"
    context = {
        "user_id": int(user_id),
        "bot_id": int(bot_id),
        "surface": "mybot_local",
        "_agent_run": {"surface": "mybot_local"},
    }
    try:
        from .agent_runtime import run_agent

        result = await run_agent(
            "auto",
            text,
            role="invest",
            persona=extra or None,
            context=context,
            system_extra=system_extra,
            max_iter=_LIGHT_MAX_ITER,
            tools_allowlist=list(_LIGHT_TOOLS),
        )
    except Exception as exc:  # noqa: BLE001 - 轻量闲聊失败不得升专家
        logger.warning("mybot local light chat failed: %s", exc)
        return _LIGHT_FALLBACK
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return _clip(answer)
    return _LIGHT_FALLBACK


def _format_identity(bot_name: str, persona: str) -> str:
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    lines = [f"我是「{title}」。日常查行情、日线、持仓和自选我直接办。"]
    if extra:
        lines.append(extra)
    lines.append("深度分析、复盘、选股或长报告会请 MyFund 专家，需要时直接说。")
    return "\n".join(lines)


def _format_local_answer(intent: str, raw: str, *, heading: str) -> str:
    text = (raw or "").strip()
    if not text:
        return f"{heading}：没有查到数据。"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return _clip(f"{heading}\n\n{text}")
    if isinstance(data, dict) and data.get("error"):
        return f"{heading}没查到：{data.get('error')}"
    if not isinstance(data, dict):
        return _clip(f"{heading}\n\n{text}")
    if intent == "holdings":
        return _clip(_format_holdings(data))
    if intent == "watchlist":
        return _clip(_format_watchlist(data))
    if intent == "quote":
        rendered = _format_quote(data)
        if rendered:
            return _clip(rendered)
    if intent == "kline":
        rendered = _format_kline(data)
        if rendered:
            return _clip(rendered)
    if intent == "daily_basic":
        rendered = _format_daily_basic(data)
        if rendered:
            return _clip(rendered)
    return _clip(_format_generic_dict(data, heading=heading))


def _format_holdings(data: dict[str, Any]) -> str:
    items = data.get("items") if isinstance(data.get("items"), list) else []
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    count = data.get("count", len(items))
    lines = [f"持仓 {count} 条。"]
    if summary:
        bits = []
        if summary.get("market_value_cny") is not None:
            bits.append(f"市值约 {summary['market_value_cny']}")
        if summary.get("pnl_cny") is not None:
            bits.append(f"盈亏 {summary['pnl_cny']}")
        if summary.get("today_pnl_cny") is not None:
            bits.append(f"今日 {summary['today_pnl_cny']}")
        if bits:
            lines.append("，".join(str(bit) for bit in bits) + "。")
    for item in items[:12]:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol") or item.get("ts_code") or ""
        name = item.get("name") or ""
        price = item.get("price") or item.get("nav") or item.get("estimate_nav")
        lines.append(f"- {symbol} {name} {price}".strip())
    if len(items) > 12:
        lines.append(f"其余 {len(items) - 12} 条已省略。")
    if not items:
        lines.append("还没有持仓，或工具没有返回明细。")
    return "\n".join(lines)


def _format_watchlist(data: dict[str, Any]) -> str:
    items = data.get("items") if isinstance(data.get("items"), list) else []
    lines = [f"自选 {len(items)} 条。"]
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol") or item.get("ts_code") or ""
        name = item.get("name") or ""
        lines.append(f"- {symbol} {name}".strip())
    if not items:
        lines.append("自选是空的。")
    return "\n".join(lines)


def _format_quote(data: dict[str, Any]) -> str:
    items = _market_items(data)
    if items:
        lines = ["行情"]
        for item in items[:12]:
            line = _format_quote_item(item)
            if line:
                lines.append(line)
        if len(lines) > 1:
            return "\n".join(lines)
    line = _format_quote_item(data)
    if line:
        return f"行情\n{line}"
    return ""


def _format_quote_item(item: dict[str, Any]) -> str:
    symbol = item.get("symbol") or item.get("code") or item.get("ts_code") or ""
    name = item.get("name") or ""
    last = _first_present(item, ("last", "price", "close"))
    pct = _first_present(item, ("change_percent", "change_pct"))
    change = item.get("change")
    bits = [str(part) for part in (symbol, name) if part]
    if last is not None:
        bits.append(str(last))
    if pct is not None:
        bits.append(_signed_number(pct, suffix="%"))
    elif change is not None:
        bits.append(_signed_number(change))
    return ("- " + " ".join(bits)).strip() if bits else ""


def _format_kline(data: dict[str, Any]) -> str:
    rows = data.get("rows")
    if not isinstance(rows, list):
        rows = data.get("items")
    if not isinstance(rows, list) or not rows:
        return ""
    symbol = data.get("symbol") or data.get("ts_code") or ""
    lines = [f"日线 {symbol}".strip()]
    usable = [row for row in rows if isinstance(row, dict)]
    for row in usable[-8:]:
        day = row.get("trade_date") or row.get("date") or ""
        close = _first_present(row, ("close", "last", "price"))
        bits = [str(part) for part in (day, f"收 {close}" if close is not None else "") if part]
        if bits:
            lines.append("- " + " ".join(bits))
    return "\n".join(lines) if len(lines) > 1 else ""


def _format_daily_basic(data: dict[str, Any]) -> str:
    items = _market_items(data)
    row = items[0] if items else data
    if not isinstance(row, dict):
        return ""
    symbol = row.get("ts_code") or row.get("symbol") or data.get("ts_code") or ""
    name = row.get("name") or ""
    fields = (
        ("pe_ttm", "PE(TTM)"),
        ("pe", "PE"),
        ("pb", "PB"),
        ("turnover_rate_f", "换手"),
        ("turnover_rate", "换手"),
        ("total_mv", "总市值"),
        ("circ_mv", "流通市值"),
        ("close", "收盘"),
    )
    seen: set[str] = set()
    bits: list[str] = []
    for key, label in fields:
        if label in seen or row.get(key) is None:
            continue
        seen.add(label)
        bits.append(f"{label} {row[key]}")
    if not bits:
        return ""
    title = " ".join(part for part in (symbol, name) if part) or "每日估值"
    return f"每日估值 {title}\n" + "，".join(bits) + "。"


def _format_generic_dict(data: dict[str, Any], *, heading: str) -> str:
    skip = {
        "ok",
        "error",
        "source",
        "source_path",
        "available",
        "degraded",
        "reason",
        "note",
        "fetched_at",
    }
    bits = [
        f"{key} {value}"
        for key, value in data.items()
        if key not in skip and value not in (None, "", [], {})
        and not isinstance(value, (dict, list))
    ]
    if bits:
        return f"{heading}：" + "，".join(bits[:8]) + "。"
    return f"{heading}：已查到，但没有可展示的字段。"


def _market_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    items = data.get("items")
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    if isinstance(items, dict):
        return [item for item in items.values() if isinstance(item, dict)]
    rows = data.get("rows")
    if isinstance(rows, list):
        return [item for item in rows if isinstance(item, dict)]
    return []


def _first_present(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if item.get(key) is not None:
            return item[key]
    return None


def _signed_number(value: Any, *, suffix: str = "") -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"{value}{suffix}"
    sign = "+" if number > 0 else ""
    rendered = f"{number:g}"
    return f"{sign}{rendered}{suffix}"


def _clip(text: str) -> str:
    if len(text) <= _ANSWER_SOFT_LIMIT:
        return text
    return text[: _ANSWER_SOFT_LIMIT - 12] + "\n…(已截断)"
