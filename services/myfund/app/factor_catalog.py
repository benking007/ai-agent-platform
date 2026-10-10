"""Read-only callable factor catalogue and explicit/implicit factor routing."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FACTOR_CATALOG_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "factors" / "factor_catalog.json"
)
USAGE_PLAIN_PATH = FACTOR_CATALOG_PATH.with_name("usage_plain.json")
CATALOG_SOURCES = ("tushare", "local", "pro", "event", "market", "gold", "silver")
FIN_DATA_CATALOG_FILES = {
    "tushare": "tushare_factor_catalog.json",
    "local": "local_factor_catalog.json",
    "pro": "pro_factor_catalog.json",
    "event": "event_factor_catalog.json",
    "market": "market_factor_catalog.json",
    "gold": "gold_factor_catalog.json",
    "silver": "silver_factor_catalog.json",
}
MARKET_FACTOR_SOURCE = "market"
GOLD_CATALOG_SOURCE = "gold"
SILVER_CATALOG_SOURCE = "silver"
MARKET_CATALOG_SOURCES = (GOLD_CATALOG_SOURCE, SILVER_CATALOG_SOURCE)
GOLD_FACTORS_PATH = "/api/v1/composite/gold-factors"
SILVER_FACTORS_PATH = "/api/v1/composite/silver-factors"
P0_FACTOR_COUNT = 12
COMBO_TECH_FACTOR_COUNT = 10
MARKET_AGG_FACTOR_COUNT = 13
MAX_FACTORS_PER_INSIGHT = 6
_REQUIRED_FIELDS = {
    "display_name",
    "factor_key",
    "description",
    "source",
    "factor_type",
    "category",
    "enabled",
    "intent_keywords",
    "local_fallback",
}
FACTOR_CATEGORIES = (
    "技术",
    "动量",
    "资金",
    "股东",
    "质量",
    "价值",
    "成长",
    "热度",
    "黄金",
    "白银",
    "风险",
    "事件",
    "流动性",
    "两融",
    "筹码",
    "预期",
    "规模",
)
FACTOR_SUBCATEGORIES = (
    "均线",
    "震荡指标",
    "波动与通道",
    "量价",
    "K线形态类",
    "趋势强度",
    "收益动量",
    "价格位置",
    "资金流",
    "股东行为",
    "估值",
    "质量",
    "成长",
    "市值",
    "情绪与宽度",
    "宏观与商品",
    "风险收益",
    "流动性",
    "两融",
    "筹码",
    "一致预期",
    "事件披露",
)
FACTOR_SCOPES = ("stock", "market")
FACTOR_COVERAGES = ("realtime", "daily", "weekly", "quarterly")
FACTOR_TIERS = ("P0", "P1")
FACTOR_GROUP_REF_PREFIX = "factor_group:"
_FACTOR_GROUP_REF_RE = re.compile(r"factor_group:([a-z][a-z0-9_]*)", re.IGNORECASE)
_TIER_SORT = {"P0": 0, "P1": 1}
# 分组按 category / subcategory / tier / scope 推导，禁止写死因子名单。
FACTOR_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "group_key": "tech",
        "display_name": "技术",
        "display_name_en": "Technical",
        "match": {"category": "技术"},
    },
    {
        "group_key": "momentum",
        "display_name": "动量",
        "display_name_en": "Momentum",
        "match": {"category": "动量"},
    },
    {
        "group_key": "flow",
        "display_name": "资金",
        "display_name_en": "Capital Flow",
        "match": {"category": "资金"},
    },
    {
        "group_key": "holder",
        "display_name": "股东",
        "display_name_en": "Holder",
        "match": {"category": "股东"},
    },
    {
        "group_key": "quality",
        "display_name": "质量",
        "display_name_en": "Quality",
        "match": {"category": "质量"},
    },
    {
        "group_key": "value",
        "display_name": "价值",
        "display_name_en": "Value",
        "match": {"category": "价值"},
    },
    {
        "group_key": "growth",
        "display_name": "成长",
        "display_name_en": "Growth",
        "match": {"category": "成长"},
    },
    {
        "group_key": "heat",
        "display_name": "热度",
        "display_name_en": "Heat",
        "match": {"category": "热度"},
    },
    {
        "group_key": "gold",
        "display_name": "黄金",
        "display_name_en": "Gold",
        "match": {"category": "黄金"},
    },
    {
        "group_key": "silver",
        "display_name": "白银",
        "display_name_en": "Silver",
        "match": {"category": "白银"},
    },
    {
        "group_key": "risk",
        "display_name": "风险",
        "display_name_en": "Risk",
        "match": {"category": "风险"},
    },
    {
        "group_key": "event",
        "display_name": "事件",
        "display_name_en": "Event",
        "match": {"category": "事件"},
    },
    {
        "group_key": "liquidity",
        "display_name": "流动性",
        "display_name_en": "Liquidity",
        "match": {"category": "流动性"},
    },
    {
        "group_key": "margin",
        "display_name": "两融",
        "display_name_en": "Margin",
        "match": {"category": "两融"},
    },
    {
        "group_key": "chips",
        "display_name": "筹码",
        "display_name_en": "Chips",
        "match": {"category": "筹码"},
    },
    {
        "group_key": "consensus",
        "display_name": "预期",
        "display_name_en": "Consensus",
        "match": {"category": "预期"},
    },
    {
        "group_key": "size",
        "display_name": "规模",
        "display_name_en": "Size",
        "match": {"category": "规模"},
    },
    {
        "group_key": "p0",
        "display_name": "核心P0",
        "display_name_en": "Core P0",
        "match": {"tier": "P0"},
    },
    {
        "group_key": "fundamental",
        "display_name": "基本面",
        "display_name_en": "Fundamental",
        "match": {"category": ("价值", "质量", "成长")},
    },
    {
        "group_key": "commodity",
        "display_name": "商品",
        "display_name_en": "Commodity",
        "match": {"category": ("黄金", "白银")},
    },
    {
        "group_key": "market",
        "display_name": "市场级",
        "display_name_en": "Market-wide",
        "match": {"scope": "market"},
    },
    {
        "group_key": "ma",
        "display_name": "均线",
        "display_name_en": "Moving Average",
        "match": {"subcategory": "均线"},
    },
    {
        "group_key": "oscillator",
        "display_name": "震荡指标",
        "display_name_en": "Oscillator",
        "match": {"subcategory": "震荡指标"},
    },
    {
        "group_key": "vol_channel",
        "display_name": "波动与通道",
        "display_name_en": "Volatility & Channel",
        "match": {"subcategory": "波动与通道"},
    },
    {
        "group_key": "price_volume",
        "display_name": "量价",
        "display_name_en": "Price-Volume",
        "match": {"subcategory": "量价"},
    },
    {
        "group_key": "candlestick",
        "display_name": "K线形态",
        "display_name_en": "Candlestick Pattern",
        "match": {"subcategory": "K线形态类"},
    },
    {
        "group_key": "breadth",
        "display_name": "情绪与宽度",
        "display_name_en": "Breadth & Sentiment",
        "match": {"subcategory": "情绪与宽度"},
    },
    {
        "group_key": "macro_commodity",
        "display_name": "宏观与商品",
        "display_name_en": "Macro & Commodity",
        "match": {"subcategory": "宏观与商品"},
    },
)
_BROAD_FACTOR_RESEARCH_RE = re.compile(
    r"全面|深度|完整(?:分析|报告)|基本面|财务|公告|研报|新闻|资讯|资金流|"
    r"行业|同业|持仓|组合|配置|技术面|压力测试|归因",
    re.IGNORECASE,
)
_BROAD_SCREENING_RE = re.compile(
    r"筛选|扫描|选股|输出(?:列表|名单)|所有(?:企业|公司|股票|个股|标的)|"
    r"全市场|符合条件(?:的)?(?:名单|列表|企业|公司|股票|个股|标的)|"
    r"帮我(?:找出|筛出|选出)|(?:股票|个股|标的|候选|自选)池|组合",
    re.IGNORECASE,
)
# 全市场排序/榜单问法。不含裸「最高/最低」，以免误伤「茅台回购比例最高吗」。
_MARKET_WIDE_RANK_RE = re.compile(
    r"哪些(?:股票|个股|公司|标的)|"
    r"排行榜|排名|排行|榜单|"
    r"前\s*\d+\s*(?:名|只|位)|"
    r"\btop\s*\d+\b|"
    r"(?:最高|最低)的(?:前|\d+)",
    re.IGNORECASE,
)
_ENGLISH_INTENT_KEYWORD_RE = re.compile(
    r"[a-z][a-z0-9]*(?:[._+-][a-z0-9]+)*", re.IGNORECASE | re.ASCII
)
_FACTOR_HINT_MARKERS = ("【#因子路由提示】", "【因子建议】", "【全市场筛选提示】")
_ROUTING_HINT_FOOTNOTE = "（内部路由提示，仅供执行参考，勿在回复中复述本段内容。）"
# 口语实时条件词。与已命中因子关键词/别名在原文中重叠时不视为残余。
_RESIDUAL_REALTIME_CONDITION_RE = re.compile(
    r"量比|振幅|市值|换手|涨跌幅|市盈率|市净率|价格|股价|"
    r"(?<![a-z0-9_*])(?:\*?st|pe|pb)(?![a-z0-9_])",
    re.IGNORECASE,
)
_INTENT_KEYWORD_OVERRIDES = {
    # “支撑/阻力”在政策、业绩和一般技术分析语境中都很常见，不能单独等同 RSRS。
    "rsrs": ("趋势强度",),
    # 原始经营现金流数值不等同增速因子；保留明确的同比/增速问法。
    "yoy_ocf": ("经营现金流增速", "现金流同比", "现金流增速"),
    # 「股票回购」会在「哪些股票回购比例」中被切成等长更早子串，挤掉 ratio。
    # 金额仍由「回购金额」与泛词「回购」覆盖；「回购比例/占比」走目录条目。
    "act_repurchase_amt_90d": ("回购金额", "回购"),
}
# 裸「现金流」是市现率口语。经营/自由现金流是报表数值；同比、增速、增长留给 yoy_ocf。
_OCF_VALUE_CASHFLOW_RE = re.compile(
    r"(?<!经营)(?<!自由)现金流(?!同比|增速|增长)"
)


class FactorCatalogError(ValueError):
    """The local factor seed is absent or violates its stable contract."""


def _normalise_lookup(value: Any) -> str:
    return str(value or "").strip().lstrip("#").casefold()


def _clean_name_list(value: Any) -> list[str]:
    return [str(alias).strip() for alias in (value or []) if str(alias).strip()]


def _lookup_candidates(item: Mapping[str, Any]) -> list[Any]:
    """Chinese and English display names / aliases used by exact lookup."""

    return [
        item.get("factor_key"),
        item.get("display_name"),
        item.get("display_name_en"),
        *(item.get("aliases") or []),
        *(item.get("aliases_en") or []),
    ]


def _intent_search_terms(item: Mapping[str, Any]) -> list[str]:
    """Colloquial intent keywords plus English display/alias phrases."""

    factor_key = str(item.get("factor_key") or "").casefold()
    terms = [
        *_INTENT_KEYWORD_OVERRIDES.get(factor_key, item.get("intent_keywords") or []),
        str(item.get("display_name_en") or "").strip().lstrip("#"),
        *(item.get("aliases_en") or []),
    ]
    seen: set[str] = set()
    out: list[str] = []
    for raw in terms:
        keyword = str(raw or "").strip()
        folded = keyword.casefold()
        if not keyword or folded in seen:
            continue
        seen.add(folded)
        out.append(keyword)
    return out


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
        item["aliases"] = _clean_name_list(item.get("aliases"))
        item["aliases_en"] = _clean_name_list(item.get("aliases_en"))
        item["display_name_en"] = str(item.get("display_name_en") or "").strip()
        item["description_en"] = str(item.get("description_en") or "").strip()
        raw_intent_keywords = item.get("intent_keywords")
        if not isinstance(raw_intent_keywords, list):
            raise FactorCatalogError(f"因子 {key} 的 intent_keywords 必须是数组")
        intent_keywords = [
            str(keyword).strip()
            for keyword in raw_intent_keywords
            if str(keyword).strip()
        ]
        if not 1 <= len(intent_keywords) <= 6 or len(intent_keywords) != len(
            raw_intent_keywords
        ):
            raise FactorCatalogError(f"因子 {key} 的 intent_keywords 须为 1-6 个非空词")
        if len({keyword.casefold() for keyword in intent_keywords}) != len(
            intent_keywords
        ):
            raise FactorCatalogError(f"因子 {key} 的 intent_keywords 不得重复")
        item["intent_keywords"] = intent_keywords
        item["sources"] = [
            str(source).strip()
            for source in item.get("sources") or [item.get("source")]
            if str(source).strip()
        ]
        scope = str(item.get("scope") or "").strip().casefold()
        item["scope"] = scope if scope in FACTOR_SCOPES else "stock"
        subcategory = str(item.get("subcategory") or "").strip()
        item["subcategory"] = subcategory
        coverage = str(item.get("coverage") or "").strip().casefold()
        item["coverage"] = coverage if coverage in FACTOR_COVERAGES else ""
        tier = str(item.get("tier") or "").strip()
        item["tier"] = tier if tier in FACTOR_TIERS else tier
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


def _field_equals(value: Any, wanted: Any) -> bool:
    actual = str(value or "").strip()
    if isinstance(wanted, (list, tuple, set, frozenset)):
        accepted = {str(item).strip() for item in wanted if str(item).strip()}
        return actual in accepted
    return actual == str(wanted or "").strip()


def _contains_folded(value: Any, needle: str) -> bool:
    haystack = _normalise_lookup(value)
    return bool(needle) and needle in haystack


def _alias_values(item: Mapping[str, Any], *, english: bool | None = None) -> list[str]:
    if english is True:
        return list(item.get("aliases_en") or [])
    if english is False:
        return list(item.get("aliases") or [])
    return [*(item.get("aliases") or []), *(item.get("aliases_en") or [])]


def _keyword_rank(item: Mapping[str, Any], query: str) -> int | None:
    """Lower is better. None means the keyword did not hit this row."""

    wanted = _normalise_lookup(query)
    if not wanted:
        return 5
    if _normalise_lookup(item.get("factor_key")) == wanted:
        return 0
    if _normalise_lookup(item.get("display_name")) == wanted:
        return 1
    if _normalise_lookup(item.get("display_name_en")) == wanted:
        return 2
    aliases = _alias_values(item)
    if any(_normalise_lookup(alias) == wanted for alias in aliases):
        return 3
    if _contains_folded(item.get("factor_key"), wanted):
        return 4
    if _contains_folded(item.get("display_name"), wanted):
        return 5
    if _contains_folded(item.get("display_name_en"), wanted):
        return 6
    if any(_contains_folded(alias, wanted) for alias in aliases):
        return 7
    if _contains_folded(item.get("description"), wanted) or _contains_folded(
        item.get("description_en"), wanted
    ):
        return 8
    return None


def search_factors(
    *,
    q: str | None = None,
    factor_key: str | None = None,
    display_name: str | None = None,
    display_name_en: str | None = None,
    alias: str | None = None,
    alias_en: str | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    scope: str | None = None,
    tier: str | None = None,
    coverage: str | None = None,
    enabled: bool | None = None,
    source: str | None = None,
    factor_type: str | None = None,
    type_matches_category: bool = False,
    page: int | None = None,
    page_size: int | None = None,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Filter the catalogue with stable ranking and optional pagination.

    Rank when ``q`` is set: exact key > Chinese name > English name > alias >
    description hit. Ties break by tier (P0 first) then ``factor_key``.
    """

    source_catalog = list(catalog) if catalog is not None else load_factor_catalog()
    ranked: list[tuple[int, int, str, dict[str, Any]]] = []
    for item in source_catalog:
        if factor_key and not _contains_folded(item.get("factor_key"), _normalise_lookup(factor_key)):
            continue
        if display_name and not _contains_folded(
            item.get("display_name"), _normalise_lookup(display_name)
        ):
            continue
        if display_name_en and not _contains_folded(
            item.get("display_name_en"), _normalise_lookup(display_name_en)
        ):
            continue
        if alias and not any(
            _contains_folded(value, _normalise_lookup(alias)) for value in _alias_values(item, english=False)
        ):
            continue
        if alias_en and not any(
            _contains_folded(value, _normalise_lookup(alias_en))
            for value in _alias_values(item, english=True)
        ):
            continue
        if category and not _field_equals(item.get("category"), category):
            continue
        if subcategory and not _field_equals(item.get("subcategory"), subcategory):
            continue
        if scope and not _field_equals(item.get("scope"), str(scope).strip().casefold()):
            continue
        if tier and not _field_equals(item.get("tier"), tier):
            continue
        if coverage and not _field_equals(
            item.get("coverage"), str(coverage).strip().casefold()
        ):
            continue
        if enabled is not None and bool(item.get("enabled")) is not bool(enabled):
            continue
        if source:
            wanted_source = source.strip().casefold()
            sources = {
                str(value).casefold()
                for value in item.get("sources") or [item.get("source")]
                if str(value).strip()
            }
            if wanted_source not in sources:
                continue
        if factor_type:
            wanted_type = factor_type.strip().casefold()
            type_hit = str(item.get("factor_type") or "").casefold() == wanted_type
            category_hit = (
                type_matches_category
                and str(item.get("category") or "").casefold() == wanted_type
            )
            if not (type_hit or category_hit):
                continue
        rank = 5
        if q is not None and str(q).strip():
            matched = _keyword_rank(item, q)
            if matched is None:
                continue
            rank = matched
        ranked.append(
            (
                rank,
                _TIER_SORT.get(str(item.get("tier") or ""), 9),
                str(item.get("factor_key") or ""),
                dict(item),
            )
        )
    ranked.sort(key=lambda row: (row[0], row[1], row[2].casefold()))
    items = [row[3] for row in ranked]
    total = len(items)
    paginate = page is not None or page_size is not None
    resolved_page = 1
    resolved_size = total if total else 0
    if paginate:
        try:
            resolved_page = max(1, int(page or 1))
        except (TypeError, ValueError):
            resolved_page = 1
        try:
            resolved_size = max(1, min(200, int(page_size or 20)))
        except (TypeError, ValueError):
            resolved_size = 20
        start = (resolved_page - 1) * resolved_size
        items = items[start : start + resolved_size]
    payload: dict[str, Any] = {
        "total": total,
        "count": len(items),
        "items": items,
    }
    if paginate:
        payload["page"] = resolved_page
        payload["page_size"] = resolved_size
    return payload


