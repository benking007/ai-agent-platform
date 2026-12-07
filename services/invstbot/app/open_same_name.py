"""把已经核对过字段的同名路径，从 fin_data_query 改到开放库。

只处理这一张路由表。参数对不上、或样本里没有调用方要的列，返回 None，
调用方继续走 fin-data。小数不在这里转成 float。
"""
from __future__ import annotations

from typing import Any

from .open_financedb import OpenFinanceDbClient
from .open_masterdata import fetch_point, same_decimal_text

_METAL_PREFIXES = ("XAU", "XAG", "XPT", "XPD")
_COMMON = frozenset({"fields", "limit"})
_DAY = ("trade_date",)
_START = ("start_date",)
_END = ("end_date",)


class _Route:
    def __init__(
        self,
        dataset_id: str,
        *,
        allowed: frozenset[str],
        code_param: str | None = "ts_code",
        day: tuple[str, ...] = _DAY,
        start: tuple[str, ...] = _START,
        end: tuple[str, ...] = _END,
        filters: tuple[tuple[str, str], ...] = (),
        metal_guard: bool = False,
    ) -> None:
        self.dataset_id = dataset_id
        self.allowed = allowed | _COMMON
        self.code_param = code_param
        self.day = day
        self.start = start
        self.end = end
        self.filters = filters
        self.metal_guard = metal_guard


def _names(*items: str) -> frozenset[str]:
    return frozenset(item for item in items if item)


def _trade(dataset_id: str, **kwargs: Any) -> _Route:
    extra = kwargs.pop("extra", ())
    return _Route(dataset_id, allowed=_names("ts_code", "trade_date", "start_date", "end_date", *extra), **kwargs)


def _month(dataset_id: str) -> _Route:
    return _Route(
        dataset_id,
        allowed=_names("m", "start_m", "end_m"),
        code_param=None,
        day=("m",),
        start=("start_m",),
        end=("end_m",),
    )


ROUTES: dict[str, _Route] = {
    "/api/v1/findata/flow/margin": _Route(
        "margin",
        allowed=_names("trade_date", "start_date", "end_date", "exchange_id"),
        code_param=None,
        filters=(("exchange_id", "exchange_id"),),
    ),
    "/api/v1/findata/flow/margin-detail": _trade("margin_detail"),
    "/api/v1/findata/flow/margin-secs": _trade(
        "margin_secs", extra=("exchange",), filters=(("exchange", "exchange"),)
    ),
    "/api/v1/findata/stock/limit/price": _trade(
        "stk_limit", extra=("exchange",), filters=(("exchange", "exchange"),)
    ),
    "/api/v1/findata/stock/limit/list": _trade(
        "limit_list_d", extra=("limit_type",), filters=(("limit_type", "limit"),)
    ),
    "/api/v1/findata/stock/limit/step": _trade(
        "limit_step", extra=("nums",), filters=(("nums", "nums"),)
    ),
    "/api/v1/findata/stock/limit/cpt": _trade("limit_cpt_list"),
    "/api/v1/findata/stock/limit/ths": _trade(
        "limit_list_ths",
        extra=("limit_type", "market"),
        filters=(("limit_type", "limit_type"), ("market", "market_type")),
    ),
    "/api/v1/findata/stock/cyq/chips": _trade("cyq_chips"),
    "/api/v1/findata/stock/cyq/perf": _trade("cyq_perf"),
    "/api/v1/findata/cb/basic": _Route(
        "cb_basic",
        allowed=_names("ts_code", "list_date", "start_date", "end_date"),
        day=("list_date",),
    ),
    "/api/v1/findata/cb/issue": _Route(
        "cb_issue",
        allowed=_names("ts_code", "ann_date", "start_date", "end_date"),
        day=("ann_date",),
    ),
    "/api/v1/findata/cb/call": _Route(
        "cb_call",
        allowed=_names("ts_code", "ann_date", "start_date", "end_date"),
        day=("ann_date",),
    ),
    "/api/v1/findata/cb/price-chg": _Route(
        "cb_price_chg", allowed=_names("ts_code")
    ),
    "/api/v1/findata/cb/daily": _trade("cb_daily"),
    "/api/v1/findata/cb/factor": _trade("cb_factor_pro"),
    "/api/v1/findata/fut/basic": _Route(
        "fut_basic",
        allowed=_names("ts_code", "exchange", "fut_code", "list_date", "start_date", "end_date"),
        day=("list_date",),
        filters=(("exchange", "exchange"), ("fut_code", "fut_code")),
    ),
    "/api/v1/findata/fut/daily": _trade("fut_daily"),
    "/api/v1/findata/fut/limit": _trade(
        "ft_limit",
        extra=("cont", "exchange"),
        filters=(("cont", "cont"), ("exchange", "exchange")),
    ),
    "/api/v1/findata/fut/mapping": _trade("fut_mapping"),
    "/api/v1/findata/fut/wsr": _Route(
        "fut_wsr",
        allowed=_names("trade_date", "start_date", "end_date", "symbol", "exchange"),
        code_param=None,
        filters=(("symbol", "symbol"), ("exchange", "exchange")),
    ),
    "/api/v1/findata/fut/holding": _Route(
        "fut_holding",
        allowed=_names("trade_date", "start_date", "end_date", "symbol", "exchange"),
        code_param="symbol",
        filters=(("exchange", "exchange"),),
    ),
    "/api/v1/findata/fut/settle": _trade(
        "fut_settle", extra=("exchange",), filters=(("exchange", "exchange"),)
    ),
    "/api/v1/findata/opt/basic": _Route(
        "opt_basic",
        allowed=_names("ts_code", "exchange", "call_put", "opt_code", "list_date", "start_date", "end_date"),
        day=("list_date",),
        filters=(
            ("exchange", "exchange"),
            ("call_put", "call_put"),
            ("opt_code", "opt_code"),
        ),
    ),
    "/api/v1/findata/fx/basic": _Route(
        "fx_obasic",
        allowed=_names("ts_code", "classify", "exchange"),
        code_param="ts_code",
        filters=(("classify", "classify"), ("exchange", "exchange")),
        metal_guard=True,
    ),
    "/api/v1/findata/fx/daily": _trade(
        "fx_daily", extra=("exchange",), filters=(("exchange", "exchange"),), metal_guard=True
    ),
    "/api/v1/findata/macro/gdp": _Route(
        "cn_gdp",
        allowed=_names("q", "start_q", "end_q"),
        code_param=None,
        day=("q",),
        start=("start_q",),
        end=("end_q",),
    ),
    "/api/v1/findata/macro/m": _month("cn_m"),
    "/api/v1/findata/macro/sf": _month("sf_month"),
    "/api/v1/findata/raw/cn_cpi": _month("cn_cpi"),
    "/api/v1/findata/raw/cn_ppi": _month("cn_ppi"),
}


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _first(params: dict[str, Any], names: tuple[str, ...]) -> str | None:
    for name in names:
        text = _text(params.get(name))
        if text:
            return text
    return None


