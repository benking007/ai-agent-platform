# -*- coding: utf-8 -*-
"""fin-data 调用前参数契约预检：能兼容就兼容。

未知 / 多传参数放行，由调用方追加友好提示。只拦截冲突式传参：
缺必填、「至少其一」未满足、取值越界或格式非法。
预检自身异常必须退化为不拦；异常要限频记 warning，并尽量保留基础校验。
"""

from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from .fin_data_catalog import endpoint_key_parameters
from .fin_data_openapi import endpoint_query_parameters, load_openapi_spec
from .findata_http import branded_path_aliases, lookup_branded

PARAM_CONTRACT_ERROR = "fin_data_param_contract"
logger = logging.getLogger(__name__)

# 数据驱动「至少其一」规则：openapi 无法表达 required 的端点。后续加条目只改此表。
PARAM_CONTRACT_ANY_OF_RULES: dict[str, tuple[str, ...]] = {
    "/api/v1/findata/macro/m": ("m", "start_m", "end_m"),
    "/api/v1/findata/macro/pmi": ("m", "start_m", "end_m"),
    "/api/v1/findata/macro/sf": ("m", "start_m", "end_m"),
    "/api/v1/findata/rate/guangzhou": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/hibor": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/libor": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/lpr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/shibor": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/shibor-quote": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/us-tbr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/us-tltr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/us-trltr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/us-trycr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/us-tycr": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/wenzhou": ("date", "start_date", "end_date"),
    "/api/v1/findata/rate/yc-cb": (
        "ts_code",
        "trade_date",
        "start_date",
        "end_date",
    ),
    "/api/v1/findata/hk/ggt/top10": ("ts_code", "trade_date"),
    "/api/v1/realtime/quotes": ("symbols", "codes"),
    "/api/v1/findata/factor/value": ("ts_code", "factor_name"),
    # 与目录补丁同文案：四元组至少其一，不是单参 required。
    "/api/v1/findata/stock/daily-basic": (
        "ts_code",
        "trade_date",
        "start_date",
        "end_date",
    ),
}

# 既有业务规则（保持 fin_data_query 原行为）。one_of 单独保留。
_PARAM_CONTRACT_ONE_OF_RULES: dict[str, tuple[str, ...]] = {
    "/api/v1/composite/industry-valuation": ("ind", "keyword"),
}

# 与 fin-data `app/param_compat.py` 同源：这三条端点的 code 族不得互并。
EXEMPT_PATHS = frozenset(
    {
        "/api/v1/findata/flow/hsgt/hold",
        "/api/v1/findata/fund/portfolio",
        "/api/v1/composite/stock-signals",
    }
)

_DATE_LIKE = frozenset({"date", "start_date", "end_date", "trade_date"})
_DATE_YMD = re.compile(r"^\d{8}$")
_DATE_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_FLEX = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
# 带时间部分：放行且不得删时间。纯日期仍走 YYYYMMDD 规则。
_DATETIME_RE = re.compile(
    r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{1,2}:\d{2}"
    r"(?::\d{1,2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?"
    r"$"
)

# 生产 badcase 高频端点：本地补枚举 / 别名 / 类型容错，不改 fin-data 契约。
HK_STOCK_DOSSIER_PATH = "/api/v1/composite/hk-stock-dossier"
KLINE_TOP_PATH = "/api/v1/kline/top"
GOLD_FACTORS_PATH = "/api/v1/composite/gold-factors"
P_GET_PATH = "/api/v1/findata/raw/p_get"
TOP_LIST_PATH = "/api/v1/findata/flow/top-list"
WATCHLIST_CALENDAR_PATH = "/api/v1/composite/watchlist-calendar"

HK_DOSSIER_PRESETS = ("basic", "minimal")
HK_DOSSIER_PRESET_ALIASES = {
    "full": "basic",
    "complete": "basic",
    "detailed": "basic",
    "all": "basic",
    "rich": "basic",
    "default": "basic",
}
HK_DOSSIER_INCLUDE_FIELDS = ("fundamentals", "ggt", "quote", "quote_5d")
HK_DOSSIER_INCLUDE_ALIASES = {
    "financial": "fundamentals",
    "fina": "fundamentals",
    "financials": "fundamentals",
    "quotes": "quote",
    "quote5d": "quote_5d",
    "quote_5day": "quote_5d",
    "southbound": "ggt",
}
KLINE_TOP_BY_VALUES = ("consecutive", "red_days", "change")
KLINE_TOP_NAME_ALIASES = {
    "order_by": "by",
    "count": "limit",
}
GOLD_FACTOR_VALUES = (
    "gold_etf_entry",
    "gold_smart_money",
    "gold_crowding",
    "gold_anchoring",
    "gold_sge_premium",
    "gold_gsr",
)
_BOOL_INT = {
    True: 1,
    False: 0,
    1: 1,
    0: 0,
    1.0: 1,
    0.0: 0,
    "true": 1,
    "false": 0,
    "yes": 1,
    "no": 0,
    "on": 1,
    "off": 0,
    "1": 1,
    "0": 0,
}
_LOCAL_ENUMS: dict[str, dict[str, tuple[str, ...]]] = {
    HK_STOCK_DOSSIER_PATH: {"preset": HK_DOSSIER_PRESETS},
    KLINE_TOP_PATH: {"by": KLINE_TOP_BY_VALUES},
}