def list_factor_groups() -> list[dict[str, Any]]:
    """Return group metadata without expanding members."""

    return [dict(group) for group in FACTOR_GROUPS]


def get_factor_group(group_key: Any) -> dict[str, Any] | None:
    wanted = parse_factor_group_ref(group_key) or _normalise_lookup(group_key)
    if not wanted:
        return None
    for group in FACTOR_GROUPS:
        if str(group["group_key"]).casefold() == wanted:
            return dict(group)
    return None


def _matches_group_rule(item: Mapping[str, Any], match: Mapping[str, Any]) -> bool:
    return all(_field_equals(item.get(field), wanted) for field, wanted in match.items())


def resolve_factor_group(
    group_key: Any,
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
    enabled_only: bool = True,
) -> list[dict[str, Any]]:
    """Resolve a group key to catalogue members via declared filter rules."""

    group = get_factor_group(group_key)
    if group is None:
        return []
    match = group.get("match") or {}
    members = [
        dict(item)
        for item in (catalog if catalog is not None else load_factor_catalog())
        if (not enabled_only or item.get("enabled")) and _matches_group_rule(item, match)
    ]
    members.sort(
        key=lambda item: (
            _TIER_SORT.get(str(item.get("tier") or ""), 9),
            str(item.get("factor_key") or "").casefold(),
        )
    )
    return members


