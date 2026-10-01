# -*- coding: utf-8 -*-
"""美股产品主数据：Tushare us_basic → us_basic 镜像 → core_instruments。

不删除主数据行。数字代码和结构损坏只打 quarantine。
``exchange_for_market('US')`` 的 NASDAQ 不是权威值，这里不会写入。

官方 us_basic 输出没有 exchange，也没有 ETF/指数枚举。缺 venue 的合格股票
写成 equity + unclassified，不标 active。只有上游给出的真实交易所
（或库里已经不是笼统 NASDAQ 的 NYSE/AMEX/NYSEARCA/BATS/IEX）才允许 active。

venue 补齐仍走 ``us_daily_adj``。入参只查文档里的 NAS/NYS/OTC。输出列
``exchange`` 能收成已知 venue 时以列为准；``ARC`` 收成 NYSEARCA。不把
AMEX/BATS/IEX/ARC 加进查询键。

Nasdaq 目录写成的 ``instrument_type=etf`` 不在这里改回股票，也不因为没出现在
``us_basic`` 里被降级。类型以目录为准。数字代码仍然隔离。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping, Optional, Sequence

from core.symbol_utils import SymbolError, parse_symbol

# 官方单次上限 6000。留出余量，并与 fill_hk_us_basic.US_PAGE 对齐。
US_BASIC_PAGE_SIZE = 5000
# 完整快照低于这个数时禁止把「不在快照里」的美股打成过期。
# 防止分页中断或空响应把约 3 万行误隔离。
DEFAULT_MIN_AUTHORITATIVE_ROWS = 1000
CORE_NAME_MAX = 64

DOCUMENTED_FIELDS = "ts_code,name,enname,classify,list_date,delist_date"
EXTENDED_FIELDS = DOCUMENTED_FIELDS + ",exchange,list_status"

# 数据集级缺口：行上不一定有 classify_gap，但验收和文档都要看见。
UPSTREAM_GAPS = (
    "tushare.us_basic 官方输出列是 ts_code,name,enname,classify,list_date,delist_date",
    "输出没有 exchange。入参 list_stauts 是文档错拼，任务不按它过滤，避免漏页",
    "classify 文档枚举 ADR/GDR/EQ/PF，样例还有 EQT。ETF 和 INDEX 不在枚举里，无法从该字段分出 ETF/指数",
    "list_status 缺省时用 delist_date 推导：有退市日=D，否则=L。暂停上市 P 区分不出来",
    "OTC/粉单若上游给了会原样记下，但不升 active",
    "笼统 NASDAQ（exchange_for_market 的旧默认）在本任务碰到该行时清空，不当成真实 venue",
    "venue 补齐仍走 us_daily_adj。入参只查文档中的 NAS/NYS/OTC，查询键就是证据",
    "输出列 exchange 能收成已知 venue 时以列为准。无过滤的 trade_date 分页只认这一列",
    "ARC 收成 NYSEARCA。AMEX/BATS/IEX 没有文档短码，只有行上命中既有别名才写",
    "不把 AMEX/NYSEARCA/BATS/IEX/ARC 加进查询键。同一代码出现在两个交易所则丢弃",
    "对不上的代码保持空 venue，不写 NASDAQ，也不把 unclassified 改成 quarantine",
)

_EQUITY = {
    "EQ",
    "EQT",
    "EQUITY",
    "CS",
    "ORD",
    "STOCK",
    "ADR",
    "GDR",
    "PF",
    "PFD",
    "PREF",
}
_ETF = {"ETF", "ETN", "ETP"}
_INDEX = {"INDEX", "IDX", "IND"}

# 上游短码。normalize_exchange 不认识 NAS/NYS，在这里收成规范码。
_VENUE_ALIASES = {
    "NAS": "NASDAQ",
    "NDAQ": "NASDAQ",
    "NASDAQ": "NASDAQ",
    "NMS": "NASDAQ",
    "NGM": "NASDAQ",
    "NCM": "NASDAQ",
    "XNAS": "NASDAQ",
    "NYS": "NYSE",
    "NYSE": "NYSE",
    "XNYS": "NYSE",
    "NYQ": "NYSE",
    "AMEX": "AMEX",
    "ASE": "AMEX",
    "NYSEMKT": "AMEX",
    "NYSEAMERICAN": "AMEX",
    "NYSEAMERICANLLC": "AMEX",
    "XASE": "AMEX",
    "AMERICAN": "AMEX",
    "ARCA": "NYSEARCA",
    "ARC": "NYSEARCA",
    "NYSEARCA": "NYSEARCA",
    "PCX": "NYSEARCA",
    "ARCX": "NYSEARCA",
    "BATS": "BATS",
    "BZX": "BATS",
    "BATY": "BATS",
    "IEX": "IEX",
    "OTC": "OTC",
    "PINK": "OTC",
    "OTCMKTS": "OTC",
    "OTCBB": "OTC",
    "GREY": "OTC",
}
# 能升 active 的 venue。NASDAQ 只有上游明确给出时才算，不能用旧默认值。
ACTIVE_VENUES = {"NYSE", "NASDAQ", "AMEX", "NYSEARCA", "BATS", "IEX"}
BLANKET_US_EXCHANGE = "NASDAQ"
# us_daily_adj（doc 338）入参 exchange 只写这三档。值是查询条件，不是猜测。
# 不追加 AMEX/ARC/BATS/IEX：未写入参枚举的过滤若被忽略，会和这三档撞车并触发丢弃。
US_DAILY_ADJ_EXCHANGES = (
    ("NAS", "NASDAQ"),
    ("NYS", "NYSE"),
    ("OTC", "OTC"),
)
# 只给 trade_date 的分页。不是交易所代码，调用时不要当成 exchange 入参。
US_DAILY_ADJ_ALL = "ALL"
US_DAILY_ADJ_VENUE_FIELDS = "ts_code,trade_date,exchange"
VENUE_SOURCE_US_BASIC = "us_basic"
VENUE_SOURCE_US_DAILY_ADJ = "us_daily_adj"
# 不在入参枚举里的 venue。某一轮一个都没分到时留在 venue.gaps。
UNMAPPED_US_VENUES = ("AMEX", "NYSEARCA", "BATS", "IEX")
_KNOWN_US_VENUES = frozenset(_VENUE_ALIASES.values())

_US_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,12}$")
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

_US_BASIC_COLUMNS = (
    "ts_code",
    "symbol",
    "name",
    "enname",
    "classify",
    "exchange",
    "exchange_source",
    "list_status",
    "list_status_source",
    "list_date",
    "delist_date",
    "instrument_type",
    "classify_gap",
    "accepted",
    "ingest_batch",
    "ingest_complete",
    "cached_at",
)

# 日线/财务宇宙排除隔离行。列还不存在的库走原 SQL。
GOVERNANCE_EXCLUSION_SQL = (
    " AND LOWER(COALESCE(governance_flag,'active'))<>'quarantine'"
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
    if len(digits) >= 8:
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


def is_digit_us_code(code: Optional[str]) -> bool:
    """纯数字（允许点、横线）的美股代码。A 股/港股误标成 US 走这里。"""
    raw = (code or "").strip().upper()
    if not raw:
        return False
    compact = raw.replace(".", "").replace("-", "")
    return bool(compact) and compact.isdigit()


def ticker_ok(code: Optional[str]) -> bool:
    raw = (code or "").strip().upper()
    return bool(raw) and bool(_US_TICKER.match(raw)) and not is_digit_us_code(raw)


def normalize_us_exchange(value: Optional[str]) -> Optional[str]:
    """收成规范 venue。空值返回 None，不猜 NASDAQ。"""
    text = _text(value)
    if text is None:
        return None
    token = re.sub(r"[^A-Z0-9]", "", text.upper())
    if not token:
        return None
    if token in _VENUE_ALIASES:
        return _VENUE_ALIASES[token]
    from core.symbol_utils import normalize_exchange

    normalized = normalize_exchange(token, "US")
    if normalized in _VENUE_ALIASES:
        return _VENUE_ALIASES[normalized]
    return normalized or token


def us_daily_adj_output_venue(value: Optional[str]) -> Optional[str]:
    """只接受已经有别名的交易所短码。认不出的原样短码不写成 venue。"""
    canonical = normalize_us_exchange(value)
    if canonical in _KNOWN_US_VENUES:
        return canonical
    return None


def classify_us_upstream(classify: Optional[str]) -> dict[str, Any]:
    """按上游 classify 给粗类。识别不了则 other，并记下缺口。不猜名字。"""
    raw = (classify or "").strip().upper()
    if not raw:
        return {
            "instrument_type": "other",
            "asset_type": None,
            "is_index": 0,
            "classify_gap": "missing_classify",
        }
    if raw in _ETF:
        return {
            "instrument_type": "etf",
            "asset_type": "ETF",
            "is_index": 0,
            "classify_gap": None,
        }
    if raw in _INDEX:
        return {
            "instrument_type": "index",
            "asset_type": "INDEX",
            "is_index": 1,
            "classify_gap": None,
        }
    if raw in _EQUITY:
        return {
            "instrument_type": "equity",
            "asset_type": "EQUITY",
            "is_index": 0,
            "classify_gap": None,
        }
    return {
        "instrument_type": "other",
        "asset_type": None,
        "is_index": 0,
        "classify_gap": f"unknown_classify:{raw[:40]}",
    }


def _list_status(raw: Optional[str], delist_date: Optional[str]) -> tuple[str, str]:
    token = (raw or "").strip().upper()
    if token in {"L", "D", "P"}:
        return token, "upstream"
    if token in {"LISTED", "ACTIVE", "TRADING"}:
        return "L", "upstream"
    if token in {"DELISTED", "DELIST"}:
        return "D", "upstream"
    if delist_date:
        return "D", "derived_delist"
    return "L", "derived_delist"


def normalize_us_basic_row(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """把一行 us_basic 收成镜像记录。解析失败返回 None。不写 NASDAQ 默认值。"""
    raw_code = _pick(row, "ts_code", "symbol", "code")
    if not raw_code:
        return None
    try:
        parsed = parse_symbol(raw_code, "US")
    except SymbolError:
        return None
    if parsed["market"] != "US":
        return None
    code = str(parsed["code"]).upper()
    symbol = f"{code}.US"
    classified = classify_us_upstream(_pick(row, "classify", "classify_type", "type"))
    name = _pick(row, "name", "name_cn", "stock_name")
    enname = _pick(row, "enname", "name_en", "fullname", "english_name")
    list_date = _yyyymmdd(_pick(row, "list_date", "list_dt"))
    delist_date = _yyyymmdd(_pick(row, "delist_date", "delist_dt"))
    status, status_source = _list_status(
        _pick(row, "list_status", "liststatus"),
        delist_date,
    )
    exchange = normalize_us_exchange(_pick(row, "exchange", "exchange_code", "venue"))
    exchange_source = _pick(row, "exchange_source")
    if exchange:
        if exchange_source not in {VENUE_SOURCE_US_BASIC, VENUE_SOURCE_US_DAILY_ADJ}:
            exchange_source = VENUE_SOURCE_US_BASIC
    else:
        exchange_source = None
    digit = is_digit_us_code(code)
    accepted = (not digit) and ticker_ok(code)
    if digit or not ticker_ok(code):
        instrument_type = "other"
        asset_type = None
        is_index = 0
        governance = "quarantine"
        gap = classified["classify_gap"] or "structural_junk"
    else:
        instrument_type = classified["instrument_type"]
        asset_type = classified["asset_type"]
        is_index = int(classified["is_index"])
        gap = classified["classify_gap"]
        governance = "unclassified"
        if (
            instrument_type in {"equity", "etf", "index"}
            and gap is None
            and (name or enname)
            and exchange in ACTIVE_VENUES
            and status in {"L", "D", "P"}
        ):
            governance = "active"
    return {
        "ts_code": code,
        "symbol": symbol,
        "code": code,
        "name": name,
        "enname": enname,
        "name_core": _clip(name),
        "enname_core": _clip(enname),
        "classify": _pick(row, "classify", "classify_type", "type"),
        "exchange": exchange,
        "exchange_source": exchange_source,
        "list_status": status,
        "list_status_source": status_source,
        "list_date": list_date,
        "delist_date": delist_date,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
        "instrument_type": instrument_type,
        "asset_type": asset_type,
        "is_index": is_index,
        "classify_gap": gap,
        "accepted": 1 if accepted else 0,
        "digit_code": digit,
        "governance_flag": governance,
        "currency": "USD",
    }


def _existing_exchange(row: Mapping[str, Any]) -> Optional[str]:
    return normalize_us_exchange(_text(row.get("exchange")))


def _effective_venue(record: Mapping[str, Any], existing: Optional[Mapping[str, Any]]) -> Optional[str]:
    """本行上游 venue 优先。库里的 NASDAQ 视为旧默认，不当证据。"""
    if record.get("exchange") in _VENUE_ALIASES.values() or record.get("exchange"):
        venue = record.get("exchange")
        if venue:
            return str(venue)
    if existing is None:
        return None
    current = _existing_exchange(existing)
    if current and current != BLANKET_US_EXCHANGE and current in ACTIVE_VENUES:
        return current
    return None


def _governance_for(record: Mapping[str, Any], venue: Optional[str]) -> str:
    if not record.get("accepted"):
        return "quarantine"
    if (
        record.get("instrument_type") in {"equity", "etf", "index"}
        and not record.get("classify_gap")
        and (record.get("name") or record.get("enname"))
        and venue in ACTIVE_VENUES
        and record.get("list_status") in {"L", "D", "P"}
    ):
        return "active"
    return "unclassified"


def _same(left: Any, right: Any) -> bool:
    if left is None and right is None:
        return True
    return str(left if left is not None else "") == str(right if right is not None else "")


def _master_fields(record: Mapping[str, Any], existing: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    venue = _effective_venue(record, existing)
    fields: dict[str, Any] = {
        "instrument_type": record["instrument_type"],
        "governance_flag": _governance_for(record, venue),
        "is_index": int(record["is_index"]),
        "source_priority": "1",
    }
    existing_status = ""
    if existing is not None:
        existing_status = str(existing.get("list_status") or "").strip().upper()
    # 推导出来的 L 不能盖掉库里已经有的 P。上游明确给了状态，或退市日推出 D，才覆盖。
    if record.get("list_status_source") == "upstream" or not existing_status:
        fields["list_status"] = record["list_status"]
    elif record.get("list_status") == "D" and record.get("delist_date"):
        fields["list_status"] = "D"
    if record.get("name_core"):
        fields["name"] = record["name_core"]
    if record.get("enname_core"):
        fields["name_en"] = record["enname_core"]
    if record.get("list_date_iso"):
        fields["list_date"] = record["list_date_iso"]
    if record.get("delist_date_iso"):
        fields["delist_date"] = record["delist_date_iso"]
    if record.get("asset_type"):
        fields["asset_type"] = record["asset_type"]
    upstream_exchange = record.get("exchange")
    current = _existing_exchange(existing) if existing else None
    if upstream_exchange:
        fields["exchange"] = upstream_exchange
    elif current == BLANKET_US_EXCHANGE:
        fields["exchange"] = None
    if existing is None or not _text(existing.get("currency")):
        fields["currency"] = "USD"
    if existing is not None:
        changed = {}
        for key, value in fields.items():
            current_value = existing.get(key)
            if key in {"list_date", "delist_date"}:
                current_value = _iso_date(current_value)
            if key == "exchange":
                if value is None:
                    if _text(existing.get("exchange")):
                        changed[key] = None
                    continue
                if _existing_exchange(existing) == value:
                    continue
                changed[key] = value
                continue
            if key == "is_index" and int(current_value or 0) == int(value):
                continue
            if key == "source_priority" and str(current_value or "") in {"1", "1.0"}:
                continue
            if not _same(current_value, value):
                changed[key] = value
        return changed
    fields["symbol"] = record["symbol"]
    fields["code"] = record["code"]
    fields["market"] = "US"
    if "exchange" not in fields:
        fields["exchange"] = None
    return fields


def _preserved_catalog_etf(row: Mapping[str, Any]) -> bool:
    """目录 ETF 的粗类和治理留给 Nasdaq 任务。us_basic 的 EQ 不能把它改回去。"""
    instrument = str(row.get("instrument_type") or "").strip().lower()
    fine = str(row.get("asset_type") or "").strip().upper()
    return instrument == "etf" or fine in {"ETF", "LOF"}


def _quarantine_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if str(row.get("instrument_type") or "").lower() != "other":
        fields["instrument_type"] = "other"
    if str(row.get("governance_flag") or "").lower() != "quarantine":
        fields["governance_flag"] = "quarantine"
    if int(row.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    if _existing_exchange(row) == BLANKET_US_EXCHANGE:
        fields["exchange"] = None
    return fields


def _obsolete_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if str(row.get("instrument_type") or "").lower() != "other":
        fields["instrument_type"] = "other"
    if str(row.get("governance_flag") or "").lower() != "unclassified":
        fields["governance_flag"] = "unclassified"
    if int(row.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    if _existing_exchange(row) == BLANKET_US_EXCHANGE:
        fields["exchange"] = None
    return fields


def plan_us_master(
    basic_rows: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
    *,
    ingest_complete: bool,
    min_authoritative_rows: int = DEFAULT_MIN_AUTHORITATIVE_ROWS,
) -> dict[str, Any]:
    """纯函数。basic_rows 是 normalize_us_basic_row 的结果。不删除。

    ingest_complete 且权威行数达到门槛时，才把不在快照里的合格美股标成
    unclassified。数字代码和结构损坏每次 apply 都隔离，不依赖快照是否拉全。
    """
    authoritative: dict[str, Mapping[str, Any]] = {}
    skipped_digit = 0
    skipped_structural = 0
    for row in basic_rows:
        if not row or not row.get("symbol"):
            continue
        if not row.get("accepted"):
            if row.get("digit_code"):
                skipped_digit += 1
            else:
                skipped_structural += 1
            continue
        symbol = str(row["symbol"]).upper()
        if symbol not in authoritative:
            authoritative[symbol] = row

    us_rows = [
        row
        for row in core_rows
        if str(row.get("market") or "").upper() == "US" and row.get("id") is not None
    ]
    by_symbol: dict[str, Mapping[str, Any]] = {}
    by_code: dict[str, Mapping[str, Any]] = {}
    for row in us_rows:
        by_symbol[str(row.get("symbol") or "").upper()] = row
        by_code[str(row.get("code") or "").upper()] = row

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    claimed: set[Any] = set()
    active = 0

    for symbol, record in authoritative.items():
        target = by_symbol.get(symbol) or by_code.get(str(record["code"]).upper())
        if target is None:
            fields = _master_fields(record, None)
            inserts.append(fields)
            if fields.get("governance_flag") == "active":
                active += 1
            continue
        claimed.add(target["id"])
        fields = _master_fields(record, target)
        if _preserved_catalog_etf(target):
            for key in ("instrument_type", "asset_type", "is_index", "governance_flag"):
                fields.pop(key, None)
            if "exchange" in fields and fields.get("exchange") is None:
                fields.pop("exchange")
        current_symbol = str(target.get("symbol") or "").upper()
        if current_symbol != symbol:
            owner = by_symbol.get(symbol)
            if owner is None or owner.get("id") == target.get("id"):
                fields["symbol"] = symbol
            else:
                fields = _quarantine_fields(target)
                if not fields:
                    fields = {"governance_flag": "quarantine"}
        if fields.get("governance_flag") == "active":
            active += 1
        if fields:
            updates.append({"id": target["id"], "fields": fields})

    reconcile = bool(ingest_complete) and len(authoritative) >= int(min_authoritative_rows)
    blocked = None
    if not ingest_complete:
        blocked = "incomplete_snapshot"
    elif len(authoritative) < int(min_authoritative_rows):
        blocked = "below_min_rows"

    quarantined = 0
    symbol_repaired = 0
    obsoleted = 0
    for row in us_rows:
        if row["id"] in claimed:
            continue
        code = str(row.get("code") or "").upper()
        symbol = str(row.get("symbol") or "").upper()
        if is_digit_us_code(code) or not ticker_ok(code):
            fields = _quarantine_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            quarantined += 1
            continue
        if _preserved_catalog_etf(row):
            continue
        desired = f"{code}.US"
        if symbol != desired:
            owner = by_symbol.get(desired)
            if owner is None or owner.get("id") == row.get("id"):
                fields = {"symbol": desired}
                if reconcile and desired not in authoritative:
                    fields.update(_obsolete_fields(row))
                    obsoleted += 1
                updates.append({"id": row["id"], "fields": fields})
                symbol_repaired += 1
                by_symbol[desired] = row
            else:
                fields = _quarantine_fields(row) or {"governance_flag": "quarantine"}
                updates.append({"id": row["id"], "fields": fields})
                quarantined += 1
            continue
        if reconcile and symbol not in authoritative:
            fields = _obsolete_fields(row)
            if fields:
                updates.append({"id": row["id"], "fields": fields})
            obsoleted += 1

    return {
        "inserts": inserts,
        "updates": updates,
        "reconcile_applied": reconcile,
        "reconcile_blocked": blocked,
        "stats": {
            "authoritative": len(authoritative),
            "inserted": len(inserts),
            "updated": len(updates),
            "active": active,
            "quarantined": quarantined,
            "symbol_repaired": symbol_repaired,
            "obsoleted": obsoleted,
            "skipped_digit": skipped_digit,
            "skipped_structural": skipped_structural,
            "reconcile_applied": reconcile,
            "reconcile_blocked": blocked,
            "deleted": 0,
        },
    }


def execute_fetch(cur: Any, conn: Any, sql: str, params: Any = None) -> list[Any]:
    """执行查询。governance 列不存在时去掉隔离条件再试一次。"""
    try:
        if params is None:
            cur.execute(sql)
        else:
            cur.execute(sql, params)
        return list(cur.fetchall())
    except Exception:
        if GOVERNANCE_EXCLUSION_SQL not in sql:
            raise
        conn.rollback()
        fallback = sql.replace(GOVERNANCE_EXCLUSION_SQL, "")
        if params is None:
            cur.execute(fallback)
        else:
            cur.execute(fallback, params)
        return list(cur.fetchall())


def load_core_us_rows(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `id`,`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`list_status`,`list_date`,`delist_date`,`currency`,`is_index`,"
        "`instrument_type`,`governance_flag`,`asset_type` "
        "FROM `core_instruments` WHERE `market`='US'"
    )
    return [dict(row) for row in cur.fetchall()]


def _checked_fields(fields: Mapping[str, Any]) -> list[tuple[str, Any]]:
    unknown = set(fields) - set(_CORE_COLUMNS)
    if unknown:
        raise ValueError(f"unexpected core_instruments columns: {sorted(unknown)}")
    return [(key, fields[key]) for key in _CORE_COLUMNS if key in fields]


def apply_us_master_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT。只动 market=US。失败整批回滚。"""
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
                "WHERE `id`=%s AND `market`='US'",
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


