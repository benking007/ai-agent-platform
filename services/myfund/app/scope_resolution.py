# -*- coding: utf-8 -*-
"""Deterministic user-owned scope resolution for chat requests.

This module resolves only data ranges (watchlist, watchlist group, or real
portfolio positions).  It deliberately does not classify the user's research
intent.  All database reads are isolated by ``user_id`` and failures degrade to
an explicit empty scope instead of aborting the chat request.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .agent_prompts import is_watchlist_fund_portfolio_review
from .db import get_conn

logger = logging.getLogger(__name__)

_WATCHLIST_ALL_RE = re.compile(r"我的自选|自选组合|自选池", re.IGNORECASE)
_WATCHLIST_FUNDS_RE = re.compile(
    r"自选基金|我的(?:自选)?基金|基金自选|自选.{0,8}基金", re.IGNORECASE
)
_WATCHLIST_STOCKS_RE = re.compile(r"自选股", re.IGNORECASE)
_PORTFOLIO_RE = re.compile(r"我的持仓|持仓", re.IGNORECASE)
_EXCLUSION_RE = re.compile(
    r"除(?:了)?\s*(?P<target>[^，。；;！？!?]{1,128}?)\s*(?:之外|外)",
    re.IGNORECASE,
)
_EXCLUSION_SPLIT_RE = re.compile(r"\s*(?:、|，|,|/|和|及|与)\s*")

_SCOPE_ALIASES = {
    "watchlist": "watchlist_all",
    "watchlist_all": "watchlist_all",
    "watchlist_funds": "watchlist_funds",
    "watchlist_stocks": "watchlist_stocks",
    "portfolio": "portfolio",
    "position": "portfolio",
    "positions": "portfolio",
    "group": "group",
    "exclusion": "exclusion",
}


@dataclass(frozen=True)
class ScopeRequest:
    """Structured scope request accepted by :func:`resolve_scope`."""

    scope_type: str
    group_name: str | None = None
    exclude: tuple[str, ...] = ()
    base_scope_type: str | None = None


def _normalized_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _match_key(value: Any) -> str:
    return re.sub(r"\s+", "", _normalized_text(value)).casefold()


def _scope_request(value: ScopeRequest | Mapping[str, Any]) -> ScopeRequest:
    if isinstance(value, ScopeRequest):
        return value
    if not isinstance(value, Mapping):
        return ScopeRequest(scope_type="")
    raw_exclude = value.get("exclude", value.get("excluded", ()))
    if isinstance(raw_exclude, str):
        excludes: Sequence[Any] = (raw_exclude,)
    elif isinstance(raw_exclude, Sequence):
        excludes = raw_exclude
    else:
        excludes = ()
    return ScopeRequest(
        scope_type=_normalized_text(value.get("scope_type")),
        group_name=_normalized_text(value.get("group_name") or value.get("group"))
        or None,
        exclude=tuple(item for raw in excludes if (item := _normalized_text(raw))),
        base_scope_type=_normalized_text(value.get("base_scope_type")) or None,
    )


def _canonical_scope(request: ScopeRequest) -> tuple[str, str | None, str]:
    requested = request.scope_type.strip().lower()
    raw_base = (
        (request.base_scope_type or "watchlist_all").strip()
        if requested == "exclusion"
        else request.scope_type.strip()
    )
    base = raw_base.lower()
    group_name = request.group_name
    if base.startswith("group/"):
        group_name = _normalized_text(raw_base.split("/", 1)[1]) or group_name
        base = "group"
    return _SCOPE_ALIASES.get(base, base), group_name, requested


def _exclusion_targets(message: str) -> tuple[str, ...]:
    targets: list[str] = []
    for match in _EXCLUSION_RE.finditer(str(message or "")):
        raw = _normalized_text(match.group("target")).strip("‘’'\"“”《》【】[]()（） ")
        if not raw:
            continue
        parts = [item for item in _EXCLUSION_SPLIT_RE.split(raw) if item]
        targets.extend(parts or [raw])
    return tuple(dict.fromkeys(targets))


def scope_prefilter_matches(message: str) -> bool:
    """Cheap static trigger only; this is not a research-intent decision."""

    text = str(message or "")
    return bool(
        _WATCHLIST_ALL_RE.search(text)
        or _WATCHLIST_FUNDS_RE.search(text)
        or _WATCHLIST_STOCKS_RE.search(text)
        or _PORTFOLIO_RE.search(text)
    )


def _request_from_message(
    message: str, group_names: Sequence[str] = ()
) -> ScopeRequest | None:
    text = str(message or "")
    # A group mentioned only inside "除了 X 之外" is an exclusion target, not
    # the requested base scope.
    group_search_text = _EXCLUSION_RE.sub("", text)
    matched_group = next(
        (
            name
            for name in sorted(
                group_names, key=lambda item: len(_match_key(item)), reverse=True
            )
            if _match_key(name) and _match_key(name) in _match_key(group_search_text)
        ),
        None,
    )
    if matched_group:
        scope_type = "group"
        group_name = matched_group
    elif is_watchlist_fund_portfolio_review(text):
        # Preserve the established whole-watchlist-fund review semantics while
        # moving the actual list lookup from a soft prompt rule into code.
        scope_type = "watchlist_funds"
        group_name = None
    elif _WATCHLIST_FUNDS_RE.search(text):
        scope_type = "watchlist_funds"
        group_name = None
    elif _WATCHLIST_STOCKS_RE.search(text):
        scope_type = "watchlist_stocks"
        group_name = None
    elif _WATCHLIST_ALL_RE.search(text):
        scope_type = "watchlist_all"
        group_name = None
    elif _PORTFOLIO_RE.search(text):
        scope_type = "portfolio"
        group_name = None
    else:
        return None
    return ScopeRequest(
        scope_type=scope_type,
        group_name=group_name,
        exclude=_exclusion_targets(text),
    )


def _group_rows(conn: Any, user_id: int) -> list[Any]:
    return list(
        conn.execute(
            "SELECT id, name, is_default, sort FROM watchlist_group "
            "WHERE user_id = ? ORDER BY is_default DESC, sort ASC, id ASC",
            (user_id,),
        ).fetchall()
    )


def _item_value(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _watchlist_items(
    conn: Any,
    user_id: int,
    groups: Sequence[Any],
    *,
    source: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, symbol, name, type, market, exchange, group_id "
        "FROM watchlist_item WHERE user_id = ? ORDER BY type ASC, id ASC",
        (user_id,),
    ).fetchall()
    group_names = {
        int(_item_value(row, "id", 0)): str(_item_value(row, "name", ""))
        for row in groups
    }
    return [
        {
            "symbol": str(_item_value(row, "symbol", "")),
            "type": str(_item_value(row, "type", "")),
            "market": str(_item_value(row, "market", "")),
            "name": str(_item_value(row, "name", "")),
            "source": source,
            "exchange": str(_item_value(row, "exchange", "")),
            "group_id": _item_value(row, "group_id"),
            "group_name": group_names.get(int(_item_value(row, "group_id", 0)), ""),
        }
        for row in rows
    ]


def _position_items(conn: Any, user_id: int) -> tuple[list[dict[str, Any]], int]:
    rows = conn.execute(
        "SELECT p.id AS portfolio_id, p.name AS portfolio_name, "
        "s.id AS snapshot_id, s.as_of, s.source AS snapshot_source, s.positions_json "
        "FROM portfolio p "
        "LEFT JOIN portfolio_snapshot s "
        "ON s.id = p.current_snapshot_id AND s.user_id = p.user_id "
        "WHERE p.user_id = ? AND p.status = 'active' ORDER BY p.id ASC",
        (user_id,),
    ).fetchall()
    items: list[dict[str, Any]] = []
    invalid_snapshots = 0
    for row in rows:
        raw = _item_value(row, "positions_json", "")
        if raw in (None, ""):
            continue
        try:
            positions = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError, json.JSONDecodeError):
            invalid_snapshots += 1
            continue
        if not isinstance(positions, list):
            invalid_snapshots += 1
            continue
        for position in positions:
            if not isinstance(position, Mapping):
                invalid_snapshots += 1
                continue
            metadata = position.get("metadata")
            metadata = metadata if isinstance(metadata, Mapping) else {}
            symbol = _normalized_text(position.get("symbol"))
            if not symbol:
                invalid_snapshots += 1
                continue
            items.append(
                {
                    "symbol": symbol,
                    "type": _normalized_text(position.get("asset_type")),
                    "market": _normalized_text(position.get("market")),
                    "name": _normalized_text(metadata.get("name")),
                    "source": "position",
                    "portfolio_id": int(_item_value(row, "portfolio_id", 0)),
                    "portfolio_name": str(_item_value(row, "portfolio_name", "")),
                    "snapshot_id": _item_value(row, "snapshot_id"),
                    "as_of": str(_item_value(row, "as_of", "")),
                    "snapshot_source": str(_item_value(row, "snapshot_source", "")),
                    "currency": _normalized_text(position.get("currency")),
                    "quantity": position.get("quantity"),
                    "cost_amount": position.get("cost_amount"),
                    "weight": metadata.get("weight"),
                }
            )
    return items, invalid_snapshots


def _group_mapping(
    items: Sequence[Mapping[str, Any]], *, portfolio: bool = False
) -> dict[str, list[dict[str, Any]]]:
    field = "portfolio_name" if portfolio else "group_name"
    mapping: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        name = str(item.get(field) or "").strip()
        if name:
            mapping.setdefault(name, []).append(dict(item))
    return mapping


def _item_matches(item: Mapping[str, Any], target: str) -> bool:
    key = _match_key(target)
    return bool(
        key
        and key
        in {
            _match_key(item.get("symbol")),
            _match_key(item.get("name")),
        }
    )


def _apply_exclusions(
    items: list[dict[str, Any]],
    groups: Mapping[str, Sequence[Mapping[str, Any]]],
    targets: Sequence[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    excluded_indexes: set[int] = set()
    records: list[dict[str, Any]] = []
    for target in dict.fromkeys(_normalized_text(value) for value in targets):
        if not target:
            continue
        matched = {
            index for index, item in enumerate(items) if _item_matches(item, target)
        }
        target_key = _match_key(target)
        matched_group_names = [
            name for name in groups if _match_key(name) == target_key
        ]
        if matched_group_names:
            group_items = [
                member
                for name in matched_group_names
                for member in groups.get(name, ())
            ]
            matched.update(
                index
                for index, item in enumerate(items)
                if any(item == member for member in group_items)
            )
        excluded_indexes.update(matched)
        records.append(
            {
                "query": target,
                "matched": bool(matched),
                "matched_count": len(matched),
                "items": [dict(items[index]) for index in sorted(matched)],
            }
        )
    remaining = [
        item for index, item in enumerate(items) if index not in excluded_indexes
    ]
    return remaining, records


def _degraded_result(
    scope_type: str,
    code: str,
    message: str,
    *,
    base_scope_type: str | None = None,
    excluded: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "status": "degraded",
        "scope_type": scope_type or "unknown",
        "base_scope_type": base_scope_type,
        "items": [],
        "groups": {},
        "excluded": [dict(item) for item in excluded],
        "degraded": True,
        "degradation": {"code": code, "message": message},
        "semantics": {
            "has_position_data": False,
            "watchlist_is_not_portfolio": True,
        },
    }


def _resolve_with_conn(
    conn: Any,
    user_id: int,
    request: ScopeRequest,
    *,
    groups: Sequence[Any] | None = None,
) -> dict[str, Any]:
    scope_type, group_name, requested_scope_type = _canonical_scope(request)
    base_scope_type = scope_type if requested_scope_type == "exclusion" else None
    if scope_type not in {
        "watchlist_all",
        "watchlist_funds",
        "watchlist_stocks",
        "portfolio",
        "group",
    }:
        return _degraded_result(
            requested_scope_type,
            "unsupported_scope",
            "未识别该范围类型，已降级为空范围；本轮不得猜测用户范围。",
            base_scope_type=base_scope_type,
        )

    invalid_snapshots = 0
    if scope_type == "portfolio":
        items, invalid_snapshots = _position_items(conn, user_id)
        group_map = _group_mapping(items, portfolio=True)
        semantics = {
            "has_position_data": bool(items),
            "watchlist_is_not_portfolio": True,
            "note": "持仓来自 active portfolio 的当前快照；数量、成本仅按快照原值提供。",
        }
    else:
        group_rows = list(groups) if groups is not None else _group_rows(conn, user_id)
        source = "group" if scope_type == "group" else "watchlist"
        items = _watchlist_items(conn, user_id, group_rows, source=source)
        if scope_type == "watchlist_funds":
            items = [item for item in items if item["type"] == "fund"]
        elif scope_type == "watchlist_stocks":
            items = [item for item in items if item["type"] in {"stock", "hk", "us"}]
        elif scope_type == "group":
            group_key = _match_key(group_name)
            items = [
                item
                for item in items
                if _match_key(item.get("group_name")) == group_key
            ]
        group_map = _group_mapping(items)
        semantics = {
            "has_position_data": False,
            "watchlist_is_not_portfolio": True,
            "note": "自选清单没有数量、成本或权重字段；自选不等于真实持仓。",
        }

    original_count = len(items)
    items, excluded = _apply_exclusions(items, group_map, request.exclude)
    group_map = _group_mapping(items, portfolio=scope_type == "portfolio")
    output_scope_type = (
        "exclusion" if requested_scope_type == "exclusion" else scope_type
    )
    result = {
        "status": "resolved",
        "scope_type": output_scope_type,
        "base_scope_type": base_scope_type,
        "group_name": group_name if scope_type == "group" else None,
        "items": items,
        "groups": group_map,
        "excluded": excluded,
        "degraded": False,
        "degradation": None,
        "semantics": semantics,
    }
    if invalid_snapshots:
        result.update(
            {
                "status": "degraded",
                "degraded": True,
                "degradation": {
                    "code": "portfolio_snapshot_invalid",
                    "message": (
                        f"有 {invalid_snapshots} 条持仓快照记录无效；已保留其余真实持仓，"
                        "不得补猜缺失项。"
                    ),
                },
            }
        )
    if not items:
        code = "scope_empty_after_exclusion" if original_count else "scope_empty"
        message = (
            "排除项应用后范围为空；本轮不得改用其它范围或猜测标的。"
            if original_count
            else "当前用户在该范围内没有可用数据；本轮不得猜测标的。"
        )
        result.update(
            {
                "status": "degraded",
                "degraded": True,
                "degradation": {"code": code, "message": message},
            }
        )
    return result


def resolve_scope(
    user_id: int, request: ScopeRequest | Mapping[str, Any]
) -> dict[str, Any]:
    """Resolve one structured scope request without ever raising to the caller."""

    parsed = _scope_request(request)
    try:
        uid = int(user_id)
    except (TypeError, ValueError, OverflowError):
        uid = 0
    if uid <= 0:
        return _degraded_result(
            parsed.scope_type,
            "invalid_user_id",
            "当前用户身份不可用，范围查询已降级；本轮不得猜测用户数据。",
        )
    try:
        with get_conn() as conn:
            return _resolve_with_conn(conn, uid, parsed)
    except Exception:  # noqa: BLE001 - chat boundary must remain available
        logger.exception("scope resolution query failed user_id=%s", uid)
        scope_type, _group_name, requested = _canonical_scope(parsed)
        return _degraded_result(
            "exclusion" if requested == "exclusion" else scope_type,
            "scope_query_failed",
            "用户范围数据查询失败，已降级为空范围；本轮不得猜测标的。",
            base_scope_type=(scope_type if requested == "exclusion" else None),
        )


def resolve_scope_from_message(user_id: int, message: str) -> dict[str, Any] | None:
    """Resolve a chat scope phrase, including dynamic user watchlist group names."""

    static_request = _request_from_message(message)
    try:
        uid = int(user_id)
    except (TypeError, ValueError, OverflowError):
        uid = 0
    if uid <= 0:
        if static_request is None:
            return None
        return _degraded_result(
            static_request.scope_type,
            "invalid_user_id",
            "当前用户身份不可用，范围查询已降级；本轮不得猜测用户数据。",
        )
    try:
        with get_conn() as conn:
            group_query_failed = False
            try:
                groups = _group_rows(conn, uid)
            except Exception:  # noqa: BLE001 - portfolio may still be readable
                if static_request is None:
                    return None
                groups = []
                group_query_failed = True
            request = _request_from_message(
                message, [str(_item_value(row, "name", "")) for row in groups]
            )
            if request is None:
                return None
            resolved_type, _group_name, requested_type = _canonical_scope(request)
            if group_query_failed and resolved_type != "portfolio":
                return _degraded_result(
                    requested_type,
                    "scope_query_failed",
                    "用户范围数据查询失败，已降级为空范围；本轮不得猜测标的。",
                )
            return _resolve_with_conn(conn, uid, request, groups=groups)
    except Exception:  # noqa: BLE001 - explicit degradation is part of the API
        if static_request is None:
            return None
        logger.exception("chat scope resolution failed user_id=%s", uid)
        return _degraded_result(
            static_request.scope_type,
            "scope_query_failed",
            "用户范围数据查询失败，已降级为空范围；本轮不得猜测标的。",
        )


def inject_scope_material(prompt: str, resolved_scope: Mapping[str, Any]) -> str:
    """Prepend explicit deterministic scope material to a chat user prompt."""

    payload = json.dumps(
        dict(resolved_scope), ensure_ascii=False, separators=(",", ":"), default=str
    )
    return (
        "【用户范围（确定性解析）】\n"
        "以下为按当前登录用户只读查询得到的范围事实，优先于对自选/持仓的猜测；"
        "status=degraded 时必须向用户说明数据缺口，不得自行补全。\n"
        f"{payload}\n\n"
        "【用户原始请求】\n"
        f"{prompt}"
    )


__all__ = [
    "ScopeRequest",
    "inject_scope_material",
    "resolve_scope",
    "resolve_scope_from_message",
    "scope_prefilter_matches",
]