def parse_factor_group_ref(value: Any) -> str | None:
    """Return the group key from ``factor_group:tech`` or a bare known key."""

    text = str(value or "").strip()
    if not text:
        return None
    match = _FACTOR_GROUP_REF_RE.fullmatch(text)
    if match:
        return match.group(1).casefold()
    folded = text.casefold()
    if folded.startswith(FACTOR_GROUP_REF_PREFIX):
        key = folded[len(FACTOR_GROUP_REF_PREFIX) :].strip()
        return key or None
    if any(str(group["group_key"]).casefold() == folded for group in FACTOR_GROUPS):
        return folded
    return None


def extract_factor_group_refs(*sources: Any) -> list[str]:
    """Collect ``factor_group:<key>`` references from nested assignment fields."""

    found: list[str] = []
    seen: set[str] = set()

    def walk(value: Any) -> None:
        if value is None or isinstance(value, (bool, int, float)):
            return
        if isinstance(value, Mapping):
            for item in value.values():
                walk(item)
            return
        if isinstance(value, (list, tuple, set)):
            for item in value:
                walk(item)
            return
        for match in _FACTOR_GROUP_REF_RE.finditer(str(value)):
            key = match.group(1).casefold()
            if key not in seen:
                seen.add(key)
                found.append(key)

    for source in sources:
        walk(source)
    return found