def persist_us_basic(
    cur: Any,
    conn: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    batch_id: str,
    publish: bool,
    cached_at: str,
) -> int:
    """幂等写入 us_basic。publish 时才把本批标成完整快照，并让其他批次失效。"""
    if not records and not publish:
        return 0
    columns = _US_BASIC_COLUMNS
    col_sql = ", ".join(f"`{column}`" for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(
        f"`{column}`=excluded.{column}" for column in columns if column != "ts_code"
    )
    sql = (
        f"INSERT INTO `us_basic` ({col_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT (`ts_code`) DO UPDATE SET {updates}"
    )
    payload = []
    for record in records:
        accepted = 1 if record.get("accepted") else 0
        payload.append(
            (
                record["ts_code"],
                record.get("symbol"),
                record.get("name"),
                record.get("enname"),
                record.get("classify"),
                record.get("exchange"),
                record.get("exchange_source"),
                record.get("list_status"),
                record.get("list_status_source"),
                record.get("list_date"),
                record.get("delist_date"),
                record.get("instrument_type"),
                record.get("classify_gap"),
                accepted,
                batch_id,
                1 if publish and accepted else 0,
                cached_at,
            )
        )
    try:
        if payload:
            cur.executemany(sql, payload)
        if publish:
            cur.execute(
                "UPDATE `us_basic` SET `accepted`=0, `ingest_complete`=0 "
                "WHERE `ingest_batch` IS NULL OR `ingest_batch`<>%s",
                (batch_id,),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(payload)


def load_published_us_basic(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `ts_code`,`symbol`,`name`,`enname`,`classify`,`exchange`,`exchange_source`,"
        "`list_status`,`list_date`,`delist_date` FROM `us_basic` "
        "WHERE `accepted`=1 AND `ingest_complete`=1"
    )
    rows = []
    for row in cur.fetchall():
        item = dict(row)
        normalized = normalize_us_basic_row(item)
        if normalized is not None:
            rows.append(normalized)
    return rows


def recent_us_session_dates(today: Optional[date] = None, *, lookback: int = 6) -> list[str]:
    """纽约时区最近几个工作日，YYYYMMDD。不查交易日历，假日由空响应再往前试。"""
    if today is None:
        try:
            from zoneinfo import ZoneInfo

            today = datetime.now(ZoneInfo("America/New_York")).date()
        except Exception:
            today = datetime.utcnow().date()
    found: list[str] = []
    cursor = today
    while len(found) < lookback and (today - cursor).days <= 21:
        if cursor.weekday() < 5:
            found.append(cursor.strftime("%Y%m%d"))
        cursor -= timedelta(days=1)
    return found


def _venue_key(row: Mapping[str, Any]) -> Optional[str]:
    raw = _pick(row, "ts_code", "symbol", "code")
    if raw is None:
        return None
    text = raw.strip().upper()
    if text.endswith(".US"):
        text = text[:-3]
    return text or None


def _row_venue(
    row: Mapping[str, Any],
    query_canonical: Optional[str],
    unmapped: set[str],
) -> Optional[str]:
    """输出列能收成已知 venue 时以列为准。认不出则退回查询键；没有查询键就跳过。"""
    raw = _pick(row, "exchange")
    if raw is not None:
        mapped = us_daily_adj_output_venue(raw)
        if mapped:
            return mapped
        token = re.sub(r"[^A-Z0-9]", "", raw.upper())
        if token:
            unmapped.add(token)
        return query_canonical
    return query_canonical


def _paginate_exchange(
    fetch_page: Callable[[str, int, int], list],
    exchange: str,
    query_canonical: Optional[str],
    page_size: int,
    max_pages: int,
    unmapped: set[str],
) -> tuple[dict[str, str], set[str], str]:
    assigned: dict[str, str] = {}
    conflicts: set[str] = set()
    previous: Optional[tuple[str, ...]] = None
    offset = 0
    for _page in range(max_pages):
        chunk = list(fetch_page(exchange, offset, page_size) or [])
        if not chunk:
            status = "complete" if assigned or conflicts else "empty"
            return assigned, conflicts, status
        signature = tuple(_venue_key(row) or "" for row in chunk if isinstance(row, Mapping))
        if previous is not None and signature == previous:
            return assigned, conflicts, "incomplete"
        previous = signature
        for row in chunk:
            if not isinstance(row, Mapping):
                continue
            key = _venue_key(row)
            venue = _row_venue(row, query_canonical, unmapped)
            if not key or not venue:
                continue
            if key in conflicts:
                continue
            previous_venue = assigned.get(key)
            if previous_venue and previous_venue != venue:
                conflicts.add(key)
                assigned.pop(key, None)
                continue
            assigned[key] = venue
        if len(chunk) < page_size:
            return assigned, conflicts, "complete"
        offset += len(chunk)
    return assigned, conflicts, "incomplete"


def _venue_overall_status(
    coverage: Mapping[str, Mapping[str, Any]],
    *,
    assigned: int,
    positive: int,
) -> str:
    """无过滤那一趟失败不把 NAS/NYS/OTC 已成功的一轮打成 failed。"""
    documented = [coverage[code]["status"] for code, _canonical in US_DAILY_ADJ_EXCHANGES if code in coverage]
    extra = coverage.get(US_DAILY_ADJ_ALL, {}).get("status")
    if any(item == "failed" for item in documented):
        return "partial" if assigned else "failed"
    if any(item == "incomplete" for item in documented) or extra == "incomplete":
        return "incomplete"
    if positive == 0:
        return "empty"
    return "complete"


def collect_us_daily_adj_venues(
    fetch_page: Callable[[str, int, int], list],
    *,
    trade_date: str,
    page_size: int = 5000,
    max_pages: int = 40,
) -> tuple[dict[str, str], dict[str, Any]]:
    """收集代码到规范 venue。同一代码落在两个交易所时丢弃，不挑 NASDAQ。

    ``fetch_page(exchange, offset, limit)`` 的 NAS/NYS/OTC 是查询键。
    ``US_DAILY_ADJ_ALL`` 表示不传 exchange，只读输出列。单边失败跳过。
    """
    assigned: dict[str, str] = {}
    conflicts: set[str] = set()
    unmapped: set[str] = set()
    coverage: dict[str, dict[str, Any]] = {}
    positive = 0
    pulls = list(US_DAILY_ADJ_EXCHANGES) + [(US_DAILY_ADJ_ALL, None)]
    for code, canonical in pulls:
        try:
            local, local_conflicts, status = _paginate_exchange(
                fetch_page,
                code,
                canonical,
                page_size,
                max_pages,
                unmapped,
            )
        except Exception as exc:  # noqa: BLE001 — 单边失败不能把其余代码写成默认交易所
            coverage[code] = {"rows": 0, "status": "failed", "error": str(exc)}
            continue
        coverage[code] = {"rows": len(local) + len(local_conflicts), "status": status}
        positive += len(local) + len(local_conflicts)
        conflicts |= local_conflicts
        for key, venue in local.items():
            if key in conflicts:
                continue
            previous = assigned.get(key)
            if previous and previous != venue:
                conflicts.add(key)
            elif key not in conflicts:
                assigned[key] = venue
    for key in conflicts:
        assigned.pop(key, None)
    observed = set(assigned.values())
    by_venue: dict[str, int] = {}
    for venue in assigned.values():
        by_venue[venue] = by_venue.get(venue, 0) + 1
    return assigned, {
        "source": VENUE_SOURCE_US_DAILY_ADJ,
        "trade_date": trade_date,
        "assigned": len(assigned),
        "conflicts": len(conflicts),
        "positive_rows": positive,
        "status": _venue_overall_status(coverage, assigned=len(assigned), positive=positive),
        "coverage": coverage,
        "by_venue": by_venue,
        "unmapped_exchanges": sorted(unmapped),
        "gaps": [name for name in UNMAPPED_US_VENUES if name not in observed],
    }


def overlay_us_venues(
    records: Sequence[Mapping[str, Any]],
    venues: Mapping[str, str],
) -> list[dict[str, Any]]:
    """只给还没有上游 venue 的行补上日线结果。已有交易所不被覆盖。"""
    overlaid: list[dict[str, Any]] = []
    for record in records:
        item = dict(record)
        if item.get("exchange"):
            item["exchange_source"] = item.get("exchange_source") or VENUE_SOURCE_US_BASIC
        else:
            venue = venues.get(str(item.get("ts_code") or "").upper())
            if venue:
                item["exchange"] = venue
                item["exchange_source"] = VENUE_SOURCE_US_DAILY_ADJ
                item["governance_flag"] = _governance_for(item, venue)
            else:
                item["exchange_source"] = None
        overlaid.append(item)
    return overlaid
