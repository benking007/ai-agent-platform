"""Only validated columns are named; unresolved columns remain in raw_row."""
from __future__ import annotations

from datetime import date
import math
import re

from .registry import STOCK_DIRECT_DATASETS, UNDATED_DATASETS

STOCK_PROFILE_FIELDS = ("last_px", "high_px", "low_px", "open_px", "TTMPeRate", "jtPeRate", "pe_rate", "dyn_pb_rate")


class SourceError(Exception):
    def __init__(self, code: str, message: str, *, restricted: bool = False):
        super().__init__(message)
        self.code, self.restricted = code, restricted


def number(value):
    if value is None or isinstance(value, bool) or str(value).strip() in {"", "--"}:
        return None
    try:
        result = float(str(value).removesuffix("%"))
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def source_date(value):
    if isinstance(value, list):
        value = value[0] if len(value) == 1 else None
    text = str(value or "")
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def check_payload(payload):
    if not isinstance(payload, dict) or "errcode" not in payload:
        raise SourceError("schema_changed", "响应缺少 errcode，等待核验")
    code = str(payload["errcode"])
    if code in {"1001", "1016"}:
        raise SourceError("auth_required", "上游要求登录，匿名采集已停止", restricted=True)
    if code != "0":
        raise SourceError("parameter_rejected" if code == "1020" else "upstream_error", f"上游返回错误码 {code}")


def _stock(code, name):
    if re.search(r"longhuvip\.com|kaipanla\.com|登录|会员", str(code) + str(name), re.I):
        raise SourceError("placeholder_wall", "上游返回占位内容，未采入数据", restricted=True)
    if not re.fullmatch(r"\d{6}", str(code)) or not isinstance(name, str) or not name.strip():
        raise SourceError("schema_changed", "股票代码或名称结构不符")


def _direct_number(value):
    if isinstance(value, str) and value.strip() not in {"", "--"} and not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value.strip()):
        raise SourceError("stock_direct_value_invalid", "个股命名字段出现非数值格式，未猜测单位")
    parsed = number(value)
    if parsed is None and value is not None and str(value).strip() not in {"", "--"}:
        raise SourceError("stock_direct_value_invalid", "个股命名字段出现不可核验的数值")
    return parsed


def _stock_plates(payload):
    rows, by_id = [], {}
    for source_list in ("List", "ListJX"):
        raw = payload.get(source_list)
        if not isinstance(raw, list):
            raise SourceError("schema_changed", "个股相关板块列表结构变化")
        for row in raw:
            if not isinstance(row, list) or len(row) < 3 or not re.fullmatch(r"8\d{5}", str(row[0])):
                raise SourceError("schema_changed", "个股相关板块行结构变化")
            _stock(row[0], row[1])
            value = _direct_number(row[2])
            if value is None:
                raise SourceError("stock_direct_value_invalid", "个股相关板块数值缺失")
            plate_id = str(row[0])
            if plate_id in by_id:
                existing = by_id[plate_id]
                if existing["raw_row"] != row:
                    raise SourceError("stock_plate_conflict", "同一板块在响应中出现冲突内容")
                if source_list not in existing["source_lists"]:
                    existing["source_lists"].append(source_list)
                continue
            item = {"plate_id": plate_id, "name": row[1], "value": value,
                    "source_lists": [source_list], "raw_row": row}
            rows.append(item)
            by_id[plate_id] = item
    return rows