def file_content_sha256(path: str | Path) -> str:
    """Stable content fingerprint; same bytes always yield the same hex digest."""

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def factor_file_fingerprint(path: str | Path) -> dict[str, Any]:
    """Return a comparable sha256/size fingerprint for a catalogue or usage file."""

    resolved = Path(path)
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        return {
            "path": str(resolved),
            "sha256": None,
            "size": None,
            "error": str(exc),
        }
    return {
        "path": str(resolved),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
    }


def default_fin_data_factors_dir() -> Path:
    """Resolve sibling ``services/fin_data/factors`` without importing fin-data."""

    return Path(__file__).resolve().parents[2] / "fin_data" / "factors"


def _factor_item_key(item: Mapping[str, Any] | dict[str, Any]) -> str:
    return str(item.get("factor_name") or item.get("factor_key") or "").strip()


def is_combo_tech_factor(item: Mapping[str, Any] | None) -> bool:
    """True when local_fallback.calc_type is combo (local compute still exists)."""

    fallback = (item or {}).get("local_fallback") or {}
    return str(fallback.get("calc_type") or "").casefold() == "combo"


def is_market_agg_factor(item: Mapping[str, Any] | None) -> bool:
    """True when local_fallback.calc_type is market_agg.

    这只标记本地兜底计算器，不是主读路径。主路径是 fin-data ``source=market``。
    """

    fallback = (item or {}).get("local_fallback") or {}
    return str(fallback.get("calc_type") or "").casefold() == "market_agg"


def is_fin_data_market_factor(item: Mapping[str, Any] | None) -> bool:
    """市场级 mkt_*：由 fin-data market catalog 经 /factor/value 提供。"""

    if not item:
        return False
    source = str(item.get("source") or "").casefold()
    key = str(item.get("factor_key") or item.get("factor_name") or "").casefold()
    return source == MARKET_FACTOR_SOURCE or key.startswith("mkt_")


def factor_supports_pct(item: Mapping[str, Any] | None) -> bool:
    """True when the catalogue marks cross-sectional percentile as available."""

    return bool((item or {}).get("pct_supported"))


def is_local_overlay_factor(item: Mapping[str, Any] | None) -> bool:
    """Local-only combo overlays — not served by fin-data factor/value.

    Combo keys with ``pct_supported`` have been sunk to fin-data; they keep a
    local compute fallback but are no longer overlay-only. Market mkt_* factors
    are served by the fin-data market catalog and are not overlays.
    """

    return is_combo_tech_factor(item) and not factor_supports_pct(item)


