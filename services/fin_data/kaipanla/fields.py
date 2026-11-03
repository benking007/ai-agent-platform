"""Normalize tag cells by the response's own headers, never by guessed offsets.

The six comma-separated header slots are retained verbatim. Only field ID and
label are interpreted. Remaining display/sort flags are not financial units.
"""
from __future__ import annotations

import re

from .parsers import SourceError, number, source_date

# Public README prefix mappings, corroborated by the current labelled response.
# In particular row[42] is deliberately absent: ZB says Q3 while TSZBTitle says Q2.
BASE_FIELDS = {
    "价格": ("price", 5, "CNY"), "涨幅": ("change_pct", 6, "percent"),
    "成交额": ("turnover", 7, "CNY"), "主力净额": ("main_net_amount", 13, "CNY"),
    "市净率(PB)": ("pb", 53, "multiple"),
    "PE(静)": ("pe_static", 62, "multiple"),
    "PE(动)": ("pe_dynamic", 60, "multiple"),
    "PE(TTM)": ("pe_ttm", 61, "multiple"),
}
INSTITUTION_FIELDS = {"99": ("increase_ratio", "增仓比例"),
                      "218": ("total_holding", "机构总持仓"),
                      "100": ("float_share_ratio", "占流通股比例")}
TAG_FIELDS = {
    "8": {"67": ("dividend_yield", r"股息率")},
    "16": {"65": ("gain_since_new_high", r"新高至今涨幅"), "63": ("new_high_date", r"新高日期"),
           "64": ("days_since_new_high", r"新高至今天数")},
    "66": {"265": ("foreign_holding_shares", r"20\d{2}Q[1-4]外资持股数"),
           "266": ("foreign_holding_ratio", r"20\d{2}Q[1-4]外资占总股本率")},
    "69": {"162": ("forecast_profit_yoy", r"20\d{2}年预测净利润同比"),
           "170": ("recent_two_quarters_profit_growth", r"近两个季度净利润增长率")},
    "21": {"267": ("rd_expense", r"\d{2}Q[1-4]研发费用"), "268": ("rd_revenue_ratio", r"\d{2}Q[1-4]研发营收占比"),
           "249": ("semiannual_rd_expense", r"20\d{2}年中报研发费用"),
           "250": ("semiannual_rd_revenue_ratio", r"20\d{2}年中报研发营收占比")},
    "13": {"43": ("ytd_net_profit_yoy", r"前三季度净利润同比"), "40": ("ytd_net_profit", r"前三季度净利润"),
           "41": ("ytd_adjusted_net_profit", r"前三季度净利润（扣非）"),
           "44": ("ytd_adjusted_net_profit_yoy", r"前三季度净利润（扣非）同比"),
           "77": ("quarter_net_profit", r"第三季度净利润"), "78": ("quarter_net_profit_yoy", r"第三季度净利润同比"),
           "79": ("quarter_net_profit_qoq", r"第三季度净利润环比"),
           "80": ("quarter_adjusted_net_profit", r"第三季度净利润（扣非）"),
           "81": ("quarter_adjusted_net_profit_yoy", r"第三季度净利润（扣非）同比"),
           "82": ("quarter_adjusted_net_profit_qoq", r"第三季度净利润（扣非）环比"),
           "42": ("ytd_revenue", r"前三季度营收"), "45": ("ytd_revenue_yoy", r"前三季度营收同比"),
           "83": ("quarter_revenue", r"第三季度营收"), "84": ("quarter_revenue_yoy", r"第三季度营收同比"),
           "85": ("quarter_revenue_qoq", r"第三季度营收环比"), "49": ("disclosure_status", r"前三季度披露进度")},
}


def _period(label):
    """Only explicit year/quarter text; do not substitute the query date's year."""
    if match := re.search(r"(?<!\d)(20\d{2})Q([1-4])", label):
        return {"year": int(match[1]), "quarter": int(match[2]), "label": match[0]}
    if match := re.search(r"(?<!\d)(\d{2})Q([1-4])", label):
        return {"year": None, "quarter": int(match[2]), "label": match[0], "year_text": match[1]}
    if match := re.search(r"(20\d{2})年(中报)?", label):
        return {"year": int(match[1]), "quarter": 2 if match[2] else None, "label": match[0]}
    return None


def _value(raw, label):
    if raw is None or str(raw).strip() in {"", "--", "-"}:
        return None
    if "日期" in label:
        value = source_date(raw)
        if value is None:
            raise SourceError("tag_value_invalid", "标签日期值无法核验")
        return value
    if "披露进度" in label:
        return str(raw)
    # Chinese display suffixes explicitly specify scale, not currency or shares.
    text = str(raw).strip()
    if match := re.fullmatch(r"(-?\d+(?:\.\d+)?)(万|亿)", text):
        return number(match[1]) * (10000 if match[2] == "万" else 100000000)
    value = number(raw)
    if value is None:
        raise SourceError("tag_value_invalid", "标签数值列出现不可核验内容")
    return value


