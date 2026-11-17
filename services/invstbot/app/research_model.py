"""Bounded, reproducible research calculations; no network, DB, eval or shell.

This is an annual business-driver / explicit P/E scenario model, not a three-
statement accounting engine, DCF or recommendation. Inputs remain attributed
facts or labelled assumptions. Nothing infers a growth rate, margin, multiple
or share count when one is missing. Dates, currencies and source authenticity
are supplied by the caller; validation does not certify the underlying evidence.

Projected EPS uses ordinary-holder earnings / weighted-average ordinary shares
(IAS 33 denominator principle: https://www.ifrs.org/issued-standards/list-of-
standards/ias-33-earnings-per-share.html/). This model does not implement dilution
adjustments; callers must not present its EPS as audited or statutory diluted EPS.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_EVEN, localcontext
from typing import Any

SCHEMA_VERSION = 1
CALCULATOR_VERSION = "business-driver-pe/1"
_SCALES = {"unit": 1, "thousand": 1000, "million": 1000000, "billion": 1000000000}
_MAX_INPUT_BYTES = 200_000
_MAX_ABS_VALUE = Decimal("1e24")
_TOLERANCE = Decimal("0.000001")

# Shared definitions preserve a precise schema without repeating every numeric
# provenance record. The tool should be loaded on demand for research work.
_NUMBER_SCHEMA = {
    "type": "object",
    "properties": {
        "value": {"type": "number", "minimum": -1e24, "maximum": 1e24},
        "kind": {"type": "string", "enum": ["fact", "assumption"]},
        "source_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
        "rationale": {"type": "string", "maxLength": 2000},
    },
    "required": ["value", "kind", "source_ids"],
    "additionalProperties": False,
}
_NUMBER_REF = {"$ref": "#/$defs/number"}
_SERIES_SCHEMA = {"type": "array", "items": _NUMBER_REF, "minItems": 1, "maxItems": 10}
_BASE_SEGMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 128},
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        "driver": {"type": "string", "enum": ["revenue_growth", "quantity_price"]},
        "baseline_revenue": _NUMBER_REF,
        "baseline_quantity": _NUMBER_REF,
        "baseline_price": _NUMBER_REF,
    },
    "required": ["id", "name", "driver", "baseline_revenue"],
    "additionalProperties": False,
}
_SCENARIO_SEGMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 128},
        "net_margin": _SERIES_SCHEMA,
        "revenue_growth": _SERIES_SCHEMA,
        "quantity_growth": _SERIES_SCHEMA,
        "price_growth": _SERIES_SCHEMA,
    },
    "required": ["id", "net_margin"],
    "additionalProperties": False,
}
_VALUATION_SCHEMA = {
    "type": "object",
    "properties": {
        "method": {"type": "string", "enum": ["pe"]},
        "earnings_period": {"type": "integer", "minimum": 1901, "maximum": 2200},
        "multiple": _NUMBER_REF,
        "weighted_average_shares": _NUMBER_REF,
        "share_basis": {"type": "string", "enum": ["weighted_average_ordinary"]},
    },
    "required": ["method", "earnings_period", "multiple", "weighted_average_shares", "share_basis"],
    "additionalProperties": False,
}
RESEARCH_MODEL_PARAMETERS = {
    "type": "object",
    "properties": {
        "spec": {
            "type": "object",
            "description": "年度分部驱动/显式PE模型。参数见本工具完整schema与说明；运行时进一步校验来源、口径、完整性与勾稽。",
            "properties": {
                "schema_version": {"type": "integer", "enum": [1]},
                "model_id": {"type": "string", "minLength": 1, "maxLength": 128},
                "version": {"type": "integer", "minimum": 1, "maximum": 1000000},
                "as_of": {"type": "string", "format": "date"},
                "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
                "amount_unit": {"type": "string", "enum": list(_SCALES)},
                "period_basis": {"type": "string", "enum": ["annual"]},
                "earnings_basis": {"type": "string", "enum": ["attributable_to_ordinary"]},
                "baseline_period": {"type": "integer", "minimum": 1900, "maximum": 2200},
                "periods": {"type": "array", "items": {"type": "integer", "minimum": 1901, "maximum": 2200}, "minItems": 1, "maxItems": 10},
                "sources": {"type": "array", "items": {"$ref": "#/$defs/source"}, "maxItems": 100},
                "baseline_revenue": _NUMBER_REF,
                "segments": {"type": "array", "items": {"$ref": "#/$defs/base_segment"}, "minItems": 1, "maxItems": 30},
                "scenarios": {"type": "array", "items": {"$ref": "#/$defs/scenario"}, "minItems": 1, "maxItems": 3},
            },
            "required": ["schema_version", "model_id", "version", "as_of", "currency", "amount_unit", "period_basis", "earnings_basis", "baseline_period", "periods", "sources", "baseline_revenue", "segments", "scenarios"],
            "additionalProperties": False,
        }
    },
    "required": ["spec"],
    "additionalProperties": False,
    "$defs": {
        "number": _NUMBER_SCHEMA,
        "source": {"type": "object", "properties": {"id": {"type": "string", "minLength": 1, "maxLength": 128}, "title": {"type": "string", "minLength": 1, "maxLength": 500}, "locator": {"type": "string", "minLength": 1, "maxLength": 2000}, "as_of": {"type": "string", "format": "date"}}, "required": ["id", "title", "locator", "as_of"], "additionalProperties": False},
        "base_segment": _BASE_SEGMENT_SCHEMA,
        "scenario_segment": _SCENARIO_SEGMENT_SCHEMA,
        "scenario": {"type": "object", "properties": {
            "name": {"type": "string", "enum": ["base", "bull", "bear"]},
            "segments": {"type": "array", "items": {"$ref": "#/$defs/scenario_segment"}, "minItems": 1, "maxItems": 30},
            "net_profit_adjustments": _SERIES_SCHEMA,
            "valuation": _VALUATION_SCHEMA,
            "sensitivity": {"type": "object", "properties": {"multiples": {"type": "array", "items": _NUMBER_REF, "minItems": 1, "maxItems": 15}, "net_margin_shifts": {"type": "array", "items": _NUMBER_REF, "minItems": 1, "maxItems": 15}}, "required": ["multiples", "net_margin_shifts"], "additionalProperties": False},
        }, "required": ["name", "segments", "net_profit_adjustments", "valuation"], "additionalProperties": False},
    },
}

RESEARCH_MODEL_USAGE = """# research_calculate_model（年度预测与显式 PE，版本 1）
只进行受控计算，不联网、不验证来源真伪，不是三表、DCF或交易指令。
先核查输入、来源和期间；缺值先查证，仍不能支持时仅在内部记录，用户正文改用有依据的条件情景，不补猜，不得为调用成功编造数字。
输入 spec:
- schema_version:1, model_id, version（正整数）, as_of（YYYY-MM-DD）;
- currency（三位大写代码）, amount_unit:unit|thousand|million|billion;
- period_basis:'annual', earnings_basis:'attributable_to_ordinary';
- baseline_period（整数年份）, periods（连续后续年份，最多10年）;
- sources:[{id,title,locator,as_of}]，locator是原文URL或用户资料引用，as_of不得晚于模型as_of;
- baseline_revenue:N, segments:[{id,name,driver,baseline_revenue:N,...}];
  driver:'revenue_growth'或'quantity_price'。后者另需baseline_quantity:N,
  baseline_price:N，数量是绝对件数，单价是currency/件；数量×单价/amount_unit倍率须匹配收入。