def _load_json_object_list(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise FactorCatalogError(f"因子目录根节点必须是 JSON 数组：{path}")
    return [item for item in raw if isinstance(item, dict)]


def load_fin_data_factor_catalogs(
    factors_dir: str | Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Load fin-data source catalogues as a source→items map."""

    root = Path(factors_dir) if factors_dir is not None else default_fin_data_factors_dir()
    loaded: dict[str, list[dict[str, Any]]] = {}
    for source, filename in FIN_DATA_CATALOG_FILES.items():
        path = root / filename
        if not path.is_file():
            loaded[source] = []
            continue
        loaded[source] = _load_json_object_list(path)
    return loaded


def validate_upstream_factor_keys(
    upstream_items: Iterable[dict[str, Any]],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
    sources: Iterable[str] | None = None,
) -> list[str]:
    """Return missing enabled keys for every requested source.

    ``sources`` defaults to tushare/local/pro/event/market/gold/silver. Callers that only have a
    single-source upstream payload should pass ``sources`` explicitly.
    """

    wanted_sources = {
        str(source).strip().casefold()
        for source in (sources if sources is not None else CATALOG_SOURCES)
        if str(source).strip()
    }
    available = {
        _factor_item_key(item).casefold()
        for item in upstream_items
        if isinstance(item, dict) and _factor_item_key(item)
    }
    return [
        str(item["factor_key"])
        for item in (catalog or load_factor_catalog())
        if item.get("enabled")
        and not is_local_overlay_factor(item)
        and str(item.get("source") or "").casefold() in wanted_sources
        and str(item["factor_key"]).casefold() not in available
    ]


def diff_factor_catalogs(
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
    upstream_by_source: Mapping[str, Iterable[dict[str, Any]]] | None = None,
    factors_dir: str | Path | None = None,
    usage_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compare myfund language overlays with all fin-data source catalogues.

    Strategy: never block the request path. Enabled keys that exist in the
    local catalogue but are absent from fin-data are ``error``-severity (the
    mapped factor cannot be served). fin-data-only keys are informational —
    language overlay vs full fin-data catalogue is an intentional subset. enabled-flag
    disagreements are warnings.
    """

    local_items = list(catalog or load_factor_catalog())
    try:
        source_map = (
            {key: list(value) for key, value in upstream_by_source.items()}
            if upstream_by_source is not None
            else load_fin_data_factor_catalogs(factors_dir)
        )
    except (OSError, json.JSONDecodeError, FactorCatalogError) as exc:
        logger.warning("fin-data 因子目录无法读取，跳过跨库校验：%s", exc)
        source_map = {source: [] for source in CATALOG_SOURCES}

    catalog_path = FACTOR_CATALOG_PATH
    usage_resolved = Path(usage_path or USAGE_PLAIN_PATH)
    fingerprints = {
        "catalog": factor_file_fingerprint(catalog_path),
        "usage_plain": factor_file_fingerprint(usage_resolved),
        "fin_data": {
            source: factor_file_fingerprint(
                (Path(factors_dir) if factors_dir is not None else default_fin_data_factors_dir())
                / filename
            )
            for source, filename in FIN_DATA_CATALOG_FILES.items()
        },
    }

    by_source: dict[str, dict[str, Any]] = {}
    missing_enabled: list[dict[str, str]] = []
    enabled_mismatches: list[dict[str, Any]] = []
    source_mismatches: list[dict[str, str]] = []
    all_upstream: dict[str, tuple[str, dict[str, Any]]] = {}
    for source, items in source_map.items():
        for item in items:
            key = _factor_item_key(item).casefold()
            if key:
                all_upstream[key] = (source, item)

    local_by_source: dict[str, dict[str, dict[str, Any]]] = {
        source: {} for source in CATALOG_SOURCES
    }
    for item in local_items:
        source = str(item.get("source") or "").casefold()
        key = str(item.get("factor_key") or "").strip()
        if source in local_by_source and key:
            local_by_source[source][key.casefold()] = item

    for source in CATALOG_SOURCES:
        upstream_items = {
            _factor_item_key(item).casefold(): item
            for item in source_map.get(source, [])
            if _factor_item_key(item)
        }
        local_items_for_source = local_by_source.get(source, {})
        catalog_only = sorted(
            local_items_for_source[key]["factor_key"]
            for key in local_items_for_source.keys() - upstream_items.keys()
        )
        upstream_only = sorted(
            _factor_item_key(upstream_items[key])
            for key in upstream_items.keys() - local_items_for_source.keys()
        )
        for key, local_item in local_items_for_source.items():
            if key not in upstream_items:
                elsewhere = all_upstream.get(key)
                if elsewhere is not None:
                    source_mismatches.append(
                        {
                            "factor_key": str(local_item["factor_key"]),
                            "catalog_source": source,
                            "fin_data_source": elsewhere[0],
                        }
                    )
                elif local_item.get("enabled") and not is_local_overlay_factor(local_item):
                    missing_enabled.append(
                        {
                            "factor_key": str(local_item["factor_key"]),
                            "source": source,
                        }
                    )
                continue
            upstream_item = upstream_items[key]
            local_enabled = bool(local_item.get("enabled"))
            upstream_enabled = bool(upstream_item.get("enabled", True))
            if local_enabled != upstream_enabled:
                enabled_mismatches.append(
                    {
                        "factor_key": str(local_item["factor_key"]),
                        "source": source,
                        "catalog_enabled": local_enabled,
                        "fin_data_enabled": upstream_enabled,
                    }
                )
        by_source[source] = {
            "catalog_count": len(local_items_for_source),
            "fin_data_count": len(upstream_items),
            "catalog_only": catalog_only,
            "fin_data_only": upstream_only,
        }

    if missing_enabled:
        severity = "error"
    elif enabled_mismatches or source_mismatches:
        severity = "warning"
    else:
        severity = "ok"
    return {
        "severity": severity,
        "blocking": False,
        "fingerprints": fingerprints,
        "by_source": by_source,
        "missing_enabled": missing_enabled,
        "enabled_mismatches": enabled_mismatches,
        "source_mismatches": source_mismatches,
        "notes": [
            "语言覆写子集对 fin-data 全目录是有意裁剪，fin_data_only 不视为同步失败",
            "仅 enabled 目录键缺失或严重来源错配记为 error，默认不阻断主流程",
        ],
    }


def log_factor_catalog_governance(report: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Emit a diagnostic governance report; never raises into the request path."""

    try:
        payload = dict(report or diff_factor_catalogs())
    except Exception:  # noqa: BLE001 - governance must stay fail-open
        logger.warning("factor catalog governance report failed", exc_info=True)
        return {"severity": "warning", "blocking": False, "error": "report_failed"}
    severity = str(payload.get("severity") or "ok")
    missing = payload.get("missing_enabled") or []
    message = (
        "factor catalog governance severity=%s catalog_only_enabled=%s "
        "enabled_mismatches=%s source_mismatches=%s catalog_sha256=%s "
        "usage_sha256=%s"
    )
    fingerprints = payload.get("fingerprints") or {}
    args = (
        severity,
        len(missing),
        len(payload.get("enabled_mismatches") or []),
        len(payload.get("source_mismatches") or []),
        (fingerprints.get("catalog") or {}).get("sha256"),
        (fingerprints.get("usage_plain") or {}).get("sha256"),
    )
    if severity == "error":
        logger.error(message, *args)
    elif severity == "warning":
        logger.warning(message, *args)
    else:
        logger.info(message, *args)
    if missing:
        logger.error(
            "factor catalog enabled keys missing from fin-data: %s",
            ",".join(
                f"{item.get('source')}:{item.get('factor_key')}" for item in missing
            ),
        )
    return payload


def factor_lookup(
    value: Any,
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    wanted = _normalise_lookup(value)
    if not wanted:
        return None
    for item in catalog or load_factor_catalog():
        if wanted in {
            _normalise_lookup(candidate) for candidate in _lookup_candidates(item)
        }:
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
        names = [
            item.get("display_name"),
            item.get("display_name_en"),
            *(item.get("aliases") or []),
            *(item.get("aliases_en") or []),
        ]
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


def _intent_keyword_pattern(factor_key: str, keyword: str) -> tuple[str, int]:
    """Regex and flags for one colloquial intent keyword."""

    if str(factor_key or "").casefold() == "ocf_to_market" and keyword == "现金流":
        return _OCF_VALUE_CASHFLOW_RE.pattern, 0
    escaped = re.escape(keyword)
    flags = re.IGNORECASE
    if _ENGLISH_INTENT_KEYWORD_RE.fullmatch(keyword):
        escaped = rf"\b{escaped}\b"
        flags |= re.ASCII
    return escaped, flags


def detect_factor_intent(
    message: str,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Find colloquial factor intents in textual order without reading hashtags."""

    text = str(message or "")
    source_catalog = list(catalog) if catalog is not None else load_factor_catalog()
    matches: list[tuple[int, int, int, dict[str, str]]] = []
    for catalog_index, item in enumerate(source_catalog):
        if not item.get("enabled"):
            continue
        intent_keywords = _intent_search_terms(item)
        factor_key = str(item.get("factor_key") or "")
        for raw_keyword in intent_keywords:
            keyword = str(raw_keyword).strip()
            if not keyword:
                continue
            pattern, flags = _intent_keyword_pattern(factor_key, keyword)
            match = re.search(pattern, text, flags)
            if match:
                matches.append(
                    (
                        match.start(),
                        match.end(),
                        catalog_index,
                        {
                            "display_name": str(item["display_name"]),
                            "factor_key": str(item["factor_key"]),
                        },
                    )
                )
    matches.sort(key=lambda value: (value[0], value[0] - value[1], value[2]))
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    occupied: list[tuple[int, int]] = []
    for start, end, _, item in matches:
        if any(
            start < used_end
            and end > used_start
            and (start, end) != (used_start, used_end)
            for used_start, used_end in occupied
        ):
            continue
        folded = item["factor_key"].casefold()
        if folded in seen:
            continue
        seen.add(folded)
        occupied.append((start, end))
        out.append(item)
        if len(out) >= MAX_FACTORS_PER_INSIGHT:
            break
    return out


def is_explicit_factor_lookup(message: str) -> bool:
    """Return whether known ``#factor`` tags form a bounded point lookup."""

    return bool(extract_factor_mentions(message)) and not bool(
        _BROAD_FACTOR_RESEARCH_RE.search(str(message or ""))
    )


def _is_broad_market_screen(message: str) -> bool:
    text = str(message or "")
    return bool(_BROAD_SCREENING_RE.search(text) or _MARKET_WIDE_RANK_RE.search(text))


def _occupied_factor_spans(
    text: str,
    clues: list[dict[str, str]],
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[tuple[int, int]]:
    source_catalog = list(catalog) if catalog is not None else load_factor_catalog()
    by_key = {
        str(item.get("factor_key") or "").casefold(): item for item in source_catalog
    }
    occupied: list[tuple[int, int]] = []
    for clue in clues:
        key = str(clue.get("factor_key") or "").casefold()
        item = by_key.get(key) or {}
        names = [
            *_lookup_candidates(item),
            *_INTENT_KEYWORD_OVERRIDES.get(key, item.get("intent_keywords") or []),
            clue.get("display_name"),
            clue.get("factor_key"),
        ]
        for raw_name in names:
            name = str(raw_name or "").strip().lstrip("#")
            if not name:
                continue
            pattern, flags = _intent_keyword_pattern(key, name)
            for match in re.finditer(pattern, text, flags):
                occupied.append(match.span())
    return occupied


def detect_residual_realtime_conditions(
    message: str,
    clues: list[dict[str, str]],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> list[str]:
    """Return leftover realtime-condition terms that do not overlap factor clues."""

    if not clues:
        return []
    text = str(message or "")
    occupied = _occupied_factor_spans(text, clues, catalog)
    found: list[str] = []
    seen: set[str] = set()
    for match in _RESIDUAL_REALTIME_CONDITION_RE.finditer(text):
        start, end = match.span()
        if any(
            start < used_end and end > used_start for used_start, used_end in occupied
        ):
            continue
        term = match.group(0)
        folded = term.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        found.append(term)
    return found


def _format_mixed_screen_hint(
    message: str,
    clues: list[dict[str, str]],
    residual: list[str],
) -> str:
    dimensions = "／".join(item["display_name"].lstrip("#") for item in clues)
    leftover = "、".join(residual)
    return (
        f"{message}\n\n【全市场筛选提示】检测到「{dimensions}」因子与「{leftover}」等"
        "实时条件的混合请求；单因子排序不支持叠加实时条件，混合请求需分步执行"
        "（先 factor_screen 再用 stock_screen）或改走 stock_screen，"
        "不要只用 factor_screen 吞掉全部条件。"
    )


def _format_factor_screen_hint(
    message: str, source_message: str, clues: list[dict[str, str]]
) -> str:
    dimensions = "／".join(item["display_name"].lstrip("#") for item in clues)
    mapping = "、".join(
        f"{item['display_name']}→{item['factor_key']}" for item in clues
    )
    return (
        f"{message}\n\n【全市场筛选提示】检测到「{dimensions}」相关全市场筛选意图，"
        f'对应因子 {mapping}；请调用 factor_screen(query="{source_message}") '
        "按其数值/分位排序取候选，不要用 factor_insight（仅个股）逐只查。"
    )


def _catalog_item_by_key(
    catalog: Iterable[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("factor_key") or "").casefold(): item
        for item in (catalog if catalog is not None else load_factor_catalog())
        if str(item.get("factor_key") or "").strip()
    }


def _clue_source(
    clue: Mapping[str, Any],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
    by_key: Mapping[str, dict[str, Any]] | None = None,
) -> str:
    lookup = by_key if by_key is not None else _catalog_item_by_key(catalog)
    item = lookup.get(str(clue.get("factor_key") or "").casefold())
    if item is None:
        item = factor_lookup(
            clue.get("factor_key") or clue.get("display_name"),
            catalog=catalog,
        )
    return str((item or {}).get("source") or "").casefold()


def _partition_market_clues(
    clues: list[dict[str, str]],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    by_key = _catalog_item_by_key(catalog)
    gold: list[dict[str, str]] = []
    silver: list[dict[str, str]] = []
    regular: list[dict[str, str]] = []
    for clue in clues:
        source = _clue_source(clue, catalog=catalog, by_key=by_key)
        if source == GOLD_CATALOG_SOURCE:
            gold.append(clue)
        elif source == SILVER_CATALOG_SOURCE:
            silver.append(clue)
        else:
            regular.append(clue)
    return gold, silver, regular


def _partition_gold_clues(
    clues: list[dict[str, str]],
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    gold, silver, regular = _partition_market_clues(clues, catalog=catalog)
    return gold, silver + regular


FACTOR_ONLY_REGULAR_SYSTEM_EXTRA = (
    "显式 #因子轻量查询：必须直接调用且仅调用 factor_insight；"
    "依据其结构化 current、pct_rank_market、as_of、note 和 signal 回答，"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得改用 fin_data_query 拉取全市场长表，也不得扩展为深度研究。"
)
FACTOR_ONLY_GOLD_SYSTEM_EXTRA = (
    "显式 #因子轻量查询（市场级）：必须直接调用且仅调用 fin_data_query "
    f"查询 `{GOLD_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`；也可不带参数取全量六因子），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得编造 ts_code、不得走证券级点查工具、不得扩展为深度研究。"
)
FACTOR_ONLY_MIXED_SYSTEM_EXTRA = (
    "显式 #因子轻量查询：普通因子必须直接调用且仅对其调用 factor_insight；"
    "依据其结构化 current、pct_rank_market、as_of、note 和 signal 回答，"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得用 fin_data_query 拉取全市场长表。"
    "显式 #因子轻量查询（市场级）：黄金因子必须直接调用且仅对其调用 "
    f"fin_data_query 查询 `{GOLD_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`；也可不带参数取全量六因子），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "不得编造 ts_code、不得走证券级点查工具。"
    "以上均为轻量查询，不得扩展为深度研究。"
)
FACTOR_ONLY_SILVER_SYSTEM_EXTRA = (
    "显式 #因子轻量查询（市场级）：必须直接调用且仅调用 fin_data_query "
    f"查询 `{SILVER_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`；也可不带参数取全量银因子），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得编造 ts_code、不得走证券级点查工具、不得扩展为深度研究。"
)
FACTOR_ONLY_MIXED_SILVER_SYSTEM_EXTRA = (
    "显式 #因子轻量查询：普通因子必须直接调用且仅对其调用 factor_insight；"
    "依据其结构化 current、pct_rank_market、as_of、note 和 signal 回答，"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得用 fin_data_query 拉取全市场长表。"
    "显式 #因子轻量查询（市场级）：银因子必须直接调用且仅对其调用 "
    f"fin_data_query 查询 `{SILVER_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`；也可不带参数取全量银因子），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "不得编造 ts_code、不得走证券级点查工具。"
    "以上均为轻量查询，不得扩展为深度研究。"
)
FACTOR_ONLY_MARKET_BOTH_SYSTEM_EXTRA = (
    "显式 #因子轻量查询（市场级）：必须直接调用且仅调用 fin_data_query；"
    f"黄金因子查询 `{GOLD_FACTORS_PATH}`，银因子查询 `{SILVER_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得编造 ts_code、不得走证券级点查工具、不得扩展为深度研究。"
)
FACTOR_ONLY_MIXED_BOTH_SYSTEM_EXTRA = (
    "显式 #因子轻量查询：普通因子必须直接调用且仅对其调用 factor_insight；"
    "依据其结构化 current、pct_rank_market、as_of、note 和 signal 回答，"
    "优先引用 readiness 与 read_guide，不得自行改写判读；"
    "不得用 fin_data_query 拉取全市场长表。"
    "显式 #因子轻量查询（市场级）：黄金因子必须直接调用且仅对其调用 "
    f"fin_data_query 查询 `{GOLD_FACTORS_PATH}`；"
    "银因子必须直接调用且仅对其调用 "
    f"fin_data_query 查询 `{SILVER_FACTORS_PATH}`"
    '（可带 `params={"factor": "<key>"}`），'
    "依据返回的 value/percentile/state/note/as_of 回答；"
    "不得编造 ts_code、不得走证券级点查工具。"
    "以上均为轻量查询，不得扩展为深度研究。"
)


def factor_only_plan(
    mentions: Iterable[Mapping[str, Any]] | None,
    *,
    catalog: Iterable[dict[str, Any]] | None = None,
) -> tuple[list[str], str]:
    """Pick factor_only allowlist + system_extra from explicit #factor mentions.

    ``mentions`` is ``extract_factor_mentions()`` output (display_name / factor_key).
    Source classification uses the main catalogue (``factor_lookup`` / source field);
    ``gold`` / ``silver`` are market-level and cannot use security-level
    ``factor_insight``.
    """
    gold_mentions, silver_mentions, regular_mentions = _partition_market_clues(
        [
            {
                "display_name": str(item.get("display_name") or ""),
                "factor_key": str(item.get("factor_key") or ""),
            }
            for item in (mentions or [])
            if isinstance(item, Mapping)
        ],
        catalog=catalog,
    )
    if gold_mentions and silver_mentions and regular_mentions:
        return ["factor_insight", "fin_data_query"], FACTOR_ONLY_MIXED_BOTH_SYSTEM_EXTRA
    if gold_mentions and regular_mentions:
        return ["factor_insight", "fin_data_query"], FACTOR_ONLY_MIXED_SYSTEM_EXTRA
    if silver_mentions and regular_mentions:
        return (
            ["factor_insight", "fin_data_query"],
            FACTOR_ONLY_MIXED_SILVER_SYSTEM_EXTRA,
        )
    if gold_mentions and silver_mentions:
        return ["fin_data_query"], FACTOR_ONLY_MARKET_BOTH_SYSTEM_EXTRA
    if gold_mentions:
        return ["fin_data_query"], FACTOR_ONLY_GOLD_SYSTEM_EXTRA
    if silver_mentions:
        return ["fin_data_query"], FACTOR_ONLY_SILVER_SYSTEM_EXTRA
    return ["factor_insight"], FACTOR_ONLY_REGULAR_SYSTEM_EXTRA


def _format_market_factor_hint(
    clues: list[dict[str, str]],
    *,
    explicit: bool,
    path: str,
) -> str:
    """Market-level commodity factors: never instruct factor_insight(ts_code, ...)."""

    mapping = "、".join(
        f"{item['display_name']}→{item['factor_key']}" for item in clues
    )
    dimensions = "／".join(item["display_name"].lstrip("#") for item in clues)
    if len(clues) == 1:
        key = clues[0]["factor_key"]
        query = f'fin_data_query(path="{path}", params={{"factor":"{key}"}})'
    else:
        keys = "、".join(item["factor_key"] for item in clues)
        query = (
            f'fin_data_query(path="{path}") 取全量，'
            f'或分别带 params={{"factor":"<key>"}} 单查（{keys}）'
        )
    if explicit:
        return (
            f"【#因子路由提示】检测到 {mapping}。这是市场级因子，无需证券代码，"
            f"禁止编造 ts_code，也不得走证券级点查工具。"
            f"请调用 {query} 取当前值/分位/状态。"
        )
    return (
        f"【因子建议】检测到你可能在问「{dimensions}」相关维度，"
        f"目录已有对应市场级因子（{mapping}）：这是市场级因子，无需证券代码，"
        f"禁止编造 ts_code，也不得走证券级点查工具。"
        f"请调用 {query} 取当前值/分位/状态。"
    )


def _format_gold_factor_hint(clues: list[dict[str, str]], *, explicit: bool) -> str:
    """Market-level gold factors: never instruct factor_insight(ts_code, ...)."""

    return _format_market_factor_hint(clues, explicit=explicit, path=GOLD_FACTORS_PATH)


def _format_silver_factor_hint(clues: list[dict[str, str]], *, explicit: bool) -> str:
    """Market-level silver factors: never instruct factor_insight(ts_code, ...)."""

    return _format_market_factor_hint(
        clues, explicit=explicit, path=SILVER_FACTORS_PATH
    )


def _market_hint_parts(
    gold_clues: list[dict[str, str]],
    silver_clues: list[dict[str, str]],
    *,
    explicit: bool,
) -> list[str]:
    parts: list[str] = []
    if gold_clues:
        parts.append(_format_gold_factor_hint(gold_clues, explicit=explicit))
    if silver_clues:
        parts.append(_format_silver_factor_hint(silver_clues, explicit=explicit))
    return parts


def _format_regular_intent_hint(clues: list[dict[str, str]]) -> str:
    dimensions = "／".join(item["display_name"].lstrip("#") for item in clues)
    mapping = "、".join(
        f"{item['display_name']}→{item['factor_key']}" for item in clues
    )
    keys = ",".join(item["factor_key"] for item in clues)
    return (
        f"【因子建议】检测到你可能在问「{dimensions}」相关维度，"
        f"目录已有对应因子（{mapping}）：涉及这些数值维度时优先调用 "
        f"factor_insight(ts_code, factors=[{keys}]) 取当前值/分位/序列作量化证据；"
        "因子不可用再降级常规取数并注明。禁止请求/回显全市场因子长表。"
    )


def _format_regular_mention_hint(
    source_message: str, clues: list[dict[str, str]]
) -> str:
    mapping = "、".join(
        f"{item['display_name']}→{item['factor_key']}" for item in clues
    )
    keys = ",".join(item["factor_key"] for item in clues)
    if is_explicit_factor_lookup(source_message):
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
    return f"【#因子路由提示】检测到 {mapping}。{instruction}"


def _join_hint_parts(message: str, parts: list[str]) -> str:
    return f"{message}\n\n" + "\n".join(part for part in parts if part)


def _build_factor_tool_hint(
    message: str,
    *,
    routing_message: str | None = None,
) -> str:
    """Add a compact routing hint; never expand an all-market factor table."""

    if any(marker in str(message or "") for marker in _FACTOR_HINT_MARKERS):
        return message
    source_message = message if routing_message is None else routing_message
    if _is_broad_market_screen(source_message):
        screen_clues = extract_factor_mentions(source_message) or detect_factor_intent(
            source_message
        )
        if not screen_clues:
            return message
        gold_clues, silver_clues, regular_clues = _partition_market_clues(screen_clues)
        if not regular_clues:
            return _join_hint_parts(
                message,
                _market_hint_parts(gold_clues, silver_clues, explicit=False),
            )
        residual = detect_residual_realtime_conditions(source_message, regular_clues)
        if residual:
            base = _format_mixed_screen_hint(message, regular_clues, residual)
        else:
            base = _format_factor_screen_hint(message, source_message, regular_clues)
        market_parts = _market_hint_parts(gold_clues, silver_clues, explicit=False)
        if market_parts:
            return f"{base}\n" + "\n".join(market_parts)
        return base
    mentions = extract_factor_mentions(source_message)
    if mentions:
        gold_clues, silver_clues, regular_clues = _partition_market_clues(mentions)
        parts: list[str] = []
        parts.extend(_market_hint_parts(gold_clues, silver_clues, explicit=True))
        if regular_clues:
            parts.append(_format_regular_mention_hint(source_message, regular_clues))
        return _join_hint_parts(message, parts)
    intents = detect_factor_intent(source_message)
    if not intents:
        return message
    gold_clues, silver_clues, regular_clues = _partition_market_clues(intents)
    parts = []
    parts.extend(_market_hint_parts(gold_clues, silver_clues, explicit=False))
    if regular_clues:
        parts.append(_format_regular_intent_hint(regular_clues))
    return _join_hint_parts(message, parts)


def inject_factor_tool_hint(
    message: str,
    *,
    routing_message: str | None = None,
) -> str:
    """Append an internal-only footnote whenever a routing hint is injected."""

    result = _build_factor_tool_hint(message, routing_message=routing_message)
    if result == message:
        return message
    return result + _ROUTING_HINT_FOOTNOTE