# 与 fin-data `app/param_compat.py` 同语义分类：只归一明显等价形式。
_ENUM_PARAM_NAMES = frozenset(
    {
        "direction",
        "exchange",
        "factor",
        "factors",
        "level",
        "market",
        "market_type",
        "period",
        "preset",
        "source",
        "sources",
        "strategy",
        "strategies",
        "type",
        "types",
    }
)
_CODE_PARAM_NAMES = frozenset(
    {
        "code",
        "codes",
        "hk_code",
        "info_code",
        "infocode",
        "symbol",
        "symbols",
        "ts_code",
        "tscode",
    }
)
_DATE_PARAM_NAMES = frozenset(
    {
        "date",
        "end_date",
        "start_date",
        "trade_date",
    }
)
_CODE_SUFFIX_RE = re.compile(
    r"^(?P<body>.+)(?P<dot>\.)(?P<sfx>SH|SZ|BJ|HK)$",
    re.IGNORECASE,
)
_DATE_EQ_RE = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})$")
_ALIAS_TARGET_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*的(?:旧版)?(?:兼容)?别名")
_ALIAS_HINT_RE = re.compile(r"兼容别名|别名|\balias\b", re.IGNORECASE)
_COMPACT_RE = re.compile(r"[^a-z0-9]")
_MULTI_US_RE = re.compile(r"_+")

_WARN_INTERVAL_SEC = 60.0
_warn_lock = threading.Lock()
_warn_last: dict[tuple[str, str], float] = {}


def _norm_path(path: str) -> str:
    if not path:
        return "/"
    stripped = path.rstrip("/")
    return stripped or "/"


def _compact_name(name: str) -> str:
    return _COMPACT_RE.sub("", name.lower())


def _is_code_family(name: str) -> bool:
    return _compact_name(name) in _CODE_PARAM_NAMES


def classify_param(name: str) -> str:
    """按参数名语义分类：enum / code / date / other。"""
    key = name.lower()
    compact = _compact_name(name)
    if key in _DATE_PARAM_NAMES or compact in _DATE_PARAM_NAMES:
        return "date"
    if key in _CODE_PARAM_NAMES or compact in _CODE_PARAM_NAMES:
        return "code"
    if key in _ENUM_PARAM_NAMES or compact in _ENUM_PARAM_NAMES:
        return "enum"
    return "other"


def normalize_enum_value(value: str) -> str:
    """名称型枚举：去空白、全角→半角、连字符/空格→下划线、小写。"""
    text = unicodedata.normalize("NFKC", value.strip())
    text = text.replace("-", "_").replace(" ", "_")
    text = _MULTI_US_RE.sub("_", text)
    return text.lower()


def normalize_code_value(value: str) -> str:
    """代码类：不得整体小写；仅把 .sh/.sz/.bj/.hk 后缀统一为大写。"""
    if "," not in value:
        return _normalize_one_code(value)
    return ",".join(_normalize_one_code(part) for part in value.split(","))


def _normalize_one_code(raw: str) -> str:
    text = raw.strip()
    if not text:
        return raw if raw == "" else text
    match = _CODE_SUFFIX_RE.match(text)
    if match:
        return f"{match.group('body')}.{match.group('sfx').upper()}"
    return text


def _looks_like_datetime(value: Any) -> bool:
    text = str(value).strip()
    return bool(_DATETIME_RE.fullmatch(text))


def normalize_date_value(value: str) -> str:
    """只归一明显等价纯日期：去空白后 YYYY-MM-DD / YYYY/MM/DD → YYYYMMDD。

    带时间部分的 datetime 原样返回，不得删时间。
    """
    stripped = value.strip()
    if _looks_like_datetime(stripped):
        return value if stripped == value else stripped
    match = _DATE_EQ_RE.fullmatch(stripped)
    if match:
        return f"{match.group(1)}{match.group(2)}{match.group(3)}"
    return value


