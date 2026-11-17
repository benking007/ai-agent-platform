"""Generated fin-data inventory access, catalogue rendering, and path policy."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Mapping
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .findata_http import branded_path_aliases

SERVICE_DIR = Path(__file__).resolve().parent.parent
CATALOG_PATH = SERVICE_DIR / "FIN_DATA_CATALOG.json"

_CACHE_LOCK = threading.RLock()
_CACHE: tuple[Path, int, dict[str, Any]] | None = None

_GROUP_ALIASES = {
    "stock": ("股票数据", "/stock/", "stock-", "a-share"),
    "quote": ("market_quotes",),
    "market": ("market_quotes",),
    "financial": ("financials",),
    "fina": ("financials",),
    "flow": ("capital_flows",),
    "capital": ("capital_flows",),
    "research": ("research_news",),
    "news": ("research_news",),
    "fund": ("公募基金", "funds_etf"),
    "etf": ("ETF专题", "funds_etf"),
    "funds_etf": ("funds_etf",),
    "index": ("指数专题",),
    "macro": ("宏观经济", "macro"),
    "bond": ("债券专题", "bond", "/cb/", "rate"),
    "fut": ("期货数据", "/fut/"),
    "opt": ("期权数据", "/opt/"),
    "hk": ("港股数据", "/hk/", "hk-"),
    "us": ("美股数据", "/us/", "us-"),
    "fx": ("外汇数据", "/fx/"),
    "spot": ("现货数据", "/spot/", "/sge/"),
    "raw": ("raw",),
}

_SEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "北向资金": ("沪深港通", "hsgt", "陆股通", "持股明细"),
    "南向资金": ("港股通", "ggt", "十大成交股"),
    "个股资金流": ("个股资金流向", "moneyflow"),
    "龙虎榜": ("top-list", "top-inst", "机构交易"),
    "机构调研": ("stk_surv", "调研"),
    "股东数据": ("股东", "holder", "持有人"),
    "etf日线": ("ETF日线", "/etf/daily", "fund_daily"),
    "基金净值": ("fund nav", "基金净值", "/fund/nav"),
    "新高": ("选股", "条件", "realtime/conditions", "策略"),
    "放量": ("选股", "条件", "realtime/conditions", "策略"),
    "量比": ("选股", "条件", "realtime/conditions", "策略"),
    "突破": ("选股", "条件", "realtime/conditions", "策略"),
    "扫描": ("选股", "条件", "realtime/conditions", "策略"),
    "选股器": ("选股", "条件", "realtime/conditions", "策略"),
    "全市场": ("选股", "条件", "realtime/conditions", "策略"),
    "筛选": ("选股", "条件", "realtime/conditions", "策略"),
    "美债": (
        "美国国债",
        "美国利率",
        "/api/v1/findata/rate/us-tycr",
        "/api/v1/findata/rate/us-tbr",
        "/api/v1/findata/rate/us-tltr",
        "/api/v1/findata/rate/us-trltr",
        "/api/v1/findata/rate/us-trycr",
        "us treasury",
    ),
    "柜台债": (
        "柜台流通式债券",
        "/api/v1/findata/bond/otc-quote",
        "/api/v1/findata/bond/otc-best-quote",
    ),
    "otc": (
        "柜台流通式债券",
        "/api/v1/findata/bond/otc-quote",
        "/api/v1/findata/bond/otc-best-quote",
    ),
    "dr007": (
        "债券回购",
        "repo_daily",
        "/api/v1/findata/bond/repo",
    ),
    "r007": (
        "债券回购",
        "repo_daily",
        "/api/v1/findata/bond/repo",
    ),
    "回购": (
        "债券回购",
        "repo_daily",
        "/api/v1/findata/bond/repo",
    ),
    "国债期货": (
        "fut_basic",
        "fut_daily",
        "/api/v1/findata/fut/basic",
        "/api/v1/findata/fut/daily",
        "债券看板总览",
        "/api/v1/composite/bond-overview",
    ),
    "同业存单": (
        "shibor_quote",
        "shibor 报价",
        "/api/v1/findata/rate/shibor-quote",
    ),
    "存单": (
        "shibor_quote",
        "shibor 报价",
        "/api/v1/findata/rate/shibor-quote",
    ),
    "债券基金": (
        "fund_basic",
        "fund dossier",
        "fund market types",
        "/api/v1/findata/fund/basic",
        "/api/v1/composite/fund-dossier",
        "/api/v1/composite/fund-market-types",
    ),
    "可转债指数": (
        "可转债",
        "tushare-cb",
        "/api/v1/findata/cb",
        "api realtime quotes",
        "/api/v1/realtime/quotes",
        "sh000832",
    ),
    "可转债": (
        "可转债",
        "tushare-cb",
        "/api/v1/findata/cb",
        "api realtime quotes",
        "/api/v1/realtime/quotes",
        "sh000832",
    ),
    "转债": (
        "可转债",
        "tushare-cb",
        "/api/v1/findata/cb",
        "api realtime quotes",
        "/api/v1/realtime/quotes",
        "sh000832",
    ),
    "convertible": (
        "可转债",
        "tushare-cb",
        "/api/v1/findata/cb",
        "api realtime quotes",
        "/api/v1/realtime/quotes",
        "sh000832",
    ),
}
_SEARCH_NOTES: dict[str, str] = {
    "dr007": (
        "DR007/R007 是银行间质押式回购利率；当前目录无专门端点。召回的 "
        "/api/v1/findata/bond/repo 是交易所债券回购日行情，仅作近似入口，口径不可混用。"
    ),
    "r007": (
        "DR007/R007 是银行间质押式回购利率；当前目录无专门端点。召回的 "
        "/api/v1/findata/bond/repo 是交易所债券回购日行情，仅作近似入口，口径不可混用。"
    ),
    "回购": (
        "当前目录的 /api/v1/findata/bond/repo 是交易所债券回购日行情；"
        "它不是银行间 DR007/R007 专门端点。"
    ),
    "同业存单": (
        "当前目录无同业存单发行利率或到期收益率专门端点；"
        "/api/v1/findata/rate/shibor-quote 仅是报价行利率的近似流动性参照。"
    ),
    "存单": (
        "当前目录无同业存单发行利率或到期收益率专门端点；"
        "/api/v1/findata/rate/shibor-quote 仅是报价行利率的近似流动性参照。"
    ),
    "债券基金": (
        "当前目录无 type=债券 的专用筛选端点；可先用基金列表或市场分类定位债券型基金，"
        "再把基金代码交给 /api/v1/composite/fund-dossier。"
    ),
    "可转债指数": (
        "中证转债指数使用 /api/v1/realtime/quotes 并传 symbols=sh000832；"
        "tushare/cb 系端点覆盖可转债个券。"
    ),
    "可转债": (
        "中证转债指数使用 /api/v1/realtime/quotes 并传 symbols=sh000832；"
        "tushare/cb 系端点覆盖可转债个券。"
    ),
    "转债": (
        "中证转债指数使用 /api/v1/realtime/quotes 并传 symbols=sh000832；"
        "tushare/cb 系端点覆盖可转债个券。"
    ),
    "convertible": (
        "中证转债指数使用 /api/v1/realtime/quotes 并传 symbols=sh000832；"
        "tushare/cb 系端点覆盖可转债个券。"
    ),
}
_SEARCH_SPLIT = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")
_ASCII_SEARCH = re.compile(r"^[0-9a-z ]+$")


def load_catalog(
    *, catalog_path: Path | None = None, force: bool = False
) -> dict[str, Any]:
    """Load the generated inventory with a cheap mtime cache."""
    global _CACHE
    path = (catalog_path or CATALOG_PATH).resolve()
    stat = path.stat()
    with _CACHE_LOCK:
        if (
            not force
            and _CACHE is not None
            and _CACHE[0] == path
            and _CACHE[1] == stat.st_mtime_ns
        ):
            return _CACHE[2]
        payload = json.loads(path.read_text(encoding="utf-8"))
        counts = payload.get("counts") if isinstance(payload, dict) else None
        paths = payload.get("paths") if isinstance(payload, dict) else None
        if not isinstance(counts, dict) or not isinstance(paths, dict):
            raise TypeError("FIN_DATA_CATALOG.json 缺少 counts/paths")
        if (
            payload.get("schema_version") != 3
            or counts.get("queryable_get_paths") != len(paths)
            or counts.get("queryable_get_paths")
            != len(payload.get("query_endpoints") or [])
            or counts.get("semantic_paths") != len(payload.get("query_endpoints") or [])
        ):
            raise ValueError("FIN_DATA_CATALOG.json 覆盖计数与目录内容不一致")
        render_policy = payload.get("render_policy")
        if not isinstance(render_policy, dict) or any(
            not isinstance(render_policy.get(key), int) or int(render_policy[key]) <= 0
            for key in (
                "catalog_response_max_bytes",
                "data_index_search_max_items",
            )
        ):
            raise ValueError("FIN_DATA_CATALOG.json 缺少有效 render_policy")
        for entry in payload.get("query_endpoints") or []:
            if not isinstance(entry, dict) or not all(
                entry.get(key)
                for key in (
                    "path",
                    "name",
                    "purpose",
                    "use_cases",
                    "returns",
                    "example",
                )
            ):
                raise ValueError("FIN_DATA_CATALOG.json 语义元数据不完整")
            if not isinstance(entry.get("key_parameters"), list):
                raise TypeError("FIN_DATA_CATALOG.json 关键参数格式错误")
        _CACHE = (path, stat.st_mtime_ns, payload)
        return payload


def catalog_runtime_metadata(*, catalog_path: Path | None = None) -> dict[str, Any]:
    """Return prompt/tool metadata owned by the generated catalogue."""

    catalog = load_catalog(catalog_path=catalog_path)
    policy = catalog["render_policy"]
    endpoints = catalog.get("query_endpoints") or []
    example = next(
        (
            dict(item.get("example") or {})
            for item in endpoints
            if isinstance(item, Mapping) and item.get("example")
        ),
        {},
    )
    from .asset_registry import get_asset_registry

    registered_assets = get_asset_registry().guide_prompt_catalog()
    return {
        "version": str(catalog.get("inventory_hash") or "unknown"),
        "generated_at": str(catalog.get("generated_at") or "unknown"),
        "queryable_get_paths": int(catalog["counts"]["queryable_get_paths"]),
        "semantic_paths": int(catalog["counts"]["semantic_paths"]),
        "catalog_response_max_bytes": int(policy["catalog_response_max_bytes"]),
        "data_index_search_max_items": int(policy["data_index_search_max_items"]),
        "endpoint_example": example,
        "registered_assets": registered_assets,
    }


def render_catalog_prompt_context(*, catalog_path: Path | None = None) -> str:
    """Render current capabilities without embedding a second inventory in code."""

    try:
        metadata = catalog_runtime_metadata(catalog_path=catalog_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return (
            "### 运行时数据目录\n"
            "目录当前不可读；仅使用实际挂载的只读工具，缺少能力时明确说明，"
            "不得猜测工具名、路径、参数或资产默认值。"
        )
    example = json.dumps(
        metadata["endpoint_example"], ensure_ascii=False, separators=(",", ":")
    )
    assets = "、".join(
        str(item.get("label") or item.get("name"))
        for item in metadata["registered_assets"]
    )
    return "\n".join(
        [
            "### 运行时数据目录",
            (
                f"目录版本 {metadata['version']}（生成于 {metadata['generated_at']}），"
                f"当前可查询 GET 与语义端点分别为 "
                f"{metadata['queryable_get_paths']} / {metadata['semantic_paths']}。"
            ),
            (
                "目录响应字节预算与语义搜索返回上限分别为 "
                f"{metadata['catalog_response_max_bytes']} / "
                f"{metadata['data_index_search_max_items']}；以工具 schema 为准。"
            ),
            f"目录登记示例（运行时读取）：{example}",
            f"asset registry 当前登记 guide 对象：{assets or '无'}。",
            "先用当前专用只读工具；覆盖不到时检索目录，再把目录返回的 GET path 和参数交给通用查询。不得猜路径、参数或代表资产。",
        ]
    )


def _compact_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _json_size(payload: Mapping[str, Any]) -> int:
    return len(_compact_json(payload).encode("utf-8"))


def _match_group(
    entry: Mapping[str, Any], catalog: Mapping[str, Any], group: str
) -> bool:
    raw = group.strip().casefold()
    if not raw:
        return True
    wanted = _GROUP_ALIASES.get(raw, (raw,))
    category = str(entry.get("category") or "")
    category_root = str(entry.get("category_root") or "")
    if any(token.casefold() in category.casefold() for token in wanted):
        return True
    if any(token.casefold() == category_root.casefold() for token in wanted):
        return True
    route = str(entry.get("path") or "")
    groups = [str(value).casefold() for value in entry.get("automation_groups") or []]
    if "raw" in wanted and bool(entry.get("is_raw")):
        return True
    if any(token.casefold() in groups for token in wanted):
        return True
    return any(_route_matches_token(route, token) for token in wanted)


def _match_keyword(entry: Mapping[str, Any], keyword: str) -> bool:
    normalized = _search_text(keyword)
    if not normalized:
        return True
    fields = [field for _weight, field in _entry_search_fields(entry) if field]
    if any(_contains_search_term(field, normalized) for field in fields):
        return True
    expansions = {
        _search_text(value)
        for alias in _matching_search_aliases(keyword)
        for value in _SEARCH_ALIASES[alias]
    }
    matched_expansions = sum(
        any(_contains_search_term(field, term) for field in fields)
        for term in expansions
        if term
    )
    return matched_expansions >= 2


def _endpoint_line(entry: Mapping[str, Any]) -> str:
    calls = ",".join(f"pro.{name}" for name in entry.get("call_names") or [])
    prefix = f"{calls} — " if calls else ""
    flags: list[str] = []
    if entry.get("is_raw"):
        flags.append("raw")
    if entry.get("is_template"):
        flags.append("模板-替换花括号段")
    suffix = f" [{'|'.join(flags)}]" if flags else ""
    tags = ",".join(str(value) for value in (entry.get("use_cases") or [])[:4])
    example = entry.get("example") if isinstance(entry.get("example"), dict) else {}
    params = example.get("params") if isinstance(example.get("params"), dict) else {}
    return (
        f"{prefix}{entry.get('name') or entry.get('title')} | {entry.get('purpose')} | "
        f"用途:{tags} | GET {entry.get('path')}{suffix} | 示例参数:{_compact_json(params)}"
    )


def _search_text(value: Any) -> str:
    return " ".join(_SEARCH_SPLIT.sub(" ", str(value or "").casefold()).split())


def _route_matches_token(route: str, token: str) -> bool:
    """Match aliases within path segments, never arbitrary route substrings."""
    route_parts = _search_text(route).split()
    token_parts = _search_text(token).split()
    if not route_parts or not token_parts:
        return False
    if len(token_parts) == 1 and str(token).strip().endswith("-"):
        return any(part.startswith(token_parts[0]) for part in route_parts)
    width = len(token_parts)
    return any(
        route_parts[index : index + width] == token_parts
        for index in range(len(route_parts) - width + 1)
    )


def _matching_search_aliases(query: str) -> list[str]:
    compact_query = _search_text(query).replace(" ", "")
    if not compact_query:
        return []
    matches = []
    for alias in _SEARCH_ALIASES:
        compact_alias = _search_text(alias).replace(" ", "")
        if compact_alias and compact_alias in compact_query:
            matches.append(alias)
    return matches


def _search_terms(query: str) -> list[str]:
    normalized = _search_text(query)
    if not normalized:
        return []
    matching_aliases = _matching_search_aliases(query)
    terms = [
        normalized,
        *(part for part in normalized.split() if len(part) >= 2),
        *(_search_text(alias) for alias in matching_aliases),
    ]
    for alias in matching_aliases:
        terms.extend(_search_text(value) for value in _SEARCH_ALIASES[alias])
    return list(dict.fromkeys(term for term in terms if term))


def _search_notes(query: str) -> list[str]:
    return list(
        dict.fromkeys(
            _SEARCH_NOTES[alias]
            for alias in _matching_search_aliases(query)
            if alias in _SEARCH_NOTES
        )
    )


def _contains_search_term(field: str, term: str) -> bool:
    field_parts = field.split()
    term_parts = term.split()
    if not field_parts or not term_parts:
        return False
    if _ASCII_SEARCH.fullmatch(term):
        width = len(term_parts)
        return any(
            field_parts[index : index + width] == term_parts
            for index in range(len(field_parts) - width + 1)
        )
    return term.replace(" ", "") in field.replace(" ", "")


def _entry_search_fields(entry: Mapping[str, Any]) -> list[tuple[int, str]]:
    parameters = entry.get("key_parameters") or []
    parameter_text = " ".join(
        f"{value.get('name', '')} {value.get('description', '')}"
        for value in parameters
        if isinstance(value, Mapping)
    )
    returns = entry.get("returns") if isinstance(entry.get("returns"), Mapping) else {}
    return_text = " ".join(
        [
            str(returns.get("description") or ""),
            " ".join(str(value) for value in returns.get("fields") or []),
        ]
    )
    return [
        (
            12,
            _search_text(
                " ".join(str(value) for value in entry.get("use_cases") or [])
            ),
        ),
        (10, _search_text(entry.get("name") or entry.get("title"))),
        (8, _search_text(entry.get("purpose"))),
        (
            7,
            _search_text(
                " ".join(str(value) for value in entry.get("call_names") or [])
            ),
        ),
        (5, _search_text(entry.get("path"))),
        (4, _search_text(entry.get("category"))),
        (3, _search_text(parameter_text)),
        (2, _search_text(return_text)),
    ]


def _entry_search_score(entry: Mapping[str, Any], terms: list[str]) -> float:
    fields = _entry_search_fields(entry)
    score = 0.0
    primary_matched = False
    secondary_matches = 0
    for term_no, term in enumerate(terms):
        term_score = 0.0
        term_matched = False
        for weight, field in fields:
            if not field:
                continue
            compact_field = field.replace(" ", "")
            compact_term = term.replace(" ", "")
            if compact_term and compact_term == compact_field:
                term_score = max(term_score, weight * (10.0 if term_no else 5.0))
                term_matched = True
                continue
            if compact_term and _contains_search_term(field, term):
                term_score = max(term_score, weight * (5.0 if term_no == 0 else 2.5))
                term_matched = True
                continue
            candidates = [value for value in field.split() if len(value) >= 2]
            ratio = max(
                (
                    SequenceMatcher(None, compact_term, value).ratio()
                    for value in candidates
                ),
                default=0.0,
            )
            fuzzy_threshold = (
                0.82
                if _ASCII_SEARCH.fullmatch(term) and len(compact_term) <= 4
                else 0.72
            )
            if ratio >= fuzzy_threshold:
                term_score = max(term_score, weight * ratio)
                term_matched = True
        score += term_score
        if term_matched:
            if term_no == 0:
                primary_matched = True
            else:
                secondary_matches += 1
    return score if primary_matched or secondary_matches >= 2 else 0.0


def data_index_search_payload(
    query: str,
    *,
    limit: int = 8,
    catalog_path: Path | None = None,
) -> dict[str, Any]:
    """Search the local semantic index without LLM or network access."""
    raw_query = str(query or "").strip()
    terms = _search_terms(raw_query)
    if not terms:
        return {
            "ok": False,
            "error": "data_index_empty_query",
            "query": raw_query,
            "matched": 0,
            "items": [],
        }
    catalog = load_catalog(catalog_path=catalog_path)
    max_items = int(catalog["render_policy"]["data_index_search_max_items"])
    safe_limit = max(1, min(max_items, int(limit)))
    ranked: list[tuple[float, str, Mapping[str, Any]]] = []
    for entry in catalog.get("query_endpoints") or []:
        if not isinstance(entry, Mapping):
            continue
        score = _entry_search_score(entry, terms)
        if score > 0:
            ranked.append((score, str(entry.get("path") or ""), entry))
    ranked.sort(key=lambda value: (-value[0], value[1]))
    items = []
    for score, _path, entry in ranked[:safe_limit]:
        items.append(
            {
                "path": entry.get("path"),
                "name": entry.get("name") or entry.get("title"),
                "purpose": entry.get("purpose"),
                "use_cases": list(entry.get("use_cases") or []),
                "key_parameters": list(entry.get("key_parameters") or [])[:8],
                "returns": dict(entry.get("returns") or {}),
                "example": dict(entry.get("example") or {}),
                "score": round(score, 3),
            }
        )
    payload: dict[str, Any] = {
        "ok": True,
        "query": raw_query,
        "matched": len(ranked),
        "returned": len(items),
        "items": items,
    }
    notes = _search_notes(raw_query)
    if notes:
        payload["notes"] = notes
    if not items:
        payload["hint"] = (
            "未命中本地语义索引；可缩短关键词或用 fin_data_catalog 浏览分类。"
        )
    return payload


def data_index_search_text(
    query: str, *, limit: int = 8, catalog_path: Path | None = None
) -> str:
    return _compact_json(
        data_index_search_payload(query, limit=limit, catalog_path=catalog_path)
    )


def catalog_payload(
    *,
    group: str = "",
    keyword: str = "",
    catalog_path: Path | None = None,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Return overview/details within the catalogue-declared response budget."""
    catalog = load_catalog(catalog_path=catalog_path)
    effective_max_bytes = int(
        max_bytes
        if max_bytes is not None
        else catalog["render_policy"]["catalog_response_max_bytes"]
    )
    counts = catalog["counts"]
    group = str(group or "").strip()
    keyword = str(keyword or "").strip()
    if not group and not keyword:
        query_group_counts: dict[str, int] = {}
        for record in catalog["paths"].values():
            for name in record.get("automation_groups") or []:
                key = str(name)
                query_group_counts[key] = query_group_counts.get(key, 0) + 1
        payload = {
            "ok": True,
            "mode": "overview",
            "version": catalog["inventory_hash"],
            "generated_at": catalog["generated_at"],
            "coverage": {
                "tushare_calls": counts["tushare_calls"],
                "business_paths": counts["tushare_business_paths"],
                "diagnostic_paths": counts["tushare_diagnostic_paths"],
                "paths": counts["tushare_paths"],
                "raw": counts["raw_paths"],
                "raw_get": counts["raw_get_paths"],
                "raw_post_denied": counts["raw_post_paths"],
                "queryable_get": counts["queryable_get_paths"],
                "queryable_templates": counts["queryable_template_paths"],
                "query_excluded": counts["query_excluded_paths"],
                "semantic_paths": counts["semantic_paths"],
                "semantic_generic": counts["semantic_generic_paths"],
            },
            "runtime": {
                "tushare_paths": counts["runtime_tushare_paths"],
                "raw": counts["runtime_raw_paths"],
                "stale": counts["runtime_tushare_paths"] != counts["tushare_paths"],
            },
            "categories": [
                {"name": item["name"], "count": item["count"]}
                for item in catalog["categories"]
            ],
            "query_groups": [
                {"name": name, "count": count}
                for name, count in sorted(query_group_counts.items())
            ],
            "usage": "未知端点时优先 data_index_search 语义检索；也可按 categories/query_groups 传 group 或 keyword 浏览，再把 GET path 交给 fin_data_query。",
        }
        if _json_size(payload) > effective_max_bytes:
            raise ValueError("fin-data 顶层目录超过目录声明的响应预算")
        return payload

    entries = [
        entry
        for entry in catalog.get("query_endpoints") or []
        if _match_group(entry, catalog, group) and _match_keyword(entry, keyword)
    ]
    base: dict[str, Any] = {
        "ok": True,
        "mode": "detail",
        "version": catalog["inventory_hash"],
        "group": group or None,
        "keyword": keyword or None,
        "matched": len(entries),
        "items": [],
    }
    for entry in entries:
        line = _endpoint_line(entry)
        candidate = {**base, "items": [*base["items"], line]}
        candidate.pop("truncated", None)
        candidate.pop("hint", None)
        remaining = len(entries) - len(candidate["items"])
        if remaining:
            candidate["truncated"] = remaining
        if _json_size(candidate) > effective_max_bytes:
            break
        base = candidate
    omitted = len(entries) - len(base["items"])
    if omitted:
        base["truncated"] = omitted
        base["hint"] = "结果受目录响应预算截断，请缩小 group 或增加 keyword。"
        while base["items"] and _json_size(base) > effective_max_bytes:
            base["items"].pop()
            base["truncated"] += 1
    if _json_size(base) > effective_max_bytes:
        raise ValueError("fin-data 目录元数据超过目录声明的响应预算")
    return base