def _limit(value: Any) -> int | None:
    if value is None or value == "":
        return 20
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _is_metal(code: str, classify: Any) -> bool:
    head = code.upper().split(".", 1)[0]
    if head.startswith(_METAL_PREFIXES):
        return True
    return _text(classify).upper() == "METAL"


def _row_matches(row: dict[str, Any], filters: tuple[tuple[str, str], ...], params: dict[str, Any]) -> bool:
    for param, field in filters:
        wanted = _text(params.get(param))
        if not wanted:
            continue
        actual = row.get(field)
        tokens = [part.strip() for part in wanted.split(",") if part.strip()]
        if not any(
            same_decimal_text(actual, token) or _text(actual) == token for token in tokens
        ):
            return False
    return True


def open_read_or_none(
    path: str,
    params: dict[str, Any] | None,
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any] | None:
    """读一条已核对的路径。返回 None 表示这次仍走 fin-data。"""
    route = ROUTES.get(path)
    if route is None or not isinstance(params, dict):
        return None
    if any(key not in route.allowed for key in params):
        return None
    code = _first(params, (route.code_param,)) if route.code_param else ""
    if route.metal_guard and _is_metal(code or "", params.get("classify")):
        return None
    limit = _limit(params.get("limit"))
    if limit is None:
        return None
    fields = params.get("fields")
    if fields is not None and not isinstance(fields, str):
        return None
    start = _first(params, route.start) or _first(params, route.day)
    end = _first(params, route.end) or _first(params, route.day)
    match = None
    if any(_text(params.get(param)) for param, _field in route.filters):
        match = lambda row, _filters=route.filters, _params=params: _row_matches(row, _filters, _params)
    ignored = {
        key: "不是开放库查询参数，已按行字段过滤或改成 start/end"
        for key in params
        if key not in {"fields", "limit", route.code_param}
    }
    return fetch_point(
        route.dataset_id,
        code=code or None,
        start=start,
        end=end,
        fields=fields,
        limit=limit,
        client=client,
        ignored=ignored or None,
        match=match,
    )