def normalize_param_value(name: str, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    kind = classify_param(name)
    if kind == "enum":
        return normalize_enum_value(value)
    if kind == "code":
        return normalize_code_value(value)
    if kind == "date":
        return normalize_date_value(value)
    return value


def _coerce_bool_int(value: Any) -> int | None:
    if isinstance(value, str):
        key: Any = value.strip().lower()
    elif isinstance(value, bool):
        key = value
    elif isinstance(value, (int, float)) and value in (0, 1, 0.0, 1.0):
        key = value
    else:
        return None
    if key in _BOOL_INT:
        return _BOOL_INT[key]
    return None


def _ymd_to_iso(value: Any) -> str | None:
    text = str(value).strip()
    if _DATE_YMD.fullmatch(text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    match = _DATE_FLEX.fullmatch(text)
    if match:
        year, month, day = match.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return None


def _split_include_tokens(value: Any) -> list[str]:
    raw_parts: list[Any]
    if isinstance(value, (list, tuple)):
        raw_parts = list(value)
    else:
        raw_parts = str(value).replace(";", ",").split(",")
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        token = normalize_enum_value(str(part)) if str(part).strip() else ""
        if not token or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tokens


def _normalize_hk_include(value: Any) -> Any:
    tokens = _split_include_tokens(value)
    if tokens == ["all"]:
        return ",".join(HK_DOSSIER_INCLUDE_FIELDS)
    mapped: list[str] = []
    unknown: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        canonical = HK_DOSSIER_INCLUDE_ALIASES.get(token, token)
        if canonical in HK_DOSSIER_INCLUDE_FIELDS:
            if canonical not in seen:
                seen.add(canonical)
                mapped.append(canonical)
        else:
            unknown.append(token)
    if mapped:
        return ",".join(mapped)
    if unknown:
        return value
    return value


def apply_path_param_overlay(path: str, params: dict[str, Any]) -> dict[str, Any]:
    """端点级安全归一：别名、布尔→0/1、kline/top 日期改为 YYYY-MM-DD。"""
    key = _norm_path(path)
    out = dict(params)
    if key == KLINE_TOP_PATH:
        for alias, canonical in KLINE_TOP_NAME_ALIASES.items():
            if alias in out and canonical not in out:
                out[canonical] = out.pop(alias)
            elif alias in out:
                out.pop(alias, None)
        if "date" in out:
            iso = _ymd_to_iso(out["date"])
            if iso:
                out["date"] = iso
        if "with_volume" in out:
            coerced = _coerce_bool_int(out["with_volume"])
            if coerced is not None:
                out["with_volume"] = coerced
    elif key == HK_STOCK_DOSSIER_PATH:
        preset = out.get("preset")
        if isinstance(preset, str):
            alias = HK_DOSSIER_PRESET_ALIASES.get(normalize_enum_value(preset))
            if alias:
                out["preset"] = alias
        if "include" in out:
            out["include"] = _normalize_hk_include(out["include"])
    return out


@dataclass
class RouteParamSpec:
    """与 fin-data RouteSpec 同构的最小声明：名称 + 描述 + 豁免。"""

    names: set[str] = field(default_factory=set)
    descriptions: dict[str, str] = field(default_factory=dict)
    exempt: bool = False


def _raw_openapi_query_params(
    path: str, spec: Mapping[str, Any] | None
) -> list[Mapping[str, Any]]:
    """从 openapi 原声明取 query 参数（含参数级 description）。"""
    if spec is None:
        return []
    paths = spec.get("paths")
    if not isinstance(paths, Mapping):
        return []
    record = paths.get(path)
    if not isinstance(record, Mapping):
        return []
    raw: list[Mapping[str, Any]] = []
    for item in record.get("parameters") or []:
        if isinstance(item, Mapping):
            raw.append(item)
    operation = record.get("get")
    if isinstance(operation, Mapping):
        for item in operation.get("parameters") or []:
            if isinstance(item, Mapping):
                raw.append(item)
    out: list[Mapping[str, Any]] = []
    for param in raw:
        if param.get("in") == "query" and param.get("name"):
            out.append(param)
    return out


def _description_of(param: Mapping[str, Any]) -> str:
    desc = param.get("description")
    if isinstance(desc, str) and desc.strip():
        return desc
    schema = param.get("schema")
    if isinstance(schema, Mapping):
        nested = schema.get("description")
        if isinstance(nested, str) and nested.strip():
            return nested
    return ""


def _route_param_spec(path: str) -> RouteParamSpec | None:
    """从端点 openapi/catalog 声明自动提取名称与描述，不写死端点别名表。"""
    supported, openapi_params, declared = _supported_and_declared(path)
    if not supported:
        return None
    descriptions: dict[str, str] = {}
    for item in declared or []:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        desc = item.get("description")
        if name and isinstance(desc, str) and desc.strip():
            descriptions[name] = desc
    spec = load_openapi_spec()
    for param in _raw_openapi_query_params(path, spec):
        name = str(param.get("name") or "").strip()
        desc = _description_of(param)
        if name and desc:
            descriptions[name] = desc
    if openapi_params:
        for name, info in openapi_params.items():
            desc = info.get("description")
            if name not in descriptions and isinstance(desc, str) and desc.strip():
                descriptions[str(name)] = desc
    return RouteParamSpec(
        names=set(supported),
        descriptions=descriptions,
        exempt=_branded_member(_norm_path(path), EXEMPT_PATHS),
    )


def _alias_target(description: str) -> str | None:
    match = _ALIAS_TARGET_RE.search(description or "")
    if match:
        return match.group(1)
    return None


def _is_alias_description(description: str) -> bool:
    return bool(_ALIAS_HINT_RE.search(description or ""))


def _singular_plural_peer(name: str, declared: set[str]) -> str | None:
    lower = {item.lower(): item for item in declared}
    if name.lower() in lower:
        return None
    if not name.endswith("s"):
        return lower.get(name.lower() + "s")
    if name.endswith("ss") or len(name) <= 1:
        return None
    return lower.get(name[:-1].lower())


def _both_singular_plural_declared(name: str, declared: set[str]) -> bool:
    lowers = {item.lower() for item in declared}
    stem = name.lower().removesuffix("s")
    return stem in lowers and (stem + "s") in lowers


def _declared_aliases(spec: RouteParamSpec) -> dict[str, str]:
    """声明名 → 描述指向的规范名（仅当目标也已声明）。"""
    mapping: dict[str, str] = {}
    for name, desc in spec.descriptions.items():
        target = _alias_target(desc)
        if target and target in spec.names and target != name:
            mapping[name] = target
    return mapping


def _family_canonical(declared_family: list[str], spec: RouteParamSpec) -> str | None:
    aliases = _declared_aliases(spec)
    pointed = [aliases[name] for name in declared_family if name in aliases]
    if pointed:
        return Counter(pointed).most_common(1)[0][0]
    primaries = [
        name
        for name in declared_family
        if not _is_alias_description(spec.descriptions.get(name, ""))
    ]
    if len(primaries) == 1:
        return primaries[0]
    return None


def _family_has_conflict(declared_family: list[str], spec: RouteParamSpec) -> bool:
    if len(declared_family) <= 1:
        return False
    canonical = _family_canonical(declared_family, spec)
    if canonical is None:
        return True
    aliases = _declared_aliases(spec)
    for name in declared_family:
        if name == canonical:
            continue
        if aliases.get(name) != canonical:
            return True
    return False


def resolve_declared_name(
    name: str, incoming_names: set[str], spec: RouteParamSpec | None
) -> str:
    """把未声明写法改成该路径的声明名；不唯一则原样放行。

    与 fin-data `resolve_declared_name` 同源：同族单复数 / 声明别名 /
    唯一模糊命中；不唯一就不猜。豁免端点不合并 code 族。
    """
    if spec is None or name in spec.names:
        return name

    exempt_family = spec.exempt and _is_code_family(name)

    if not exempt_family and not _both_singular_plural_declared(name, spec.names):
        peer = _singular_plural_peer(name, spec.names)
        if peer is not None and peer not in incoming_names:
            return peer

    compact = _compact_name(name)
    fuzzy = [item for item in spec.names if _compact_name(item) == compact]
    if len(fuzzy) == 1 and fuzzy[0] not in incoming_names:
        return fuzzy[0]

    if not exempt_family and _is_code_family(name):
        family = [item for item in spec.names if _is_code_family(item)]
        if family and not _family_has_conflict(family, spec):
            canonical = _family_canonical(family, spec)
            if canonical and canonical not in incoming_names and canonical != name:
                return canonical

    return name


def apply_param_compat(
    params: Mapping[str, Any] | None,
    path: str | None = None,
) -> dict[str, Any]:
    """同语义归一，并回写到可变 mapping。异常由调用方 fail-open。

    传入 path 时先按端点声明做名称归一（与 fin-data 中间件同源），再按新名做值归一。
    不传 path 时只做值归一，保持既有调用方签名。
    """
    if not isinstance(params, Mapping):
        return {}
    items = [(str(key), value) for key, value in params.items()]
    if path:
        spec = _route_param_spec(path)
        incoming = {key for key, _ in items}
        items = [
            (resolve_declared_name(key, incoming, spec), value) for key, value in items
        ]
    rewritten = {name: normalize_param_value(name, value) for name, value in items}
    if path:
        rewritten = apply_path_param_overlay(path, rewritten)
    if isinstance(params, MutableMapping):
        for stale in [key for key in list(params) if key not in rewritten]:
            del params[stale]
        for key, value in rewritten.items():
            params[key] = value
    return rewritten


def _present_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(params, Mapping):
        return {}
    return {
        str(key): value
        for key, value in params.items()
        if value is not None and value != ""
    }


def _branded_member(path: str, table: Mapping[str, Any] | set[str] | frozenset[str]) -> bool:
    if path in table:
        return True
    return any(alias in table for alias in branded_path_aliases(path))


def _business_rules_for(path: str) -> dict[str, Any]:
    rule: dict[str, Any] = {}
    any_of = lookup_branded(PARAM_CONTRACT_ANY_OF_RULES, path)
    if any_of:
        rule["any_of"] = list(any_of)
    one_of = lookup_branded(_PARAM_CONTRACT_ONE_OF_RULES, path)
    if one_of:
        rule["one_of"] = list(one_of)
    return rule


def _param_alias_hint(given_name: str, supported: set[str]) -> str | None:
    """常见错误参数名 → 指向该端点实际支持参数的可执行提示。"""
    if given_name in {"symbol", "symbols"} and "ts_code" in supported:
        return (
            "该端点（tushare 系）用 ts_code，带市场后缀"
            "（如 600150.SH / 000001.SZ / 00700.HK）"
        )
    if given_name == "ts_code" and "code" in supported:
        return "本端点用 code（纯裸码，如 600519 / 300750）"
    if given_name == "code" and "codes" in supported:
        return "本端点用 codes（复数，逗号分隔）"
    if given_name in {"symbol", "code", "codes"} and "symbols" in supported:
        return "本端点用 symbols（复数，如 sh000001,sz000426）"
    if given_name in {"industry", "industry_name"} and (
        "ind" in supported or "keyword" in supported
    ):
        return (
            "本端点用 ind（申万代码，如 801080.SI）或 keyword（行业关键词，如 半导体）"
        )
    return None


def _alias_hints_for_unknown(given: set[str], supported: set[str]) -> list[str]:
    hints: list[str] = []
    for name in sorted(given):
        if name in supported:
            continue
        hint = _param_alias_hint(name, supported)
        if hint:
            hints.append(hint)
    return hints


def _validate_param_value(name: str, value: Any, info: Mapping[str, Any]) -> str | None:
    """按 openapi 约束校验单个参数取值；越界/格式非法时返回可执行错误文案。"""
    maximum = info.get("maximum")
    minimum = info.get("minimum")
    if maximum is not None or minimum is not None:
        try:
            num = float(str(value))
        except (TypeError, ValueError):
            num = None
        if num is not None:
            if maximum is not None and num > maximum:
                return f"参数 {name}={value} 超出上限 {maximum}（请改到 ≤ {maximum}）"
            if minimum is not None and num < minimum:
                return f"参数 {name}={value} 低于下限 {minimum}（请改到 ≥ {minimum}）"
    max_length = info.get("maxLength")
    min_length = info.get("minLength")
    text = str(value)
    if max_length is not None and len(text) > max_length:
        return f"参数 {name} 长度 {len(text)} 超出上限 {max_length}（请缩短后再查）"
    if min_length is not None and len(text) < min_length:
        return f"参数 {name} 长度 {len(text)} 低于下限 {min_length}（请补全后再查）"
    pattern = info.get("pattern")
    if pattern and isinstance(value, str):
        if name in _DATE_LIKE and _looks_like_datetime(value):
            return None
        try:
            if not re.fullmatch(pattern, value):
                if name in _DATE_LIKE:
                    return (
                        f"参数 {name} 取值 {value!r} 不符合日期格式。"
                        "请改成 YYYYMMDD（如 20260911）"
                    )
                return (
                    f"参数 {name} 取值 {value!r} 不符合格式 {pattern}，"
                    "请按该格式改写后再查"
                )
        except re.error:
            pass
    enum = info.get("enum")
    if enum is not None:
        allowed = {str(item) for item in enum}
        if str(value) not in allowed and value not in list(enum):
            return (
                f"参数 {name} 取值 {value!r} 不在允许范围 {list(enum)} 内，"
                "请改成其中之一"
            )
    return None


def _validate_date_like(name: str, value: Any) -> str | None:
    """日期类：纯日期接受 YYYYMMDD 或零填充 YYYY-MM-DD；datetime 原样放行。"""
    if name not in _DATE_LIKE:
        return None
    text = str(value).strip()
    if _DATE_YMD.fullmatch(text) or _DATE_ISO.fullmatch(text):
        return None
    if _looks_like_datetime(text):
        return None
    return (
        f"参数 {name} 取值 {text!r} 不是合法日期。"
        "请改成 YYYYMMDD（如 20260911）或 YYYY-MM-DD（如 2026-09-11）"
    )


def _business_rule_error(rule: Mapping[str, Any], given: set[str]) -> str | None:
    """校验「至少一个 / 二选一」类业务规则，返回违规文案。"""
    any_of = rule.get("any_of")
    if any_of:
        present = [name for name in any_of if name in given]
        if not present:
            return f"至少提供 {' / '.join(any_of)} 之一"
    one_of = rule.get("one_of")
    if one_of:
        present = [name for name in one_of if name in given]
        if len(present) != 1:
            return f"必须且只能提供 {' / '.join(one_of)} 之一"
    return None


def _any_of_hint(any_of: list[str]) -> str:
    joined = " / ".join(any_of)
    if set(any_of) == {"symbols", "codes"}:
        return (
            f"至少传 {joined} 之一（如 symbols=sh600519 或 codes=600519）。"
            "请修正参数，不要原样重试。"
        )
    if any(name in _DATE_LIKE for name in any_of):
        return (
            f"至少传 {joined} 之一（日期格式 YYYYMMDD，如 20260911）。"
            "请修正参数，不要原样重试。"
        )
    return f"至少传 {joined} 之一。请修正参数，不要原样重试。"


def _join_hint(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def _contract_payload(
    *,
    message: str,
    hint: str,
    missing: list[str] | None = None,
    suggested: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": PARAM_CONTRACT_ERROR,
        "status": 400,
        "message": message,
        "hint": hint,
    }
    if missing:
        payload["missing"] = missing
    if suggested:
        payload["suggested"] = suggested
    return payload


def _supported_and_declared(
    path: str,
) -> tuple[set[str], dict[str, dict[str, Any]] | None, list[dict[str, Any]] | None]:
    """返回 (supported_names, openapi_params|None, catalog_declared|None)。"""
    declared = endpoint_key_parameters(path)
    spec = load_openapi_spec()
    openapi_params = endpoint_query_parameters(path, spec)
    catalog_names = {
        str(item.get("name"))
        for item in (declared or [])
        if isinstance(item, Mapping) and item.get("name")
    }
    openapi_names = set(openapi_params) if openapi_params is not None else set()
    if not catalog_names and not openapi_names:
        return set(), openapi_params, declared
    supported = openapi_names if openapi_names else catalog_names
    return supported, openapi_params, declared


def _warn_compat_failure(
    stage: str,
    path: str,
    params: Mapping[str, Any] | None,
    exc: BaseException,
) -> None:
    """预检/归一异常限频 warning：带端点与参数名，不抛、不改返回。"""
    key = (stage, path)
    now = time.monotonic()
    with _warn_lock:
        last = _warn_last.get(key, 0.0)
        if now - last < _WARN_INTERVAL_SEC:
            return
        _warn_last[key] = now
    names = ",".join(sorted(str(name) for name in (params or {}))) or "-"
    logger.warning(
        "fin_data_param_contract %s failed path=%s params=%s: %s",
        stage,
        path,
        names,
        exc,
        exc_info=exc,
    )


def _compat_present(path: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    """名称+值归一；失败则退回仅值归一 / 原参数，并限频记 warning。"""
    try:
        return _present_params(apply_param_compat(params, path=path))
    except Exception as exc:  # noqa: BLE001 - 名称归一失败不得阻断
        _warn_compat_failure("normalize", path, params, exc)
        try:
            return _present_params(apply_param_compat(params))
        except Exception as exc2:  # noqa: BLE001 - 值归一失败再退回原参数
            _warn_compat_failure("normalize_value", path, params, exc2)
            return _present_params(params)


def ignored_params(path: str, params: Mapping[str, Any] | None = None) -> list[str]:
    """多传 / 未知参数名列表（按字母序）。无声明或预检异常时返回空列表。"""
    try:
        present = _compat_present(path, params)
        supported, _, _ = _supported_and_declared(path)
        if not supported:
            return []
        return sorted(name for name in present if name not in supported)
    except Exception as exc:  # noqa: BLE001 - 提示失败不得影响调用
        _warn_compat_failure("ignored_params", path, params, exc)
        return []


def ignored_params_note(
    path: str, params: Mapping[str, Any] | None = None
) -> str | None:
    """给模型看的忽略提示；没有多余参数时返回 None。"""
    try:
        ignored = ignored_params(path, params)
        if not ignored:
            return None
        supported, _, _ = _supported_and_declared(path)
        if not supported:
            return None
        names = ", ".join(ignored)
        labels = "/".join(sorted(supported))
        return f"注: 参数 {names} 不被该数据接口支持，已忽略；支持的参数: {labels}"
    except Exception as exc:  # noqa: BLE001 - 提示失败不得影响调用
        _warn_compat_failure("ignored_params_note", path, params, exc)
        return None


def _value_and_rule_errors(
    path: str,
    present: dict[str, Any],
    supported: set[str],
    openapi_params: dict[str, dict[str, Any]] | None,
) -> dict[str, Any] | None:
    given = set(present)
    if openapi_params is not None:
        for name in sorted(given):
            if name not in supported:
                continue
            info = openapi_params.get(name)
            if info:
                value_error = _validate_param_value(name, present[name], info)
                if value_error:
                    return _contract_payload(
                        message=value_error,
                        hint="请按提示改参数取值后再查，不要原样重试。",
                    )
            date_error = _validate_date_like(name, present[name])
            if date_error:
                return _contract_payload(
                    message=date_error,
                    hint="请把日期改成 YYYYMMDD（如 20260911），不要原样重试。",
                )
    else:
        for name in sorted(given):
            if name not in supported:
                continue
            date_error = _validate_date_like(name, present[name])
            if date_error:
                return _contract_payload(
                    message=date_error,
                    hint="请把日期改成 YYYYMMDD（如 20260911），不要原样重试。",
                )
    return None


def _required_and_rule_errors(
    path: str,
    present: dict[str, Any],
    supported: set[str],
    declared: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    given = set(present)
    alias_hints = _alias_hints_for_unknown(given, supported)
    rule = _business_rules_for(path)
    if rule:
        rule_error = _business_rule_error(rule, given)
        if rule_error:
            any_of = [str(item) for item in (rule.get("any_of") or [])]
            one_of = [str(item) for item in (rule.get("one_of") or [])]
            hint = (
                _any_of_hint(any_of)
                if any_of
                else "请按提示补齐或去重参数，不要原样重试。"
            )
            return _contract_payload(
                message=f"端点 {path} {rule_error}",
                hint=_join_hint(*alias_hints, hint),
                missing=any_of or one_of,
                suggested=any_of or one_of,
            )

    if not declared:
        return None
    missing = [
        str(item.get("name"))
        for item in declared
        if isinstance(item, Mapping)
        and item.get("required") is True
        and item.get("name")
        and str(item.get("name")) not in given
    ]
    if not missing:
        return None
    labels = []
    for item in declared:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        labels.append(f"{name}(必填)" if item.get("required") is True else name)
    missing_text = "、".join(missing)
    declared_text = "/".join(labels)
    aliases: list[str] = []
    missing_set = set(missing)
    if "ts_code" in missing_set and ("symbol" in given or "code" in given):
        aliases.append(
            "该端点（tushare 系）用 ts_code，带市场后缀"
            "（如 600150.SH / 002155.SZ / 00700.HK / 001302.OF）"
        )
    if "symbols" in missing_set and ("symbol" in given or "codes" in given):
        aliases.append("本端点用 symbols（复数，如 sh000001,sz000426）")
    if "code" in missing_set and "ts_code" in given:
        aliases.append("本端点用 code（纯裸码，如 600519）")
    if "trade_date" in missing_set:
        aliases.append("trade_date 为交易日，格式 YYYYMMDD（如 20260911）")
    if _branded_member(path, {P_GET_PATH}) and "name" in missing_set:
        aliases.append(
            "name 是自选组合名称（必填）。本端点不是通用取数入口；"
            f"不知道组合名就不要调用 {P_GET_PATH}"
        )
    if path == WATCHLIST_CALENDAR_PATH and "codes" in missing_set:
        aliases.append(
            "codes 必填，逗号分隔且带 .SH/.SZ/.BJ/.HK 后缀，"
            "如 000426.SZ,00700.HK。user_id 不是本端点参数"
        )
    if _branded_member(path, {TOP_LIST_PATH}) and "trade_date" in missing_set:
        aliases.append(
            "trade_date 必填，格式 YYYYMMDD（如 20261009）；"
            "不要传 null，查最新龙虎榜须先给出最近交易日"
        )
    aliases.extend(hint for hint in alias_hints if hint not in aliases)
    hint = (
        _join_hint(*aliases, "请补齐必填参数后再查，不要原样重试。")
        if aliases
        else "请补齐必填参数后再查，不要原样重试。"
    )
    return _contract_payload(
        message=f"端点 {path} 缺少必填参数 {missing_text}；端点参数：{declared_text}",
        hint=hint,
        missing=missing,
        suggested=missing,
    )


def _param_contract_error_basic(
    path: str, params: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """openapi/别名不可用时仍执行的基础校验：日期、any_of/one_of、catalog required。"""
    present = _compat_present(path, params)
    supported, _, declared = _supported_and_declared(path)
    if not supported:
        declared_names = {
            str(item.get("name"))
            for item in (declared or [])
            if isinstance(item, Mapping) and item.get("name")
        }
        supported = declared_names
    for name in sorted(present):
        if supported and name not in supported:
            continue
        date_error = _validate_date_like(name, present[name])
        if date_error:
            return _contract_payload(
                message=date_error,
                hint="请把日期改成 YYYYMMDD（如 20260911），不要原样重试。",
            )
    local_error = _local_overlay_errors(path, present)
    if local_error:
        return local_error
    return _required_and_rule_errors(path, present, supported, declared)


def _param_contract_error_inner(
    path: str, params: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """本地参数契约校验。无冲突返回 None（放行，含多传未知参数）。

    多传 / 未知参数名不再拦截，由 ignored_params / ignored_params_note 暴露。
    仍拦截：取值越界 / 格式 / 枚举、至少其一 / 二选一、catalog required。
    声明源优先复用 catalog key_parameters（含显式 enum）；bounds 等来自
    fin-data openapi.json（TTL 缓存，获取失败仍保留 catalog 基础契约）。
    预检前先做名称归一 + 同语义值归一（并回写可变 params），再按归一后的值校验。
    """
    present = _compat_present(path, params)
    supported, openapi_params, declared = _supported_and_declared(path)
    if not supported:
        return None

    value_error = _value_and_rule_errors(path, present, supported, openapi_params)
    if value_error:
        return value_error
    # OpenAPI 未必暴露业务枚举；仅消费 catalog 明确声明的 enum，不从描述
    # 猜取值，也不扩大未知参数的拦截面。复用已有校验和前置兼容归一逻辑。
    for item in declared or []:
        name = item.get("name")
        enum = item.get("enum")
        if name in supported and name in present and isinstance(enum, list) and enum:
            enum_error = _validate_param_value(name, present[name], {"enum": enum})
            if enum_error:
                return _contract_payload(
                    message=enum_error,
                    hint="请按提示改参数取值后再查，不要原样重试。",
                )
    local_error = _local_overlay_errors(path, present)
    if local_error:
        return local_error
    return _required_and_rule_errors(path, present, supported, declared)


def _local_overlay_errors(
    path: str, present: Mapping[str, Any]
) -> dict[str, Any] | None:
    """catalog/openapi 未声明的业务枚举与类型；只拦生产已确认的错误簇。"""
    key = _norm_path(path)
    if key == GOLD_FACTORS_PATH and "factor" in present:
        value = present["factor"]
        if (isinstance(value, str) and "," in value) or isinstance(value, (list, tuple)):
            return _contract_payload(
                message=(
                    "参数 factor 只能传单个值，合法值："
                    f"{' / '.join(GOLD_FACTOR_VALUES)}。"
                    f"当前取值 {value!r} 无效"
                ),
                hint="请改成其中一个因子后再查，不要原样重试。",
            )
    enums = _LOCAL_ENUMS.get(key) or {}
    for name, allowed in enums.items():
        if name not in present:
            continue
        enum_error = _validate_param_value(name, present[name], {"enum": list(allowed)})
        if enum_error:
            return _contract_payload(
                message=enum_error,
                hint="请按提示改参数取值后再查，不要原样重试。",
            )
    if key == HK_STOCK_DOSSIER_PATH and "include" in present:
        tokens = _split_include_tokens(present["include"])
        unknown = [
            token
            for token in tokens
            if HK_DOSSIER_INCLUDE_ALIASES.get(token, token)
            not in HK_DOSSIER_INCLUDE_FIELDS
            and token != "all"
        ]
        if unknown:
            legal = "/".join(HK_DOSSIER_INCLUDE_FIELDS)
            return _contract_payload(
                message=(
                    f"参数 include 含未知字段 {unknown}；"
                    f"合法字段仅 {legal}（可用 all 表示全部）"
                ),
                hint="请改成合法字段或去掉未知字段后再查，不要原样重试。",
            )
    if key == KLINE_TOP_PATH and "with_volume" in present:
        value = present["with_volume"]
        if value not in (0, 1) or isinstance(value, bool):
            return _contract_payload(
                message=(
                    f"参数 with_volume 取值 {value!r} 必须是整数 0 或 1"
                    "（1=只返回放量红K，0=不过滤）"
                ),
                hint="请把 with_volume 改成 0 或 1，不要传 true/false。",
            )
    if key == KLINE_TOP_PATH and "date" in present:
        text = str(present["date"]).strip()
        if not _DATE_ISO.fullmatch(text) and _ymd_to_iso(text) is None:
            return _contract_payload(
                message=(
                    f"参数 date 取值 {text!r} 不符合 kline/top 要求。"
                    "请改成 YYYY-MM-DD（如 2026-09-16）"
                ),
                hint="kline/top 的 date 必须是 YYYY-MM-DD，不要用 YYYYMMDD。",
            )
    return None


def param_contract_error(
    path: str, params: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """预检 path + params。拦截时返回原因（含 missing/suggested），否则 None。

    仅多传未知参数时返回 None（放行）；调用方可再用 ignored_params 取被忽略名单。
    预检自身异常退化为不拦，避免把能跑的调用搞挂；异常限频记 warning，
    并尽量走一遍基础校验。
    """
    try:
        return _param_contract_error_inner(path, params)
    except Exception as exc:  # noqa: BLE001 - 预检失败必须放行
        _warn_compat_failure("precheck", path, params, exc)
        try:
            return _param_contract_error_basic(path, params)
        except Exception as exc2:  # noqa: BLE001 - 基础校验也失败才彻底放行
            _warn_compat_failure("precheck_basic", path, params, exc2)
            return None


# 模型可见的契约摘要。与上面的预检同一套规则，避免只在服务端拦截。
# 与 fin-data core.cn_pmi_fields.DEFAULT_CN_PMI_FIELDS 同一套小写上游列。
CN_PMI_CANONICAL_FIELDS = "month,pmi020101,pmi020301,pmi020202"
_VISIBLE_REQUIRED_FALLBACK = {
    P_GET_PATH: ("name",),
    WATCHLIST_CALENDAR_PATH: ("codes",),
    TOP_LIST_PATH: ("trade_date",),
}


def contracted_endpoint_paths() -> tuple[str, ...]:
    """预检真正会拦的端点。fin_data_query 把这份清单贴进模型看到的 schema。"""
    paths: list[str] = []
    for path in (
        *PARAM_CONTRACT_ANY_OF_RULES,
        *_PARAM_CONTRACT_ONE_OF_RULES,
        P_GET_PATH,
        WATCHLIST_CALENDAR_PATH,
        TOP_LIST_PATH,
        GOLD_FACTORS_PATH,
        KLINE_TOP_PATH,
        HK_STOCK_DOSSIER_PATH,
    ):
        if path not in paths:
            paths.append(path)
    return tuple(paths)


def _visible_required_names(path: str) -> tuple[str, ...]:
    declared = None
    try:
        declared = endpoint_key_parameters(path)
    except (OSError, TypeError, ValueError):
        declared = None
    if declared:
        names = tuple(
            str(item.get("name"))
            for item in declared
            if isinstance(item, Mapping)
            and item.get("required") is True
            and item.get("name")
        )
        if names:
            return names
    fallback = lookup_branded(_VISIBLE_REQUIRED_FALLBACK, path)
    return tuple(fallback or ())


def _visible_contract_body(path: str) -> str:
    """单端点契约，措辞与 param_contract_error 的拦截原因对齐。"""
    bits: list[str] = []
    rule = _business_rules_for(path)
    any_of = [str(name) for name in (rule.get("any_of") or [])]
    one_of = [str(name) for name in (rule.get("one_of") or [])]
    if any_of:
        bits.append(f"{' / '.join(any_of)} 至少提供一个")
    if one_of:
        bits.append(f"必须且只能提供 {' / '.join(one_of)} 之一")
    covered = set(any_of) | set(one_of)
    for name in _visible_required_names(path):
        if name not in covered:
            bits.append(f"{name} 必填")
    key = _norm_path(path)
    if key.endswith("/macro/pmi") or any(
        alias.endswith("/macro/pmi") for alias in branded_path_aliases(path)
    ):
        bits.append(
            f"fields 默认 {CN_PMI_CANONICAL_FIELDS}"
            "（pmi010000→pmi020101，pmi010400→pmi020301）"
        )
    if key == GOLD_FACTORS_PATH:
        bits.append("factor 只能单值：" + "/".join(GOLD_FACTOR_VALUES))
    if key == KLINE_TOP_PATH:
        bits.append("date 必须 YYYY-MM-DD；with_volume 必须整数 0 或 1")
    if key == HK_STOCK_DOSSIER_PATH:
        bits.append("preset 仅 basic/minimal")
    return "；".join(bits)


def _compress_contract_paths(paths: list[str]) -> str:
    prefix = "/api/v1/findata/rate/"
    if len(paths) > 1 and all(
        item.startswith(prefix) and "/" not in item[len(prefix):] for item in paths
    ):
        slugs = ",".join(item[len(prefix):] for item in paths)
        return f"{prefix}{{{slugs}}}"
    if len(paths) == 1:
        return paths[0]
    return " ".join(paths)


def model_visible_param_contract(paths: Iterable[str]) -> str:
    """给模型看的 fin_data_param_contract 摘要。空规则返回空串。"""
    buckets: dict[str, list[str]] = {}
    order: list[str] = []
    for path in paths:
        body = _visible_contract_body(str(path))
        if not body:
            continue
        label = _norm_path(str(path))
        if body not in buckets:
            buckets[body] = []
            order.append(body)
        if label not in buckets[body]:
            buckets[body].append(label)
    if not order:
        return ""
    parts = [
        f"{_compress_contract_paths(buckets[body])}：{body}" for body in order
    ]
    return "fin_data_param_contract " + " | ".join(parts)