def catalog_text(
    *, group: str = "", keyword: str = "", catalog_path: Path | None = None
) -> str:
    return _compact_json(
        catalog_payload(group=group, keyword=keyword, catalog_path=catalog_path)
    )


_TEMPLATE_SEGMENT = re.compile(r"^\{([a-z][a-z0-9_]*)\}$")
_SAFE_SLUG = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,127})$")
_SAFE_CODE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,31})$")
_INTEGER_PARAMETERS = frozenset(
    {"run_id", "task_id", "job_id", "log_id", "leader_id", "position_id"}
)
_CODE_PARAMETERS = frozenset({"code", "stock_code", "symbol", "ts_code"})


def _valid_template_value(name: str, value: str) -> bool:
    if not value or value in {".", ".."} or ".." in value:
        return False
    if name in _INTEGER_PARAMETERS or name.endswith("_id"):
        return bool(re.fullmatch(r"[0-9]{1,20}", value))
    if name in _CODE_PARAMETERS or name.endswith("_code"):
        return bool(_SAFE_CODE.fullmatch(value))
    return bool(_SAFE_SLUG.fullmatch(value))


def _template_match(template: str, concrete: str) -> tuple[bool, bool]:
    """Return (literal shape matched, all parameter values valid)."""
    template_parts = template.strip("/").split("/")
    concrete_parts = concrete.strip("/").split("/")
    if len(template_parts) != len(concrete_parts):
        return False, False
    has_parameter = False
    parameters_valid = True
    for expected, actual in zip(template_parts, concrete_parts, strict=True):
        match = _TEMPLATE_SEGMENT.fullmatch(expected)
        if match:
            has_parameter = True
            if not _valid_template_value(match.group(1), actual):
                parameters_valid = False
        elif expected != actual:
            return False, False
    return has_parameter, has_parameter and parameters_valid


