# -*- coding: utf-8 -*-
"""港交所 List of Securities → 港股 ETF 镜像记录。

只认封闭类别：``Category=Exchange Traded Products`` 且 ``Sub-Category`` 是
``Exchange Traded Funds`` 或 ``Leveraged and Inverse``。名称、代号段都不算类型。
杠杆及反向产品和交易所买卖基金一样写成 ``instrument_type=etf``。

表头对不上时调用方不得写主表。本模块不访问数据库，也不下载文件。
"""

from __future__ import annotations

import io
from typing import Any, Mapping, Optional, Sequence

from core.hk_product_master import _clip, _governance, _iso_date, _yyyymmdd
from core.symbol_utils import SymbolError, currency_for_market, parse_symbol

HKEX_LIST_URL = (
    "https://www.hkex.com.hk/eng/services/trading/securities/"
    "securitieslists/ListOfSecurities.xlsx"
)
HKEX_LIST_SOURCE = "hkex_list_of_securities"
HKEX_LIST_STATUS_SOURCE = "hkex_snapshot"
# 公开文件大约 1.7 万行。远低于这个数视为半截文件，调用方不写主表。
DEFAULT_MIN_HKEX_SHEET_ROWS = 1000
HKEX_SHEET_NAME = "ListOfSecurities"

# 2026-10-01 抽样的整行表头。缺任何一列都是 header_mismatch。
HKEX_LIST_HEADERS: tuple[str, ...] = (
    "Stock Code",
    "Name of Securities",
    "Category",
    "Sub-Category",
    "Board Lot",
    "ISIN",
    "Expiry Date",
    "Subject to Stamp Duty",
    "Shortsell Eligible",
    "CAS Eligible",
    "VCM Eligible",
    "Admitted to CCASS",
    "Debt Securities Board Lot (Nominal)",
    "Debt Securities Investor Type",
    "POS Eligible",
    "Spread Table",
    "Trading Currency",
    "RMB Counter",
)

ETF_CATEGORY = "Exchange Traded Products"
# 封闭对照。杠杆及反向按决定收成 etf，不另开粗类。
ETF_SUBCATEGORIES = frozenset({
    "Exchange Traded Funds",
    "Leveraged and Inverse",
})

# currency_for_market 只有 CNY/HKD/USD。港交所写 RMB，收成已有的 CNY。
# 其余是该文件抽样里出现过的交易货币，不是临时发明的代码。
_CURRENCY_MAP = {
    "HKD": "HKD",
    "USD": "USD",
    "CNY": "CNY",
    "RMB": "CNY",
    "CNH": "CNY",
    "EUR": "EUR",
    "JPY": "JPY",
    "AUD": "AUD",
    "SGD": "SGD",
    "GBP": "GBP",
}


def map_hkex_currency(value: Any) -> Optional[str]:
    text = "" if value is None else str(value).strip().upper()
    if not text:
        return None
    return _CURRENCY_MAP.get(text)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text


def _header_index(row: Sequence[Any]) -> Optional[dict[str, int]]:
    labels = [_cell(item) for item in row]
    labels = [label.splitlines()[0].strip() if label else "" for label in labels]
    found = {label: index for index, label in enumerate(labels) if label}
    if not found:
        return None
    if any(name not in found for name in HKEX_LIST_HEADERS):
        if "Stock Code" in found or "Category" in found:
            return {}
        return None
    return found


def _hk_code(raw: str) -> Optional[str]:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return None
    try:
        parsed = parse_symbol(digits, "HK")
    except SymbolError:
        return None
    if parsed["market"] != "HK":
        return None
    return str(parsed["code"])


def _record(
    *,
    code: str,
    enname: Optional[str],
    classify: str,
    currency: Optional[str],
    name: Optional[str],
    list_date: Optional[str],
) -> dict[str, Any]:
    symbol = f"{code}.HK"
    accepted = len(code) == 5 and code.isdigit()
    gap = None if accepted else "non_hk_etf_code"
    instrument_type = "etf" if accepted else "other"
    status = "L"
    exchange = "HKEX" if accepted else None
    governance = _governance(
        accepted=accepted,
        instrument_type=instrument_type,
        gap=gap,
        name=name,
        enname=enname,
        exchange=exchange,
        status=status,
    )
    resolved_currency = currency or currency_for_market("HK")
    return {
        "ts_code": code,
        "symbol": symbol if accepted or code else None,
        "code": code,
        "name": name,
        "enname": enname,
        "name_core": _clip(name),
        "enname_core": _clip(enname),
        "fullname": None,
        "classify": classify,
        "exchange": exchange,
        "exchange_source": HKEX_LIST_SOURCE if accepted else None,
        "list_status": status,
        "list_status_source": HKEX_LIST_STATUS_SOURCE,
        "list_date": list_date,
        "delist_date": None,
        "list_date_iso": _iso_date(list_date),
        "delist_date_iso": None,
        "curr_type": currency,
        "instrument_type": instrument_type,
        "asset_type": "ETF" if accepted else None,
        "is_index": 0,
        "classify_gap": gap,
        "source_api": HKEX_LIST_SOURCE,
        "coverage": "hkex_list" if accepted else None,
        "accepted": 1 if accepted else 0,
        "family": "etf",
        "governance_flag": governance,
        "currency": resolved_currency,
        "ambiguous_numeric": False,
    }