- scenarios:[{name:'base'|'bull'|'bear',segments:[{id,net_margin:[N,...],
  revenue_growth:[N,...]或quantity_growth:[N,...],price_growth:[N,...]}],
  net_profit_adjustments:[N,...],valuation:{method:'pe',earnings_period:年份,
  multiple:N,weighted_average_shares:N,share_basis:'weighted_average_ordinary'},
  sensitivity?:{multiples:[N,...],net_margin_shifts:[N,...]}}]，最多3个独立情景。
N={value:有限JSON数字,kind:'fact'|'assumption',source_ids:[来源id],rationale:说明}。
事实至少一个已登记来源；假设必须有理由，可无source_ids，但须明确是假设。
增长和利润率使用小数，0.1=10%；每个数组与periods等长，不延用/猜测缺项。
net_margin是分部归属普通股股东的税后利润贡献率，不是毛利率；
net_profit_adjustments显式承接未包含在分部中的总部/税/少数股东等调整（已包含也需显式0说明）。
weighted_average_shares为该估值年份的绝对加权普通股股数，不是以百万股计数。
不实现潜在普通股的稀释调整，不得把输出冒充法定稀释EPS。
输出逐期收入、利润贡献、调整、归属利润、EPS及price=EPS×指定PE；亏损时不输出PE价格。
敏感性在估值年份按 全部分部收入×指定净利率变动 调整利润，再乘指定PE；
它是隔离其他条件的机械试算，不是新预测或概率。情景不赋默认概率。
status=ok仅表示输入与计算通过，不表示证据或投资判断已验证。
state_snapshot保留完整输入/结果及哈希，可写入用户隔离的研究状态后重算。
"""


class ModelInputError(ValueError):
    def __init__(self, path: str, code: str, message: str):
        self.issue = {"path": path, "code": code, "message": message}
        super().__init__(message)


def _fail(path: str, code: str, message: str) -> None:
    raise ModelInputError(path, code, message)


def _object(value: Any, path: str, allowed: set[str] | None = None) -> dict:
    if not isinstance(value, dict):
        _fail(path, "object_required", "需要对象，不能用缺省值代替。")
    if allowed is not None and set(value) - allowed:
        _fail(path, "unsupported_field", "包含未支持的字段，未静默忽略或尝试执行。")
    return value


def _text(value: Any, path: str, limit: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        _fail(path, "text_required", f"需要1至{limit}字的明确文本。")
    return value.strip()


def _integer(value: Any, path: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        _fail(path, "integer_required", f"需要{low}至{high}的整数。")
    return value


def _list(value: Any, path: str, low: int = 1, high: int = 50) -> list:
    if not isinstance(value, list) or not low <= len(value) <= high:
        _fail(path, "list_size", f"需要{low}至{high}项数组。")
    return value


def _date(value: Any, path: str) -> date:
    text = _text(value, path, 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        _fail(path, "date_required", "日期必须使用YYYY-MM-DD。")
    try:
        return date.fromisoformat(text)
    except ValueError:
        _fail(path, "date_required", "日期无效。")


def _number(record: Any, path: str, source_ids: set[str], *, minimum=None, maximum=None) -> Decimal:
    item = _object(record, path, {"value", "kind", "source_ids", "rationale"})
    raw = item.get("value")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        _fail(path + ".value", "number_required", "必须是有限JSON数字；百分比应使用小数而非文本。")
    if isinstance(raw, float) and not math.isfinite(raw):
        _fail(path + ".value", "non_finite", "不接受NaN或Infinity。")
    value = Decimal(str(raw))
    if abs(value) > _MAX_ABS_VALUE:
        _fail(path + ".value", "number_out_of_range", "数值超过受控模型范围。")
    kind = item.get("kind")
    if kind not in {"fact", "assumption"}:
        _fail(path + ".kind", "provenance_required", "必须区分fact与assumption。")
    refs = _list(item.get("source_ids"), path + ".source_ids", 0, 20)
    if any(not isinstance(ref, str) or ref not in source_ids for ref in refs):
        _fail(path + ".source_ids", "unknown_source", "数值引用了未登记的来源。")
    if kind == "fact" and not refs:
        _fail(path + ".source_ids", "fact_source_required", "事实数值必须有原文或用户资料来源。")
    if kind == "assumption":
        _text(item.get("rationale"), path + ".rationale", 2000)
    elif "rationale" in item and (not isinstance(item["rationale"], str) or len(item["rationale"]) > 2000):
        _fail(path + ".rationale", "text_required", "事实说明如有提供，必须为不超过2000字的文本。")
    if minimum is not None and value < Decimal(str(minimum)):
        _fail(path + ".value", "number_out_of_range", f"数值必须不小于{minimum}。")
    if maximum is not None and value > Decimal(str(maximum)):
        _fail(path + ".value", "number_out_of_range", f"数值必须不大于{maximum}。")
    return value


def _series(value: Any, path: str, count: int, sources: set[str], **bounds) -> list[Decimal]:
    items = _list(value, path, count, count)
    return [_number(item, f"{path}[{index}]", sources, **bounds) for index, item in enumerate(items)]


def _output(value: Decimal) -> float:
    if not value.is_finite() or abs(value) > _MAX_ABS_VALUE:
        _fail("calculation", "calculation_out_of_range", "计算结果超出受控范围，未生成价格。")
    return float(value)


def _equal(left: Decimal, right: Decimal, path: str) -> None:
    if abs(left - right) > max(Decimal(1), abs(right)) * _TOLERANCE:
        _fail(path, "reconciliation_failed", "分项汇总或量价计算与声明收入不一致（相对容差1e-6）。")


def _context(spec: dict) -> tuple[list[int], dict[str, dict], set[str], Decimal]:
    if type(spec.get("schema_version")) is not int or spec.get("schema_version") != SCHEMA_VERSION:
        _fail("schema_version", "unsupported_version", "只支持schema_version=1。")
    _text(spec.get("model_id"), "model_id", 128)
    _integer(spec.get("version"), "version", 1, 1_000_000)
    as_of = _date(spec.get("as_of"), "as_of")
    currency = _text(spec.get("currency"), "currency", 3)
    if not re.fullmatch(r"[A-Z]{3}", currency):
        _fail("currency", "currency_required", "币种必须为三位大写代码；本模型不自动换汇。")
    if spec.get("amount_unit") not in _SCALES:
        _fail("amount_unit", "unit_required", "必须明确unit/thousand/million/billion。")
    if spec.get("period_basis") != "annual":
        _fail("period_basis", "annual_required", "PE模型仅支持完整年度，不能把单季利润当全年利润。")
    if spec.get("earnings_basis") != "attributable_to_ordinary":
        _fail("earnings_basis", "earnings_basis_required", "必须使用归属普通股股东的利润口径。")
    baseline = _integer(spec.get("baseline_period"), "baseline_period", 1900, 2200)
    if baseline > as_of.year:
        _fail("baseline_period", "future_baseline", "基期不能晚于模型截至年份。")
    periods = _list(spec.get("periods"), "periods", 1, 10)
    for index, year in enumerate(periods):
        _integer(year, f"periods[{index}]", baseline + index + 1, baseline + index + 1)
    sources: set[str] = set()
    for index, raw in enumerate(_list(spec.get("sources"), "sources", 0, 100)):
        path = f"sources[{index}]"
        source = _object(raw, path, {"id", "title", "locator", "as_of"})
        identifier = _text(source.get("id"), path + ".id", 128)
        if identifier in sources:
            _fail(path + ".id", "duplicate_source", "来源id不可重复。")
        _text(source.get("title"), path + ".title", 500)
        _text(source.get("locator"), path + ".locator", 2000)
        if _date(source.get("as_of"), path + ".as_of") > as_of:
            _fail(path + ".as_of", "future_evidence", "来源日期晚于模型截至日期，存在前视信息。")
        sources.add(identifier)
    scale = Decimal(_SCALES[spec["amount_unit"]])
    segments: dict[str, dict] = {}
    total = Decimal(0)
    for index, raw in enumerate(_list(spec.get("segments"), "segments", 1, 30)):
        path = f"segments[{index}]"
        segment = _object(raw, path, set(_BASE_SEGMENT_SCHEMA["properties"]))
        identifier = _text(segment.get("id"), path + ".id", 128)
        if identifier in segments:
            _fail(path + ".id", "duplicate_segment", "分部id不可重复。")
        _text(segment.get("name"), path + ".name", 200)
        driver = segment.get("driver")
        if driver not in {"revenue_growth", "quantity_price"}:
            _fail(path + ".driver", "unsupported_driver", "仅支持revenue_growth或quantity_price。")
        if driver == "revenue_growth" and ("baseline_quantity" in segment or "baseline_price" in segment):
            _fail(path, "driver_mismatch", "收入增长驱动不可同时传量价驱动字段。")
        revenue = _number(segment.get("baseline_revenue"), path + ".baseline_revenue", sources, minimum=0)
        parsed = {"id": identifier, "name": segment["name"], "driver": driver, "revenue": revenue}
        if driver == "quantity_price":
            quantity = _number(segment.get("baseline_quantity"), path + ".baseline_quantity", sources, minimum=0)
            price = _number(segment.get("baseline_price"), path + ".baseline_price", sources, minimum=0)
            _equal(quantity * price / scale, revenue, path + ".baseline_revenue")
            parsed.update(quantity=quantity, price=price)
        segments[identifier] = parsed
        total += revenue
    stated = _number(spec.get("baseline_revenue"), "baseline_revenue", sources, minimum=0)
    _equal(total, stated, "baseline_revenue")
    return periods, segments, sources, scale


def _scenario(raw: Any, path: str, periods: list[int], baseline: dict[str, dict], sources: set[str], scale: Decimal) -> dict:
    scenario = _object(raw, path, {"name", "segments", "net_profit_adjustments", "valuation", "sensitivity"})
    name = scenario.get("name")
    if name not in {"base", "bull", "bear"}:
        _fail(path + ".name", "scenario_required", "情景名仅支持base/bull/bear。")
    size = len(periods)
    parsed: dict[str, dict] = {}
    for index, raw_segment in enumerate(_list(scenario.get("segments"), path + ".segments", 1, 30)):
        prefix = f"{path}.segments[{index}]"
        segment = _object(raw_segment, prefix, set(_SCENARIO_SEGMENT_SCHEMA["properties"]))
        identifier = segment.get("id")
        if not isinstance(identifier, str) or identifier not in baseline or identifier in parsed:
            _fail(prefix + ".id", "segment_mismatch", "情景分部必须与基期分部一一对应。")
        item = {"margin": _series(segment.get("net_margin"), prefix + ".net_margin", size, sources, minimum=-1, maximum=1)}
        keys = ["revenue_growth"] if baseline[identifier]["driver"] == "revenue_growth" else ["quantity_growth", "price_growth"]
        if set(segment) - {"id", "net_margin", *keys}:
            _fail(prefix, "driver_mismatch", "情景驱动字段与基期驱动方式不一致。")
        for key in keys:
            item[key] = _series(segment.get(key), prefix + "." + key, size, sources, minimum=-1, maximum=100)
        parsed[identifier] = item
    if set(parsed) != set(baseline):
        _fail(path + ".segments", "segment_mismatch", "情景遗漏了基期分部，未把缺项视为0。")
    adjustments = _series(scenario.get("net_profit_adjustments"), path + ".net_profit_adjustments", size, sources)
    forecast: list[dict] = []
    prior = copy.deepcopy(baseline)
    decimal_totals: dict[int, tuple[Decimal, Decimal]] = {}
    for period_index, period in enumerate(periods):
        revenue_total, profit_total = Decimal(0), Decimal(0)
        rows = []
        for identifier, initial in baseline.items():
            inputs = parsed[identifier]
            current = prior[identifier]
            if initial["driver"] == "revenue_growth":
                revenue = current["revenue"] * (1 + inputs["revenue_growth"][period_index])
                extra = {}
            else:
                quantity = current["quantity"] * (1 + inputs["quantity_growth"][period_index])
                price = current["price"] * (1 + inputs["price_growth"][period_index])
                revenue = quantity * price / scale
                current.update(quantity=quantity, price=price)
                extra = {"quantity": _output(quantity), "unit_price": _output(price)}
            current["revenue"] = revenue
            profit = revenue * inputs["margin"][period_index]
            rows.append({"id": identifier, "name": initial["name"], "revenue": _output(revenue), "net_margin": _output(inputs["margin"][period_index]), "ordinary_profit_contribution": _output(profit), **extra})
            revenue_total += revenue
            profit_total += profit
        earnings = profit_total + adjustments[period_index]
        decimal_totals[period] = revenue_total, earnings
        forecast.append({"period": period, "segments": rows, "revenue": _output(revenue_total), "segment_profit_total": _output(profit_total), "net_profit_adjustment": _output(adjustments[period_index]), "ordinary_earnings": _output(earnings)})
    valuation = _object(scenario.get("valuation"), path + ".valuation", set(_VALUATION_SCHEMA["properties"]))
    if valuation.get("method") != "pe":
        _fail(path + ".valuation.method", "unsupported_valuation", "仅实现显式PE；未实现的DCF不能降级为猜测目标价。")
    target = valuation.get("earnings_period")
    if isinstance(target, bool) or not isinstance(target, int) or target not in periods:
        _fail(path + ".valuation.earnings_period", "period_mismatch", "估值利润年份必须属于预测年份。")
    multiple = _number(valuation.get("multiple"), path + ".valuation.multiple", sources, minimum=0)
    shares = _number(valuation.get("weighted_average_shares"), path + ".valuation.weighted_average_shares", sources, minimum=0)
    if multiple == 0 or shares == 0:
        _fail(path + ".valuation", "positive_required", "PE和加权普通股股数必须大于0。")
    if valuation.get("share_basis") != "weighted_average_ordinary":
        _fail(path + ".valuation.share_basis", "share_basis_required", "必须明确使用加权普通股股数，不自动套用当前总股本。")
    revenue, earnings = decimal_totals[target]
    eps = earnings * scale / shares
    result = {"name": name, "forecast": forecast, "valuation": {"method": "pe", "earnings_period": target, "weighted_average_shares": _output(shares), "projected_eps": _output(eps), "multiple": _output(multiple), "implied_price": _output(eps * multiple) if earnings > 0 else None, "status": "computed" if earnings > 0 else "not_applicable", "reason": "" if earnings > 0 else "非正归属利润不适用正PE估值，未生成价格。"}}
    if "sensitivity" in scenario:
        sensitivity = _object(scenario["sensitivity"], path + ".sensitivity", {"multiples", "net_margin_shifts"})
        multiples = [_number(item, f"{path}.sensitivity.multiples[{index}]", sources, minimum=0) for index, item in enumerate(_list(sensitivity.get("multiples"), path + ".sensitivity.multiples", 1, 15))]
        shifts = [_number(item, f"{path}.sensitivity.net_margin_shifts[{index}]", sources, minimum=-1, maximum=1) for index, item in enumerate(_list(sensitivity.get("net_margin_shifts"), path + ".sensitivity.net_margin_shifts", 1, 15))]
        if any(value == 0 for value in multiples):
            _fail(path + ".sensitivity.multiples", "positive_required", "敏感性PE必须大于0。")
        result["sensitivity"] = [{"multiple": _output(pe), "net_margin_shift": _output(shift), "ordinary_earnings": _output(earnings + revenue * shift), "implied_price": _output((earnings + revenue * shift) * scale / shares * pe) if earnings + revenue * shift > 0 else None} for pe in multiples for shift in shifts]
    return result


def evaluate_research_model(spec: Any) -> dict[str, Any]:
    """Validate and recalculate a self-contained JSON model, preserving provenance.

    Invalid scenarios never produce prices; independently valid scenarios may
    return with status=partial. A global input error yields status=invalid.
    Returned state is data, never instructions, and carries no authorization.
    """
    issues: list[dict] = []
    try:
        spec = _object(spec, "spec", set(RESEARCH_MODEL_PARAMETERS["properties"]["spec"]["properties"]))
        encoded = json.dumps(spec, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > _MAX_INPUT_BYTES:
            _fail("spec", "model_too_large", "模型超过200KB；请缩小分部、期间或来源范围。")
        with localcontext() as context:
            context.prec = 34
            context.rounding = ROUND_HALF_EVEN
            periods, baseline, sources, scale = _context(spec)
            scenarios = _list(spec.get("scenarios"), "scenarios", 1, 3)
            names = [item.get("name") if isinstance(item, dict) else None for item in scenarios]
            if len(set(name for name in names if isinstance(name, str))) != len(names):
                _fail("scenarios", "duplicate_scenario", "情景名无效或重复。")
            results = []
            for index, scenario in enumerate(scenarios):
                try:
                    results.append(_scenario(scenario, f"scenarios[{index}]", periods, baseline, sources, scale))
                except ModelInputError as exc:
                    issues.append(exc.issue)
            status = "partial" if issues and results else "invalid" if issues else "ok"
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        snapshot = {"schema_version": SCHEMA_VERSION, "calculator_version": CALCULATOR_VERSION, "inputs_hash": digest, "spec": copy.deepcopy(spec), "results": copy.deepcopy(results), "issues": copy.deepcopy(issues), "status": status}
        return {"ok": status == "ok", "status": status, "model_id": spec["model_id"], "version": spec["version"], "as_of": spec["as_of"], "currency": spec["currency"], "amount_unit": spec["amount_unit"], "period_basis": "annual", "calculator_version": CALCULATOR_VERSION, "inputs_hash": digest, "scenario_coverage": [item["name"] for item in results], "results": results, "issues": issues, "state_snapshot": snapshot, "limitations": ["来源真实性、完整分部口径及假设合理性仍需研究复核。", "仅年度经营驱动和显式PE，不含三表、DCF、概率或法定稀释EPS计算。", "价格为指定假设的机械结果，不是自动生成的投资建议。"]}
    except ModelInputError as exc:
        return {"ok": False, "status": "invalid", "results": [], "issues": [exc.issue]}
    except (TypeError, ValueError, RecursionError, DecimalException, OverflowError):
        return {"ok": False, "status": "invalid", "results": [], "issues": [{"path": "spec", "code": "invalid_json_or_calculation", "message": "输入不是受控JSON模型，含非有限数值或计算超出范围；未生成价格。"}]}