def endpoint_record(
    path: str, *, catalog_path: Path | None = None
) -> dict[str, Any] | None:
    catalog = load_catalog(catalog_path=catalog_path)
    if "{" in path or "}" in path:
        return None
    record = catalog["paths"].get(path)
    if not isinstance(record, dict):
        for alias in branded_path_aliases(path):
            record = catalog["paths"].get(alias)
            if isinstance(record, dict):
                break
    if isinstance(record, dict):
        return dict(record)
    for template, candidate in catalog["paths"].items():
        if "{" not in template or not isinstance(candidate, dict):
            continue
        shape_matches, valid = _template_match(template, path)
        if shape_matches and valid:
            return {**candidate, "path_template": template}
    return None


def endpoint_key_parameters(
    path: str, *, catalog_path: Path | None = None
) -> list[dict[str, Any]] | None:
    """Return declared key_parameters for an exact catalog path, or None."""
    if "{" in path:
        return None
    catalog = load_catalog(catalog_path=catalog_path)
    wanted = set(branded_path_aliases(path))
    for entry in catalog.get("query_endpoints") or []:
        if not isinstance(entry, Mapping) or entry.get("path") not in wanted:
            continue
        declared = entry.get("key_parameters")
        if not isinstance(declared, list) or not declared:
            return None
        return [
            dict(item) for item in declared if isinstance(item, Mapping)
        ] or None
    return None


