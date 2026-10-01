"""ScreenSpecV1 的批量 A 股执行器。

本模块只消费 JSON 契约，不依赖也不导入 myfund。历史/日频谓词读取 fin-data
规范表；实时谓词逐条复用 ``services.realtime_conditions`` 的单条件执行器，
再在本地完成 AND/OR 组合。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from core._timeutil import BJ_TZ
from core.db_config import is_mysql
from core.db_connection import get_connection
from core.symbol_utils import SymbolError, normalize_symbol

ScreenKind = Literal["screen_only", "screen_then_analyze", "screen_then_aggregate"]
ScreenLogic = Literal["AND", "OR"]
PredicateOp = Literal[
    "gt",
    "gte",
    "lt",
    "lte",
    "eq",
    "ne",
    "between",
    "crosses_above",
    "crosses_below",
]
PredicateWindow = Literal[
    "realtime",
    "1d",
    "5d",
    "10d",
    "14d",
    "20d",
    "21d",
    "30d",
    "60d",
    "120d",
    "250d",
    "latest_quarter",
    "ttm",
    "3y",
    "5y",
]
PredicateUnit = Literal[
    "boolean",
    "count",
    "percent",
    "percentage_point",
    "percentile",
    "ratio",
    "score",
    "yuan",
    "wan_yuan",
]
UniverseMode = Literal[
    # 对外简化契约。
    "all",
    "watchlist",
    "selfstock",
    "symbols",
    # C1 当前 TaskUniverse 编译产物的兼容值。
    "screening",
    "snapshot",
    "dynamic",
]

MAX_SCREEN_PREDICATES = 32
MAX_SCREEN_LIMIT = 5_000
MAX_UNIVERSE_SYMBOLS = 5_000

_CMP = frozenset({"gt", "gte", "lt", "lte", "eq", "ne", "between"})
_CROSS_CMP = frozenset({*_CMP, "crosses_above", "crosses_below"})


@dataclass(frozen=True)
class FieldRegistration:
    source: Literal[
        "kline_local",
        "financial",
        "factor_library",
        "moneyflow",
        "realtime_conditions",
    ]
    ops: frozenset[str]
    windows: frozenset[str]
    units: frozenset[str]


# 跨服务不得 import myfund；这里是 C1 注册表的 fin-data 契约镜像。
PREDICATE_FIELD_REGISTRY: dict[str, FieldRegistration] = {
    "amplitude_5d": FieldRegistration(
        "kline_local", _CMP, frozenset({"5d"}), frozenset({"percent"})
    ),
    "close": FieldRegistration(
        "kline_local", _CROSS_CMP, frozenset({"1d"}), frozenset({"yuan"})
    ),
    "close_vs_ema": FieldRegistration(
        "factor_library",
        _CROSS_CMP,
        frozenset({"21d"}),
        frozenset({"ratio"}),
    ),
    "close_vs_high": FieldRegistration(
        "kline_local", _CROSS_CMP, frozenset({"20d"}), frozenset({"ratio"})
    ),
    "close_vs_ma": FieldRegistration(
        "factor_library",
        _CROSS_CMP,
        frozenset({"20d", "60d", "120d", "250d"}),
        frozenset({"ratio"}),
    ),
    "consecutive_up_days": FieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"5d", "10d", "20d", "30d"}),
        frozenset({"count"}),
    ),
    "drawdown": FieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"20d", "60d", "120d", "250d", "3y", "5y"}),
        frozenset({"percent", "ratio"}),
    ),
    "free_cash_flow": FieldRegistration(
        "financial", _CMP, frozenset({"ttm"}), frozenset({"yuan", "wan_yuan"})
    ),
    "is_multi_ma_bullish": FieldRegistration(
        "factor_library",
        frozenset({"eq", "ne"}),
        frozenset({"60d", "120d", "250d"}),
        frozenset({"boolean"}),
    ),
    "ma5_vs_ma60": FieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"60d"}),
        frozenset({"percent"}),
    ),
    "ma_slope": FieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"60d"}),
        frozenset({"percent"}),
    ),
    "main_net_inflow": FieldRegistration(
        "moneyflow",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"yuan", "wan_yuan"}),
    ),
    "main_net_inflow_pct": FieldRegistration(
        "moneyflow",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"percent"}),
    ),
    "netprofit_growth_yoy": FieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "pe_percentile": FieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"3y", "5y"}),
        frozenset({"percentile"}),
    ),
    "pe_ttm": FieldRegistration(
        "financial", _CMP, frozenset({"ttm"}), frozenset({"ratio"})
    ),
    "price_change_pct": FieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d", "30d", "60d"}),
        frozenset({"percent"}),
    ),
    "profit_growth_acceleration": FieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter"}),
        frozenset({"percentage_point"}),
    ),
    "realtime_price_change_pct": FieldRegistration(
        "realtime_conditions",
        _CMP,
        frozenset({"realtime"}),
        frozenset({"percent"}),
    ),
    "realtime_volume_ratio": FieldRegistration(
        "realtime_conditions",
        _CMP,
        frozenset({"realtime"}),
        frozenset({"ratio"}),
    ),
    "revenue_growth_acceleration": FieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter"}),
        frozenset({"percentage_point"}),
    ),
    "revenue_growth_yoy": FieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "roe": FieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "rsi": FieldRegistration(
        "factor_library", _CMP, frozenset({"14d"}), frozenset({"score"})
    ),
    "turnover_rate": FieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"percent"}),
    ),
    "volume_ratio": FieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"5d", "10d", "20d", "30d", "60d"}),
        frozenset({"ratio"}),
    ),
}


class ScreenUniverseV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: UniverseMode
    symbols: list[str] = Field(default_factory=list, max_length=MAX_UNIVERSE_SYMBOLS)
    asset_type: str | None = Field(default=None, max_length=32)
    ref: str | None = Field(default=None, max_length=128)
    watchlist_id: int | None = Field(default=None, ge=1)
    filters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("symbols")
    @classmethod
    def normalize_symbols(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for raw in value:
            item = str(raw or "").strip()
            if not item:
                raise ValueError("symbols 不允许空字符串")
            if len(item) > 32:
                raise ValueError("symbols 单项长度不能超过 32")
            if item not in normalized:
                normalized.append(item)
        return normalized

    @model_validator(mode="after")
    def validate_scope(self):
        asset_type = str(self.asset_type or "stock").strip().lower()
        if asset_type not in {"stock", "a", "a_stock", "ashare"}:
            raise ValueError("screen/execute 当前仅支持 A 股 stock universe")
        market = str(self.filters.get("market") or "A").strip().upper()
        if market not in {"A", "CN", "ASHARE", "A_SHARE"}:
            raise ValueError("universe.filters.market 仅支持 A 股")
        if self.mode in {"symbols", "snapshot"} and not self.symbols:
            raise ValueError(f"universe.mode={self.mode} 时 symbols 不能为空")
        return self


class ScreenPredicateV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_id: str = Field(min_length=1, max_length=64)
    op: PredicateOp
    window: PredicateWindow | None = None
    unit: PredicateUnit | None = None
    value: Any
    missing: Literal["drop", "flag"] = "drop"

    @field_validator("field_id")
    @classmethod
    def normalize_field_id(cls, value: str) -> str:
        return value.strip().lower()

    @model_validator(mode="after")
    def validate_registered_capability(self):
        registration = PREDICATE_FIELD_REGISTRY.get(self.field_id)
        if registration is None:
            raise ValueError(f"未注册 field_id: {self.field_id}")
        if self.op not in registration.ops:
            raise ValueError(f"field_id={self.field_id} 不支持 op={self.op}")
        if self.window is None:
            if len(registration.windows) != 1:
                raise ValueError(f"field_id={self.field_id} 必须显式提供 window")
            self.window = next(iter(registration.windows))  # type: ignore[assignment]
        if self.window not in registration.windows:
            raise ValueError(f"field_id={self.field_id} 不支持 window={self.window}")
        if self.unit is None:
            if len(registration.units) != 1:
                raise ValueError(f"field_id={self.field_id} 必须显式提供 unit")
            self.unit = next(iter(registration.units))  # type: ignore[assignment]
        if self.unit not in registration.units:
            raise ValueError(f"field_id={self.field_id} 不支持 unit={self.unit}")
        if self.op == "between":
            if (
                not isinstance(self.value, Sequence)
                or isinstance(self.value, (str, bytes, bytearray))
                or len(self.value) != 2
            ):
                raise ValueError("op=between 时 value 必须是两个边界值")
            for boundary in self.value:
                _validate_number(boundary, "between 边界")
        elif self.unit == "boolean":
            if not isinstance(self.value, bool):
                raise ValueError("unit=boolean 时 value 必须是布尔值")
        else:
            _validate_number(self.value, "value")
        return self


class ScreenSortV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_id: str = Field(min_length=1, max_length=64)
    direction: Literal["asc", "desc"] = "desc"

    @field_validator("field_id")
    @classmethod
    def validate_field(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in PREDICATE_FIELD_REGISTRY:
            raise ValueError(f"排序 field_id 未注册: {normalized}")
        return normalized


PositiveStrictInt = Annotated[StrictInt, Field(ge=1, le=MAX_SCREEN_LIMIT)]


class ScreenSpecV1(BaseModel):
    """与 myfund C1 等价、由 fin-data 独立维护的输入模型。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: StrictInt = 1
    stage: Literal["screen"] = "screen"
    kind: ScreenKind
    universe: ScreenUniverseV1
    as_of: date
    logic: ScreenLogic
    predicates: list[ScreenPredicateV1] = Field(
        min_length=1, max_length=MAX_SCREEN_PREDICATES
    )
    sort: ScreenSortV1 | None = None
    limit: PositiveStrictInt = 100
    scope: Literal["A"] = "A"

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("schema_version 仅支持 1")
        return value

    @field_validator("as_of", mode="before")
    @classmethod
    def validate_as_of_format(cls, value: Any) -> Any:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        text = str(value or "")
        if (
            len(text) != 10
            or text[4] != "-"
            or text[7] != "-"
            or not text.replace("-", "").isdigit()
        ):
            raise ValueError("as_of 必须是 YYYY-MM-DD")
        return value


