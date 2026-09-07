"""Read-only callable factor catalogue and ``#factor`` mention routing."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

FACTOR_CATALOG_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "factors" / "factor_catalog.json"
)
P0_FACTOR_COUNT = 12
MAX_FACTORS_PER_INSIGHT = 6
_REQUIRED_FIELDS = {
    "display_name",
    "factor_key",
    "description",
    "source",
    "factor_type",
    "category",
    "enabled",
    "local_fallback",
}
_BROAD_FACTOR_RESEARCH_RE = re.compile(
    r"全面|深度|完整(?:分析|报告)|基本面|财务|公告|研报|新闻|资讯|资金流|"
    r"行业|同业|持仓|组合|配置|技术面|压力测试|归因",
    re.IGNORECASE,
)


class FactorCatalogError(ValueError):
    """The local factor seed is absent or violates its stable contract."""


def _normalise_lookup(value: Any) -> str:
    return str(value or "").strip().lstrip("#").casefold()


@lru_cache(maxsize=4)
def _load_cached(path_text: str, mtime_ns: int) -> tuple[dict[str, Any], ...]:
    del mtime_ns
    path = Path(path_text)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FactorCatalogError(f"因子目录不存在：{path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise FactorCatalogError(f"因子目录无法读取：{exc}") from exc
    if not isinstance(raw, list):
        raise FactorCatalogError("因子目录根节点必须是 JSON 数组")
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for index, source_item in enumerate(raw):
        if not isinstance(source_item, dict):
            raise FactorCatalogError(f"因子目录第 {index + 1} 项不是对象")
        missing = sorted(_REQUIRED_FIELDS - source_item.keys())
        if missing:
            raise FactorCatalogError(
                f"因子目录第 {index + 1} 项缺少字段：{', '.join(missing)}"
            )
        item = dict(source_item)
        key = str(item.get("factor_key") or "").strip()
        display = str(item.get("display_name") or "").strip()
        if not key or not display.startswith("#"):
            raise FactorCatalogError(f"因子目录第 {index + 1} 项 key/display 无效")
        folded = key.casefold()
        if folded in seen:
            raise FactorCatalogError(f"因子目录 factor_key 重复：{key}")
        seen.add(folded)
        fallback = item.get("local_fallback")
        if not isinstance(fallback, dict) or not str(fallback.get("note") or ""):
            raise FactorCatalogError(f"因子 {key} 缺少本地兜底口径说明")
        item["factor_key"] = key
        item["display_name"] = display
        item["aliases"] = [
            str(alias).strip()
            for alias in item.get("aliases") or []
            if str(alias).strip()
        ]
        item["sources"] = [
            str(source).strip()
            for source in item.get("sources") or [item.get("source")]
            if str(source).strip()
        ]
        items.append(item)
    return tuple(items)


def load_factor_catalog(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load the local seed, automatically invalidating the cache after edits."""

    resolved = Path(path or FACTOR_CATALOG_PATH).resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = -1
    return [dict(item) for item in _load_cached(str(resolved), mtime_ns)]


def validate_upstream_factor_keys(
    upstream_items: Iterable[dict[str, Any]],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[str]:
    """Return missing enabled Tushare keys without assuming catalogue size."""

    available = {
        str(item.get("factor_name") or item.get("factor_key") or "").strip().casefold()
        for item in upstream_items
        if isinstance(item, dict)
    }
    return [
        str(item["factor_key"])
        for item in (catalog or load_factor_catalog())
        if item.get("enabled")
        and str(item.get("source") or "").casefold() == "tushare"
        and str(item["factor_key"]).casefold() not in available
    ]


def factor_lookup(
    value: Any,
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    wanted = _normalise_lookup(value)
    if not wanted:
        return None
    for item in catalog or load_factor_catalog():
        candidates = [
            item.get("factor_key"),
            item.get("display_name"),
            *(item.get("aliases") or []),
        ]
        if wanted in {_normalise_lookup(candidate) for candidate in candidates}:
            return dict(item)
    return None


def resolve_factor_requests(
    factors: Iterable[Any],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    raw = list(factors or [])
    if not raw:
        raise ValueError("factors 至少提供 1 个因子")
    if len(raw) > MAX_FACTORS_PER_INSIGHT:
        raise ValueError(f"factors 最多 {MAX_FACTORS_PER_INSIGHT} 个")
    source_catalog = list(catalog or load_factor_catalog())
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    unknown: list[str] = []
    for value in raw:
        item = factor_lookup(value, catalog=source_catalog)
        if item is None or not item.get("enabled"):
            unknown.append(str(value))
            continue
        folded = str(item["factor_key"]).casefold()
        if folded not in seen:
            seen.add(folded)
            resolved.append(item)
    if unknown:
        raise ValueError("未知或未启用因子：" + "、".join(unknown))
    return resolved


def extract_factor_mentions(
    text: str,
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Find known hashtag display names in textual order, without fuzzy guessing."""

    matches: list[tuple[int, int, dict[str, str]]] = []
    for item in catalog or load_factor_catalog():
        if not item.get("enabled"):
            continue
        names = [item["display_name"], *(item.get("aliases") or [])]
        hashtag_names = {name for name in names if str(name).startswith("#")}
        for name in hashtag_names:
            for match in re.finditer(
                re.escape(str(name)), str(text or ""), re.IGNORECASE
            ):
                matches.append(
                    (
                        match.start(),
                        -len(str(name)),
                        {
                            "display_name": str(item["display_name"]),
                            "factor_key": str(item["factor_key"]),
                        },
                    )
                )
    matches.sort(key=lambda value: (value[0], value[1]))
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    occupied: list[tuple[int, int]] = []
    for start, negative_length, item in matches:
        end = start - negative_length
        if any(
            start < used_end and end > used_start for used_start, used_end in occupied
        ):
            continue
        if item["factor_key"] not in seen:
            seen.add(item["factor_key"])
            occupied.append((start, end))
            out.append(item)
    return out[:MAX_FACTORS_PER_INSIGHT]


def is_explicit_factor_lookup(message: str) -> bool:
    """Return whether known ``#factor`` tags form a bounded point lookup."""

    return bool(extract_factor_mentions(message)) and not bool(
        _BROAD_FACTOR_RESEARCH_RE.search(str(message or ""))
    )


def inject_factor_tool_hint(message: str) -> str:
    """Add a compact routing hint; never expand an all-market factor table."""

    mentions = extract_factor_mentions(message)
    if not mentions:
        return message
    mapping = "、".join(
        f"{item['display_name']}→{item['factor_key']}" for item in mentions
    )
    keys = ",".join(item["factor_key"] for item in mentions)
    if is_explicit_factor_lookup(message):
        instruction = (
            f"直接调用 factor_insight(ts_code, factors=[{keys}]) 取数并据其输出回答；"
            "这是轻量因子点查，只使用该专用工具，禁止展开全量深析、派发子代理，"
            "也禁止请求/回显全市场因子长表。"
        )
    else:
        instruction = (
            f"先调用 factor_insight(ts_code, factors=[{keys}])，使用其规则化结论作为"
            "对应分析模块的量化证据；禁止请求/回显全市场因子长表，也不要把不同来源的"
            "同名因子当成同口径比较。因子证据需与基本面/事件交叉验证。"
        )
    return f"{message}\n\n【#因子路由提示】检测到 {mapping}。{instruction}"