def _invalid_template_parameter(path: str, catalog: Mapping[str, Any]) -> bool:
    for template in catalog.get("paths") or {}:
        if "{" not in template:
            continue
        shape_matches, valid = _template_match(str(template), path)
        if shape_matches and not valid:
            return True
    return False


def endpoint_policy_error(
    path: str,
    *,
    automation_role: str = "",
    automation_tool_groups: Mapping[str, Any] | None = None,
    catalog_path: Path | None = None,
) -> dict[str, Any] | None:
    """Validate OpenAPI membership, read-only method, and automation switches."""
    if "{" in path or "}" in path:
        return {
            "ok": False,
            "error": "fin_data_path_template_unresolved",
            "status": 400,
            "message": "模板路径必须先把花括号参数替换为具体值",
            "hint": "从 data_index_search/fin_data_catalog 读取示例并替换模板参数；不可原样传入 {code}/{run_id}。",
        }
    catalog = load_catalog(catalog_path=catalog_path)
    record = endpoint_record(path, catalog_path=catalog_path)
    if record is None:
        if _invalid_template_parameter(path, catalog):
            return {
                "ok": False,
                "error": "fin_data_path_parameter_invalid",
                "status": 400,
                "message": "模板路径参数格式非法",
                "hint": "code 仅限字母数字、点和连字符；各类 *_id 仅限数字。",
            }
        return {
            "ok": False,
            "error": "fin_data_endpoint_not_found",
            "status": 404,
            "message": "path 不在本地 OpenAPI 成员索引中",
            "hint": "先调用 data_index_search 语义检索，或用 fin_data_catalog 浏览有效路径；不要重复猜测。",
        }
    methods = [str(method).lower() for method in record.get("methods") or []]
    if "get" not in methods:
        return {
            "ok": False,
            "error": "fin_data_read_only_denied",
            "status": 405,
            "message": "该端点不是只读 GET，普通对话与自动化均不可调用",
            "methods": methods,
            "hint": "仅可使用 fin_data_catalog 列出的 GET 端点。",
        }
    role = str(automation_role or "").strip().lower()
    if role not in {"automation_child", "automation_parent", "executor"}:
        return None
    required = ["general_data_web", *(record.get("automation_groups") or [])]
    required = list(dict.fromkeys(str(name) for name in required))
    if not isinstance(automation_tool_groups, Mapping):
        return {
            "ok": False,
            "error": "fin_data_automation_config_missing",
            "status": 403,
            "message": "自动化查询缺少可信的工具组配置，已按 fail-closed 拒绝",
            "required_groups": required,
            "hint": "由运行时重新绑定完整 automation_config 后再试。",
        }
    invalid = [
        name
        for name in required
        if name not in automation_tool_groups
        or not isinstance(automation_tool_groups.get(name), bool)
    ]
    if invalid:
        return {
            "ok": False,
            "error": "fin_data_automation_config_invalid",
            "status": 403,
            "message": "自动化工具组配置缺项或类型错误，已按 fail-closed 拒绝",
            "invalid_groups": invalid,
            "required_groups": required,
            "hint": "修复管理员 automation_config 后再试。",
        }
    disabled = [name for name in required if not automation_tool_groups[name]]
    if disabled:
        return {
            "ok": False,
            "error": "fin_data_automation_group_disabled",
            "status": 403,
            "message": "自动化开关禁止通过通用查询访问该端点分类",
            "disabled_groups": disabled,
            "required_groups": required,
            "hint": "启用对应管理员工具组，或使用当前已允许分类的数据源。",
        }
    return None


def structured_error_text(payload: Mapping[str, Any]) -> str:
    return _compact_json(payload)
