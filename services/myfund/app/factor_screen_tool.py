"""Deterministic single-factor market screening for the agent harness."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from .factor_catalog import (
    FACTOR_GROUP_REF_PREFIX,
    detect_factor_intent,
    detect_residual_realtime_conditions,
    factor_lookup,
    is_fin_data_market_factor,
    load_factor_catalog,
    parse_factor_group_ref,
    resolve_factor_group,
)
from .factor_insight import (
    explicit_local_factor_error,
    format_data_date_display,
    resolve_factor_value_dates,
    window_factor_unavailable_error,
)
from .proxy import canonical_upstream_error_code, public_message_for_upstream_code

FactorFetcher = Callable[[str, dict[str, Any]], Awaitable[Any]]

_FACTOR_VALUE_PATH = "/api/v1/tushare/factor/value"
_FACTOR_LIST_PATH = "/api/v1/tushare/factor/list"
_DEFAULT_LIMIT = 30
_MAX_LIMIT = 100
_TZ_SH = timezone(timedelta(hours=8))
_ASCII_NAME_RE = re.compile(r"[a-z][a-z0-9_]*(?:[.+-][a-z0-9_]+)*", re.IGNORECASE)
_FACTOR_KEY_TOKEN_RE = re.compile(
    r"(?<![a-z0-9_])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![a-z0-9_])",
    re.IGNORECASE | re.ASCII,
)
_DEFAULT_SUGGESTION_GROUP = "fundamental"


def _compact_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _clean_text(value: Any, default: str = "-", *, max_length: int = 200) -> str:
    text = " ".join(str(value).split()) if value is not None else ""
    return text[:max_length] or default


def _normalise_name(value: Any) -> str:
    return str(value or "").strip().lstrip("#").casefold()


def _name_match_span(query: str, candidate: str) -> tuple[int, int] | None:
    if not candidate:
        return None
    if _ASCII_NAME_RE.fullmatch(candidate):
        match = re.search(
            rf"(?<![a-z0-9_]){re.escape(candidate)}(?![a-z0-9_])",
            query,
            re.IGNORECASE | re.ASCII,
        )
        return match.span() if match else None
    start = query.casefold().find(candidate.casefold())
    return (start, start + len(candidate)) if start >= 0 else None


def _explicit_factor_matches(
    query: str, catalog: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    matches: list[tuple[int, int, int, dict[str, Any]]] = []
    for catalog_index, item in enumerate(catalog):
        names = [
            item.get("factor_key"),
            item.get("display_name"),
            *(item.get("aliases") or []),
        ]
        best: tuple[int, int] | None = None
        for raw_name in names:
            name = _normalise_name(raw_name)
            span = _name_match_span(query, name)
            if span is None:
                continue
            if best is None or (span[1] - span[0], -span[0]) > (
                best[1] - best[0],
                -best[0],
            ):
                best = span
        if best is not None:
            matches.append((best[0], best[1], catalog_index, dict(item)))

    # Prefer the longest name when aliases overlap (for example PEG5Y vs PEG).
    matches.sort(key=lambda match: (match[0], match[0] - match[1], match[2]))
    accepted: list[tuple[int, int, dict[str, Any]]] = []
    for start, end, _, item in matches:
        if any(
            start < used_end and end > used_start
            for used_start, used_end, _ in accepted
        ):
            continue
        accepted.append((start, end, item))
    return [item for _, _, item in accepted]


def resolve_factor_screen_query(
    query: str,
    *,
    catalog: Iterable[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Resolve one enabled factor without fuzzy guessing.

    The second result contains competing matches when the query is ambiguous.
    """

    source_catalog = [
        dict(item)
        for item in (catalog if catalog is not None else load_factor_catalog())
        if item.get("enabled")
    ]
    if _normalise_name(query).startswith(FACTOR_GROUP_REF_PREFIX):
        group_key = parse_factor_group_ref(query)
        members = (
            resolve_factor_group(group_key, catalog=source_catalog) if group_key else []
        )
        if len(members) == 1:
            return members[0], []
        return None, members
    exact = factor_lookup(query, catalog=source_catalog)
    if exact is not None and exact.get("enabled"):
        return exact, []

    explicit = _explicit_factor_matches(query, source_catalog)
    if len(explicit) == 1:
        return explicit[0], []
    if len(explicit) > 1:
        return None, explicit

    intents = detect_factor_intent(query, catalog=source_catalog)
    intent_items = [
        item
        for mention in intents
        if (item := factor_lookup(mention["factor_key"], catalog=source_catalog))
        is not None
    ]
    if len(intent_items) == 1:
        return intent_items[0], []
    return None, intent_items


