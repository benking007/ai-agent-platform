# -*- coding: utf-8 -*-
"""港股 ETF / 指数产品主数据：镜像表 → core_instruments。

不删除主数据行。A 股 ``etf_basic`` 不在这里读写。

Tushare 没有港股 ETF 列表。``hk_basic`` 的 ``market`` 是板块，不是产品类型。
只有类型字段或 ``market`` 整值落在封闭令牌集里，才标成 ETF / 指数。名称里出现
「ETF」「恒生」不算数（恒生银行不是指数，盈富基金在没有类型字段时也不猜）。

指数 venue 只有上游把 market/exchange 写成 HKEX 才填。``index_global`` 文档里的
HSI / HKTECH / HKAH 没有 venue，写成 ``index + unclassified``，并且不触发全量对账。

``hk_basic`` 本身是港交所上市列表，本产品的港股 venue 只有 HKEX。从该端点收进来的
合格 ETF 把 exchange 记为 HKEX，来源 ``hk_basic_endpoint``。这和美股不同：美股
``us_basic`` 覆盖多个 venue，缺列不能写成 NASDAQ。

股票列表对齐不走 ``plan_hk_master``。那条函数只处理 ETF / 指数。
上市股票的插入、改名和 core-only 降级在 ``plan_hk_equity_master``，
由 ``crawl/crawl_hk_basic.py`` 调用。两条路径都不删除主数据。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Mapping, Optional, Sequence

from core.symbol_utils import (
    SymbolError,
    currency_for_market,
    normalize_exchange,
    parse_symbol,
)

# 港股 ETF 数量远小于 A 股。完整快照低于这个数时，不把「不在快照里」的港股 ETF 打成过期。
DEFAULT_MIN_HK_ETF_ROWS = 30
# index_basic 的港股探测尚未在文档里保证。低于这个数不对账指数。
# index_global 文档种子只有 3 只，故意过不了这道门槛。
DEFAULT_MIN_HK_INDEX_ROWS = 8
# index_basic 单次上限。打满视为可能被截断，不允许对账。
INDEX_BASIC_ROW_CAP = 8000
CORE_NAME_MAX = 128

HK_BASIC_DOCUMENTED_FIELDS = (
    "ts_code,name,fullname,enname,cn_spell,market,list_status,"
    "list_date,delist_date,trade_unit,isin,curr_type"
)
HK_BASIC_EXTENDED_FIELDS = (
    HK_BASIC_DOCUMENTED_FIELDS + ",classify,fund_type,etf_type,product_type,sec_type,exchange"
)
INDEX_BASIC_FIELDS = (
    "ts_code,name,fullname,market,publisher,index_type,category,"
    "base_date,base_point,list_date,exp_date"
)
INDEX_BASIC_PROBE_MARKETS = ("HK", "HKEX", "HI")

# index_global 文档代码表里的港股指数。行情接口，不是全市场列表。
INDEX_GLOBAL_HK_SEED = (
    {"ts_code": "HSI", "name": "恒生指数"},
    {"ts_code": "HKTECH", "name": "恒生科技指数"},
    {"ts_code": "HKAH", "name": "恒生AH股H指数"},
)

UPSTREAM_GAPS = (
    "tushare 没有港股 ETF 列表。etf_basic 只覆盖沪深，fund_basic 是境内公募，本任务不读这两张",
    "hk_basic 输出列没有 classify。market 文档含义是市场类别（主板/创业板），不是 ETF/指数",
    "只认类型字段或 market 的整值令牌 ETF/ETN/ETP。名称包含 ETF 或恒生不算",
    "index_basic 文档市场没有 HK。任务探测 HK/HKEX/HI；返回 .SH/.SZ 或 SSE 视为过滤失效，整批丢弃",
    "index_global 是行情接口。只收下文档代码表的 HSI/HKTECH/HKAH，不调用行情，也不把它当全市场",
    "指数没有上游 venue 时 exchange 留空，governance_flag=unclassified。不把 HK/HI 猜成 HKEX",
    "hk_basic 端点对应的上市 venue 记为 HKEX（来源 hk_basic_endpoint）。合格 ETF 可以是 active",
    "5 位数字是合法港股 ETF 代码。超过 5 位、带空格、或指数代码为纯数字，不进入权威集",
    "数字指数代码不覆盖已经存在的港股股票行。任何路径都不 DELETE",
)

_ETF_TOKENS = {"ETF", "ETN", "ETP", "HKETF"}
_INDEX_TOKENS = {"INDEX", "IDX", "IND"}
_TYPE_FIELDS = (
    "classify",
    "classify_type",
    "fund_type",
    "etf_type",
    "product_type",
    "sec_type",
    "security_type",
    "stk_type",
    "index_type",
)
_A_SHARE_SUFFIXES = {"SH", "SZ", "BJ", "CSI", "SI", "OF"}
_A_SHARE_MARKETS = {"SSE", "SZSE", "BSE", "CSI", "SW", "MSCI", "CICC", "OTH", "SH", "SZ", "BJ"}
_HK_INDEX_SUFFIXES = {"HK", "HI", "HKEX"}
_HK_INDEX_MARKETS = {"HK", "HKEX", "HI", "HSI"}
_HK_VENUE_TOKENS = {"HK", "HKEX", "SEHK", "XHKG", "HKG"}
_INDEX_CODE = re.compile(r"^[A-Z][A-Z0-9]{0,16}$")
_HK_ETF_CODE = re.compile(r"^\d{5}$")
_MISSING = {"", "none", "nan", "nat", "null"}

_CORE_COLUMNS = (
    "symbol",
    "code",
    "market",
    "exchange",
    "name",
    "name_en",
    "list_status",
    "list_date",
    "delist_date",
    "currency",
    "is_index",
    "source_priority",
    "instrument_type",
    "governance_flag",
    "asset_type",
)

_ETF_COLUMNS = (
    "ts_code",
    "symbol",
    "name",
    "enname",
    "fullname",
    "classify",
    "exchange",
    "exchange_source",
    "list_status",
    "list_status_source",
    "list_date",
    "delist_date",
    "curr_type",
    "instrument_type",
    "classify_gap",
    "source_api",
    "accepted",
    "ingest_batch",
    "ingest_complete",
    "cached_at",
)

_INDEX_COLUMNS = (
    "symbol",
    "ts_code",
    "name",
    "fullname",
    "market_raw",
    "publisher",
    "category",
    "exchange",
    "exchange_source",
    "list_status",
    "list_status_source",
    "list_date",
    "delist_date",
    "instrument_type",
    "classify_gap",
    "source_api",
    "coverage",
    "accepted",
    "ingest_batch",
    "ingest_complete",
    "cached_at",
)


def upstream_gaps() -> tuple[str, ...]:
    return UPSTREAM_GAPS


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, float) and value != value:
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = item()
        except (TypeError, ValueError):
            pass
    text = str(value).strip()
    if not text or text.lower() in _MISSING:
        return None
    return text


def _pick(row: Mapping[str, Any], *names: str) -> Optional[str]:
    lower = {str(key).lower(): key for key in row.keys()}
    for name in names:
        key = lower.get(name.lower())
        if key is None:
            continue
        text = _text(row.get(key))
        if text is not None:
            return text
    return None


def _token(value: Any) -> Optional[str]:
    text = _text(value)
    if text is None:
        return None
    return text.strip().upper()


def _yyyymmdd(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = _text(value)
    if text is None:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8 and digits[:8] != "00000000":
        return digits[:8]
    return None


def _iso_date(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    compact = _yyyymmdd(value)
    if compact:
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return None


def _clip(value: Optional[str], limit: int = CORE_NAME_MAX) -> Optional[str]:
    if not value:
        return None
    return value[:limit]


def _split_code(raw: str) -> tuple[str, str]:
    text = raw.strip().upper()
    if "." not in text:
        return text, ""
    body, suffix = text.rsplit(".", 1)
    return body.strip(), suffix.strip()


def explicit_hk_venue(value: Any) -> Optional[str]:
    """只认明确的港交所别名。空值和主板/创业板返回 None，不猜 HKEX。"""
    token = _token(value)
    if token is None:
        return None
    compact = re.sub(r"[^A-Z0-9]", "", token)
    if compact in _HK_VENUE_TOKENS or compact == "HKEX":
        return "HKEX"
    return None


def explicit_product_kind(row: Mapping[str, Any]) -> Optional[str]:
    """整值令牌。不扫描名称，也不把「主板」当成类型。"""
    for name in _TYPE_FIELDS:
        token = _token(_pick(row, name))
        if token in _ETF_TOKENS:
            return "etf"
        if token in _INDEX_TOKENS:
            return "index"
    market = _token(_pick(row, "market"))
    if market in _ETF_TOKENS:
        return "etf"
    if market in _INDEX_TOKENS:
        return "index"
    return None


def _list_status(raw: Optional[str], end_date: Optional[str]) -> tuple[str, str]:
    token = (raw or "").strip().upper()
    if token in {"L", "D", "P"}:
        return token, "upstream"
    if token in {"LISTED", "ACTIVE", "TRADING"}:
        return "L", "upstream"
    if token in {"DELISTED", "DELIST"}:
        return "D", "upstream"
    if end_date:
        return "D", "derived_delist"
    return "L", "derived_delist"


def _governance(
    *,
    accepted: bool,
    instrument_type: str,
    gap: Optional[str],
    name: Optional[str],
    enname: Optional[str],
    exchange: Optional[str],
    status: str,
) -> str:
    if not accepted:
        return "quarantine"
    if (
        instrument_type in {"etf", "index"}
        and gap is None
        and (name or enname)
        and exchange == "HKEX"
        and status in {"L", "D", "P"}
    ):
        return "active"
    return "unclassified"


def _etf_junk(symbol: Optional[str], code: Optional[str], *, reason: str) -> dict[str, Any]:
    return {
        "ts_code": code or "",
        "symbol": symbol,
        "code": code,
        "name": None,
        "enname": None,
        "name_core": None,
        "enname_core": None,
        "fullname": None,
        "classify": None,
        "exchange": None,
        "exchange_source": None,
        "list_status": None,
        "list_status_source": None,
        "list_date": None,
        "delist_date": None,
        "list_date_iso": None,
        "delist_date_iso": None,
        "curr_type": None,
        "instrument_type": "other",
        "asset_type": None,
        "is_index": 0,
        "classify_gap": reason,
        "source_api": "hk_basic",
        "coverage": None,
        "accepted": 0,
        "family": "etf",
        "governance_flag": "quarantine",
        "currency": "HKD",
        "ambiguous_numeric": False,
    }


def normalize_hk_etf_row(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """把一行明确的港股 ETF 收成镜像记录。不是 ETF 的行返回 None。"""
    if explicit_product_kind(row) != "etf":
        return None
    raw_code = _pick(row, "ts_code", "symbol", "code")
    if not raw_code:
        return None
    classify = None
    for name in _TYPE_FIELDS:
        token = _token(_pick(row, name))
        if token in _ETF_TOKENS:
            classify = _pick(row, name)
            break
    if classify is None:
        classify = _pick(row, "market")
    try:
        parsed = parse_symbol(raw_code, "HK")
    except SymbolError:
        return _etf_junk(None, _token(raw_code), reason="structural_junk")
    if parsed["market"] != "HK":
        return _etf_junk(None, str(parsed["code"]), reason="not_hk")
    code = str(parsed["code"]).upper()
    symbol = f"{code}.HK"
    name = _pick(row, "name", "name_cn", "csname", "extname")
    enname = _pick(row, "enname", "name_en", "fullname", "english_name")
    fullname = _pick(row, "fullname", "cname")
    list_date = _yyyymmdd(_pick(row, "list_date", "list_dt"))
    delist_date = _yyyymmdd(_pick(row, "delist_date", "delist_dt"))
    status, status_source = _list_status(_pick(row, "list_status", "status"), delist_date)
    upstream_venue = explicit_hk_venue(_pick(row, "exchange", "exchange_code", "venue"))
    if upstream_venue:
        exchange, exchange_source = upstream_venue, "upstream"
    else:
        exchange, exchange_source = "HKEX", "hk_basic_endpoint"
    accepted = bool(_HK_ETF_CODE.match(code))
    gap = None if accepted else "non_hk_etf_code"
    instrument_type = "etf" if accepted else "other"
    asset_type = "ETF" if accepted else None
    governance = _governance(
        accepted=accepted,
        instrument_type=instrument_type,
        gap=gap,
        name=name,
        enname=enname,
        exchange=exchange if accepted else None,
        status=status,
    )
    return {
        "ts_code": code,
        "symbol": symbol,
        "code": code,
        "name": name,
        "enname": enname,
        "name_core": _clip(name),
        "enname_core": _clip(enname),
        "fullname": fullname,
        "classify": classify,
        "exchange": exchange if accepted else None,
        "exchange_source": exchange_source if accepted else None,
        "list_status": status,
        "list_status_source": status_source,
        "list_date": list_date,
        "delist_date": delist_date,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
        "curr_type": _token(_pick(row, "curr_type", "currency")),
        "instrument_type": instrument_type,
        "asset_type": asset_type,
        "is_index": 0,
        "classify_gap": gap,
        "source_api": "hk_basic",
        "coverage": "hk_listing" if accepted else None,
        "accepted": 1 if accepted else 0,
        "family": "etf",
        "governance_flag": governance,
        "currency": _token(_pick(row, "curr_type", "currency")) or "HKD",
        "ambiguous_numeric": False,
    }


def _index_rejected_market(row_market: str, suffix: str) -> bool:
    if suffix in _A_SHARE_SUFFIXES:
        return True
    if row_market in _A_SHARE_MARKETS and suffix not in _HK_INDEX_SUFFIXES:
        return True
    return False


def normalize_hk_index_row(
    row: Mapping[str, Any],
    *,
    source_api: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """收成港股指数镜像记录。A 股后缀和文档外的裸代码返回 None。"""
    source = source_api or _pick(row, "source_api") or "index_basic"
    raw_code = _pick(row, "ts_code", "symbol", "code")
    if not raw_code:
        return None
    body, suffix = _split_code(raw_code)
    if not body:
        return None
    row_market = _token(_pick(row, "market")) or ""
    if source == "index_global_doc":
        if body not in {item["ts_code"] for item in INDEX_GLOBAL_HK_SEED}:
            return None
        coverage = "doc_seed"
        gap: Optional[str] = "index_global_doc_seed"
    elif source == "hk_basic":
        if suffix in _A_SHARE_SUFFIXES:
            return None
        coverage = "hk_listing"
        gap = None
    elif _index_rejected_market(row_market, suffix) or not (
        suffix in _HK_INDEX_SUFFIXES or row_market in _HK_INDEX_MARKETS
    ):
        return None
    else:
        coverage = "full_list"
        gap = None

    name = _pick(row, "name", "name_cn")
    fullname = _pick(row, "fullname")
    enname = _pick(row, "enname", "name_en")
    list_date = _yyyymmdd(_pick(row, "list_date"))
    delist_date = _yyyymmdd(_pick(row, "exp_date", "delist_date"))
    status, status_source = _list_status(_pick(row, "list_status"), delist_date)
    venue = explicit_hk_venue(_pick(row, "exchange", "exchange_code", "venue"))
    exchange_source = "upstream" if venue else None
    if venue is None and row_market == "HKEX":
        venue = "HKEX"
        exchange_source = "upstream"
    if venue is None and source == "hk_basic":
        venue = "HKEX"
        exchange_source = "hk_basic_endpoint"

    compact = re.sub(r"[^A-Z0-9]", "", body)
    ambiguous = bool(compact) and compact.isdigit()
    if ambiguous:
        code = compact.zfill(5) if len(compact) <= 5 else compact
        symbol = f"{code}.HK"
        accepted = False
        gap = "ambiguous_numeric_index"
        instrument_type = "other"
        asset_type = None
        is_index = 0
        venue = None
        exchange_source = None
    elif not _INDEX_CODE.match(body):
        return {
            "ts_code": raw_code.strip().upper(),
            "symbol": None,
            "code": body,
            "name": name,
            "enname": enname,
            "name_core": _clip(name),
            "enname_core": _clip(enname),
            "fullname": fullname,
            "classify": _pick(row, "category", "index_type"),
            "exchange": None,
            "exchange_source": None,
            "list_status": status,
            "list_status_source": status_source,
            "list_date": list_date,
            "delist_date": delist_date,
            "list_date_iso": _iso_date(list_date),
            "delist_date_iso": _iso_date(delist_date),
            "curr_type": "HKD",
            "market_raw": row_market or None,
            "publisher": _pick(row, "publisher"),
            "category": _pick(row, "category"),
            "instrument_type": "other",
            "asset_type": None,
            "is_index": 0,
            "classify_gap": "structural_junk",
            "source_api": source,
            "coverage": coverage,
            "accepted": 0,
            "family": "index",
            "governance_flag": "quarantine",
            "currency": "HKD",
            "ambiguous_numeric": False,
        }
    else:
        code = body
        symbol = f"{code}.HK"
        accepted = True
        instrument_type = "index"
        asset_type = "INDEX"
        is_index = 1

    governance = _governance(
        accepted=accepted,
        instrument_type=instrument_type if accepted else "other",
        gap=gap,
        name=name,
        enname=enname,
        exchange=venue,
        status=status,
    )
    return {
        "ts_code": raw_code.strip().upper(),
        "symbol": symbol,
        "code": code,
        "name": name,
        "enname": enname,
        "name_core": _clip(name),
        "enname_core": _clip(enname),
        "fullname": fullname,
        "classify": _pick(row, "category", "index_type"),
        "exchange": venue if accepted else None,
        "exchange_source": exchange_source if accepted else None,
        "list_status": status,
        "list_status_source": status_source,
        "list_date": list_date,
        "delist_date": delist_date,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
        "curr_type": "HKD",
        "market_raw": row_market or None,
        "publisher": _pick(row, "publisher"),
        "category": _pick(row, "category"),
        "instrument_type": instrument_type if accepted else "other",
        "asset_type": asset_type,
        "is_index": is_index,
        "classify_gap": gap,
        "source_api": source,
        "coverage": coverage,
        "accepted": 1 if accepted else 0,
        "family": "index",
        "governance_flag": governance,
        "currency": "HKD",
        "ambiguous_numeric": ambiguous,
    }


def index_global_hk_seed_rows() -> list[dict[str, Any]]:
    rows = []
    for item in INDEX_GLOBAL_HK_SEED:
        normalized = normalize_hk_index_row(
            {**item, "source_api": "index_global_doc"},
            source_api="index_global_doc",
        )
        if normalized is not None:
            rows.append(normalized)
    return rows


def split_hk_basic_products(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """从 hk_basic 里拆出显式 ETF / 指数。没有类型令牌的股票留在原港股管道。"""
    etf_rows: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []
    explicit = False
    for row in rows:
        kind = explicit_product_kind(row)
        if kind == "etf":
            explicit = True
            item = normalize_hk_etf_row(row)
            if item is not None:
                etf_rows.append(item)
        elif kind == "index":
            explicit = True
            item = normalize_hk_index_row(row, source_api="hk_basic")
            if item is not None:
                index_rows.append(item)
    return etf_rows, index_rows, explicit


def index_probe_kept(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], str]:
    """留下能确认为港股指数的行。整页都是 A 股时视为过滤失效。"""
    if not rows:
        return [], "empty"
    kept: list[dict[str, Any]] = []
    a_share = 0
    for row in rows:
        raw = _pick(row, "ts_code", "symbol", "code") or ""
        _body, suffix = _split_code(raw)
        row_market = _token(_pick(row, "market")) or ""
        if suffix in _A_SHARE_SUFFIXES or (
            row_market in _A_SHARE_MARKETS and suffix not in _HK_INDEX_SUFFIXES
        ):
            a_share += 1
        item = normalize_hk_index_row(row, source_api="index_basic")
        if item is not None:
            kept.append(item)
    if a_share and not kept:
        return [], "filter_ignored"
    if len(rows) >= INDEX_BASIC_ROW_CAP:
        return kept, "truncated"
    return kept, "ok"


def _row_family(row: Mapping[str, Any]) -> str:
    instrument = str(row.get("instrument_type") or "").strip().lower()
    if instrument in {"etf", "index", "equity", "other"}:
        return instrument
    asset = str(row.get("asset_type") or "").strip().upper()
    if asset in {"ETF", "LOF"}:
        return "etf"
    if asset == "INDEX":
        return "index"
    if asset == "EQUITY":
        return "equity"
    if int(row.get("is_index") or 0) == 1:
        return "index"
    return ""


def _same(left: Any, right: Any) -> bool:
    if left is None and right is None:
        return True
    return str(left if left is not None else "") == str(right if right is not None else "")


def hk_master_name_fields(
    *,
    chinese: Any,
    english: Any,
    existing_name: Any = None,
    existing_name_en: Any = None,
    fill_blank_only: bool = False,
) -> dict[str, str]:
    """主表名称字段。

    ``chinese`` 来自 hk_basic，``english`` 来自港交所 Name of Securities。
    没有中文名时，用英文短名填 ``name``，但只填空，不盖掉已经写上的中文名。
    ``fill_blank_only`` 为真时，``name_en`` 同样只补空，给回填脚本用。
    """
    chinese_text = _clip(_text(chinese))
    english_text = _clip(_text(english))
    current_name = _text(existing_name)
    current_en = _text(existing_name_en)
    fields: dict[str, str] = {}
    if chinese_text and not (fill_blank_only and current_name):
        fields["name"] = chinese_text
    elif english_text and not current_name:
        fields["name"] = english_text
    if english_text and not (fill_blank_only and current_en):
        fields["name_en"] = english_text
    return fields


def _hk_symbol_key(raw: Any) -> Optional[str]:
    text = _text(raw)
    if text is None:
        return None
    try:
        parsed = parse_symbol(text, "HK")
    except SymbolError:
        return None
    if parsed["market"] != "HK":
        return None
    return str(parsed["symbol"])


def plan_hk_etf_name_backfill(
    core_rows: Sequence[Mapping[str, Any]],
    mirror_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """只给主表里名称为空的港股 ETF 做 UPDATE 计划。不删除，不改类型。"""
    by_symbol: dict[str, Mapping[str, Any]] = {}
    for row in mirror_rows:
        symbol = _hk_symbol_key(row.get("symbol") or row.get("ts_code") or row.get("code"))
        if symbol is None:
            continue
        current = by_symbol.get(symbol)
        if current is None:
            by_symbol[symbol] = row
            continue
        current_named = _text(current.get("name")) or _text(current.get("enname"))
        incoming_named = _text(row.get("name")) or _text(row.get("enname"))
        if not current_named and incoming_named:
            by_symbol[symbol] = row

    updates: list[dict[str, Any]] = []
    skipped_filled = 0
    skipped_no_source = 0
    skipped_other = 0
    for row in core_rows:
        if str(row.get("market") or "").upper() != "HK":
            skipped_other += 1
            continue
        if str(row.get("instrument_type") or "").strip().lower() != "etf":
            skipped_other += 1
            continue
        if row.get("id") is None:
            skipped_other += 1
            continue
        symbol = _hk_symbol_key(row.get("symbol") or row.get("code"))
        mirror = by_symbol.get(symbol or "")
        if mirror is None:
            skipped_no_source += 1
            continue
        fields = hk_master_name_fields(
            chinese=mirror.get("name"),
            english=mirror.get("enname"),
            existing_name=row.get("name"),
            existing_name_en=row.get("name_en"),
            fill_blank_only=True,
        )
        if not fields:
            skipped_filled += 1
            continue
        updates.append(
            {
                "id": row["id"],
                "symbol": symbol,
                "fields": fields,
            }
        )
    return {
        "updates": updates,
        "skipped_filled": skipped_filled,
        "skipped_no_source": skipped_no_source,
        "skipped_other": skipped_other,
        "deleted": 0,
    }


def apply_hk_etf_name_backfill(
    cur: Any,
    conn: Any,
    plan: Mapping[str, Any],
    *,
    apply: bool,
) -> dict[str, Any]:
    """按计划补名称。只 UPDATE 空的 name / name_en，不 DELETE。"""
    updates = list(plan.get("updates") or [])
    summary = {
        "dry_run": not apply,
        "planned": len(updates),
        "updated": 0,
        "deleted": 0,
    }
    if not apply:
        return summary
    for item in updates:
        raw_fields = item.get("fields") or {}
        fields = {
            key: raw_fields[key]
            for key in ("name", "name_en")
            if key in raw_fields and _text(raw_fields[key])
        }
        if not fields or item.get("id") is None:
            continue
        assignments = []
        params: list[Any] = []
        for column in ("name", "name_en"):
            if column not in fields:
                continue
            # 空串和 NULL 都补；已经有字的格子保持原值。
            assignments.append(
                f"`{column}`=CASE WHEN `{column}` IS NULL OR TRIM(`{column}`)='' "
                f"THEN %s ELSE `{column}` END"
            )
            params.append(fields[column])
        params.append(item["id"])
        cur.execute(
            "UPDATE `core_instruments` SET "
            + ", ".join(assignments)
            + " WHERE `id`=%s AND `market`='HK' "
            "AND LOWER(TRIM(COALESCE(`instrument_type`,'')))='etf'",
            params,
        )
        summary["updated"] += 1
    conn.commit()
    return summary


def _master_fields(record: Mapping[str, Any], existing: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "instrument_type": record["instrument_type"],
        "governance_flag": record["governance_flag"],
        "is_index": int(record["is_index"]),
        "source_priority": 1,
    }
    existing_status = ""
    if existing is not None:
        existing_status = str(existing.get("list_status") or "").strip().upper()
    if record.get("list_status_source") == "upstream" or not existing_status:
        if record.get("list_status"):
            fields["list_status"] = record["list_status"]
    elif record.get("list_status") == "D" and record.get("delist_date"):
        fields["list_status"] = "D"
    # 港交所列表只有英文短名。中文名只在 hk_basic 对得上时才有。
    # 对不上时把英文短名写入主表 name，已有中文名不覆盖。
    fields.update(
        hk_master_name_fields(
            chinese=record.get("name_core"),
            english=record.get("enname_core"),
            existing_name=existing.get("name") if existing is not None else None,
            existing_name_en=existing.get("name_en") if existing is not None else None,
            fill_blank_only=False,
        )
    )
    if record.get("list_date_iso"):
        fields["list_date"] = record["list_date_iso"]
    if record.get("delist_date_iso"):
        fields["delist_date"] = record["delist_date_iso"]
    if record.get("asset_type"):
        fields["asset_type"] = record["asset_type"]
    if record.get("exchange"):
        fields["exchange"] = record["exchange"]
    if existing is None or not _text(existing.get("currency")):
        fields["currency"] = record.get("currency") or "HKD"
    if existing is not None:
        changed = {}
        for key, value in fields.items():
            current_value = existing.get(key)
            if key in {"list_date", "delist_date"}:
                current_value = _iso_date(current_value)
            if key == "is_index" and int(current_value or 0) == int(value):
                continue
            if key == "source_priority" and str(current_value or "") in {"1", "1.0"}:
                continue
            if not _same(current_value, value):
                changed[key] = value
        return changed
    fields["symbol"] = record["symbol"]
    fields["code"] = record["code"]
    fields["market"] = "HK"
    if "exchange" not in fields:
        fields["exchange"] = None
    return fields


def _quarantine_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if str(row.get("instrument_type") or "").lower() != "other":
        fields["instrument_type"] = "other"
    if str(row.get("governance_flag") or "").lower() != "quarantine":
        fields["governance_flag"] = "quarantine"
    if int(row.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    return fields


def _obsolete_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if str(row.get("instrument_type") or "").lower() != "other":
        fields["instrument_type"] = "other"
    if str(row.get("governance_flag") or "").lower() != "unclassified":
        fields["governance_flag"] = "unclassified"
    if int(row.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    return fields


def _structural_junk(row: Mapping[str, Any]) -> bool:
    family = _row_family(row)
    if family not in {"etf", "index"}:
        return False
    code = str(row.get("code") or "").upper()
    symbol = str(row.get("symbol") or "").upper()
    if (not code) or (not symbol):
        return True
    if any(ch.isspace() for ch in code) or any(ch.isspace() for ch in symbol):
        return True
    if symbol != f"{code}.HK":
        return True
    if family == "etf":
        return _HK_ETF_CODE.match(code) is None
    return _INDEX_CODE.match(code) is None


def _take_authoritative(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], list[Mapping[str, Any]]]:
    authoritative: dict[str, Mapping[str, Any]] = {}
    junk: list[Mapping[str, Any]] = []
    for row in rows:
        if not row:
            continue
        if not row.get("accepted"):
            junk.append(row)
            continue
        symbol = str(row.get("symbol") or "").upper()
        if not symbol:
            junk.append(row)
            continue
        current = authoritative.get(symbol)
        if current is None:
            authoritative[symbol] = row
            continue
        # 同一只指数：index_basic 完整列表优先于文档种子。
        if current.get("coverage") != "full_list" and row.get("coverage") == "full_list":
            authoritative[symbol] = row
    return authoritative, junk


def plan_hk_master(
    etf_rows: Sequence[Mapping[str, Any]],
    index_rows: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
    *,
    etf_ingest_complete: bool,
    index_ingest_complete: bool,
    etf_block_reason: Optional[str] = None,
    index_block_reason: Optional[str] = None,
    min_etf_rows: int = DEFAULT_MIN_HK_ETF_ROWS,
    min_index_rows: int = DEFAULT_MIN_HK_INDEX_ROWS,
) -> dict[str, Any]:
    """纯函数。只动 market=HK 的 ETF/指数。不删除，不改港股股票，除非该 symbol 被明确标成 ETF。"""
    etf_auth, etf_junk = _take_authoritative(etf_rows)
    index_auth, index_junk = _take_authoritative(index_rows)
    overlap = set(etf_auth) & set(index_auth)
    for symbol in overlap:
        etf_auth.pop(symbol, None)
        index_auth.pop(symbol, None)

    if etf_block_reason:
        etf_reconcile = False
        etf_blocked = etf_block_reason
    elif not etf_ingest_complete:
        etf_reconcile = False
        etf_blocked = "incomplete_snapshot"
    elif len(etf_auth) < int(min_etf_rows):
        etf_reconcile = False
        etf_blocked = "below_min_rows"
    else:
        etf_reconcile = True
        etf_blocked = None

    full_index = [row for row in index_auth.values() if row.get("coverage") == "full_list"]
    if index_block_reason:
        index_reconcile = False
        index_blocked = index_block_reason
    elif not index_ingest_complete:
        index_reconcile = False
        index_blocked = "incomplete_snapshot"
    elif len(full_index) < int(min_index_rows):
        index_reconcile = False
        index_blocked = "below_min_rows"
    else:
        index_reconcile = True
        index_blocked = None

    hk_rows = [
        row
        for row in core_rows
        if str(row.get("market") or "").upper() == "HK" and row.get("id") is not None
    ]
    by_symbol: dict[str, Mapping[str, Any]] = {}
    by_code: dict[str, Mapping[str, Any]] = {}
    for row in hk_rows:
        by_symbol[str(row.get("symbol") or "").upper()] = row
        by_code[str(row.get("code") or "").upper()] = row

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    claimed: set[Any] = set()
    active = 0
    equity_collision = 0
    type_conflict = len(overlap)

    def _apply_family(authoritative: Mapping[str, Mapping[str, Any]], family: str) -> None:
        nonlocal active, equity_collision, type_conflict
        for symbol, record in authoritative.items():
            target = by_symbol.get(symbol) or by_code.get(str(record.get("code") or "").upper())
            if target is not None:
                target_family = _row_family(target)
                if family == "index" and target_family == "equity":
                    equity_collision += 1
                    continue
                if family == "index" and target_family == "etf":
                    type_conflict += 1
                    continue
                if family == "etf" and target_family == "index":
                    type_conflict += 1
                    continue
            if target is None:
                fields = _master_fields(record, None)
                inserts.append(fields)
                if fields.get("governance_flag") == "active":
                    active += 1
                continue
            claimed.add(target["id"])
            fields = _master_fields(record, target)
            current_symbol = str(target.get("symbol") or "").upper()
            if current_symbol != symbol:
                owner = by_symbol.get(symbol)
                if owner is None or owner.get("id") == target.get("id"):
                    fields["symbol"] = symbol
                else:
                    fields = _quarantine_fields(target) or {"governance_flag": "quarantine"}
            if fields.get("governance_flag") == "active":
                active += 1
            if fields:
                updates.append({"id": target["id"], "fields": fields})

    _apply_family(etf_auth, "etf")
    _apply_family(index_auth, "index")

    junk_symbols = {
        str(row.get("symbol") or "").upper()
        for row in [*etf_junk, *index_junk]
        if row.get("symbol")
    }
    quarantined = 0
    obsoleted_etf = 0
    obsoleted_index = 0
    for row in hk_rows:
        if row["id"] in claimed:
            continue
        family = _row_family(row)
        symbol = str(row.get("symbol") or "").upper()
        if symbol in junk_symbols and family in {"etf", "index"}:
            fields = _quarantine_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            quarantined += 1
            continue
        if _structural_junk(row):
            fields = _quarantine_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            quarantined += 1
            continue
        if etf_reconcile and family == "etf" and symbol not in etf_auth:
            fields = _obsolete_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            obsoleted_etf += 1
            continue
        if index_reconcile and family == "index" and symbol not in index_auth:
            fields = _obsolete_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            obsoleted_index += 1

    return {
        "inserts": inserts,
        "updates": updates,
        "etf_reconcile_applied": etf_reconcile,
        "index_reconcile_applied": index_reconcile,
        "etf_reconcile_blocked": etf_blocked,
        "index_reconcile_blocked": index_blocked,
        "stats": {
            "authoritative_etf": len(etf_auth),
            "authoritative_index": len(index_auth),
            "authoritative_index_full_list": len(full_index),
            "inserted": len(inserts),
            "updated": len(updates),
            "active": active,
            "quarantined": quarantined,
            "obsoleted_etf": obsoleted_etf,
            "obsoleted_index": obsoleted_index,
            "equity_collision": equity_collision,
            "type_conflict": type_conflict,
            "skipped_junk": len(etf_junk) + len(index_junk),
            "etf_reconcile_applied": etf_reconcile,
            "index_reconcile_applied": index_reconcile,
            "etf_reconcile_blocked": etf_blocked,
            "index_reconcile_blocked": index_blocked,
            "deleted": 0,
        },
    }


def load_core_hk_rows(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `id`,`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`list_status`,`list_date`,`delist_date`,`currency`,`is_index`,"
        "`instrument_type`,`governance_flag`,`asset_type` "
        "FROM `core_instruments` WHERE `market`='HK'"
    )
    return [dict(row) for row in cur.fetchall()]


def _checked_fields(fields: Mapping[str, Any]) -> list[tuple[str, Any]]:
    unknown = set(fields) - set(_CORE_COLUMNS)
    if unknown:
        raise ValueError(f"unexpected core_instruments columns: {sorted(unknown)}")
    return [(key, fields[key]) for key in _CORE_COLUMNS if key in fields]


def apply_hk_master_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT。只动 market=HK。失败整批回滚。"""
    try:
        for item in plan.get("updates") or []:
            pairs = _checked_fields(item["fields"])
            if not pairs:
                continue
            assignments = ", ".join(f"`{column}`=%s" for column, _ in pairs)
            params = [value for _, value in pairs]
            params.append(item["id"])
            cur.execute(
                f"UPDATE `core_instruments` SET {assignments} "
                "WHERE `id`=%s AND `market`='HK'",
                params,
            )
        inserts = list(plan.get("inserts") or [])
        if inserts:
            columns = [column for column in _CORE_COLUMNS if any(column in row for row in inserts)]
            col_sql = ", ".join(f"`{column}`" for column in columns)
            placeholders = ", ".join(["%s"] * len(columns))
            cur.executemany(
                f"INSERT INTO `core_instruments` ({col_sql}) VALUES ({placeholders})",
                [tuple(row.get(column) for column in columns) for row in inserts],
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    stats = dict(plan.get("stats") or {})
    stats["deleted"] = 0
    return stats


def _persist(
    cur: Any,
    conn: Any,
    table: str,
    columns: Sequence[str],
    conflict: str,
    records: Sequence[Mapping[str, Any]],
    *,
    batch_id: str,
    publish: bool,
    cached_at: str,
) -> int:
    if not records and not publish:
        return 0
    col_sql = ", ".join(f"`{column}`" for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(
        f"`{column}`=excluded.{column}" for column in columns if column != conflict
    )
    sql = (
        f"INSERT INTO `{table}` ({col_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT (`{conflict}`) DO UPDATE SET {updates}"
    )
    payload = []
    for record in records:
        accepted = 1 if record.get("accepted") else 0
        complete = 1 if publish and accepted and record.get("coverage") == "full_list" else 0
        if table == "hk_etf_basic":
            complete = 1 if publish and accepted else 0
        values = {
            "ts_code": record.get("ts_code"),
            "symbol": record.get("symbol"),
            "name": record.get("name"),
            "enname": record.get("enname"),
            "fullname": record.get("fullname"),
            "classify": record.get("classify"),
            "exchange": record.get("exchange"),
            "exchange_source": record.get("exchange_source"),
            "list_status": record.get("list_status"),
            "list_status_source": record.get("list_status_source"),
            "list_date": record.get("list_date"),
            "delist_date": record.get("delist_date"),
            "curr_type": record.get("curr_type"),
            "instrument_type": record.get("instrument_type"),
            "classify_gap": record.get("classify_gap"),
            "source_api": record.get("source_api"),
            "market_raw": record.get("market_raw"),
            "publisher": record.get("publisher"),
            "category": record.get("category"),
            "coverage": record.get("coverage"),
            "accepted": accepted,
            "ingest_batch": batch_id,
            "ingest_complete": complete,
            "cached_at": cached_at,
        }
        if not values.get(conflict):
            continue
        payload.append(tuple(values.get(column) for column in columns))
    try:
        if payload:
            cur.executemany(sql, payload)
        if publish:
            cur.execute(
                f"UPDATE `{table}` SET `accepted`=0, `ingest_complete`=0 "
                "WHERE `ingest_batch` IS NULL OR `ingest_batch`<>%s",
                (batch_id,),
            )
            if table == "hk_index_basic":
                # 文档种子和 hk_basic 零星指数不算完整快照，避免被上面的 publish 误标。
                cur.execute(
                    "UPDATE `hk_index_basic` SET `ingest_complete`=0 "
                    "WHERE `coverage` IS NULL OR `coverage`<>'full_list'"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(payload)


def _dedupe(records: Sequence[Mapping[str, Any]], key: str) -> list[Mapping[str, Any]]:
    chosen: dict[str, Mapping[str, Any]] = {}
    for record in records:
        token = str(record.get(key) or "").upper()
        if not token:
            continue
        current = chosen.get(token)
        if current is None or (
            current.get("coverage") != "full_list" and record.get("coverage") == "full_list"
        ):
            chosen[token] = record
    return list(chosen.values())


def persist_hk_etf_basic(
    cur: Any,
    conn: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    batch_id: str,
    publish: bool,
    cached_at: str,
) -> int:
    stored = _dedupe([row for row in records if row.get("symbol")], "ts_code")
    return _persist(
        cur,
        conn,
        "hk_etf_basic",
        _ETF_COLUMNS,
        "ts_code",
        stored,
        batch_id=batch_id,
        publish=publish,
        cached_at=cached_at,
    )


def persist_hk_index_basic(
    cur: Any,
    conn: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    batch_id: str,
    publish: bool,
    cached_at: str,
) -> int:
    stored = _dedupe([row for row in records if row.get("symbol")], "symbol")
    return _persist(
        cur,
        conn,
        "hk_index_basic",
        _INDEX_COLUMNS,
        "symbol",
        stored,
        batch_id=batch_id,
        publish=publish,
        cached_at=cached_at,
    )


def _from_mirror_etf(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    if str(row.get("source_api") or "") == "hkex_list_of_securities":
        from core.hkex_securities_list import record_from_hkex_mirror

        return record_from_hkex_mirror(row)
    payload = {
        "ts_code": row.get("ts_code"),
        "name": row.get("name"),
        "enname": row.get("enname"),
        "fullname": row.get("fullname"),
        "classify": row.get("classify"),
        "exchange": row.get("exchange"),
        "list_status": row.get("list_status"),
        "list_date": row.get("list_date"),
        "delist_date": row.get("delist_date"),
        "curr_type": row.get("curr_type"),
    }
    return normalize_hk_etf_row(payload)


def _from_mirror_index(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    payload = {
        "ts_code": row.get("ts_code"),
        "name": row.get("name"),
        "fullname": row.get("fullname"),
        "market": row.get("market_raw"),
        "publisher": row.get("publisher"),
        "category": row.get("category"),
        "exchange": row.get("exchange"),
        "list_status": row.get("list_status"),
        "list_date": row.get("list_date"),
        "delist_date": row.get("delist_date"),
        "source_api": row.get("source_api"),
    }
    if str(row.get("source_api") or "") == "index_global_doc":
        payload = {
            "ts_code": row.get("ts_code") or str(row.get("symbol") or "").split(".")[0],
            "name": row.get("name"),
            "source_api": "index_global_doc",
        }
    return normalize_hk_index_row(payload, source_api=row.get("source_api"))


def load_published_hk_products(cur: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """已发布 ETF，加上指数完整快照和仍然有效的文档种子。"""
    cur.execute(
        "SELECT `ts_code`,`symbol`,`name`,`enname`,`fullname`,`classify`,`exchange`,"
        "`exchange_source`,`list_status`,`list_status_source`,`list_date`,`delist_date`,"
        "`curr_type`,`source_api`,`classify_gap` FROM `hk_etf_basic` "
        "WHERE `accepted`=1 AND `ingest_complete`=1"
    )
    etf_rows = []
    for row in cur.fetchall():
        item = _from_mirror_etf(dict(row))
        if item is not None and item.get("accepted"):
            etf_rows.append(item)
    cur.execute(
        "SELECT `symbol`,`ts_code`,`name`,`fullname`,`market_raw`,`publisher`,`category`,"
        "`exchange`,`list_status`,`list_date`,`delist_date`,`source_api`,`coverage` "
        "FROM `hk_index_basic` WHERE `accepted`=1 AND (`ingest_complete`=1 OR `coverage`='doc_seed')"
    )
    index_rows = []
    for row in cur.fetchall():
        item = _from_mirror_index(dict(row))
        if item is not None and item.get("accepted"):
            index_rows.append(item)
    return etf_rows, index_rows


# --- 港股股票：hk_basic → core_instruments。ETF/指数仍走 plan_hk_master。 ---

# 生产港股上市约 2700。低于这个数时，即使 L+D+P 都拉过，也不把缺席行降级。
DEFAULT_MIN_LISTED_ROWS = 2000
EQUITY_NAME_MAX = 64
LIST_BOARD_MAX = 32
COMPLETE_STATUSES = frozenset({"L", "D", "P"})
# 恒生指数种子。代码不是五位数字，hk_basic 解析不了，也不能当成缺口。
INDEX_SEED_CODES = frozenset({"HSI", "HKTECH", "HKAH"})
_LIST_STATUS = frozenset({"L", "D", "P"})
_ETF_ASSET = frozenset({"ETF", "LOF"})

_EQUITY_CORE_COLUMNS = (
    "symbol",
    "code",
    "market",
    "exchange",
    "name",
    "name_en",
    "list_status",
    "list_date",
    "delist_date",
    "currency",
    "is_index",
    "source_priority",
    "instrument_type",
    "governance_flag",
    "asset_type",
    "list_board",
)

_UPDATE_GUARD = (
    " AND `market`='HK'"
    " AND UPPER(`code`) NOT IN ('HSI','HKTECH','HKAH')"
    " AND LOWER(COALESCE(`instrument_type`,''))<>'index'"
    " AND COALESCE(`is_index`,0)=0"
    " AND LOWER(COALESCE(`instrument_type`,''))<>'etf'"
    " AND UPPER(COALESCE(`asset_type`,'')) NOT IN ('ETF','LOF')"
)


def _status(value: Any) -> Optional[str]:
    text = _text(value)
    if text is None:
        return None
    token = text.upper()
    if token in _LIST_STATUS:
        return token
    return None


def _norm_cmp(value: Any, *, status: bool = False) -> Optional[str]:
    if status:
        return _status(value)
    if isinstance(value, (datetime, date)):
        return _iso_date(value)
    text = _text(value)
    return text


def is_hk_index_seed(row: Mapping[str, Any]) -> bool:
    code = str(row.get("code") or "").strip().upper()
    symbol = str(row.get("symbol") or "").strip().upper()
    stem = symbol.split(".", 1)[0] if symbol else ""
    return code in INDEX_SEED_CODES or stem in INDEX_SEED_CODES


def protected_hk_kind(row: Mapping[str, Any]) -> Optional[str]:
    """指数种子、指数行、ETF 行不参与 hk_basic 对账。"""
    if is_hk_index_seed(row):
        return "index"
    instrument = str(row.get("instrument_type") or "").strip().lower()
    if instrument == "index" or int(row.get("is_index") or 0) == 1:
        return "index"
    fine = str(row.get("asset_type") or "").strip().upper()
    if instrument == "etf" or fine in _ETF_ASSET:
        return "etf"
    return None


def normalize_hk_basic_row(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """把一行 hk_basic 收成五位代码的港股记录。解析失败返回 None。"""
    if "name_core" in row and row.get("symbol") and row.get("code"):
        return dict(row)
    raw_code = _pick(row, "ts_code", "symbol", "code")
    if not raw_code:
        return None
    try:
        parsed = parse_symbol(raw_code, "HK")
    except SymbolError:
        return None
    if parsed["market"] != "HK":
        return None
    code = str(parsed["code"])
    if not code.isdigit():
        return None
    name = _pick(row, "name", "name_cn", "stock_name")
    enname = _pick(row, "enname", "name_en", "english_name")
    list_date = _yyyymmdd(_pick(row, "list_date", "list_dt"))
    delist_date = _yyyymmdd(_pick(row, "delist_date", "delist_dt"))
    return {
        "ts_code": f"{code}.HK",
        "symbol": f"{code}.HK",
        "code": code,
        "name": name,
        "enname": enname,
        "name_core": _clip(name, EQUITY_NAME_MAX),
        "enname_core": _clip(enname, EQUITY_NAME_MAX),
        "list_status": _status(_pick(row, "list_status", "liststatus")),
        "list_date": list_date,
        "delist_date": delist_date,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
        "list_board": _clip(_pick(row, "list_board", "board"), LIST_BOARD_MAX),
    }


def _insert_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    name = record.get("name_core")
    enname = record.get("enname_core")
    return {
        "symbol": record["symbol"],
        "code": record["code"],
        "market": "HK",
        "exchange": normalize_exchange(None, "HK"),
        "name": name,
        "name_en": enname,
        "list_status": record.get("list_status") or "L",
        "list_date": record.get("list_date_iso"),
        "delist_date": record.get("delist_date_iso"),
        "currency": currency_for_market("HK"),
        "is_index": 0,
        "source_priority": "1",
        "instrument_type": "equity",
        "governance_flag": "active" if (name or enname) else "unclassified",
        "asset_type": "EQUITY",
        "list_board": record.get("list_board"),
    }


def _changed_fields(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    """镜像非空才覆盖。名称按截断后的 64 字比较，(新)/(五百) 这类差异直接采用镜像。"""
    fields: dict[str, Any] = {}

    def put(column: str, new: Any, current: Any, *, status: bool = False) -> None:
        if new is None:
            return
        current_norm = _norm_cmp(current, status=status)
        new_norm = _norm_cmp(new, status=status)
        if current_norm != new_norm:
            fields[column] = new

    put("name", record.get("name_core"), existing.get("name"))
    put("name_en", record.get("enname_core"), existing.get("name_en"))
    put("list_status", record.get("list_status"), existing.get("list_status"), status=True)
    put("list_date", record.get("list_date_iso"), existing.get("list_date"))
    put("delist_date", record.get("delist_date_iso"), existing.get("delist_date"))
    put("list_board", record.get("list_board"), existing.get("list_board"))
    return fields


def _demote_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    flag = str(row.get("governance_flag") or "").strip().lower()
    if flag in {"unclassified", "quarantine"}:
        return {}
    return {"governance_flag": "unclassified"}


def plan_hk_equity_master(
    basic_rows: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
    *,
    statuses_covered: Sequence[str] = ("L",),
    min_listed_rows: int = DEFAULT_MIN_LISTED_ROWS,
) -> dict[str, Any]:
    """纯函数。basic_rows 可以是原始 hk_basic，或 normalize_hk_basic_row 的结果。

    ``statuses_covered`` 含 L、D、P 且上市行数达到门槛时，才把不在快照里的
    港股股票降为 unclassified。其他情况下 core-only 只报告、不改。
    任何路径都不删除。
    """
    authoritative: dict[str, Mapping[str, Any]] = {}
    skipped_unparsed = 0
    for row in basic_rows:
        record = normalize_hk_basic_row(row) if row else None
        if record is None or not record.get("symbol"):
            skipped_unparsed += 1
            continue
        symbol = str(record["symbol"]).upper()
        if symbol not in authoritative:
            authoritative[symbol] = record

    covered = {str(item).strip().upper() for item in statuses_covered if str(item).strip()}
    listed_n = sum(1 for record in authoritative.values() if record.get("list_status") == "L")
    if not COMPLETE_STATUSES <= covered:
        reconcile = False
        blocked: Optional[str] = "not_complete_snapshot"
    elif listed_n < int(min_listed_rows):
        reconcile = False
        blocked = "below_min_rows"
    else:
        reconcile = True
        blocked = None

    hk_rows = [
        row
        for row in core_rows
        if str(row.get("market") or "").upper() == "HK" and row.get("id") is not None
    ]
    protected_by_symbol: dict[str, Mapping[str, Any]] = {}
    protected_by_code: dict[str, Mapping[str, Any]] = {}
    by_symbol: dict[str, Mapping[str, Any]] = {}
    by_code: dict[str, Mapping[str, Any]] = {}
    candidates: list[Mapping[str, Any]] = []
    index_preserved: list[str] = []
    etf_preserved: list[str] = []
    for row in hk_rows:
        kind = protected_hk_kind(row)
        symbol = str(row.get("symbol") or "").upper()
        code = str(row.get("code") or "").upper()
        if kind == "index":
            index_preserved.append(symbol or code)
            if symbol:
                protected_by_symbol[symbol] = row
            if code:
                protected_by_code[code] = row
            continue
        if kind == "etf":
            etf_preserved.append(symbol or code)
            if symbol:
                protected_by_symbol[symbol] = row
            if code:
                protected_by_code[code] = row
            continue
        candidates.append(row)
        if symbol:
            by_symbol[symbol] = row
        if code:
            by_code[code] = row

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    claimed: set[Any] = set()
    skipped_unlisted = 0
    name_symbols: list[str] = []
    status_symbols: list[str] = []

    for symbol, record in authoritative.items():
        code = str(record["code"]).upper()
        if symbol in protected_by_symbol or code in protected_by_code:
            continue
        target = by_symbol.get(symbol) or by_code.get(code)
        if target is None:
            if record.get("list_status") != "L":
                skipped_unlisted += 1
                continue
            inserts.append(_insert_fields(record))
            continue
        claimed.add(target["id"])
        fields = _changed_fields(record, target)
        current_symbol = str(target.get("symbol") or "").upper()
        if current_symbol != symbol:
            owner = by_symbol.get(symbol)
            if owner is None or owner.get("id") == target.get("id"):
                fields["symbol"] = symbol
        if "name" in fields or "name_en" in fields:
            name_symbols.append(symbol)
        if "list_status" in fields:
            status_symbols.append(symbol)
        if fields:
            updates.append({"id": target["id"], "fields": fields})

    core_only: list[dict[str, Any]] = []
    demoted = 0
    kept = 0
    for row in candidates:
        if row["id"] in claimed:
            continue
        symbol = str(row.get("symbol") or "").upper()
        code = str(row.get("code") or "").upper()
        if reconcile:
            fields = _demote_fields(row)
            action = "demote"
            if fields:
                updates.append({"id": row["id"], "fields": fields})
                demoted += 1
            else:
                flag = str(row.get("governance_flag") or "").strip().lower()
                if flag == "quarantine":
                    action = "keep"
                    kept += 1
                else:
                    demoted += 1
        else:
            action = "keep"
            kept += 1
        core_only.append(
            {
                "id": row["id"],
                "symbol": symbol,
                "code": code,
                "action": action,
            }
        )

    return {
        "inserts": inserts,
        "updates": updates,
        "core_only": core_only,
        "reconcile_applied": reconcile,
        "reconcile_blocked": blocked,
        "stats": {
            "authoritative": len(authoritative),
            "listed": listed_n,
            "inserted": len(inserts),
            "updated": len(updates),
            "name_updates": len(name_symbols),
            "status_updates": len(status_symbols),
            "inserted_symbols": [row["symbol"] for row in inserts],
            "name_update_symbols": name_symbols,
            "status_update_symbols": status_symbols,
            "core_only": len(core_only),
            "core_only_kept": kept,
            "core_only_demoted": demoted,
            "core_only_symbols": [row["symbol"] for row in core_only],
            "index_preserved": len(index_preserved),
            "index_symbols": index_preserved,
            "etf_preserved": len(etf_preserved),
            "skipped_unlisted": skipped_unlisted,
            "skipped_unparsed": skipped_unparsed,
            "reconcile_applied": reconcile,
            "reconcile_blocked": blocked,
            "deleted": 0,
        },
    }


def load_core_hk_equity_rows(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `id`,`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`list_status`,`list_date`,`delist_date`,`currency`,`is_index`,"
        "`instrument_type`,`governance_flag`,`asset_type`,`list_board` "
        "FROM `core_instruments` WHERE `market`='HK'"
    )
    return [dict(row) for row in cur.fetchall()]


def load_hk_basic_mirror(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `ts_code`,`name`,`enname`,`list_date`,`delist_date`,"
        "`list_status`,`list_board` FROM `hk_basic`"
    )
    return [dict(row) for row in cur.fetchall()]


def _checked_equity_fields(fields: Mapping[str, Any]) -> list[tuple[str, Any]]:
    unknown = set(fields) - set(_EQUITY_CORE_COLUMNS)
    if unknown:
        raise ValueError(f"unexpected core_instruments columns: {sorted(unknown)}")
    return [(key, fields[key]) for key in _EQUITY_CORE_COLUMNS if key in fields]


def apply_hk_equity_master_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT。只动 market=HK 的股票行。失败整批回滚。不删除。"""
    try:
        for item in plan.get("updates") or []:
            pairs = _checked_equity_fields(item["fields"])
            if not pairs:
                continue
            assignments = ", ".join(f"`{column}`=%s" for column, _ in pairs)
            params = [value for _, value in pairs]
            params.append(item["id"])
            cur.execute(
                f"UPDATE `core_instruments` SET {assignments} "
                f"WHERE `id`=%s{_UPDATE_GUARD}",
                params,
            )
        inserts = list(plan.get("inserts") or [])
        if inserts:
            columns = [column for column in _EQUITY_CORE_COLUMNS if any(column in row for row in inserts)]
            col_sql = ", ".join(f"`{column}`" for column in columns)
            placeholders = ", ".join(["%s"] * len(columns))
            cur.executemany(
                f"INSERT INTO `core_instruments` ({col_sql}) VALUES ({placeholders})",
                [tuple(row.get(column) for column in columns) for row in inserts],
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    stats = dict(plan.get("stats") or {})
    stats["deleted"] = 0
    return stats