def _validate_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是有限数字")  # noqa: TRY004
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数字")
    return number


class ScreenExecutionError(ValueError):
    def __init__(self, payload: Mapping[str, Any], status_code: int = 422) -> None:
        self.payload = dict(payload)
        self.status_code = status_code
        super().__init__(str(self.payload.get("message") or self.payload))


class ScreenStoreError(RuntimeError):
    """规范只读存储不可用。"""


def _iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip().replace("/", "-")
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    digits = "".join(char for char in text if char.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _year_window_start(as_of: str, years: int) -> str:
    current = date.fromisoformat(as_of)
    try:
        return current.replace(year=current.year - years).isoformat()
    except ValueError:
        # 2 月 29 日向前按自然年对齐到 2 月 28 日。
        return current.replace(year=current.year - years, day=28).isoformat()


@dataclass(frozen=True)
class UniverseResolution:
    instruments: list[dict[str, Any]]
    unresolved: list[str]


@dataclass(frozen=True)
class PePercentileWindowData:
    values: dict[str, float]
    start_date: str
    end_date: str
    expected_trade_days: int
    available_trade_days: int
    complete: bool
    reason: str | None = None

    def receipt(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "start_date": self.start_date,
            "end_date": self.end_date,
            "expected_trade_days": self.expected_trade_days,
            "available_trade_days": self.available_trade_days,
            "complete_series": len(self.values),
            "complete": self.complete,
        }
        if self.reason:
            payload["reason"] = self.reason
        return payload


class ScreenDataStore:
    """基于 fin-data 规范表的只读查询层；db_path 仅用于测试隔离。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path

    def _connect(self):
        if self.db_path is not None or not is_mysql():
            return get_connection(db_path=self.db_path)
        return get_connection(read_timeout=180)

    def _fetchall(
        self, sql: str, params: Sequence[Any] = (), *, label: str
    ) -> list[dict[str, Any]]:
        try:
            conn = self._connect()
        except Exception as exc:
            raise ScreenStoreError(f"{label} 连接失败: {exc}") from exc
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [dict(row) if not isinstance(row, dict) else row for row in rows]
        except Exception as exc:
            raise ScreenStoreError(f"{label} 查询失败: {exc}") from exc
        finally:
            conn.close()

    def _first_date(self, candidates: Sequence[tuple[str, Sequence[Any], str]]) -> str:
        failures: list[str] = []
        for sql, params, label in candidates:
            try:
                rows = self._fetchall(sql, params, label=label)
            except ScreenStoreError as exc:
                failures.append(str(exc))
                continue
            normalized = _iso_date(rows[0].get("trade_date")) if rows else None
            if normalized:
                return normalized
        if len(failures) == len(candidates):
            raise ScreenStoreError("; ".join(failures))
        raise ScreenExecutionError(
            {
                "error": "as_of_unresolvable",
                "message": "请求日期之前没有可用的 A 股交易日",
                "resolved_as_of": None,
                "results": [],
                "empty_reason": "as_of_unresolvable",
            }
        )

    def normalize_as_of(self, requested: date) -> str:
        iso = requested.isoformat()
        compact = iso.replace("-", "")
        calendar_as_of = self._first_date(
            (
                (
                    (
                        "SELECT MAX(trade_date) AS trade_date "
                        "FROM core_trade_calendar "
                        "WHERE market IN ('SH','SZ') AND is_trade_day = 1 "
                        "AND trade_date <= ?"
                    ),
                    (iso,),
                    "core_trade_calendar",
                ),
                (
                    (
                        "SELECT MAX(cal_date) AS trade_date FROM tushare_trade_cal "
                        "WHERE is_open = 1 AND cal_date <= ?"
                    ),
                    (compact,),
                    "tushare_trade_cal",
                ),
                (
                    (
                        "SELECT MAX(trade_date) AS trade_date "
                        "FROM market_daily_kline WHERE trade_date <= ?"
                    ),
                    (iso,),
                    "market_daily_kline",
                ),
            )
        )
        try:
            return self._first_date(
                (
                    (
                        (
                            "SELECT MAX(trade_date) AS trade_date "
                            "FROM market_daily_kline WHERE trade_date <= ?"
                        ),
                        (calendar_as_of,),
                        "market_daily_kline",
                    ),
                )
            )
        except ScreenExecutionError as exc:
            raise ScreenExecutionError(
                {
                    "error": "as_of_data_unavailable",
                    "message": "归一后的交易日之前没有可用的 A 股日线数据",
                    "as_of": calendar_as_of,
                    "resolved_as_of": None,
                    "results": [],
                    "empty_reason": "as_of_data_unavailable",
                }
            ) from exc

    def resolve_universe(
        self, universe: ScreenUniverseV1, as_of: str
    ) -> UniverseResolution:
        if universe.mode in {"watchlist", "selfstock", "dynamic"}:
            raise ScreenExecutionError(
                {
                    "error": "universe_resolution_failed",
                    "message": (
                        f"universe.mode={universe.mode} 需要调用方先解析为 symbols；"
                        "fin-data 不持有 myfund 自选股"
                    ),
                    "as_of": as_of,
                    "resolved_as_of": as_of,
                    "results": [],
                    "empty_reason": "universe_unresolved",
                }
            )

        requested_symbols: list[str] = []
        invalid: list[str] = []
        explicit = universe.mode in {"symbols", "snapshot"} or bool(universe.symbols)
        if explicit:
            for raw in universe.symbols:
                try:
                    symbol = normalize_symbol(raw)
                except SymbolError:
                    invalid.append(raw)
                    continue
                if symbol.rsplit(".", 1)[-1] not in {"SH", "SZ", "BJ"}:
                    invalid.append(raw)
                    continue
                if symbol not in requested_symbols:
                    requested_symbols.append(symbol)

        clauses = [
            "market IN ('SH','SZ','BJ')",
            "(is_index = 0 OR is_index IS NULL)",
            "(list_status IS NULL OR list_status = '' OR list_status = 'L')",
            "(list_date IS NULL OR list_date <= ?)",
            "(delist_date IS NULL OR delist_date > ?)",
        ]
        params: list[Any] = [as_of, as_of]
        if explicit:
            if not requested_symbols:
                raise ScreenExecutionError(
                    {
                        "error": "universe_resolution_failed",
                        "message": "universe.symbols 中没有合法 A 股代码",
                        "as_of": as_of,
                        "resolved_as_of": as_of,
                        "results": [],
                        "empty_reason": "universe_unresolved",
                    }
                )
            placeholders = ",".join("?" for _ in requested_symbols)
            clauses.append(f"symbol IN ({placeholders})")
            params.extend(requested_symbols)
        rows: list[dict[str, Any]] | None = None
        type_errors: list[str] = []
        # 生产规范表已有类型列；旧 SQLite fixture/开发库可能尚未补列，沿用
        # canonical_sink 的兼容读法，最后才退到仅按 market/is_index 判断。
        for type_sql in (
            "COALESCE(instrument_type, asset_type) AS resolved_type, governance_flag",
            "COALESCE(instrument_type, asset_type) AS resolved_type",
            "asset_type AS resolved_type",
            "NULL AS resolved_type",
        ):
            try:
                rows = self._fetchall(
                    "SELECT id, symbol, name, "
                    f"{type_sql} FROM core_instruments "
                    f"WHERE {' AND '.join(clauses)} ORDER BY symbol",
                    params,
                    label="core_instruments",
                )
                break
            except ScreenStoreError as exc:
                type_errors.append(str(exc))
        if rows is None:
            raise ScreenStoreError("; ".join(type_errors))
        allowed_types = {"", "EQUITY", "STOCK", "A_STOCK", "ASHARE"}
        rows = [
            row
            for row in rows
            if str(row.get("governance_flag") or "active").strip().lower() != "quarantine"
            and str(row.get("resolved_type") or "").strip().upper() not in {"QUARANTINE"}
            and str(row.get("resolved_type") or "").strip().upper() in allowed_types
        ]
        found = {str(row.get("symbol") or "").upper() for row in rows}
        unresolved = invalid + [item for item in requested_symbols if item not in found]
        if not rows:
            raise ScreenExecutionError(
                {
                    "error": "universe_resolution_failed",
                    "message": "universe 未解析出任何有效 A 股标的",
                    "as_of": as_of,
                    "resolved_as_of": as_of,
                    "results": [],
                    "empty_reason": "universe_empty",
                    "unresolved_symbols": unresolved,
                }
            )
        return UniverseResolution(rows, unresolved)

    def _recent_start(self, table: str, as_of: str, days: int) -> str | None:
        rows = self._fetchall(
            f"SELECT DISTINCT trade_date FROM {table} "
            "WHERE trade_date <= ? ORDER BY trade_date DESC LIMIT ?",
            (as_of, max(1, days)),
            label=table,
        )
        dates = [_iso_date(row.get("trade_date")) for row in rows]
        dates = [item for item in dates if item]
        return dates[-1] if dates else None

    @staticmethod
    def _instrument_filter(instrument_ids: Sequence[int]) -> tuple[str, list[int]]:
        if not instrument_ids:
            return "", []
        placeholders = ",".join("?" for _ in instrument_ids)
        return f" AND i.id IN ({placeholders})", list(instrument_ids)

    def load_bars(
        self, instrument_ids: Sequence[int], as_of: str, lookback: int
    ) -> dict[str, list[dict[str, Any]]]:
        start = self._recent_start("market_daily_kline", as_of, lookback)
        if not start:
            return {}
        instrument_sql, ids = self._instrument_filter(instrument_ids)
        base = (
            "SELECT i.symbol, k.trade_date, k.open, k.high, k.low, k.close, "
            "k.pre_close, k.pct_chg, k.vol, k.amount, {adj} AS adj_factor "
            "FROM market_daily_kline k "
            "JOIN core_instruments i ON i.id = k.instrument_id {adj_join} "
            "WHERE k.trade_date >= ? AND k.trade_date <= ? "
            "AND i.market IN ('SH','SZ','BJ') "
            "AND (i.is_index = 0 OR i.is_index IS NULL)"
            f"{instrument_sql} ORDER BY i.symbol, k.trade_date"
        )
        params: list[Any] = [start, as_of, *ids]
        try:
            rows = self._fetchall(
                base.format(
                    adj="a.adj_factor",
                    adj_join=(
                        "LEFT JOIN market_adj_factor a ON a.instrument_id = "
                        "k.instrument_id AND a.trade_date = k.trade_date"
                    ),
                ),
                params,
                label="market_daily_kline+market_adj_factor",
            )
        except ScreenStoreError:
            rows = self._fetchall(
                base.format(adj="NULL", adj_join=""),
                params,
                label="market_daily_kline",
            )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            row["trade_date"] = _iso_date(row.get("trade_date"))
            grouped[str(row.get("symbol") or "")].append(row)
        return dict(grouped)

    def load_daily_basic(
        self, instrument_ids: Sequence[int], as_of: str, lookback: int
    ) -> dict[str, list[dict[str, Any]]]:
        start = self._recent_start("market_daily_basic", as_of, lookback)
        if not start:
            return {}
        instrument_sql, ids = self._instrument_filter(instrument_ids)
        rows = self._fetchall(
            "SELECT i.symbol, b.trade_date, b.pe_ttm, b.turnover_rate, "
            "b.volume_ratio FROM market_daily_basic b "
            "JOIN core_instruments i ON i.id = b.instrument_id "
            "WHERE b.trade_date >= ? AND b.trade_date <= ?"
            f"{instrument_sql} ORDER BY i.symbol, b.trade_date",
            (start, as_of, *ids),
            label="market_daily_basic",
        )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            row["trade_date"] = _iso_date(row.get("trade_date"))
            grouped[str(row.get("symbol") or "")].append(row)
        return dict(grouped)

    def load_pe_percentiles(
        self,
        instrument_ids: Sequence[int],
        as_of: str,
        windows: Sequence[str],
    ) -> dict[str, PePercentileWindowData]:
        results: dict[str, PePercentileWindowData] = {}
        instrument_sql, ids = self._instrument_filter(instrument_ids)
        calendar_bounds = self._fetchall(
            "SELECT MIN(trade_date) AS min_date, MAX(trade_date) AS max_date "
            "FROM core_trade_calendar WHERE market IN ('SH','SZ')",
            label="core_trade_calendar",
        )
        calendar_min = _iso_date(calendar_bounds[0].get("min_date"))
        calendar_max = _iso_date(calendar_bounds[0].get("max_date"))

        for window in dict.fromkeys(windows):
            years = {"3y": 3, "5y": 5}[window]
            start = _year_window_start(as_of, years)
            calendar_rows = self._fetchall(
                "SELECT DISTINCT trade_date FROM core_trade_calendar "
                "WHERE market IN ('SH','SZ') AND is_trade_day = 1 "
                "AND trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
                (start, as_of),
                label="core_trade_calendar",
            )
            expected_dates = {
                item
                for row in calendar_rows
                if (item := _iso_date(row.get("trade_date"))) is not None
            }
            basic_rows = self._fetchall(
                "SELECT DISTINCT trade_date FROM market_daily_basic "
                "WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
                (start, as_of),
                label="market_daily_basic",
            )
            available_dates = {
                item
                for row in basic_rows
                if (item := _iso_date(row.get("trade_date"))) is not None
            }
            calendar_covers_window = (
                calendar_min is not None
                and calendar_min <= start
                and calendar_max is not None
                and calendar_max >= as_of
                and bool(expected_dates)
            )
            complete = calendar_covers_window and available_dates == expected_dates
            reason: str | None = None
            if not calendar_covers_window:
                reason = "calendar_window_unavailable"
            elif not complete:
                reason = "market_daily_basic_window_incomplete"

            values: dict[str, float] = {}
            if complete and instrument_ids:
                rows = self._fetchall(
                    "SELECT i.symbol, COUNT(*) AS observed_dates, "
                    "COUNT(b.pe_ttm) AS valid_dates, "
                    "SUM(CASE WHEN b.pe_ttm <= current.pe_ttm THEN 1 ELSE 0 END) "
                    "AS rank_le FROM market_daily_basic current "
                    "JOIN market_daily_basic b "
                    "ON b.instrument_id = current.instrument_id "
                    "JOIN core_instruments i ON i.id = current.instrument_id "
                    "WHERE current.trade_date = ? AND b.trade_date >= ? "
                    "AND b.trade_date <= ? AND current.pe_ttm IS NOT NULL"
                    f"{instrument_sql} GROUP BY i.symbol, current.pe_ttm",
                    (as_of, start, as_of, *ids),
                    label="market_daily_basic.pe_ttm_history",
                )
                expected_count = len(expected_dates)
                for row in rows:
                    observed = int(row.get("observed_dates") or 0)
                    valid = int(row.get("valid_dates") or 0)
                    rank_le = _float(row.get("rank_le"))
                    if (
                        observed != expected_count
                        or valid != expected_count
                        or rank_le is None
                    ):
                        continue
                    # C1 的 percentile 单位是 0~1；含当前值的经验分布函数保证
                    # ``lte`` 边界稳定，且不把当前 PE 或稀疏样本冒充历史分位。
                    values[str(row.get("symbol") or "")] = rank_le / valid

            results[window] = PePercentileWindowData(
                values=values,
                start_date=start,
                end_date=as_of,
                expected_trade_days=len(expected_dates),
                available_trade_days=len(available_dates),
                complete=complete,
                reason=reason,
            )
        return results

    def load_moneyflow(
        self, instrument_ids: Sequence[int], as_of: str, lookback: int
    ) -> dict[str, list[dict[str, Any]]]:
        start = self._recent_start("flow_money_flow", as_of, lookback)
        if not start:
            return {}
        instrument_sql, ids = self._instrument_filter(instrument_ids)
        rows = self._fetchall(
            "SELECT i.symbol, f.trade_date, f.main_net FROM flow_money_flow f "
            "JOIN core_instruments i ON i.id = f.instrument_id "
            "WHERE f.trade_date >= ? AND f.trade_date <= ?"
            f"{instrument_sql} ORDER BY i.symbol, f.trade_date",
            (start, as_of, *ids),
            label="flow_money_flow",
        )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            row["trade_date"] = _iso_date(row.get("trade_date"))
            grouped[str(row.get("symbol") or "")].append(row)
        return dict(grouped)

    def load_financials(
        self, instrument_ids: Sequence[int], as_of: str
    ) -> dict[str, list[dict[str, Any]]]:
        instrument_sql, ids = self._instrument_filter(instrument_ids)
        rows = self._fetchall(
            "SELECT i.symbol, f.end_date, f.ann_date, f.roe, f.or_yoy, "
            "f.netprofit_yoy, f.fcff FROM fundamental_fina_indicator f "
            "JOIN core_instruments i ON i.id = f.instrument_id "
            "WHERE f.ann_date IS NOT NULL AND f.ann_date <= ?"
            f"{instrument_sql} ORDER BY i.symbol, f.end_date DESC",
            (as_of, *ids),
            label="fundamental_fina_indicator",
        )
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            symbol = str(row.get("symbol") or "")
            if len(grouped[symbol]) < 2:
                row["end_date"] = _iso_date(row.get("end_date"))
                row["ann_date"] = _iso_date(row.get("ann_date"))
                grouped[symbol].append(row)
        return dict(grouped)


@dataclass
class _PredicateRun:
    predicate: ScreenPredicateV1
    executed: bool = False
    unsupported: str | None = None
    values: dict[str, Any] | None = None
    matches: set[str] | None = None
    evaluated: int = 0
    missing: int = 0
    data_as_of: str | None = None
    window_coverage: dict[str, Any] | None = None

    def receipt(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "field_id": self.predicate.field_id,
            "executed": self.executed,
            "unsupported": bool(self.unsupported),
            "counts": {
                "evaluated": self.evaluated,
                "matched": len(self.matches or ()),
                "missing": self.missing,
            },
        }
        if self.unsupported:
            payload["unsupported_reason"] = self.unsupported
        if self.data_as_of:
            payload["data_as_of"] = self.data_as_of
        if self.window_coverage is not None:
            payload["window_coverage"] = self.window_coverage
        return payload


_KLINE_FIELDS = {
    "amplitude_5d",
    "close",
    "close_vs_ema",
    "close_vs_high",
    "close_vs_ma",
    "consecutive_up_days",
    "drawdown",
    "is_multi_ma_bullish",
    "ma5_vs_ma60",
    "ma_slope",
    "price_change_pct",
    "rsi",
    "volume_ratio",
}
_BASIC_FIELDS = {"pe_ttm", "turnover_rate"}
_PE_PERCENTILE_FIELDS = {"pe_percentile"}
_MONEYFLOW_FIELDS = {"main_net_inflow", "main_net_inflow_pct"}
_FINANCIAL_FIELDS = {
    "free_cash_flow",
    "netprofit_growth_yoy",
    "profit_growth_acceleration",
    "revenue_growth_acceleration",
    "revenue_growth_yoy",
    "roe",
}
_REALTIME_FIELDS = {"realtime_price_change_pct", "realtime_volume_ratio"}
_WINDOW_DAYS = {
    "1d": 1,
    "5d": 5,
    "10d": 10,
    "14d": 14,
    "20d": 20,
    "21d": 21,
    "30d": 30,
    "60d": 60,
    "120d": 120,
    "250d": 250,
}


class ScreenExecutor:
    def __init__(
        self,
        store: ScreenDataStore | None = None,
        *,
        realtime_fetcher: Callable[..., Mapping[str, Any]] | None = None,
        now_fn: Callable[[], date] | None = None,
    ) -> None:
        self.store = store or ScreenDataStore()
        self.realtime_fetcher = realtime_fetcher
        self.now_fn = now_fn or (lambda: datetime.now(BJ_TZ).date())

    @staticmethod
    def _static_unsupported(predicate: ScreenPredicateV1) -> str | None:
        if predicate.field_id == "drawdown" and predicate.window in {"3y", "5y"}:
            return "3y/5y 回撤需预计算长周期因子，当前批量执行器仅支持至 250d"
        if predicate.field_id == "free_cash_flow":
            return (
                "fundamental_fina_indicator 只有报告期 fcff/ocfps/cfps，"
                "缺经营现金流与资本开支构成字段，当前不能生成 TTM 自由现金流"
            )
        if (
            predicate.field_id in {"netprofit_growth_yoy", "revenue_growth_yoy", "roe"}
            and predicate.window == "ttm"
        ):
            return f"{predicate.field_id} 当前只有报告期口径，不伪装为 TTM"
        return None

    @staticmethod
    def _kline_lookback(predicate: ScreenPredicateV1) -> int:
        days = _WINDOW_DAYS.get(str(predicate.window), 1)
        if predicate.field_id in {"close_vs_ema", "rsi"}:
            return days * 4 + 2
        if predicate.field_id == "is_multi_ma_bullish":
            periods = {
                "60d": (5, 10, 20, 60),
                "120d": (10, 20, 60, 120),
                "250d": (20, 60, 120, 250),
            }[str(predicate.window)]
            return max(periods) + 1
        return days + 2

    @staticmethod
    def _source_for(predicate: ScreenPredicateV1) -> str:
        field = predicate.field_id
        if field in _KLINE_FIELDS:
            return "kline"
        if field in _BASIC_FIELDS:
            return "daily_basic"
        if field in _PE_PERCENTILE_FIELDS:
            return "pe_percentile"
        if field in _MONEYFLOW_FIELDS:
            return "moneyflow"
        if field in _FINANCIAL_FIELDS:
            return "financial"
        if field in _REALTIME_FIELDS:
            return "realtime"
        return "unsupported"

    def execute(self, spec: ScreenSpecV1) -> dict[str, Any]:
        actual_as_of = self.store.normalize_as_of(spec.as_of)
        universe = self.store.resolve_universe(spec.universe, actual_as_of)
        instruments = universe.instruments
        instrument_ids = [int(item["id"]) for item in instruments]
        symbols = [str(item["symbol"]) for item in instruments]
        names = {
            str(item["symbol"]): item.get("name")
            for item in instruments
            if item.get("name")
        }
        runs = [_PredicateRun(predicate=item) for item in spec.predicates]
        partial_failures: list[dict[str, Any]] = []
        if universe.unresolved:
            partial_failures.append(
                {
                    "code": "unresolved_symbols",
                    "message": "部分 universe.symbols 未解析",
                    "symbols": universe.unresolved,
                }
            )

        for run in runs:
            run.unsupported = self._static_unsupported(run.predicate)

        needed = [run for run in runs if not run.unsupported]
        data: dict[str, Any] = {}
        source_failures: dict[str, str] = {}

        kline_runs = [
            run
            for run in needed
            if self._source_for(run.predicate) == "kline"
            or run.predicate.field_id == "main_net_inflow_pct"
        ]
        if kline_runs:
            lookback = max(self._kline_lookback(run.predicate) for run in kline_runs)
            try:
                data["kline"] = self.store.load_bars(
                    instrument_ids, actual_as_of, lookback
                )
            except ScreenStoreError as exc:
                source_failures["kline"] = str(exc)

        basic_runs = [
            run for run in needed if self._source_for(run.predicate) == "daily_basic"
        ]
        if basic_runs:
            lookback = max(
                _WINDOW_DAYS.get(str(run.predicate.window), 1) for run in basic_runs
            )
            try:
                data["daily_basic"] = self.store.load_daily_basic(
                    instrument_ids, actual_as_of, lookback
                )
            except ScreenStoreError as exc:
                source_failures["daily_basic"] = str(exc)

        pe_percentile_runs = [
            run for run in needed if self._source_for(run.predicate) == "pe_percentile"
        ]
        if pe_percentile_runs:
            try:
                data["pe_percentile"] = self.store.load_pe_percentiles(
                    instrument_ids,
                    actual_as_of,
                    [str(run.predicate.window) for run in pe_percentile_runs],
                )
            except ScreenStoreError as exc:
                source_failures["pe_percentile"] = str(exc)

        moneyflow_runs = [
            run for run in needed if self._source_for(run.predicate) == "moneyflow"
        ]
        if moneyflow_runs:
            lookback = max(
                _WINDOW_DAYS.get(str(run.predicate.window), 1) for run in moneyflow_runs
            )
            try:
                data["moneyflow"] = self.store.load_moneyflow(
                    instrument_ids, actual_as_of, lookback
                )
            except ScreenStoreError as exc:
                source_failures["moneyflow"] = str(exc)

        financial_runs = [
            run for run in needed if self._source_for(run.predicate) == "financial"
        ]
        if financial_runs:
            try:
                data["financial"] = self.store.load_financials(
                    instrument_ids, actual_as_of
                )
            except ScreenStoreError as exc:
                source_failures["financial"] = str(exc)

        for run in runs:
            if run.unsupported:
                continue
            source = self._source_for(run.predicate)
            dependencies = {source}
            if run.predicate.field_id == "main_net_inflow_pct":
                dependencies.add("kline")
            failed = [item for item in dependencies if item in source_failures]
            if failed:
                message = "; ".join(source_failures[item] for item in failed)
                run.unsupported = f"数据源不可用: {message}"
                partial_failures.append(
                    {
                        "field_id": run.predicate.field_id,
                        "code": "predicate_data_unavailable",
                        "message": message,
                    }
                )
                continue
            if source == "realtime":
                self._execute_realtime(
                    run,
                    symbols,
                    actual_as_of,
                    partial_failures,
                )
                continue
            values: dict[str, Any] = {}
            matches: set[str] = set()
            for symbol in symbols:
                current, previous = self._metric(
                    run.predicate, symbol, actual_as_of, data
                )
                if current is None:
                    continue
                values[symbol] = current
                if _compare(current, previous, run.predicate):
                    matches.add(symbol)
            run.executed = True
            run.values = values
            run.matches = matches
            run.evaluated = len(values)
            run.missing = len(symbols) - len(values)
            run.data_as_of = actual_as_of
            if run.predicate.field_id == "pe_percentile":
                window_data = (data.get("pe_percentile") or {}).get(
                    str(run.predicate.window)
                )
                if window_data is not None:
                    run.window_coverage = window_data.receipt()

        executed = [run for run in runs if run.executed]
        coverage = {
            "data_as_of": actual_as_of,
            "scanned": len(symbols),
            "matched": 0,
            "returned": 0,
            "truncated": False,
            "truncated_count": 0,
            "per_predicate": [run.receipt() for run in runs],
        }
        if not executed:
            raise ScreenExecutionError(
                {
                    "error": "all_predicates_unsupported",
                    "message": "没有可执行谓词；详见 coverage.per_predicate",
                    "as_of": actual_as_of,
                    "resolved_as_of": actual_as_of,
                    "coverage": coverage,
                    "results": [],
                    "empty_reason": "all_predicates_unsupported",
                    **(
                        {"partial_failures": partial_failures}
                        if partial_failures
                        else {}
                    ),
                }
            )

        results: list[dict[str, Any]] = []
        for symbol in symbols:
            decisions = [symbol in (run.matches or set()) for run in executed]
            matched = all(decisions) if spec.logic == "AND" else any(decisions)
            if not matched:
                continue
            evidence: dict[str, Any] = {}
            for run in executed:
                assert run.values is not None
                if symbol in run.values:
                    evidence[run.predicate.field_id] = _json_number(run.values[symbol])
                elif run.predicate.missing == "flag":
                    evidence[run.predicate.field_id] = None
            item: dict[str, Any] = {
                "symbol": symbol,
                "score": round(sum(decisions) / len(executed), 6),
                "evidence": evidence,
            }
            if symbol in names:
                item["name"] = names[symbol]
            results.append(item)

        self._sort_results(results, spec.sort, executed, partial_failures)
        matched_count = len(results)
        limited = results[: spec.limit]
        coverage.update(
            {
                "matched": matched_count,
                "returned": len(limited),
                "truncated": matched_count > spec.limit,
                "truncated_count": max(0, matched_count - spec.limit),
            }
        )
        payload: dict[str, Any] = {
            "as_of": actual_as_of,
            "resolved_as_of": actual_as_of,
            "coverage": coverage,
            "results": limited,
        }
        if not limited:
            has_values = any(run.evaluated for run in executed)
            payload["empty_reason"] = (
                "no_matches" if has_values else "no_predicate_data"
            )
        if partial_failures:
            payload["partial_failures"] = partial_failures
        return payload

    def _metric(
        self,
        predicate: ScreenPredicateV1,
        symbol: str,
        as_of: str,
        data: Mapping[str, Any],
    ) -> tuple[Any, Any]:
        field = predicate.field_id
        if field in _KLINE_FIELDS:
            return _kline_metric(
                field,
                predicate,
                (data.get("kline") or {}).get(symbol, []),
                as_of,
            )
        if field in _BASIC_FIELDS:
            return _basic_metric(
                field,
                predicate,
                (data.get("daily_basic") or {}).get(symbol, []),
                as_of,
            )
        if field in _PE_PERCENTILE_FIELDS:
            window_data = (data.get("pe_percentile") or {}).get(str(predicate.window))
            if window_data is None:
                return None, None
            return _float(window_data.values.get(symbol)), None
        if field in _MONEYFLOW_FIELDS:
            return _moneyflow_metric(
                field,
                predicate,
                (data.get("moneyflow") or {}).get(symbol, []),
                (data.get("kline") or {}).get(symbol, []),
                as_of,
            )
        if field in _FINANCIAL_FIELDS:
            return _financial_metric(
                field,
                predicate,
                (data.get("financial") or {}).get(symbol, []),
            )
        return None, None

    def _execute_realtime(
        self,
        run: _PredicateRun,
        universe_symbols: Sequence[str],
        as_of: str,
        partial_failures: list[dict[str, Any]],
    ) -> None:
        if self.now_fn().isoformat() != as_of:
            run.unsupported = "realtime 谓词只支持请求当日，不支持历史 as_of"
            return
        fetcher = self.realtime_fetcher
        if fetcher is None:
            from services.realtime_conditions import fetch_realtime_conditions

            fetcher = fetch_realtime_conditions
        try:
            payload = fetcher(
                q=_realtime_query(run.predicate),
                limit=MAX_SCREEN_LIMIT,
                add_index=0,
            )
            status = int(payload.get("upstream_status") or 200)
            if status >= 400:
                raise RuntimeError(f"upstream_status={status}")
            items = payload.get("items") or []
        except Exception as exc:  # noqa: BLE001 - upstream isolation
            message = str(exc)[:300]
            run.unsupported = f"realtime_conditions 执行失败: {message}"
            partial_failures.append(
                {
                    "field_id": run.predicate.field_id,
                    "code": "realtime_conditions_failed",
                    "message": message,
                }
            )
            return

        universe_set = set(universe_symbols)
        values: dict[str, Any] = {}
        matches: set[str] = set()
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, Mapping):
                continue
            try:
                symbol = normalize_symbol(
                    str(item.get("symbol") or item.get("code") or "")
                )
            except SymbolError:
                continue
            if symbol not in universe_set:
                continue
            value = _realtime_evidence(run.predicate.field_id, item)
            if value is not None:
                values[symbol] = value
            # 上游已经执行同一条 DSL；值可解析时再做一次本地校验。
            if value is None or _compare(value, None, run.predicate):
                matches.add(symbol)
        run.executed = True
        run.values = values
        run.matches = matches
        run.evaluated = len(universe_symbols)
        run.missing = 0
        run.data_as_of = as_of

    @staticmethod
    def _sort_results(
        results: list[dict[str, Any]],
        sort: ScreenSortV1 | None,
        executed: Sequence[_PredicateRun],
        partial_failures: list[dict[str, Any]],
    ) -> None:
        results.sort(key=lambda item: str(item["symbol"]))
        if sort is None:
            results.sort(key=lambda item: float(item["score"]), reverse=True)
            return
        if not any(run.predicate.field_id == sort.field_id for run in executed):
            partial_failures.append(
                {
                    "field_id": sort.field_id,
                    "code": "sort_field_not_executed",
                    "message": "sort.field_id 必须同时是已执行谓词字段",
                }
            )
            results.sort(key=lambda item: float(item["score"]), reverse=True)
            return
        present = [
            item for item in results if item["evidence"].get(sort.field_id) is not None
        ]
        missing = [
            item for item in results if item["evidence"].get(sort.field_id) is None
        ]
        present.sort(
            key=lambda item: item["evidence"][sort.field_id],
            reverse=sort.direction == "desc",
        )
        results[:] = [*present, *missing]


def _adjusted_values(
    bars: Sequence[Mapping[str, Any]], column: str
) -> list[float] | None:
    values = [_float(row.get(column)) for row in bars]
    if any(value is None for value in values):
        return None
    factors = [_float(row.get("adj_factor")) for row in bars]
    if all(value is not None and value > 0 for value in factors):
        latest = factors[-1]
        assert latest is not None
        return [
            float(value) * float(factor) / latest
            for value, factor in zip(values, factors, strict=True)
        ]
    return None


def _ema(values: Sequence[float], period: int) -> list[float]:
    alpha = 2.0 / (period + 1.0)
    output = [float(values[0])]
    for value in values[1:]:
        output.append(alpha * float(value) + (1.0 - alpha) * output[-1])
    return output


def _rsi(values: Sequence[float], period: int) -> list[float | None]:
    output: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return output
    gains = [
        max(values[index] - values[index - 1], 0.0) for index in range(1, len(values))
    ]
    losses = [
        max(values[index - 1] - values[index], 0.0) for index in range(1, len(values))
    ]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def score() -> float:
        if avg_loss == 0:
            return 100.0 if avg_gain > 0 else 50.0
        relative = avg_gain / avg_loss
        return 100.0 - 100.0 / (1.0 + relative)

    output[period] = score()
    for offset in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[offset]) / period
        avg_loss = (avg_loss * (period - 1) + losses[offset]) / period
        output[offset + 1] = score()
    return output


def _ratio(numerator: float, denominator: float) -> float | None:
    if abs(denominator) <= 1e-12:
        return None
    return numerator / denominator


def _window_metric(
    values: Sequence[float], period: int, fn: Callable[[Sequence[float]], float | None]
) -> tuple[float | None, float | None]:
    if len(values) < period:
        return None, None
    current = fn(values[-period:])
    previous = fn(values[-period - 1 : -1]) if len(values) >= period + 1 else None
    return current, previous


def _kline_metric(
    field: str,
    predicate: ScreenPredicateV1,
    bars: Sequence[Mapping[str, Any]],
    as_of: str,
) -> tuple[Any, Any]:
    if not bars or bars[-1].get("trade_date") != as_of:
        return None, None
    period = _WINDOW_DAYS.get(str(predicate.window), 1)
    closes = _adjusted_values(bars, "close")
    if not closes:
        return None, None
    raw_closes = [_float(row.get("close")) for row in bars]
    if field == "amplitude_5d":
        highs = _adjusted_values(bars, "high")
        lows = _adjusted_values(bars, "low")
        if not highs or not lows or len(closes) < period + 2:
            return None, None
        # 区间不含 as_of；分母是该区间前一交易日的复权收盘价。
        base_close = closes[-period - 2]
        amplitude_ratio = _ratio(
            max(highs[-period - 1 : -1]) - min(lows[-period - 1 : -1]),
            base_close,
        )
        current = amplitude_ratio * 100.0 if amplitude_ratio is not None else None
        return current, None
    if field == "close":
        return raw_closes[-1], raw_closes[-2] if len(raw_closes) >= 2 else None
    if field == "close_vs_ma":
        return _window_metric(
            closes,
            period,
            lambda window: _ratio(window[-1], sum(window) / len(window)),
        )
    if field == "ma5_vs_ma60":

        def ma_spread(values: Sequence[float]) -> float | None:
            if len(values) < period:
                return None
            ma5 = sum(values[-5:]) / 5
            ma60 = sum(values[-period:]) / period
            ratio = _ratio(ma5, ma60)
            return (ratio - 1.0) * 100.0 if ratio is not None else None

        return ma_spread(closes), ma_spread(closes[:-1])
    if field == "ma_slope":

        def ma_slope(values: Sequence[float]) -> float | None:
            if len(values) < period + 1:
                return None
            current_ma = sum(values[-period:]) / period
            previous_ma = sum(values[-period - 1 : -1]) / period
            ratio = _ratio(current_ma, previous_ma)
            return (ratio - 1.0) * 100.0 if ratio is not None else None

        # “MA60 方向”按相邻两个交易日的 MA60 百分比变化定义。
        return ma_slope(closes), ma_slope(closes[:-1])
    if field == "close_vs_ema":
        if len(closes) < period:
            return None, None
        emas = _ema(closes, period)
        current = _ratio(closes[-1], emas[-1])
        previous = _ratio(closes[-2], emas[-2]) if len(closes) >= 2 else None
        return current, previous
    if field == "close_vs_high":
        highs = _adjusted_values(bars, "high")
        if not highs or len(closes) < period + 1:
            return None, None
        current = _ratio(closes[-1], max(highs[-period - 1 : -1]))
        previous = None
        if len(closes) >= period + 2:
            previous = _ratio(closes[-2], max(highs[-period - 2 : -2]))
        return current, previous
    if field == "price_change_pct":
        if len(closes) < period + 1:
            return None, None
        current_ratio = _ratio(closes[-1], closes[-period - 1])
        current = (current_ratio - 1.0) * 100.0 if current_ratio is not None else None
        previous = None
        if len(closes) >= period + 2:
            previous_ratio = _ratio(closes[-2], closes[-period - 2])
            previous = (
                (previous_ratio - 1.0) * 100.0 if previous_ratio is not None else None
            )
        return current, previous
    if field == "volume_ratio":
        volumes = [_float(row.get("vol")) for row in bars]
        if any(value is None for value in volumes[-period - 1 :]):
            return None, None
        if len(volumes) < period + 1:
            return None, None
        numeric = [float(value) for value in volumes if value is not None]
        current = _ratio(numeric[-1], sum(numeric[-period - 1 : -1]) / period)
        previous = None
        if len(numeric) >= period + 2:
            previous = _ratio(numeric[-2], sum(numeric[-period - 2 : -2]) / period)
        return current, previous
    if field == "consecutive_up_days":

        def count_up(end: int) -> int | None:
            start = max(1, end - period + 1)
            if end <= 0:
                return None
            count = 0
            for index in range(end, start - 1, -1):
                if closes[index] <= closes[index - 1]:
                    break
                count += 1
            return count

        return count_up(len(closes) - 1), count_up(len(closes) - 2)
    if field == "drawdown":

        def drawdown(window: Sequence[float]) -> float | None:
            ratio = _ratio(window[-1], max(window))
            if ratio is None:
                return None
            value = 1.0 - ratio
            return value * 100.0 if predicate.unit == "percent" else value

        return _window_metric(closes, period, drawdown)
    if field == "is_multi_ma_bullish":
        periods = {
            "60d": (5, 10, 20, 60),
            "120d": (10, 20, 60, 120),
            "250d": (20, 60, 120, 250),
        }[str(predicate.window)]

        def aligned(values: Sequence[float]) -> bool | None:
            if len(values) < max(periods):
                return None
            averages = [sum(values[-item:]) / item for item in periods]
            chain = [values[-1], *averages]
            return all(left > right for left, right in pairwise(chain))

        return aligned(closes), aligned(closes[:-1])
    if field == "rsi":
        scores = _rsi(closes, period)
        return scores[-1], scores[-2] if len(scores) >= 2 else None
    return None, None


def _basic_metric(
    field: str,
    predicate: ScreenPredicateV1,
    rows: Sequence[Mapping[str, Any]],
    as_of: str,
) -> tuple[Any, Any]:
    if not rows or rows[-1].get("trade_date") != as_of:
        return None, None
    if field == "pe_ttm":
        return _float(rows[-1].get("pe_ttm")), None
    period = _WINDOW_DAYS.get(str(predicate.window), 1)
    values = [_float(row.get("turnover_rate")) for row in rows]
    if len(values) < period or any(item is None for item in values[-period:]):
        return None, None
    current = sum(float(item) for item in values[-period:] if item is not None) / period
    previous = None
    if len(values) >= period + 1 and all(
        item is not None for item in values[-period - 1 : -1]
    ):
        previous = (
            sum(float(item) for item in values[-period - 1 : -1] if item is not None)
            / period
        )
    return current, previous


def _moneyflow_metric(
    field: str,
    predicate: ScreenPredicateV1,
    rows: Sequence[Mapping[str, Any]],
    bars: Sequence[Mapping[str, Any]],
    as_of: str,
) -> tuple[Any, Any]:
    period = _WINDOW_DAYS.get(str(predicate.window), 1)
    if (
        len(rows) < period
        or not rows
        or rows[-1].get("trade_date") != as_of
        or any(_float(row.get("main_net")) is None for row in rows[-period:])
    ):
        return None, None
    latest = rows[-period:]
    main_net = sum(float(row["main_net"]) for row in latest)
    if field == "main_net_inflow":
        if predicate.unit == "wan_yuan":
            main_net /= 10_000.0
        return main_net, None
    amounts = {str(row.get("trade_date")): _float(row.get("amount")) for row in bars}
    selected_amounts = [amounts.get(str(row.get("trade_date"))) for row in latest]
    if any(value is None for value in selected_amounts):
        return None, None
    # Tushare daily.amount 是千元；flow_money_flow.main_net 是元。
    turnover_yuan = (
        sum(float(value) for value in selected_amounts if value is not None) * 1_000.0
    )
    ratio = _ratio(main_net, turnover_yuan)
    return (ratio * 100.0 if ratio is not None else None), None


def _financial_metric(
    field: str,
    predicate: ScreenPredicateV1,
    rows: Sequence[Mapping[str, Any]],
) -> tuple[Any, Any]:
    if not rows:
        return None, None
    latest = rows[0]
    if field == "free_cash_flow":
        value = _float(latest.get("fcff"))
        if value is not None and predicate.unit == "wan_yuan":
            value /= 10_000.0
        return value, None
    if field == "revenue_growth_yoy":
        return _float(latest.get("or_yoy")), None
    if field == "netprofit_growth_yoy":
        return _float(latest.get("netprofit_yoy")), None
    if field == "roe":
        return _float(latest.get("roe")), None
    if field in {"profit_growth_acceleration", "revenue_growth_acceleration"}:
        if len(rows) < 2:
            return None, None
        column = "netprofit_yoy" if field == "profit_growth_acceleration" else "or_yoy"
        current = _float(rows[0].get(column))
        previous = _float(rows[1].get(column))
        if current is None or previous is None:
            return None, None
        return current - previous, None
    return None, None


def _compare(current: Any, previous: Any, predicate: ScreenPredicateV1) -> bool:
    op = predicate.op
    target = predicate.value
    if op == "between":
        low, high = target
        return float(low) <= float(current) <= float(high)
    if op == "crosses_above":
        return previous is not None and float(previous) <= float(target) < float(
            current
        )
    if op == "crosses_below":
        return previous is not None and float(previous) >= float(target) > float(
            current
        )
    if op == "gt":
        return current > target
    if op == "gte":
        return current >= target
    if op == "lt":
        return current < target
    if op == "lte":
        return current <= target
    if op == "eq":
        return current == target
    if op == "ne":
        return current != target
    return False


def _realtime_query(predicate: ScreenPredicateV1) -> str:
    label = (
        "最新涨跌幅" if predicate.field_id == "realtime_price_change_pct" else "量比"
    )
    suffix = "%" if predicate.unit == "percent" else ""
    if predicate.op == "between":
        low, high = predicate.value
        return f"{label}{low}{suffix}-{high}{suffix}"
    operators = {
        "gt": "大于",
        "gte": "大于等于",
        "lt": "小于",
        "lte": "小于等于",
        "eq": "等于",
        "ne": "不等于",
    }
    return f"{label}{operators[predicate.op]}{predicate.value}{suffix}"


def _realtime_evidence(field: str, item: Mapping[str, Any]) -> float | None:
    if field == "realtime_price_change_pct":
        return _float(item.get("change_percent"))
    raw = item.get("raw")
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            normalized = str(key).lower()
            if "量比" in normalized or "volume_ratio" in normalized:
                parsed = _float(value)
                if parsed is not None:
                    return parsed
    return _float(item.get("volume_ratio"))


def _json_number(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 8)
    return value


__all__ = [
    "MAX_SCREEN_LIMIT",
    "PREDICATE_FIELD_REGISTRY",
    "ScreenDataStore",
    "ScreenExecutionError",
    "ScreenExecutor",
    "ScreenPredicateV1",
    "ScreenSpecV1",
    "ScreenStoreError",
]
