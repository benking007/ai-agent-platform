# -*- coding: utf-8 -*-
"""Nasdaq Trader 符号目录 → 美股 ETF 镜像，再回写 core_instruments。

读 ``nasdaqlisted.txt`` 与 ``otherlisted.txt``。只收 ``ETF=Y`` 且 ``Test Issue=N``。
纳斯达克文件的 Q/G/S 写成 NASDAQ，因为那是该文件的上市市场。
其他文件只认说明页上的 A/N/P/Z/V。``F`` / ``M`` 留下原始短码，venue 空着，
``governance_flag=unclassified``，不写成 NASDAQ。

不写 ``us_basic``，也不碰 ``us_basic.ingest_complete``。
缺席降级只打这份镜像以前写成 ``etf`` 的美股行。不删除。
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from core.us_product_master import (
    ACTIVE_VENUES,
    is_digit_us_code,
    normalize_us_exchange,
    ticker_ok,
)

NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
NASDAQ_CATALOG_SOURCE = "nasdaq_trader"
# 两份文件抽样 ETF=Y 合计约 5700。半截目录过不了这道线，不能拿来降级。
DEFAULT_MIN_US_ETF_ROWS = 4000

NASDAQ_LISTED_HEADER = (
    "Symbol",
    "Security Name",
    "Market Category",
    "Test Issue",
    "Financial Status",
    "Round Lot Size",
    "ETF",
    "NextShares",
)
OTHER_LISTED_HEADER = (
    "ACT Symbol",
    "Security Name",
    "Exchange",
    "CQS Symbol",
    "ETF",
    "Round Lot Size",
    "Test Issue",
    "NASDAQ Symbol",
)

# 纳斯达克文件自己的市场分类，不是 exchange_for_market('US') 的旧默认。
_NASDAQ_MARKET = {
    "Q": "NASDAQ",
    "G": "NASDAQ",
    "S": "NASDAQ",
}
# 说明页允许的 Exchange。不在这里的短码不发明 venue。
_OTHER_EXCHANGE = {
    "A": "AMEX",
    "N": "NYSE",
    "P": "NYSEARCA",
    "Z": "BATS",
    "V": "IEX",
}
_KEEP_VENUE = ACTIVE_VENUES | {"OTC"}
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
_MIRROR_COLUMNS = (
    "ts_code",
    "symbol",
    "name",
    "enname",
    "etf_flag",
    "test_issue",
    "exchange",
    "exchange_raw",
    "exchange_source",
    "list_status",
    "list_status_source",
    "instrument_type",
    "classify_gap",
    "source_file",
    "accepted",
    "ingest_batch",
    "ingest_complete",
    "cached_at",
)
_NAME_MAX = 64


def _clip(value: Optional[str], limit: int = _NAME_MAX) -> Optional[str]:
    if not value:
        return None
    return value[:limit]


def _parts(line: str) -> list[str]:
    text = line.strip().strip("|")
    return [part.strip() for part in text.split("|")]


def _flag(value: str) -> str:
    return value.strip().upper()


def parse_symbol_directory(text: str, source_file: str) -> dict[str, Any]:
    """解析一份目录。表头不匹配时 ``status=header_mismatch``，行是空的。"""
    if source_file == "nasdaqlisted":
        expected = NASDAQ_LISTED_HEADER
        symbol_key = "Symbol"
        venue_key = "Market Category"
        venue_map = _NASDAQ_MARKET
    elif source_file == "otherlisted":
        expected = OTHER_LISTED_HEADER
        symbol_key = "ACT Symbol"
        venue_key = "Exchange"
        venue_map = _OTHER_EXCHANGE
    else:
        raise ValueError(f"unknown nasdaq catalog file: {source_file}")

    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return _empty("header_mismatch", source_file)
    header = _parts(lines[0])
    if tuple(header) != expected:
        return _empty("header_mismatch", source_file)

    index = {name: pos for pos, name in enumerate(header)}
    rows: list[dict[str, Any]] = []
    skipped_test = 0
    skipped_not_etf = 0
    skipped_digit = 0
    complete = False
    for line in lines[1:]:
        parts = _parts(line)
        first = parts[0] if parts else ""
        if first.lower().startswith("file creation time"):
            complete = True
            continue
        if len(parts) < len(expected):
            continue
        symbol = parts[index[symbol_key]].strip().upper()
        if not symbol or symbol.lower().startswith("file creation time"):
            continue
        if _flag(parts[index["ETF"]]) != "Y":
            skipped_not_etf += 1
            continue
        if _flag(parts[index["Test Issue"]]) == "Y":
            skipped_test += 1
            continue
        raw_venue = parts[index[venue_key]].strip().upper()
        name = parts[index["Security Name"]].strip() or None
        if is_digit_us_code(symbol) or not ticker_ok(symbol):
            skipped_digit += 1
            continue
        venue = venue_map.get(raw_venue)
        gap = None if venue else f"unmapped_exchange:{raw_venue or 'blank'}"
        status = "L"
        governance = "unclassified"
        if name and venue in ACTIVE_VENUES:
            governance = "active"
        rows.append(
            {
                "ts_code": symbol,
                "symbol": f"{symbol}.US",
                "code": symbol,
                "name": name,
                "enname": name,
                "name_core": _clip(name),
                "enname_core": _clip(name),
                "etf_flag": "Y",
                "test_issue": "N",
                "exchange": venue,
                "exchange_raw": raw_venue or None,
                "exchange_source": NASDAQ_CATALOG_SOURCE if venue else None,
                "list_status": status,
                "list_status_source": NASDAQ_CATALOG_SOURCE,
                "instrument_type": "etf",
                "asset_type": "ETF",
                "is_index": 0,
                "classify_gap": gap,
                "source_file": source_file,
                "accepted": 1,
                "governance_flag": governance,
                "currency": "USD",
                "market": "US",
            }
        )
    return {
        "status": "ok",
        "source_file": source_file,
        "rows": rows,
        "qualified": len(rows),
        "complete": complete,
        "skipped_test": skipped_test,
        "skipped_not_etf": skipped_not_etf,
        "skipped_digit": skipped_digit,
    }


def _empty(status: str, source_file: str) -> dict[str, Any]:
    return {
        "status": status,
        "source_file": source_file,
        "rows": [],
        "qualified": 0,
        "complete": False,
        "skipped_test": 0,
        "skipped_not_etf": 0,
        "skipped_digit": 0,
    }


def _row_family(row: Mapping[str, Any]) -> str:
    instrument = str(row.get("instrument_type") or "").strip().lower()
    if instrument in {"etf", "index", "equity", "other"}:
        return instrument
    fine = str(row.get("asset_type") or "").strip().upper()
    if fine in {"ETF", "LOF"}:
        return "etf"
    return ""


def _existing_venue(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    if row is None:
        return None
    return normalize_us_exchange(row.get("exchange"))


def merge_catalog_rows(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """同一代码两份文件给出不同 venue 时两边都丢掉，避免猜一个。"""
    chosen: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        if not symbol or not row.get("accepted"):
            continue
        current = chosen.get(symbol)
        if current is None:
            chosen[symbol] = dict(row)
            continue
        if current.get("exchange") != row.get("exchange"):
            conflicts.add(symbol)
    for symbol in conflicts:
        chosen.pop(symbol, None)
    return list(chosen.values()), len(conflicts)


def plan_us_etf_master(
    records: Sequence[Mapping[str, Any]],
    core_rows: Sequence[Mapping[str, Any]],
    *,
    ingest_complete: bool,
    previously_owned: Sequence[str],
    min_rows: int = DEFAULT_MIN_US_ETF_ROWS,
) -> dict[str, Any]:
    """只动这份目录拥有的美股 ETF。不降级股票，不碰其他市场。"""
    authoritative = {str(row["symbol"]).upper(): row for row in records if row.get("accepted")}
    owned = {str(item).upper() for item in previously_owned if str(item).strip()}
    if not ingest_complete:
        reconcile = False
        blocked: Optional[str] = "incomplete_snapshot"
    elif len(authoritative) < int(min_rows):
        reconcile = False
        blocked = "below_min_rows"
    else:
        reconcile = True
        blocked = None

    us_rows = [
        row
        for row in core_rows
        if str(row.get("market") or "").upper() == "US" and row.get("id") is not None
    ]
    by_symbol = {str(row.get("symbol") or "").upper(): row for row in us_rows}
    by_code = {str(row.get("code") or "").upper(): row for row in us_rows}

    inserts: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    claimed: set[Any] = set()
    active = 0
    type_conflict = 0

    for symbol, record in authoritative.items():
        target = by_symbol.get(symbol) or by_code.get(str(record.get("code") or "").upper())
        if target is not None and _row_family(target) == "index":
            type_conflict += 1
            continue
        if target is None:
            fields = _insert_fields(record)
            inserts.append(fields)
            if fields.get("governance_flag") == "active":
                active += 1
            continue
        claimed.add(target["id"])
        fields = _update_fields(record, target)
        if fields.get("governance_flag") == "active" or (
            "governance_flag" not in fields
            and str(target.get("governance_flag") or "") == "active"
            and str(record.get("governance_flag") or "") == "active"
        ):
            active += 1
        if fields:
            updates.append({"id": target["id"], "fields": fields})

    obsoleted = 0
    if reconcile:
        for row in us_rows:
            if row["id"] in claimed:
                continue
            if _row_family(row) != "etf":
                continue
            symbol = str(row.get("symbol") or "").upper()
            if symbol not in owned or symbol in authoritative:
                continue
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
            "authoritative_etf": len(authoritative),
            "inserted": len(inserts),
            "updated": len(updates),
            "active": active,
            "obsoleted_etf": obsoleted,
            "type_conflict": type_conflict,
            "reconcile_applied": reconcile,
            "reconcile_blocked": blocked,
            "deleted": 0,
        },
    }


def _governance(record: Mapping[str, Any], venue: Optional[str]) -> str:
    if venue == "OTC":
        return "unclassified"
    if (
        record.get("instrument_type") == "etf"
        and (record.get("name") or record.get("enname"))
        and venue in ACTIVE_VENUES
        and record.get("list_status") in {"L", "D", "P"}
    ):
        return "active"
    return "unclassified"


def _insert_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    venue = record.get("exchange")
    return {
        "symbol": record["symbol"],
        "code": record["code"],
        "market": "US",
        "exchange": venue,
        "name": record.get("name_core"),
        "name_en": record.get("enname_core"),
        "list_status": record.get("list_status") or "L",
        "currency": "USD",
        "is_index": 0,
        "source_priority": "1",
        "instrument_type": "etf",
        "governance_flag": _governance(record, venue),
        "asset_type": "ETF",
    }


def _update_fields(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    held = _existing_venue(existing)
    catalog_venue = record.get("exchange")
    if held in _KEEP_VENUE:
        venue = held
        write_exchange = False
    else:
        venue = catalog_venue
        write_exchange = True
    fields: dict[str, Any] = {
        "instrument_type": "etf",
        "asset_type": "ETF",
        "is_index": 0,
        "governance_flag": _governance(record, venue),
        "source_priority": "1",
        "list_status": record.get("list_status") or "L",
    }
    if write_exchange:
        fields["exchange"] = venue
    if record.get("name_core"):
        fields["name"] = record["name_core"]
    if record.get("enname_core"):
        fields["name_en"] = record["enname_core"]
    if not str(existing.get("currency") or "").strip():
        fields["currency"] = "USD"
    changed: dict[str, Any] = {}
    for key, value in fields.items():
        current = existing.get(key)
        if key == "exchange":
            current_venue = _existing_venue(existing)
            if value is None:
                if str(existing.get("exchange") or "").strip():
                    changed[key] = None
                continue
            if current_venue == value:
                continue
            changed[key] = value
            continue
        if key == "is_index" and int(current or 0) == int(value):
            continue
        if key == "source_priority" and str(current or "") in {"1", "1.0"}:
            continue
        if str(current if current is not None else "") != str(value if value is not None else ""):
            changed[key] = value
    return changed


def _obsolete_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if str(row.get("instrument_type") or "").lower() != "other":
        fields["instrument_type"] = "other"
    if str(row.get("governance_flag") or "").lower() != "unclassified":
        fields["governance_flag"] = "unclassified"
    if int(row.get("is_index") or 0) != 0:
        fields["is_index"] = 0
    return fields


def load_owned_us_etf_symbols(cur: Any) -> list[str]:
    cur.execute(
        "SELECT `symbol` FROM `us_etf_basic` "
        "WHERE `accepted`=1 AND `symbol` IS NOT NULL"
    )
    return [str(row["symbol"] if isinstance(row, Mapping) else row[0]) for row in cur.fetchall()]


def load_core_us_rows(cur: Any) -> list[dict[str, Any]]:
    from core.us_product_master import load_core_us_rows as _load

    return _load(cur)


def _checked(fields: Mapping[str, Any]) -> list[tuple[str, Any]]:
    unknown = set(fields) - set(_CORE_COLUMNS)
    if unknown:
        raise ValueError(f"unexpected core_instruments columns: {sorted(unknown)}")
    return [(key, fields[key]) for key in _CORE_COLUMNS if key in fields]


def apply_us_etf_plan(cur: Any, conn: Any, plan: Mapping[str, Any]) -> dict[str, Any]:
    """按计划 UPDATE/INSERT。只动 market=US。失败整批回滚。不删除。"""
    try:
        for item in plan.get("updates") or []:
            pairs = _checked(item["fields"])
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


def persist_us_etf_basic(
    cur: Any,
    conn: Any,
    records: Sequence[Mapping[str, Any]],
    *,
    batch_id: str,
    publish: bool,
    cached_at: str,
) -> int:
    if not records and not publish:
        return 0
    columns = _MIRROR_COLUMNS
    col_sql = ", ".join(f"`{column}`" for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(
        f"`{column}`=excluded.{column}" for column in columns if column != "ts_code"
    )
    sql = (
        f"INSERT INTO `us_etf_basic` ({col_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT (`ts_code`) DO UPDATE SET {updates}"
    )
    payload = []
    for record in records:
        if not record.get("ts_code"):
            continue
        accepted = 1 if record.get("accepted") else 0
        payload.append(
            (
                record["ts_code"],
                record.get("symbol"),
                record.get("name"),
                record.get("enname"),
                record.get("etf_flag"),
                record.get("test_issue"),
                record.get("exchange"),
                record.get("exchange_raw"),
                record.get("exchange_source"),
                record.get("list_status"),
                record.get("list_status_source"),
                record.get("instrument_type"),
                record.get("classify_gap"),
                record.get("source_file"),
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
                "UPDATE `us_etf_basic` SET `accepted`=0, `ingest_complete`=0 "
                "WHERE `ingest_batch` IS NULL OR `ingest_batch`<>%s",
                (batch_id,),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return len(payload)