def parse(dataset: str, payload: dict, requested_date: str | None = None, *, tag_id: str | None = None) -> dict:
    check_payload(payload)
    if dataset == "tags":
        raw = payload.get("List")
        if not isinstance(raw, list):
            raise SourceError("schema_changed", "标签 List 缺失")
        rows = []
        for item in raw:
            if not isinstance(item, dict) or not re.fullmatch(r"\d{1,4}", str(item.get("TSZB", ""))) or not isinstance(item.get("TSZB_N"), str):
                raise SourceError("schema_changed", "标签结构变化")
            rows.append({"tag_id": str(item["TSZB"]), "name": item["TSZB_N"], "is_open": str(item.get("IsOpen")) == "1", "sort_type": item.get("TSZB_Type"), "raw": item})
        day, total = None, len(rows)
    elif dataset == "stock_profile":
        if requested_date is None:
            raise SourceError("date_required", "个股盘口采集必须指定待核验日期")
        day, total = source_date(payload.get("day")), None
        _stock(payload.get("code"), payload.get("name"))
        real = payload.get("real")
        if not isinstance(real, dict) or not any(key in real for key in STOCK_PROFILE_FIELDS):
            raise SourceError("schema_changed", "个股盘口 real 命名字段缺失")
        metrics = {key: _direct_number(real.get(key)) for key in STOCK_PROFILE_FIELDS}
        if not any(value is not None for value in metrics.values()):
            raise SourceError("empty_unverified", "个股盘口命名字段全部缺失，未作为有效数据采入")
        rows = [{"symbol": str(payload["code"]), "name": payload["name"], **metrics,
                 "metrics": metrics, "raw_row": payload}]
    elif dataset == "stock_plates":
        day, total = None, None
        rows = _stock_plates(payload)
    elif dataset == "auction":
        day, total = source_date(payload.get("day")), None
        raw = payload.get("bid")
        if not re.fullmatch(r"\d{6}", str(payload.get("code", ""))) or not isinstance(raw, list):
            raise SourceError("schema_changed", "竞价响应结构变化")
        rows = []
        for i, row in enumerate(raw):
            if not isinstance(row, list) or len(row) < 4 or not re.fullmatch(r"09:(?:1[5-9]|2[0-5])", str(row[0])):
                raise SourceError("schema_changed", "竞价记录结构变化")
            rows.append({"sequence": i, "time_label": row[0], "price": number(row[1]), "symbol": str(payload["code"]), "raw_row": row})
    elif dataset == "dragon_tiger":
        day, total = source_date(payload.get("Time")), None
        raw = payload.get("list")
        if not isinstance(raw, list):
            raise SourceError("schema_changed", "龙虎榜 list 缺失")
        rows = []
        for row in raw:
            if not isinstance(row, dict):
                raise SourceError("schema_changed", "龙虎榜行结构变化")
            _stock(row.get("ID"), row.get("Name"))
            rows.append({"symbol": row["ID"], "name": row["Name"], "change_pct": number(row.get("IncreaseAmount")), "turnover": number(row.get("Turnover")), "raw_row": row})
    else:
        day, total = source_date(payload.get("Day")), number(payload.get("Count"))
        raw = payload.get("list")
        if not isinstance(raw, list) or total is None or total < 0 or not total.is_integer():
            raise SourceError("schema_changed", "板块列表或 Count 结构变化")
        total = int(total)
        rows = []
        for row in raw:
            if not isinstance(row, list) or len(row) < 2:
                raise SourceError("schema_changed", "板块个股列不足")
            _stock(row[0], row[1])
            if len(row) < 8:
                raise SourceError("schema_changed", "板块个股列不足")
            rows.append({"symbol": row[0], "name": row[1], "theme_text": row[4], "price": number(row[5]), "change_pct": number(row[6]), "turnover": number(row[7]), "raw_row": row})
    if dataset not in UNDATED_DATASETS:
        if day is None:
            raise SourceError("date_missing", "响应未提供可核实的数据日期")
        if requested_date and day != requested_date:
            raise SourceError("date_mismatch", f"请求日期 {requested_date}，响应日期 {day}")
    if not rows:
        raise SourceError("empty_unverified", "上游成功但内容为空，尚不能区分真实空与静默限制")
    fields = {}
    if dataset == "tag_stocks" or dataset == "institution_ranking":
        from .fields import attach_tag_fields
        fields = attach_tag_fields(rows, payload, tag_id=tag_id or "20", required=dataset == "tag_stocks")
    elif dataset in STOCK_DIRECT_DATASETS:
        # These parsed JSON samples verify named keys/row structure only. They
        # do not verify valuation definitions, units or complete coverage.
        fields = {"semantic_status": "partial", "semantic_warnings": [f"{dataset}_field_contract_unverified"],
                  "universe_complete": None, "raw_payload": payload}
        if dataset == "stock_profile":
            fields["field_schema"] = [{"key": key, "label": key, "unit": None, "unit_status": "unverified"}
                                      for key in STOCK_PROFILE_FIELDS]
        else:
            fields["semantic_warnings"].extend(["stock_plates_date_unavailable", "stock_plates_universe_unverified"])
    return {"items": rows, "data_date": day, "upstream_total": total, "row_count": len(rows), "is_complete": None, "ttag": payload.get("ttag"), **fields}