def _factor_suggestions(
    catalog: Iterable[Mapping[str, Any]],
) -> list[dict[str, str]]:
    members = resolve_factor_group(_DEFAULT_SUGGESTION_GROUP, catalog=catalog)
    return [
        {
            "display_name": str(item.get("display_name") or ""),
            "factor_name": str(item.get("factor_key") or ""),
            "category": str(item.get("category") or ""),
        }
        for item in members
        if str(item.get("factor_key") or "").strip()
    ]


async def _resolve_runtime_factor(
    query: str, fetcher: FactorFetcher
) -> dict[str, Any] | None:
    """Validate an explicit non-local key against the live factor directory."""

    tokens = {
        match.group(1).casefold() for match in _FACTOR_KEY_TOKEN_RE.finditer(query)
    }
    if len(tokens) != 1:
        return None
    try:
        payload = await fetcher(_FACTOR_LIST_PATH, {})
    except Exception:  # noqa: BLE001 - failure means the key cannot be validated
        return None
    if not isinstance(payload, Mapping) or not isinstance(payload.get("items"), list):
        return None
    wanted = next(iter(tokens))
    for item in payload["items"]:
        if not isinstance(item, Mapping) or item.get("enabled") is False:
            continue
        factor_name = str(item.get("factor_name") or "").strip()
        if factor_name.casefold() == wanted:
            return {
                "factor_key": factor_name,
                "display_name": f"#{factor_name}",
                "category": str(item.get("factor_type") or "技术"),
                "enabled": True,
            }
    return None


def _factor_clues(
    factor: Mapping[str, Any] | None, matches: Iterable[Mapping[str, Any]]
) -> list[dict[str, str]]:
    if factor is not None:
        items: Iterable[Mapping[str, Any]] = (factor,)
    else:
        items = matches
    clues: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        key = str(item.get("factor_key") or "").strip()
        if not key or key.casefold() in seen:
            continue
        seen.add(key.casefold())
        clues.append(
            {
                "display_name": str(item.get("display_name") or key),
                "factor_key": key,
            }
        )
    return clues


def _mixed_conditions_error(query: str, residual: Iterable[str]) -> str:
    leftover = "、".join(str(item) for item in residual if str(item).strip())
    return _compact_json(
        {
            "ok": False,
            "error": "mixed_conditions_unsupported",
            "message": (
                "单因子排序不支持叠加实时条件，请分步（先 factor_screen 再用 "
                "stock_screen）或改走 stock_screen。"
                + (f" 未纳入的实时条件：{leftover}。" if leftover else "")
            ),
            "query": _clean_text(query),
            "residual_conditions": [
                str(item) for item in residual if str(item).strip()
            ],
        }
    )


def _resolution_error(
    query: str,
    catalog: Iterable[Mapping[str, Any]],
    matches: Iterable[Mapping[str, Any]],
) -> str:
    candidates = [
        {
            "display_name": str(item.get("display_name") or ""),
            "factor_name": str(item.get("factor_key") or ""),
        }
        for item in matches
    ]
    ambiguous = len(candidates) > 1
    return _compact_json(
        {
            "ok": False,
            "error": "factor_ambiguous" if ambiguous else "factor_not_resolved",
            "message": (
                "query 同时命中多个因子，请明确指定一个因子。"
                if ambiguous
                else "无法从 query 确认因子；请使用目录中的因子名、别名或意图关键词。"
            ),
            "query": _clean_text(query),
            "candidates": candidates,
            "suggestions": _factor_suggestions(catalog),
        }
    )


def _parse_limit(args: Mapping[str, Any]) -> tuple[int | None, str]:
    raw = args.get("limit", _DEFAULT_LIMIT)
    if raw in (None, ""):
        raw = _DEFAULT_LIMIT
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        return None, "参数错误: limit 应为整数"
    return max(1, min(_MAX_LIMIT, limit)), ""


def _parse_percentile(args: Mapping[str, Any], key: str) -> tuple[float | None, str]:
    raw = args.get(key)
    if raw in (None, ""):
        return None, ""
    if isinstance(raw, bool):
        return None, f"参数错误: {key} 应为 0-1 之间的数字"
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None, f"参数错误: {key} 应为 0-1 之间的数字"
    if not math.isfinite(value) or not 0 <= value <= 1:
        return None, f"参数错误: {key} 应为 0-1 之间的数字"
    return value, ""


