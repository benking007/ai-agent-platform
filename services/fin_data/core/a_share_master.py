# -*- coding: utf-8 -*-
"""A 股产品主数据：stock_basic / etf_basic → core_instruments。

不删除主数据行。两条计划分开：

* ``plan_a_equity_master`` 只处理沪深京股票。每日上市快照及显式
  upsert-only 状态刷新不降级 core-only；只有允许对账的同一次 L+D+P
  且上市行数达到门槛才把缺席股票标成
  ``unclassified``。不把 ``stock_basic.industry`` 写进主表三级行业。
* ``plan_a_etf_master`` 只按 ``etf_basic`` 的身份对齐 ETF：类型、名称、
  上市状态、交易所。不写跟踪指数、基金类型、份额。不降级缺席行。

A 股 venue 由 ts_code 后缀决定（.SH→SSE，.SZ→SZSE，.BJ→BSE）。这和美股
不同：美股没有单一主交易所，缺列不能写成 NASDAQ。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping, Optional, Sequence

from core.symbol_utils import (
    SymbolError,
    currency_for_market,
    normalize_exchange,
    parse_symbol,
)

# 2026 年沪深京上市股票约 5400。低于这个数时，即使 L+D+P 都拉过，也不降级。
DEFAULT_MIN_A_LISTED_ROWS = 4000
EQUITY_NAME_MAX = 64
LIST_BOARD_MAX = 32
A_MARKETS = frozenset({"SH", "SZ", "BJ"})
COMPLETE_STATUSES = frozenset({"L", "D", "P"})
_LIST_STATUS = frozenset({"L", "D", "P"})
_MARKET_EXCHANGE = {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}
_EXCHANGE_TOKENS = frozenset({"SSE", "SZSE", "BSE", "SH", "SZ", "BJ"})
_ETF_FINE = frozenset({"ETF", "LOF"})
_SKIP_FINE = frozenset({"REIT"})
_MISSING = {"", "none", "nan", "nat", "null"}

_EQUITY_COLUMNS = (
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

_ETF_COLUMNS = (
    "symbol",
    "code",
    "market",
    "exchange",
    "name",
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

_EQUITY_GUARD = (
    " AND `market` IN ('SH','SZ','BJ')"
    " AND LOWER(COALESCE(`instrument_type`,''))<>'index'"
    " AND COALESCE(`is_index`,0)=0"
    " AND LOWER(COALESCE(`instrument_type`,''))<>'etf'"
    " AND UPPER(COALESCE(`asset_type`,'')) NOT IN ('ETF','LOF','REIT')"
)

_ETF_GUARD = (
    " AND `market` IN ('SH','SZ','BJ')"
    " AND LOWER(COALESCE(`instrument_type`,''))<>'index'"
    " AND COALESCE(`is_index`,0)=0"
    " AND UPPER(COALESCE(`asset_type`,''))<>'REIT'"
)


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


def _clip(value: Optional[str], limit: int = EQUITY_NAME_MAX) -> Optional[str]:
    if not value:
        return None
    return value[:limit]


def _yyyymmdd(value: Any) -> Optional[str]:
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


def _status(value: Any) -> Optional[str]:
    text = _text(value)
    if text is None:
        return None
    token = text.upper()
    if token in _LIST_STATUS:
        return token
    if text in {"上市"} or token in {"LISTED", "ACTIVE", "TRADING"}:
        return "L"
    if text in {"退市"} or token in {"DELISTED", "DELIST"}:
        return "D"
    if text in {"暂停", "暂停上市"} or token in {"PAUSE", "SUSPEND"}:
        return "P"
    return None


def _norm_cmp(value: Any, *, status: bool = False, as_date: bool = False) -> Optional[str]:
    if status:
        return _status(value)
    if as_date or isinstance(value, (datetime, date)):
        return _iso_date(value)
    return _text(value)


def _parse_a(raw: Optional[str]) -> Optional[dict[str, str]]:
    if not raw:
        return None
    try:
        parsed = parse_symbol(raw)
    except SymbolError:
        return None
    if parsed["market"] not in A_MARKETS:
        return None
    return parsed


def _board(row: Mapping[str, Any]) -> Optional[str]:
    explicit = _pick(row, "list_board", "board")
    if explicit:
        return _clip(explicit, LIST_BOARD_MAX)
    raw_market = _pick(row, "market")
    if raw_market and raw_market.upper() not in _EXCHANGE_TOKENS:
        return _clip(raw_market, LIST_BOARD_MAX)
    return None


def is_valid_a_equity_code_for_market(code: str, market: str, *, asset_type: Optional[str] = None, instrument_type: Optional[str] = None, is_index: Any = 0) -> bool:
    """Validate whether a 6-digit code prefix is valid for its A-share market.

    For A-share equities (non-index, non-ETF/LOF/REIT):
    - SH: 6xxxxx (main/STAR) or 900xxx (B-share)
    - SZ: 00xxxx, 30xxxx, or 200xxx (B-share)
    - BJ: 43xxxx, 8xxxxx, or 920xxx
    A row such as ``000018.SH`` (SZ prefix ``000`` on ``SH``) is upstream garbage.
    """
    mkt = str(market or "").strip().upper()
    if mkt not in A_MARKETS:
        return True
    inst = str(instrument_type or "").strip().lower()
    fine = str(asset_type or "").strip().upper()
    if inst in {"index", "etf", "fund"} or int(is_index or 0) == 1 or fine in {"ETF", "LOF", "REIT", "INDEX", "SW_INDEX"}:
        return True
    digits = str(code or "").strip()
    if len(digits) != 6 or not digits.isdigit():
        return False
    if mkt == "SH":
        return digits.startswith(("6", "900"))
    if mkt == "SZ":
        return digits.startswith(("00", "30", "200"))
    if mkt == "BJ":
        return digits.startswith(("4", "8", "92"))
    return True


def is_delisted_equity_record(list_status: Optional[str], name: Optional[str] = None, delist_date: Optional[str] = None) -> bool:
    """True when an equity row is delisted/suspended by status, delist_date, or (退)/退市 name marker."""
    status = _status(list_status)
    if status in {"D", "P"}:
        return True
    if _yyyymmdd(delist_date):
        return True
    raw_name = str(name or "").strip()
    if raw_name and (
        raw_name.endswith(("退", "(退)", "（退）", "退市"))
        or "(退)" in raw_name
        or "（退）" in raw_name
    ):
        return True
    return False


def _a_exchange(market: str, raw_exchange: Optional[str]) -> str:
    """后缀决定 venue。上游交易所只有和后缀一致时才当作来源确认。"""
    expected = _MARKET_EXCHANGE[market]
    upstream = normalize_exchange(raw_exchange, market) if raw_exchange else None
    if upstream in _MARKET_EXCHANGE.values() and upstream != expected:
        return expected
    return expected


def normalize_a_equity_row(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """把一行 stock_basic 收成沪深京股票。解析失败或代码前缀与交易所冲突返回 None。"""
    if row.get("symbol") and row.get("code") and row.get("market") in A_MARKETS and "name_core" in row:
        if not is_valid_a_equity_code_for_market(str(row["code"]), str(row["market"])):
            return None
        return dict(row)
    parsed = _parse_a(_pick(row, "ts_code", "symbol", "code"))
    if parsed is None:
        return None
    market = parsed["market"]
    code = parsed["code"]
    if not is_valid_a_equity_code_for_market(code, market):
        return None
    name = _pick(row, "name", "name_cn", "stock_name")
    enname = _pick(row, "enname", "name_en", "english_name")
    list_date = _yyyymmdd(_pick(row, "list_date", "list_dt"))
    delist_date = _yyyymmdd(_pick(row, "delist_date", "delist_dt"))
    raw_status = _status(_pick(row, "list_status", "liststatus", "status"))
    if is_delisted_equity_record(raw_status, name, delist_date) and raw_status not in {"D", "P"}:
        raw_status = "D"
    return {
        "ts_code": f"{code}.{market}",
        "symbol": f"{code}.{market}",
        "code": code,
        "market": market,
        "name": name,
        "enname": enname,
        "name_core": _clip(name),
        "enname_core": _clip(enname),
        "exchange": _a_exchange(market, _pick(row, "exchange", "exchange_code")),
        "list_status": raw_status,
        "list_date": list_date,
        "delist_date": delist_date,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
        "list_board": _board(row),
        "industry": _clip(_pick(row, "industry"), 64),
    }


def _equity_kind(row: Mapping[str, Any]) -> Optional[str]:
    instrument = str(row.get("instrument_type") or "").strip().lower()
    fine = str(row.get("asset_type") or "").strip().upper()
    if instrument == "index" or int(row.get("is_index") or 0) == 1:
        return "index"
    if instrument == "etf" or fine in _ETF_FINE:
        return "etf"
    if fine in _SKIP_FINE:
        return "reit"
    return None


def _insert_equity(record: Mapping[str, Any]) -> dict[str, Any]:
    name = record.get("name_core")
    enname = record.get("enname_core")
    status = record.get("list_status") or "L"
    delisted = is_delisted_equity_record(status, name, record.get("delist_date_iso"))
    if delisted and status == "L":
        status = "D"
    return {
        "symbol": record["symbol"],
        "code": record["code"],
        "market": record["market"],
        "exchange": record["exchange"],
        "name": name,
        "name_en": enname,
        "list_status": status,
        "list_date": record.get("list_date_iso"),
        "delist_date": record.get("delist_date_iso"),
        "currency": currency_for_market(str(record["market"])),
        "is_index": 0,
        "source_priority": "1",
        "instrument_type": "equity",
        "governance_flag": "unclassified" if delisted else ("active" if (name or enname) else "unclassified"),
        "asset_type": "EQUITY",
        "list_board": record.get("list_board"),
    }


def _changed_equity(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}

    def put(column: str, new: Any, current: Any, *, status: bool = False, as_date: bool = False) -> None:
        if new is None:
            return
        if _norm_cmp(current, status=status, as_date=as_date) != _norm_cmp(new, status=status, as_date=as_date):
            fields[column] = new

    put("name", record.get("name_core"), existing.get("name"))
    put("name_en", record.get("enname_core"), existing.get("name_en"))
    eff_status = record.get("list_status")
    eff_name = record.get("name_core") or existing.get("name")
    eff_delist = record.get("delist_date_iso") or existing.get("delist_date")
    if is_delisted_equity_record(eff_status, eff_name, eff_delist):
        if eff_status not in {"D", "P"}:
            eff_status = "D"
        if str(existing.get("governance_flag") or "").strip().lower() == "active":
            fields["governance_flag"] = "unclassified"
    put("list_status", eff_status, existing.get("list_status"), status=True)
    put("list_date", record.get("list_date_iso"), existing.get("list_date"), as_date=True)
    put("delist_date", record.get("delist_date_iso"), existing.get("delist_date"), as_date=True)
    put("list_board", record.get("list_board"), existing.get("list_board"))
    put("exchange", record.get("exchange"), existing.get("exchange"))
    return fields


def _demote_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    flag = str(row.get("governance_flag") or "").strip().lower()
    if flag in {"unclassified", "quarantine"}:
        return {}
    return {"governance_flag": "unclassified"}


def _index_rows(core_rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    selected = []
    for row in core_rows:
        if str(row.get("market") or "").upper() not in A_MARKETS:
            continue
        if row.get("id") is None:
            continue
        selected.append(row)
    return selected


def plan_a_equity_master(
    basic_rows: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
    *,
    statuses_covered: Sequence[str] = ("L",),
    min_listed_rows: int = DEFAULT_MIN_A_LISTED_ROWS,
    allow_reconcile: bool = True,
) -> dict[str, Any]:
    """纯函数。上市快照不降级；L+D+P 且上市行数够才把缺席股票标成 unclassified。

    allow_reconcile=False 只回写真实返回的身份/状态，不降级缺席行。
    不删除。不写 industry。ETF / 指数 / REIT 不参与。
    """
    authoritative: dict[str, Mapping[str, Any]] = {}
    skipped_unparsed = 0
    for row in basic_rows:
        record = normalize_a_equity_row(row) if row else None
        if record is None or not record.get("symbol"):
            skipped_unparsed += 1
            continue
        symbol = str(record["symbol"]).upper()
        if symbol not in authoritative:
            authoritative[symbol] = record

    covered = {str(item).strip().upper() for item in statuses_covered if str(item).strip()}
    listed_n = sum(1 for record in authoritative.values() if record.get("list_status") == "L")
    if not allow_reconcile:
        reconcile = False
        blocked: Optional[str] = "upsert_only"
    elif not COMPLETE_STATUSES <= covered:
        reconcile = False
        blocked = "not_complete_snapshot"
    elif listed_n < int(min_listed_rows):
        reconcile = False
        blocked = "below_min_rows"
    else:
        reconcile = True
        blocked = None

    protected_symbols: set[str] = set()
    protected_keys: set[tuple[str, str]] = set()
    by_symbol: dict[str, Mapping[str, Any]] = {}
    by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    candidates: list[Mapping[str, Any]] = []
    index_preserved: list[str] = []
    etf_preserved: list[str] = []
    for row in _index_rows(core_rows):
        symbol = str(row.get("symbol") or "").upper()
        code = str(row.get("code") or "").upper()
        market = str(row.get("market") or "").upper()
        kind = _equity_kind(row)
        if kind:
            if kind == "index":
                index_preserved.append(symbol or code)
            else:
                etf_preserved.append(symbol or code)
            if symbol:
                protected_symbols.add(symbol)
            if code and market:
                protected_keys.add((code, market))
            continue
        candidates.append(row)
        if symbol:
            by_symbol[symbol] = row
        if code and market:
            by_key[(code, market)] = row

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    claimed: set[Any] = set()
    skipped_unlisted = 0
    name_symbols: list[str] = []
    status_symbols: list[str] = []

    for symbol, record in authoritative.items():
        code = str(record["code"]).upper()
        market = str(record["market"]).upper()
        if symbol in protected_symbols or (code, market) in protected_keys:
            continue
        target = by_symbol.get(symbol) or by_key.get((code, market))
        if target is None:
            if record.get("list_status") != "L":
                skipped_unlisted += 1
                continue
            inserts.append(_insert_equity(record))
            continue
        claimed.add(target["id"])
        fields = _changed_equity(record, target)
        current_symbol = str(target.get("symbol") or "").upper()
        if current_symbol != symbol and symbol not in by_symbol:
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
        market = str(row.get("market") or "").upper()
        if not is_valid_a_equity_code_for_market(
            code,
            market,
            asset_type=row.get("asset_type"),
            instrument_type=row.get("instrument_type"),
            is_index=row.get("is_index"),
        ):
            if str(row.get("governance_flag") or "").strip().lower() != "quarantine":
                updates.append({"id": row["id"], "fields": {"governance_flag": "quarantine"}})
                demoted += 1
            core_only.append({"id": row["id"], "symbol": symbol, "code": code, "action": "quarantine"})
            continue
        if is_delisted_equity_record(row.get("list_status"), row.get("name"), row.get("delist_date")):
            demote_f: dict[str, Any] = {}
            if str(row.get("governance_flag") or "").strip().lower() == "active":
                demote_f["governance_flag"] = "unclassified"
            if _status(row.get("list_status")) not in {"D", "P"}:
                demote_f["list_status"] = "D"
            if demote_f:
                updates.append({"id": row["id"], "fields": demote_f})
                demoted += 1
            core_only.append({"id": row["id"], "symbol": symbol, "code": code, "action": "demote"})
            continue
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
        core_only.append({"id": row["id"], "symbol": symbol, "code": code, "action": action})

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
            "etf_preserved": len(etf_preserved),
            "skipped_unlisted": skipped_unlisted,
            "skipped_unparsed": skipped_unparsed,
            "reconcile_applied": reconcile,
            "reconcile_blocked": blocked,
            "deleted": 0,
        },
    }


def _etf_status(raw: Any, delist_date: Optional[str]) -> Optional[str]:
    status = _status(raw)
    if status:
        return status
    if _text(raw):
        return None
    if delist_date:
        return "D"
    return "L"


def normalize_a_etf_row(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """只收身份字段。track_index / fund_type / unit 不进入结果。"""
    if row.get("symbol") and row.get("instrument_type") == "etf" and "name_core" in row:
        return dict(row)
    parsed = _parse_a(_pick(row, "ts_code", "symbol", "code"))
    if parsed is None:
        return None
    market = parsed["market"]
    code = parsed["code"]
    name = _pick(row, "name", "csname", "extname", "cname", "etf_name")
    list_date = _yyyymmdd(_pick(row, "list_date", "list_dt"))
    delist_date = _yyyymmdd(_pick(row, "delist_date", "delist_dt"))
    status = _etf_status(_pick(row, "list_status", "status", "liststatus"), delist_date)
    return {
        "ts_code": f"{code}.{market}",
        "symbol": f"{code}.{market}",
        "code": code,
        "market": market,
        "name": name,
        "name_core": _clip(name),
        "exchange": _a_exchange(market, _pick(row, "exchange", "exchange_code")),
        "list_status": status,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": _iso_date(delist_date),
    }


def _etf_governance(record: Mapping[str, Any], existing: Optional[Mapping[str, Any]]) -> Optional[str]:
    if existing is not None and str(existing.get("governance_flag") or "").strip().lower() == "quarantine":
        return None
    status = record.get("list_status")
    named = record.get("name_core") or (existing and _text(existing.get("name")))
    if status == "L" and named:
        return "active"
    if status in {"D", "P"}:
        return "unclassified"
    if existing is None:
        return "unclassified"
    return None


def _insert_etf(record: Mapping[str, Any]) -> dict[str, Any]:
    governance = _etf_governance(record, None) or "unclassified"
    return {
        "symbol": record["symbol"],
        "code": record["code"],
        "market": record["market"],
        "exchange": record["exchange"],
        "name": record.get("name_core"),
        "list_status": record.get("list_status") or "L",
        "list_date": record.get("list_date_iso"),
        "delist_date": record.get("delist_date_iso"),
        "currency": currency_for_market(str(record["market"])),
        "is_index": 0,
        "source_priority": "1",
        "instrument_type": "etf",
        "governance_flag": governance,
        "asset_type": "ETF",
    }


def _changed_etf(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}

    def put(column: str, new: Any, current: Any, *, status: bool = False, as_date: bool = False) -> None:
        if new is None:
            return
        if _norm_cmp(current, status=status, as_date=as_date) != _norm_cmp(new, status=status, as_date=as_date):
            fields[column] = new

    put("name", record.get("name_core"), existing.get("name"))
    put("list_status", record.get("list_status"), existing.get("list_status"), status=True)
    put("list_date", record.get("list_date_iso"), existing.get("list_date"), as_date=True)
    put("delist_date", record.get("delist_date_iso"), existing.get("delist_date"), as_date=True)
    put("exchange", record.get("exchange"), existing.get("exchange"))
    put("instrument_type", "etf", existing.get("instrument_type"))
    fine = str(existing.get("asset_type") or "").strip().upper()
    if fine in {"", "EQUITY", "ETF"}:
        put("asset_type", "ETF", existing.get("asset_type"))
    governance = _etf_governance(record, existing)
    if governance is not None:
        put("governance_flag", governance, existing.get("governance_flag"))
    if int(existing.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    return fields


def plan_a_etf_master(
    basic_rows: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """纯函数。只 upsert 能解析的沪深京 ETF。缺席行保持原样，不降级、不删除。

    卫星属性（跟踪指数、基金类型、份额）不出现在计划字段里。
    """
    authoritative: dict[str, Mapping[str, Any]] = {}
    skipped_unparsed = 0
    for row in basic_rows:
        record = normalize_a_etf_row(row) if row else None
        if record is None or not record.get("symbol"):
            skipped_unparsed += 1
            continue
        symbol = str(record["symbol"]).upper()
        if symbol not in authoritative:
            authoritative[symbol] = record

    by_symbol: dict[str, Mapping[str, Any]] = {}
    by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    protected: set[str] = set()
    protected_keys: set[tuple[str, str]] = set()
    index_preserved: list[str] = []
    for row in _index_rows(core_rows):
        symbol = str(row.get("symbol") or "").upper()
        code = str(row.get("code") or "").upper()
        market = str(row.get("market") or "").upper()
        instrument = str(row.get("instrument_type") or "").strip().lower()
        fine = str(row.get("asset_type") or "").strip().upper()
        if instrument == "index" or int(row.get("is_index") or 0) == 1 or fine in _SKIP_FINE:
            index_preserved.append(symbol or code)
            if symbol:
                protected.add(symbol)
            if code and market:
                protected_keys.add((code, market))
            continue
        if symbol:
            by_symbol[symbol] = row
        if code and market:
            by_key[(code, market)] = row

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    name_symbols: list[str] = []
    for symbol, record in authoritative.items():
        code = str(record["code"]).upper()
        market = str(record["market"]).upper()
        if symbol in protected or (code, market) in protected_keys:
            continue
        target = by_symbol.get(symbol) or by_key.get((code, market))
        if target is None:
            inserts.append(_insert_etf(record))
            continue
        fields = _changed_etf(record, target)
        if "name" in fields:
            name_symbols.append(symbol)
        if fields:
            updates.append({"id": target["id"], "fields": fields})

    return {
        "inserts": inserts,
        "updates": updates,
        "reconcile_applied": False,
        "reconcile_blocked": "upsert_only",
        "stats": {
            "authoritative": len(authoritative),
            "inserted": len(inserts),
            "updated": len(updates),
            "name_updates": len(name_symbols),
            "inserted_symbols": [row["symbol"] for row in inserts],
            "name_update_symbols": name_symbols,
            "index_preserved": len(index_preserved),
            "skipped_unparsed": skipped_unparsed,
            "core_only_demoted": 0,
            "reconcile_applied": False,
            "reconcile_blocked": "upsert_only",
            "deleted": 0,
        },
    }


def load_core_a_rows(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `id`,`symbol`,`code`,`market`,`exchange`,`name`,`name_en`,"
        "`list_status`,`list_date`,`delist_date`,`currency`,`is_index`,"
        "`instrument_type`,`governance_flag`,`asset_type`,`list_board` "
        "FROM `core_instruments` WHERE `market` IN ('SH','SZ','BJ')"
    )
    return [dict(row) for row in cur.fetchall()]


def load_a_stock_basic_mirror(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `ts_code`,`name`,`enname`,`exchange`,`list_board`,`industry`,"
        "`list_status`,`list_date`,`delist_date` FROM `a_stock_basic`"
    )
    return [dict(row) for row in cur.fetchall()]


def load_etf_basic_mirror(cur: Any) -> list[dict[str, Any]]:
    cur.execute(
        "SELECT `ts_code`,`name`,`list_date`,`delist_date`,`status` FROM `etf_basic`"
    )
    return [dict(row) for row in cur.fetchall()]


def _checked(fields: Mapping[str, Any], allowed: Sequence[str]) -> list[tuple[str, Any]]:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"unexpected core_instruments columns: {sorted(unknown)}")
    return [(key, fields[key]) for key in allowed if key in fields]


def _apply(cur: Any, conn: Any, plan: Mapping[str, Any], allowed: Sequence[str], guard: str) -> dict[str, Any]:
    try:
        for item in plan.get("updates") or []:
            pairs = _checked(item["fields"], allowed)
            if not pairs:
                continue
            assignments = ", ".join(f"`{column}`=%s" for column, _ in pairs)
            params = [value for _, value in pairs]
            params.append(item["id"])
            cur.execute(
                f"UPDATE `core_instruments` SET {assignments} WHERE `id`=%s{guard}",
                params,
            )
        inserts = list(plan.get("inserts") or [])
        if inserts:
            columns = [column for column in allowed if any(column in row for row in inserts)]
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


def apply_a_equity_master_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT 沪深京股票。失败整批回滚。不删除。"""
    return _apply(cur, conn, plan, _EQUITY_COLUMNS, _EQUITY_GUARD)


def apply_a_etf_master_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT 沪深京 ETF。失败整批回滚。不删除，不降级缺席行。"""
    return _apply(cur, conn, plan, _ETF_COLUMNS, _ETF_GUARD)