def parse_hkex_list_grid(
    grid: Sequence[Sequence[Any]],
    *,
    hk_basic_by_code: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """解析工作表行。``status=ok`` 只表示表头合格，合格 ETF 仍可能为 0。"""
    header: Optional[dict[str, int]] = None
    scanned = 0
    data_rows = 0
    records: list[dict[str, Any]] = []
    skipped_category = 0
    for row in grid:
        if header is None:
            scanned += 1
            found = _header_index(row)
            if found is None:
                if scanned >= 15:
                    break
                continue
            if not found:
                return {
                    "status": "header_mismatch",
                    "rows": [],
                    "data_rows": 0,
                    "qualified": 0,
                    "skipped_category": 0,
                }
            header = found
            continue
        code_raw = _cell(row[header["Stock Code"]]) if header["Stock Code"] < len(row) else ""
        if not code_raw:
            continue
        data_rows += 1
        category = _cell(row[header["Category"]]) if header["Category"] < len(row) else ""
        subcategory = _cell(row[header["Sub-Category"]]) if header["Sub-Category"] < len(row) else ""
        if category != ETF_CATEGORY or subcategory not in ETF_SUBCATEGORIES:
            skipped_category += 1
            continue
        code = _hk_code(code_raw)
        if code is None:
            continue
        enname = _cell(row[header["Name of Securities"]]) or None
        trading = row[header["Trading Currency"]] if header["Trading Currency"] < len(row) else None
        currency = map_hkex_currency(trading)
        basic = (hk_basic_by_code or {}).get(code) or {}
        chinese = _cell(basic.get("name")) or None
        list_date = _yyyymmdd(basic.get("list_date"))
        if not enname:
            enname = _cell(basic.get("enname")) or None
        records.append(
            _record(
                code=code,
                enname=enname,
                classify=subcategory,
                currency=currency,
                name=chinese,
                list_date=list_date,
            )
        )
    if header is None or header == {}:
        return {
            "status": "header_mismatch",
            "rows": [],
            "data_rows": 0,
            "qualified": 0,
            "skipped_category": 0,
        }
    qualified = sum(1 for row in records if row.get("accepted"))
    return {
        "status": "ok",
        "rows": records,
        "data_rows": data_rows,
        "qualified": qualified,
        "skipped_category": skipped_category,
    }


def parse_hkex_xlsx_bytes(
    payload: bytes,
    *,
    hk_basic_by_code: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    if not payload:
        return {
            "status": "header_mismatch",
            "rows": [],
            "data_rows": 0,
            "qualified": 0,
            "skipped_category": 0,
        }
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
    try:
        if HKEX_SHEET_NAME in workbook.sheetnames:
            sheet = workbook[HKEX_SHEET_NAME]
        elif workbook.sheetnames:
            sheet = workbook[workbook.sheetnames[0]]
        else:
            return {
                "status": "header_mismatch",
                "rows": [],
                "data_rows": 0,
                "qualified": 0,
                "skipped_category": 0,
            }
        grid = [tuple(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    return parse_hkex_list_grid(grid, hk_basic_by_code=hk_basic_by_code)


def record_from_hkex_mirror(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """把已发布的港交所镜像行还原成 ``plan_hk_master`` 记录。"""
    if str(row.get("source_api") or "") != HKEX_LIST_SOURCE:
        return None
    code = _cell(row.get("ts_code"))
    if not code:
        return None
    classify = _cell(row.get("classify"))
    if classify not in ETF_SUBCATEGORIES:
        return None
    name = _cell(row.get("name")) or None
    enname = _cell(row.get("enname")) or None
    currency = map_hkex_currency(row.get("curr_type"))
    list_date = _yyyymmdd(row.get("list_date"))
    return _record(
        code=code,
        enname=enname,
        classify=classify,
        currency=currency,
        name=name,
        list_date=list_date,
    )