def _parse_trade_date(args: Mapping[str, Any]) -> tuple[str | None, str]:
    raw = str(args.get("trade_date") or "").strip()
    if not raw:
        return datetime.now(_TZ_SH).strftime("%Y%m%d"), ""
    if not re.fullmatch(r"\d{8}", raw):
        return None, "参数错误: trade_date 应为 YYYYMMDD"
    try:
        datetime.strptime(raw, "%Y%m%d").replace(tzinfo=_TZ_SH)
    except ValueError:
        return None, "参数错误: trade_date 不是有效日期"
    return raw, ""


def _finite_number(value: Any) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _format_factor_value(value: Any) -> str:
    number = _finite_number(value)
    if number is None:
        return _clean_text(value)
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _format_percentile(value: Any) -> str:
    number = _finite_number(value)
    return f"{number * 100:.2f}%" if number is not None else "-"


def _row_metric(item: Mapping[str, Any]) -> float | None:
    percentile = _finite_number(item.get("pct_rank"))
    return (
        percentile
        if percentile is not None
        else _finite_number(item.get("factor_value"))
    )


def _market_count(payload: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> int:
    raw = payload.get("count")
    if isinstance(raw, bool):
        return len(rows)
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return len(rows)
    return max(0, value)


def _upstream_tool_error(exc: BaseException) -> dict[str, str] | None:
    """Map fin-data queue_full / timeout / upstream_* onto a public tool error."""
    detail = getattr(exc, "detail", None)
    if not isinstance(detail, Mapping):
        return None
    code = canonical_upstream_error_code(
        detail.get("error_code") or detail.get("error") or detail.get("code") or ""
    )
    message = public_message_for_upstream_code(code)
    if not code or not message:
        return None
    return {"error": code, "message": message}


async def build_factor_screen(
    args: Mapping[str, Any],
    *,
    fetcher: FactorFetcher,
) -> str:
    """Resolve, fetch, filter and compactly render one market-wide factor."""

    query = _clean_text(args.get("query"), "", max_length=200)
    if not query:
        return "缺少 query：请用自然语言描述单因子选股条件"

    limit, error = _parse_limit(args)
    if error:
        return error
    direction = str(args.get("direction") or "desc").strip().lower()
    if direction not in {"asc", "desc"}:
        return "参数错误: direction 仅支持 asc 或 desc"
    pct_min, error = _parse_percentile(args, "pct_min")
    if error:
        return error
    pct_max, error = _parse_percentile(args, "pct_max")
    if error:
        return error
    if pct_min is not None and pct_max is not None and pct_min > pct_max:
        return "参数错误: pct_min 不能大于 pct_max"
    trade_date, error = _parse_trade_date(args)
    if error:
        return error

    try:
        catalog = load_factor_catalog()
        factor, matches = resolve_factor_screen_query(query, catalog=catalog)
    except (OSError, TypeError, ValueError) as exc:
        return _compact_json(
            {
                "ok": False,
                "error": "factor_catalog_unavailable",
                "message": _clean_text(exc),
            }
        )
    if factor is None and not matches:
        factor = await _resolve_runtime_factor(query, fetcher)
    clues = _factor_clues(factor, matches)
    if clues:
        residual = detect_residual_realtime_conditions(query, clues, catalog=catalog)
        if residual:
            return _mixed_conditions_error(query, residual)
    if factor is None:
        return _resolution_error(query, catalog, matches)

    factor_name = str(factor["factor_key"])
    assert limit is not None and trade_date is not None
    params: dict[str, Any] = {
        "factor_name": factor_name,
        "trade_date": trade_date,
    }
    # 上游 /factor/value 不接受 limit，截断在本工具内完成（ranked[:limit]）；
    # 曾因透传 limit 被参数契约预检拦下，勿再加回。
    wants_percentile = pct_min is not None or pct_max is not None
    if is_fin_data_market_factor(factor):
        if wants_percentile:
            return _compact_json(
                {
                    "ok": False,
                    "error": "market_factor_pct_unsupported",
                    "message": "市场级因子无个股横截面分位，不支持 pct_min/pct_max，也不传 with_pct",
                    "factor_name": factor_name,
                }
            )
    elif (
        wants_percentile
        or str(factor.get("source") or "").casefold() != "local"
        or bool(factor.get("pct_supported"))
    ):
        params["with_pct"] = True
    try:
        payload = await fetcher(_FACTOR_VALUE_PATH, params)
    except Exception as exc:  # noqa: BLE001 - keep the harness tool contract stable
        explicit = explicit_local_factor_error(
            exc
        ) or window_factor_unavailable_error(exc)
        if explicit:
            return _compact_json(
                {
                    "ok": False,
                    "error": explicit["code"],
                    "message": explicit["message"],
                    "factor_name": factor_name,
                }
            )
        mapped = _upstream_tool_error(exc)
        if mapped:
            return _compact_json(
                {
                    "ok": False,
                    "error": mapped["error"],
                    "message": mapped["message"],
                    "factor_name": factor_name,
                }
            )
        return _compact_json(
            {
                "ok": False,
                "error": "factor_data_unavailable",
                "message": "因子数据暂不可用，请稍后重试。",
                "factor_name": factor_name,
            }
        )
    explicit = explicit_local_factor_error(payload) or window_factor_unavailable_error(
        payload
    )
    if explicit:
        return _compact_json(
            {
                "ok": False,
                "error": explicit["code"],
                "message": explicit["message"],
                "factor_name": factor_name,
            }
        )
    if not isinstance(payload, Mapping) or not isinstance(payload.get("items"), list):
        return _compact_json(
            {
                "ok": False,
                "error": "factor_data_invalid",
                "message": "因子数据返回格式无法识别。",
                "factor_name": factor_name,
            }
        )

    rows = [
        item
        for item in payload["items"]
        if isinstance(item, Mapping)
        and (
            not item.get("factor_name")
            or str(item.get("factor_name")).casefold() == factor_name.casefold()
        )
    ]
    filtered: list[Mapping[str, Any]] = []
    for item in rows:
        percentile = _finite_number(item.get("pct_rank"))
        if pct_min is not None and (percentile is None or percentile < pct_min):
            continue
        if pct_max is not None and (percentile is None or percentile > pct_max):
            continue
        if _row_metric(item) is None:
            continue
        filtered.append(item)

    descending = direction == "desc"
    sort_by_percentile = any(
        _finite_number(item.get("pct_rank")) is not None for item in filtered
    )

    def ranking_key(item: Mapping[str, Any]) -> tuple[bool, float, str]:
        percentile = _finite_number(item.get("pct_rank"))
        metric = (
            percentile
            if sort_by_percentile and percentile is not None
            else _finite_number(item.get("factor_value"))
        )
        missing_primary = sort_by_percentile and percentile is None
        signed_metric = -(metric or 0.0) if descending else (metric or 0.0)
        return missing_primary, signed_metric, str(item.get("ts_code") or "")

    ranked = sorted(filtered, key=ranking_key)
    selected = ranked[:limit]
    display_name = str(factor.get("display_name") or factor_name)
    data_date, requested_date = resolve_factor_value_dates(
        payload, requested_fallback=trade_date, rows=rows
    )
    market_count = _market_count(payload, rows)
    lines = [
        f"因子选股：{display_name}（{factor_name}）",
        format_data_date_display(data_date, requested_date),
        f"市场覆盖：{market_count} 只；过滤后：{len(filtered)} 只；展示：{len(selected)} 只",
        f"排序：{'市场分位' if sort_by_percentile else '因子值'}{'降序' if descending else '升序'}",
    ]
    if pct_min is not None or pct_max is not None:
        lines.append(
            "分位区间："
            f"{_format_percentile(pct_min) if pct_min is not None else '不限'}"
            " - "
            f"{_format_percentile(pct_max) if pct_max is not None else '不限'}"
        )
    if not selected:
        lines.append("未找到符合分位条件且包含有效因子数据的股票。")
        return "\n".join(lines)

    for rank, item in enumerate(selected, 1):
        name = _clean_text(
            item.get("name") or item.get("stock_name"), "名称未知", max_length=40
        )
        ts_code = _clean_text(item.get("ts_code"), max_length=20)
        lines.append(
            f"{rank}. {name}｜ts_code={ts_code}"
            f"｜因子值={_format_factor_value(item.get('factor_value'))}"
            f"｜市场分位={_format_percentile(item.get('pct_rank'))}"
        )
    return "\n".join(lines)