def attach_tag_fields(rows, payload, *, tag_id, required=False):
    if "ZB" in payload and (not isinstance(payload["ZB"], list) or any(not isinstance(label, str) for label in payload["ZB"])):
        raise SourceError("tag_schema_changed", "报告期标签结构变化，等待核验")
    titles, values = payload.get("TSZBTitle"), payload.get("TSZBlist")
    if not titles and not values:
        if required:
            raise SourceError("tag_fields_missing", "标签响应缺少表头与扩展值，未更新快照")
        return {"field_schema": [], "semantic_status": "unverified", "semantic_warnings": ["tag_fields_missing"]}
    if not isinstance(titles, list) or not titles or not isinstance(values, list) or len(values) != len(rows):
        raise SourceError("tag_fields_misaligned", "标签扩展值与股票行无法逐行对应")
    schema, used = [], set()
    for index, title in enumerate(titles):
        parts = title.split(",") if isinstance(title, str) else []
        if len(parts) != 6 or any(not re.fullmatch(r"\d{1,6}", p) for p in [parts[0], *parts[2:]]) or not parts[1].strip():
            raise SourceError("tag_schema_changed", "标签表头结构变化，等待核验")
        field_id, label = parts[:2]
        base = BASE_FIELDS.get(label) if field_id == "0" else None
        known = INSTITUTION_FIELDS.get(field_id) if str(tag_id) == "20" else None
        if known and known[1] != label:
            raise SourceError("tag_schema_changed", "机构字段编号与名称不符，等待核验")
        named = TAG_FIELDS.get(str(tag_id), {}).get(field_id)
        if named and not re.fullmatch(named[1], label):
            raise SourceError("tag_schema_changed", "特色指标编号与名称不符，等待核验")
        key = base[0] if base else known[0] if known else named[0] if named else f"field_{field_id}" if field_id != "0" else f"column_{index}"
        if key in used:
            raise SourceError("tag_schema_changed", "标签表头字段重复，等待核验")
        used.add(key)
        schema.append({"key": key, "field_id": field_id, "label": label,
                       "index": index, "raw_header": title,
                       "source": "base_row" if base else "tag_row",
                       "base_index": base[1] if base else None,
                       "unit": base[2] if base else "share" if key == "foreign_holding_shares" else "day" if key == "days_since_new_high" else "date" if key == "new_high_date" else None,
                       "unit_status": "verified" if base or key in {"foreign_holding_shares", "days_since_new_high", "new_high_date"} else "unverified",
                       "value_type": "date" if "日期" in label else "string" if "披露进度" in label else "number",
                       "report_period": _period(label)})
    for row, cells in zip(rows, values):
        if not isinstance(cells, list) or len(cells) != len(schema) or any(isinstance(v, (dict, list, bool)) for v in cells):
            raise SourceError("tag_fields_misaligned", "标签扩展列数或类型与表头不符")
        metrics = {}
        for field in schema:
            raw = cells[field["index"]]
            if field["source"] == "base_row":
                position = field["base_index"]
                if position >= len(row["raw_row"]):
                    raise SourceError("tag_schema_changed", "已核验基础列缺失")
                raw = row["raw_row"][position]
            value = _value(raw, field["label"])
            if field["key"] in {key for key, _ in INSTITUTION_FIELDS.values()} and value is not None and not isinstance(value, (int, float)):
                raise SourceError("tag_value_invalid", "机构指标不是可核实的有限数值")
            metrics[field["key"]] = value
        row.update(metrics=metrics, raw_tag_row=cells)
    warnings = set()
    if any(field["unit_status"] != "verified" for field in schema):
        warnings.add("extended_units_unverified")
    if any(("季度" in field["label"] or "今年" in field["label"] or "明年" in field["label"] or "后年" in field["label"])
           and field["report_period"] is None for field in schema):
        warnings.add("report_period_unverified")
    context = None
    if str(tag_id) == "20":
        present = {field["key"] for field in schema}
        if not set(key for key, _ in INSTITUTION_FIELDS.values()).issubset(present):
            raise SourceError("tag_schema_changed", "机构标签必需扩展字段缺失")
        labels = [field["label"] for field in schema if "季度机构增仓" in field["label"]]
        base_labels = [label for label in payload.get("ZB", []) if isinstance(label, str) and "季度机构增仓" in label]
        conflict = bool(labels and base_labels and set(labels) != set(base_labels))
        if conflict:
            warnings.add("institution_period_conflict")
        context = {"report_period": None, "tag_period_labels": labels,
                   "base_period_labels": base_labels,
                   "period_status": "conflicting_labels" if conflict else "unverified",
                   "increase_amount": None, "can_compare_across_periods": False,
                   "note": "比例和持仓保留原始数值；单位及报告年份未核验，不换算、不推算季度金额。"}
    return {"field_schema": schema, "semantic_status": "partial" if warnings else "verified",
            "semantic_warnings": sorted(warnings), "institution_context": context,
            "upstream_labels": {"ZB": payload.get("ZB", [])}}
