"""Tushare A/HK/US financial backfill with a fail-closed production sink.

The module deliberately creates no schema and has no import-time side effects.
API calls are serialized through a host-wide ceiling plus endpoint-specific
limiters. Empty, truncated, malformed, rate-limited, or failed responses never
advance a completeness watermark. A-share writes are canonical-only.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from clients.tushare_client_pool import call as tushare_call
from core.db_config import require_mysql_production
from core.db_connection import get_connection
from core.job_errors import is_retryable_job_error
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync.canonical_sink import (
    CanonicalWriteResult,
    write_canonical_rows,
)
from sync.watermark import (
    advance_watermark,
    build_watermark_key,
    normalize_date,
    read_watermark,
)

SOURCE = "tushare"
INDICATOR_TARGET = "fundamental_fina_indicator"
STATEMENT_TARGET = "fundamental_financial_statement"
DEFAULT_START = "1990-01-01"
DEFAULT_END = datetime.now(timezone.utc).date().isoformat()
DEFAULT_FINANCE_RATE_PER_MIN = 100.0
DEFAULT_ENDPOINT_RATE_PER_MIN = 25.0
DEFAULT_MICRO_SHARD_SIZE = 100
DEFAULT_RATE_LIMIT_RETRIES = 5
DEFAULT_HISTORY_WINDOW_YEARS = 8
WRITE_CHUNK_SIZE = 500

ENDPOINTS = {
    "HK": (
        "hk_fina_indicator",
        "hk_income",
        "hk_balancesheet",
        "hk_cashflow",
    ),
    "US": (
        "us_fina_indicator",
        "us_income",
        "us_balancesheet",
        "us_cashflow",
    ),
    "A": (
        "a_fina_indicator",
        "a_income",
        "a_balancesheet",
        "a_cashflow",
    ),
}
PHASES = {
    "hk_indicator": ("HK", ("hk_fina_indicator",)),
    "hk_statements": ("HK", ("hk_income", "hk_balancesheet", "hk_cashflow")),
    "us_indicator": ("US", ("us_fina_indicator",)),
    "us_statements": ("US", ("us_income", "us_balancesheet", "us_cashflow")),
    "a_indicator": ("A", ("a_fina_indicator",)),
    "a_statements": ("A", ("a_income", "a_balancesheet", "a_cashflow")),
}
PHASE_ORDER = tuple(PHASES)

# Verified 2026-09-02: us_basic recognizes BRK.B as the canonical code while
# us_fina_indicator and all three statement endpoints return no rows.  Common
# aliases BRK-B and BRK/B are absent from us_basic too, so this is coverage, not
# a ts_code mapping bug. The detail read path fills that hole from yfinance or
# SEC companyfacts (clients/us_sparse_fina.py). The daily preheat is
# cron_store us_sparse_fina_daily; it writes data/us_sparse_fina.sqlite only.
# This backfill still must not advance a Tushare watermark for an empty upstream.
KNOWN_UPSTREAM_UNSUPPORTED = {
    ("US", "BRK.B"): "Tushare US finance does not cover BRK.B (alias probe verified)",
}
STATEMENT_TYPES = {
    "a_income": "income",
    "hk_income": "income",
    "us_income": "income",
    "a_balancesheet": "bs",
    "hk_balancesheet": "bs",
    "us_balancesheet": "bs",
    "a_cashflow": "cf",
    "hk_cashflow": "cf",
    "us_cashflow": "cf",
}
ROW_LIMITS = {
    "a_fina_indicator": 100,
    "a_income": 100,
    "a_balancesheet": 100,
    "a_cashflow": 100,
    "hk_fina_indicator": 200,
    "us_fina_indicator": 200,
    "hk_income": 10_000,
    "us_income": 10_000,
    "hk_balancesheet": 10_000,
    "us_balancesheet": 10_000,
    "hk_cashflow": 10_000,
    "us_cashflow": 10_000,
}
UPSTREAM_APIS = {
    "a_fina_indicator": "fina_indicator",
    "a_income": "income",
    "a_balancesheet": "balancesheet",
    "a_cashflow": "cashflow",
}

HK_MIRROR_COLUMNS = (
    "ts_code",
    "end_date",
    "name",
    "report_type",
    "std_report_date",
    "operate_income",
    "operate_income_yoy",
    "operate_income_qoq",
    "gross_profit",
    "gross_profit_yoy",
    "gross_profit_ratio",
    "holder_profit",
    "holder_profit_yoy",
    "basic_eps",
    "diluted_eps",
    "eps_ttm",
    "bps",
    "per_oi",
    "per_netcash_operate",
    "cached_at",
)
US_MIRROR_COLUMNS = (
    "ts_code",
    "end_date",
    "security_name_abbr",
    "report_type",
    "ind_type",
    "date_type",
    "currency",
    "notice_date",
    "operate_income",
    "operate_income_yoy",
    "gross_profit",
    "gross_profit_yoy",
    "parent_holder_netprofit",
    "parent_holder_netprofit_yoy",
    "basic_eps",
    "diluted_eps",
    "gross_profit_ratio",
    "net_profit_ratio",
    "roe_avg",
    "roa",
    "cached_at",
)
CANONICAL_INDICATOR_COLUMNS = (
    "instrument_id",
    "end_date",
    "ann_date",
    "roe",
    "roa",
    "roe_dt",
    "roe_waa",
    "grossprofit_margin",
    "netprofit_margin",
    "ebit_of_gr",
    "npta",
    "debt_to_assets",
    "current_ratio",
    "quick_ratio",
    "debt_to_eqt",
    "inventory_turnover",
    "ar_turnover",
    "assets_turn",
    "ca_turn",
    "cashflow_ratio",
    "ocfps",
    "cfps",
    "fcff",
    "yoy_netprofit",
    "yoy_revenue",
    "netprofit_yoy",
    "or_yoy",
    "op_yoy",
    "equity_yoy",
    "basic_eps",
    "dt_eps",
    "bps",
    "q_roe",
    "cached_at",
)
STATEMENT_COLUMNS = (
    "instrument_id",
    "report_type",
    "end_date",
    "ann_date",
    "statement_type",
    "comp_type",
    "basic_eps",
    "diluted_eps",
    "revenue",
    "total_revenue",
    "operate_profit",
    "n_income",
    "net_income",
    "net_income_attr",
    "total_assets",
    "total_liab",
    "total_hldr_eqy_exc_min_int",
    "n_cashflow_act",
    "n_cashflow_inv_act",
    "n_cash_flows_fnc_act",
    "items_json",
    "currency",
    "cached_at",
)

DRY_RUN_CODES = {
    "HK": ("00700.HK", "00005.HK", "09988.HK"),
    "US": ("AAPL", "MSFT", "NVDA"),
    "A": ("000001.SZ", "001232.SZ", "920010.BJ"),
}
PILOT_CODES = {
    "HK": (
        "00700.HK",
        "09988.HK",
        "03690.HK",
        "01810.HK",
        "00941.HK",
        "01299.HK",
        "02318.HK",
        "00388.HK",
        "00005.HK",
        "00001.HK",
        "00883.HK",
        "00939.HK",
        "01398.HK",
        "03988.HK",
        "02628.HK",
        "00267.HK",
        "00016.HK",
        "00003.HK",
        "01024.HK",
        "09888.HK",
    ),
    "US": (
        "AAPL",
        "MSFT",
        "NVDA",
        "AMZN",
        "GOOGL",
        "GOOG",
        "META",
        "BRK.B",
        "TSLA",
        "AVGO",
        "LLY",
        "JPM",
        "WMT",
        "V",
        "MA",
        "XOM",
        "ORCL",
        "COST",
        "HD",
        "PG",
        "JNJ",
        "BAC",
        "NFLX",
        "CRM",
        "ABBV",
        "CVX",
        "KO",
        "MRK",
        "AMD",
        "PEP",
        "TMO",
        "CSCO",
        "ACN",
        "MCD",
        "IBM",
        "GE",
        "ABT",
        "LIN",
        "DIS",
        "INTC",
        "QCOM",
        "ADBE",
        "NKE",
        "PFE",
        "CAT",
        "TXN",
        "AMGN",
        "ISRG",
        "UBER",
        "NOW",
    ),
    "A": ("000001.SZ", "001232.SZ", "920010.BJ"),
}

Logger = Callable[[str], None]
FetchCall = Callable[..., Any]
ConnectionFactory = Callable[[], Any]


class FinancialBackfillError(RuntimeError):
    """Base error for fail-closed financial backfill operations."""


class RateLimitError(FinancialBackfillError):
    """The upstream or local token guard rejected a request."""

    retryable = True


class MappingConflictError(FinancialBackfillError):
    """Duplicate upstream rows disagree on a canonical business value."""


class UpstreamUnsupportedError(FinancialBackfillError):
    """A verified upstream coverage gap; it never advances a watermark."""


class BackfillControlYield(FinancialBackfillError):
    """Cooperative pause/cancel requested by a JobContext."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class Instrument:
    instrument_id: int
    symbol: str
    code: str
    market: str
    currency: str | None = None
    list_date: str | None = None

    @property
    def upstream_code(self) -> str:
        return self.symbol if self.market in {"A", "HK"} else self.code


@dataclass(frozen=True)
class IndicatorRow:
    end_date: str
    end_date_compact: str
    mirror: dict[str, Any]
    canonical: dict[str, Any]
    report_type: str
    ann_date: str | None
    currency: str | None


@dataclass(frozen=True)
class StatementRow:
    end_date: str
    report_type: str
    statement_type: str
    values: dict[str, Any]


@dataclass(frozen=True)
class WriteResult:
    mirror_upserts: int
    canonical_upserts: int
    mirror_new_keys: int
    canonical_new_keys: int
    replay_new_keys: int
    watermark_advanced: bool
    manifest_record_id: str | None = None


@dataclass(frozen=True)
class PhaseShard:
    phase: str
    market: str
    endpoints: tuple[str, ...]
    shard_no: int
    instruments: tuple[Instrument, ...]


class FixedIntervalLimiter:
    """Strict no-burst limiter shared across all financial endpoints."""

    def __init__(
        self,
        rate_per_min: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not math.isfinite(rate_per_min) or rate_per_min <= 0:
            raise ValueError("rate_per_min must be a finite positive number")
        self.rate_per_min = float(rate_per_min)
        self.interval_s = 60.0 / self.rate_per_min
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_at: float | None = None

    def wait(self) -> float:
        now = self._monotonic()
        slept = 0.0
        if self._next_at is not None and now < self._next_at:
            slept = self._next_at - now
            self._sleep(slept)
            now = self._monotonic()
        self._next_at = max(now, self._next_at or now) + self.interval_s
        return slept


class CompositeAdaptiveLimiter:
    """Apply one shared token ceiling and one independent endpoint limiter."""

    def __init__(
        self,
        global_limiter: GlobalAdaptiveLimiter,
        endpoint_limiter: GlobalAdaptiveLimiter,
    ) -> None:
        self.global_limiter = global_limiter
        self.endpoint_limiter = endpoint_limiter

    def wait(self) -> float:
        return self.global_limiter.wait() + self.endpoint_limiter.wait()

    def drain_events(self) -> list[dict[str, Any]]:
        return [
            *self.global_limiter.drain_events(),
            *self.endpoint_limiter.drain_events(),
        ]

    def on_rate_limit(
        self,
        *,
        endpoint: str,
        attempt: int,
        error: BaseException,
        retry_after_s: float | None = None,
    ) -> dict[str, Any]:
        return self.endpoint_limiter.on_rate_limit(
            endpoint=endpoint,
            attempt=attempt,
            error=error,
            retry_after_s=retry_after_s,
        )

    def sleep_backoff(self, seconds: float) -> None:
        self.endpoint_limiter.sleep_backoff(seconds)


def build_endpoint_limiters(
    endpoints: Sequence[str],
    *,
    global_rate_per_min: float,
    endpoint_rate_per_min: float,
    sleep: Callable[[float], None] = time.sleep,
    state_dir: str | os.PathLike[str] = "/tmp",
) -> dict[str, CompositeAdaptiveLimiter]:
    """Build persistent endpoint×token limiters behind one host-wide ceiling."""

    shared = GlobalAdaptiveLimiter(
        rate_per_min=global_rate_per_min,
        sleep=sleep,
    )
    root = Path(state_dir)
    return {
        endpoint: CompositeAdaptiveLimiter(
            shared,
            GlobalAdaptiveLimiter(
                rate_per_min=endpoint_rate_per_min,
                baseline_rate_per_min=endpoint_rate_per_min,
                state_path=root / f"fin-data-tushare-financial-{endpoint}-rate.json",
                sleep=sleep,
            ),
        )
        for endpoint in endpoints
    }


class RepairManifestWriter:
    """Append fsync'd before-images and commit markers for precise repair."""

    def __init__(self, path: str | os.PathLike[str], *, run_id: str) -> None:
        self.path = Path(path)
        self.run_id = str(run_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _append(self, payload: Mapping[str, Any]) -> None:
        line = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=_json_value,
        )
        with self.path.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def prepare(self, record: dict[str, Any]) -> str:
        record_id = uuid.uuid4().hex
        self._append(
            {
                **record,
                "version": 1,
                "kind": "prepared",
                "record_id": record_id,
                "run_id": self.run_id,
                "prepared_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return record_id

    def mark_committed(self, record_id: str) -> None:
        self._append(
            {
                "version": 1,
                "kind": "committed",
                "record_id": record_id,
                "run_id": self.run_id,
                "committed_at": datetime.now(timezone.utc).isoformat(),
            }
        )


def _frame_to_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        source = value
    elif hasattr(value, "to_dict"):
        source = value.to_dict(orient="records")
    else:
        source = list(value)
    return [dict(row) for row in source if isinstance(row, Mapping)]


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else None
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, (datetime,)):
        return value.isoformat(sep=" ")
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


def _row_hash(row: Mapping[str, Any] | None) -> str | None:
    if row is None:
        return None
    encoded = json.dumps(
        _json_value(dict(row)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def iter_phase_micro_shards(
    instruments_by_market: Mapping[str, Sequence[Instrument]],
    *,
    phases: Sequence[str] = PHASE_ORDER,
    micro_shard_size: int = DEFAULT_MICRO_SHARD_SIZE,
) -> Iterable[PhaseShard]:
    """Yield phase-ordered, stable-ID micro-shards."""
    if micro_shard_size <= 0:
        raise ValueError("micro_shard_size must be positive")
    unknown = [phase for phase in phases if phase not in PHASES]
    if unknown:
        raise ValueError(f"unknown financial phases: {unknown}")
    for phase in phases:
        market, endpoints = PHASES[phase]
        ordered = sorted(
            instruments_by_market.get(market, ()), key=lambda item: item.instrument_id
        )
        for offset in range(0, len(ordered), micro_shard_size):
            yield PhaseShard(
                phase=phase,
                market=market,
                endpoints=endpoints,
                shard_no=offset // micro_shard_size,
                instruments=tuple(ordered[offset : offset + micro_shard_size]),
            )


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _optional_date(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return normalize_date(value)
    except ValueError:
        return None


def _compact_date(value: str) -> str:
    return normalize_date(value).replace("-", "")


def _report_type(value: Any) -> str:
    text = str(value or "").strip()
    upper = text.upper()
    if upper in {"Q1", "Q2", "Q3", "Q4"}:
        return upper
    if "Q1" in upper or "一季" in text:
        return "Q1"
    if "Q2" in upper or "中报" in text or "半年" in text:
        return "H1"
    if "Q3" in upper or "三季" in text:
        return "Q3"
    if "Q4" in upper or "FY" in upper or "年报" in text:
        return "FY"
    return "NA"


def _indicator_score(raw: Mapping[str, Any]) -> tuple[str, int, int, str]:
    report_text = str(raw.get("report_type") or raw.get("ind_type") or "")
    formal = int(any(word in report_text for word in ("年报", "FY", "Q4")))
    announced = str(
        raw.get("f_ann_date") or raw.get("ann_date") or raw.get("notice_date") or ""
    )
    non_null = sum(value is not None and value != "" for value in raw.values())
    stable = json.dumps(
        _json_value(dict(raw)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (
        announced,
        int(str(raw.get("update_flag") or "") == "1") + formal,
        non_null,
        stable,
    )


def _canonical_indicator(
    raw: Mapping[str, Any], instrument: Instrument
) -> dict[str, Any]:
    market = instrument.market
    if market == "A":
        yoy_profit = _number(raw.get("netprofit_yoy"))
        yoy_revenue = _number(raw.get("or_yoy"))
        return {
            "instrument_id": instrument.instrument_id,
            "end_date": normalize_date(raw.get("end_date")),
            "ann_date": _optional_date(raw.get("ann_date")),
            "roe": _number(raw.get("roe")),
            "roa": _number(raw.get("roa")),
            "roe_dt": _number(raw.get("roe_dt")),
            "roe_waa": _number(raw.get("roe_waa")),
            "grossprofit_margin": _number(
                raw.get("grossprofit_margin")
                if raw.get("grossprofit_margin") is not None
                else raw.get("gross_margin")
            ),
            "netprofit_margin": _number(raw.get("netprofit_margin")),
            "ebit_of_gr": _number(raw.get("ebit_of_gr")),
            "npta": _number(raw.get("npta")),
            "debt_to_assets": _number(raw.get("debt_to_assets")),
            "current_ratio": _number(raw.get("current_ratio")),
            "quick_ratio": _number(raw.get("quick_ratio")),
            "debt_to_eqt": _number(raw.get("debt_to_eqt")),
            "inventory_turnover": _number(raw.get("inventory_turnover")),
            "ar_turnover": _number(
                raw.get("ar_turnover")
                if raw.get("ar_turnover") is not None
                else raw.get("ar_turn")
            ),
            "assets_turn": _number(raw.get("assets_turn")),
            "ca_turn": _number(raw.get("ca_turn")),
            "cashflow_ratio": _number(raw.get("cashflow_ratio")),
            "ocfps": _number(raw.get("ocfps")),
            "cfps": _number(raw.get("cfps")),
            "fcff": _number(raw.get("fcff")),
            "yoy_netprofit": yoy_profit,
            "yoy_revenue": yoy_revenue,
            "netprofit_yoy": yoy_profit,
            "or_yoy": yoy_revenue,
            "op_yoy": _number(raw.get("op_yoy")),
            "equity_yoy": _number(
                raw.get("equity_yoy")
                if raw.get("equity_yoy") is not None
                else raw.get("eqt_yoy")
            ),
            "basic_eps": _number(
                raw.get("basic_eps")
                if raw.get("basic_eps") is not None
                else raw.get("eps")
            ),
            "dt_eps": _number(raw.get("dt_eps")),
            "bps": _number(raw.get("bps")),
            "q_roe": _number(raw.get("q_roe")),
        }
    if market == "HK":
        yoy_profit = _number(raw.get("holder_profit_yoy"))
        yoy_revenue = _number(raw.get("operate_income_yoy"))
        return {
            "instrument_id": instrument.instrument_id,
            "end_date": normalize_date(raw.get("end_date")),
            "ann_date": None,
            "roe": _number(
                raw.get("roe_avg") if raw.get("roe_avg") is not None else raw.get("roe")
            ),
            "roa": _number(raw.get("roa")),
            "roe_dt": None,
            "roe_waa": None,
            "grossprofit_margin": _number(raw.get("gross_profit_ratio")),
            "netprofit_margin": _number(raw.get("net_profit_ratio")),
            "ebit_of_gr": None,
            "npta": None,
            "debt_to_assets": _number(raw.get("debt_asset_ratio")),
            "current_ratio": _number(raw.get("current_ratio")),
            "quick_ratio": None,
            "debt_to_eqt": _number(raw.get("equity_ratio")),
            "inventory_turnover": None,
            "ar_turnover": None,
            "assets_turn": None,
            "ca_turn": None,
            "cashflow_ratio": _number(raw.get("ocf_sales")),
            "ocfps": _number(raw.get("per_netcash_operate")),
            "cfps": None,
            "fcff": None,
            "yoy_netprofit": yoy_profit,
            "yoy_revenue": yoy_revenue,
            "netprofit_yoy": yoy_profit,
            "or_yoy": yoy_revenue,
            "op_yoy": None,
            "equity_yoy": None,
            "basic_eps": _number(raw.get("basic_eps")),
            "dt_eps": _number(raw.get("diluted_eps")),
            "bps": _number(raw.get("bps")),
            "q_roe": None,
        }
    yoy_profit = _number(raw.get("parent_holder_netprofit_yoy"))
    yoy_revenue = _number(raw.get("operate_income_yoy"))
    return {
        "instrument_id": instrument.instrument_id,
        "end_date": normalize_date(raw.get("end_date")),
        "ann_date": _optional_date(raw.get("notice_date")),
        "roe": _number(
            raw.get("roe_avg") if raw.get("roe_avg") is not None else raw.get("roe")
        ),
        "roa": _number(raw.get("roa")),
        "roe_dt": None,
        "roe_waa": None,
        "grossprofit_margin": _number(raw.get("gross_profit_ratio")),
        "netprofit_margin": _number(raw.get("net_profit_ratio")),
        "ebit_of_gr": None,
        "npta": None,
        "debt_to_assets": _number(
            raw.get("debt_asset_ratio")
            if raw.get("debt_asset_ratio") is not None
            else raw.get("debt_ratio")
        ),
        "current_ratio": _number(raw.get("current_ratio")),
        "quick_ratio": _number(raw.get("speed_ratio")),
        "debt_to_eqt": _number(raw.get("equity_ratio")),
        "inventory_turnover": _number(raw.get("inventory_tr")),
        "ar_turnover": _number(raw.get("accounts_rece_tr")),
        "assets_turn": _number(raw.get("total_assets_tr")),
        "ca_turn": None,
        "cashflow_ratio": _number(raw.get("ocf_liqdebt")),
        "ocfps": None,
        "cfps": None,
        "fcff": None,
        "yoy_netprofit": yoy_profit,
        "yoy_revenue": yoy_revenue,
        "netprofit_yoy": yoy_profit,
        "or_yoy": yoy_revenue,
        "op_yoy": None,
        "equity_yoy": None,
        "basic_eps": _number(raw.get("basic_eps")),
        "dt_eps": _number(raw.get("diluted_eps")),
        "bps": _number(raw.get("bps")),
        "q_roe": None,
    }


def _mirror_indicator(raw: Mapping[str, Any], instrument: Instrument) -> dict[str, Any]:
    if instrument.market == "A":
        return {}
    columns = HK_MIRROR_COLUMNS if instrument.market == "HK" else US_MIRROR_COLUMNS
    numeric_columns = set(columns) - {
        "ts_code",
        "end_date",
        "name",
        "security_name_abbr",
        "report_type",
        "ind_type",
        "date_type",
        "currency",
        "notice_date",
        "std_report_date",
        "cached_at",
    }
    row: dict[str, Any] = {}
    for column in columns:
        if column == "ts_code":
            row[column] = instrument.upstream_code
        elif column == "end_date":
            row[column] = _compact_date(str(raw.get(column) or ""))
        elif column == "cached_at":
            continue
        elif column in numeric_columns:
            row[column] = _number(raw.get(column))
        else:
            row[column] = raw.get(column)
    return row


def normalize_indicators(
    raw_rows: Any,
    *,
    instrument: Instrument,
    start_date: str,
    end_date: str,
) -> list[IndicatorRow]:
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    candidates: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in _frame_to_records(raw_rows):
        row_end = normalize_date(raw.get("end_date"))
        in_range = (
            row_end <= end_iso
            if instrument.market == "A"
            else start_iso <= row_end <= end_iso
        )
        if not in_range:
            raise ValueError(f"indicator end_date outside requested window: {row_end}")
        upstream_code = str(raw.get("ts_code") or "").upper()
        if upstream_code and upstream_code != instrument.upstream_code.upper():
            raise ValueError(
                f"indicator ts_code mismatch: {upstream_code} != {instrument.upstream_code}"
            )
        candidates[row_end].append(raw)

    normalized: list[IndicatorRow] = []
    for row_end, choices in sorted(candidates.items()):
        canonical_choices = [_canonical_indicator(raw, instrument) for raw in choices]
        comparable_fields = set(CANONICAL_INDICATOR_COLUMNS) - {
            "instrument_id",
            "end_date",
            "cached_at",
        }
        conflicts = {
            field: sorted(
                {
                    row.get(field)
                    for row in canonical_choices
                    if row.get(field) is not None
                }
            )
            for field in comparable_fields
        }
        conflicts = {
            field: values for field, values in conflicts.items() if len(values) > 1
        }
        if conflicts and instrument.market != "A":
            raise MappingConflictError(
                f"conflicting indicator duplicates {instrument.upstream_code} {row_end}: "
                f"{json.dumps(conflicts, ensure_ascii=False, sort_keys=True)}"
            )
        selected = max(choices, key=_indicator_score)
        canonical = _canonical_indicator(selected, instrument)
        mirror = _mirror_indicator(selected, instrument)
        report = _report_type(selected.get("ind_type") or selected.get("report_type"))
        normalized.append(
            IndicatorRow(
                end_date=row_end,
                end_date_compact=_compact_date(row_end),
                mirror=mirror,
                canonical=canonical,
                report_type=report,
                ann_date=canonical.get("ann_date"),
                currency=str(selected.get("currency") or instrument.currency or "")
                or None,
            )
        )
    return normalized


_ALIASES = {
    "basic_eps": ("基本每股收益",),
    "diluted_eps": ("稀释每股收益", "摊薄每股收益"),
    "revenue": ("营业收入", "营业额", "净销售额", "收入"),
    "total_revenue": ("营业总收入", "收入总额"),
    "operate_profit": ("营业利润", "经营利润", "经营溢利"),
    "n_income": ("净利润",),
    "net_income": ("净利润",),
    "net_income_attr": (
        "归属于母公司股东的净利润",
        "归母净利润",
        "本公司拥有人应占利润",
    ),
    "total_assets": ("资产总计", "总资产", "资产合计"),
    "total_liab": ("负债合计", "总负债", "负债总额"),
    "total_hldr_eqy_exc_min_int": (
        "归属于母公司股东权益",
        "股东权益合计",
        "权益合计",
    ),
    "n_cashflow_act": (
        "经营活动产生的现金流量净额",
        "经营活动现金流量净额",
        "经营业务现金净额",
    ),
    "n_cashflow_inv_act": (
        "投资活动产生的现金流量净额",
        "投资活动现金流量净额",
    ),
    "n_cash_flows_fnc_act": (
        "筹资活动产生的现金流量净额",
        "筹资活动现金流量净额",
    ),
}


def _pick_alias(items: Mapping[str, Any], column: str) -> float | None:
    for alias in _ALIASES[column]:
        value = _number(items.get(alias))
        if value is not None:
            return value
    return None


def _a_statement_score(raw: Mapping[str, Any]) -> tuple[int, str, int, str]:
    final = int(str(raw.get("update_flag") or "") == "1")
    announced = str(raw.get("f_ann_date") or raw.get("ann_date") or "")
    non_null = sum(value is not None and value != "" for value in raw.values())
    stable = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    return final, announced, non_null, stable


def _normalize_a_statements(
    raw_rows: Any,
    *,
    endpoint: str,
    instrument: Instrument,
    start_date: str,
    end_date: str,
) -> list[StatementRow]:
    statement_type = STATEMENT_TYPES[endpoint]
    _start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for raw in _frame_to_records(raw_rows):
        row_end = normalize_date(raw.get("end_date"))
        if row_end > end_iso:
            raise ValueError(f"statement end_date outside requested window: {row_end}")
        upstream_code = str(raw.get("ts_code") or "").upper()
        if upstream_code and upstream_code != instrument.upstream_code.upper():
            raise ValueError(
                f"statement ts_code mismatch: {upstream_code} != {instrument.upstream_code}"
            )
        report_type = str(raw.get("report_type") or raw.get("end_type") or "NA")
        if len(report_type) > 8:
            raise ValueError(f"report_type too long: {report_type!r}")
        groups[(row_end, report_type)].append(raw)

    normalized: list[StatementRow] = []
    for (row_end, report_type), choices in sorted(groups.items()):
        selected = max(choices, key=_a_statement_score)
        payload = {
            "schema_version": 1,
            "source": SOURCE,
            "endpoint": endpoint,
            "raw_count": len(choices),
            "selected": _json_value(selected),
        }
        values = {
            "instrument_id": instrument.instrument_id,
            "report_type": report_type,
            "end_date": row_end,
            "ann_date": _optional_date(
                selected.get("f_ann_date") or selected.get("ann_date")
            ),
            "statement_type": statement_type,
            "comp_type": str(selected.get("comp_type") or "") or None,
            "basic_eps": _number(selected.get("basic_eps")),
            "diluted_eps": _number(selected.get("diluted_eps")),
            "revenue": _number(
                selected.get("revenue")
                if selected.get("revenue") is not None
                else selected.get("total_revenue")
            ),
            "total_revenue": _number(
                selected.get("total_revenue")
                if selected.get("total_revenue") is not None
                else selected.get("revenue")
            ),
            "operate_profit": _number(selected.get("operate_profit")),
            "n_income": _number(selected.get("n_income")),
            "net_income": _number(
                selected.get("net_income")
                if selected.get("net_income") is not None
                else selected.get("net_profit")
            ),
            "net_income_attr": _number(
                selected.get("net_income_attr_p")
                if selected.get("net_income_attr_p") is not None
                else selected.get("n_income_attr_p")
            ),
            "total_assets": _number(selected.get("total_assets")),
            "total_liab": _number(selected.get("total_liab")),
            "total_hldr_eqy_exc_min_int": _number(
                selected.get("total_hldr_eqy_exc_min_int")
                if selected.get("total_hldr_eqy_exc_min_int") is not None
                else selected.get("total_hldr_eqy_inc_min_int")
            ),
            "n_cashflow_act": _number(selected.get("n_cashflow_act")),
            "n_cashflow_inv_act": _number(selected.get("n_cashflow_inv_act")),
            "n_cash_flows_fnc_act": _number(selected.get("n_cash_flows_fnc_act")),
            "items_json": json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
                allow_nan=False,
            ),
            "currency": instrument.currency or "CNY",
        }
        normalized.append(StatementRow(row_end, report_type, statement_type, values))
    return normalized


def normalize_statements(
    raw_rows: Any,
    *,
    endpoint: str,
    instrument: Instrument,
    start_date: str,
    end_date: str,
    indicator_context: Mapping[str, IndicatorRow],
) -> list[StatementRow]:
    if instrument.market == "A":
        return _normalize_a_statements(
            raw_rows,
            endpoint=endpoint,
            instrument=instrument,
            start_date=start_date,
            end_date=end_date,
        )
    statement_type = STATEMENT_TYPES[endpoint]
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for raw in _frame_to_records(raw_rows):
        row_end = normalize_date(raw.get("end_date"))
        if not start_iso <= row_end <= end_iso:
            raise ValueError(f"statement end_date outside requested window: {row_end}")
        upstream_code = str(raw.get("ts_code") or "").upper()
        if upstream_code and upstream_code != instrument.upstream_code.upper():
            raise ValueError(
                f"statement ts_code mismatch: {upstream_code} != {instrument.upstream_code}"
            )
        indicator = indicator_context.get(row_end)
        report = (
            _report_type(raw.get("ind_type"))
            if instrument.market == "US"
            else indicator.report_type
            if indicator
            else "NA"
        )
        groups[(row_end, report)].append(raw)

    normalized: list[StatementRow] = []
    for (row_end, report), rows in sorted(groups.items()):
        by_name: dict[str, list[Any]] = defaultdict(list)
        for raw in rows:
            name = str(raw.get("ind_name") or "").strip()
            if not name:
                raise ValueError(
                    f"missing ind_name for {endpoint} {instrument.upstream_code}"
                )
            by_name[name].append(_number(raw.get("ind_value")))

        items: dict[str, Any] = {}
        conflicts: dict[str, list[Any]] = {}
        for name, values in sorted(by_name.items()):
            distinct = sorted(
                set(values), key=lambda value: (value is None, str(value))
            )
            items[name] = distinct[0]
            if len(distinct) > 1:
                conflicts[name] = distinct

        indicator = indicator_context.get(row_end)
        payload = {
            "schema_version": 1,
            "source": SOURCE,
            "endpoint": endpoint,
            "raw_count": len(rows),
            "items": items,
            "conflicts": conflicts,
        }
        values = {
            "instrument_id": instrument.instrument_id,
            "report_type": report,
            "end_date": row_end,
            "ann_date": indicator.ann_date if indicator else None,
            "statement_type": statement_type,
            "comp_type": None,
            "basic_eps": _pick_alias(items, "basic_eps"),
            "diluted_eps": _pick_alias(items, "diluted_eps"),
            "revenue": _pick_alias(items, "revenue"),
            "total_revenue": _pick_alias(items, "total_revenue"),
            "operate_profit": _pick_alias(items, "operate_profit"),
            "n_income": _pick_alias(items, "n_income"),
            "net_income": _pick_alias(items, "net_income"),
            "net_income_attr": _pick_alias(items, "net_income_attr"),
            "total_assets": _pick_alias(items, "total_assets"),
            "total_liab": _pick_alias(items, "total_liab"),
            "total_hldr_eqy_exc_min_int": _pick_alias(
                items, "total_hldr_eqy_exc_min_int"
            ),
            "n_cashflow_act": _pick_alias(items, "n_cashflow_act"),
            "n_cashflow_inv_act": _pick_alias(items, "n_cashflow_inv_act"),
            "n_cash_flows_fnc_act": _pick_alias(items, "n_cash_flows_fnc_act"),
            "items_json": json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            "currency": indicator.currency if indicator else instrument.currency,
        }
        normalized.append(StatementRow(row_end, report, statement_type, values))
    return normalized


def _upsert_sql(
    table: str,
    columns: Sequence[str],
    key_columns: set[str],
    *,
    preserve_non_null: bool = False,
) -> str:
    quoted = ",".join(f"`{column}`" for column in columns)
    placeholders = ",".join("%s" for _ in columns)
    updates = []
    for column in columns:
        if column in key_columns:
            continue
        if preserve_non_null and column != "cached_at":
            updates.append(f"`{column}`=COALESCE(excluded.{column},`{column}`)")
        else:
            updates.append(f"`{column}`=excluded.{column}")
    keys = ",".join(f"`{column}`" for column in columns if column in key_columns)
    return (
        f"INSERT INTO `{table}` ({quoted}) VALUES ({placeholders}) "
        f"ON CONFLICT({keys}) DO UPDATE SET {','.join(updates)}"
    )


def _chunks(rows: Sequence[tuple[Any, ...]]) -> Iterable[Sequence[tuple[Any, ...]]]:
    for offset in range(0, len(rows), WRITE_CHUNK_SIZE):
        yield rows[offset : offset + WRITE_CHUNK_SIZE]


def _execute_many(conn: Any, sql: str, rows: Sequence[tuple[Any, ...]]) -> None:
    cur = conn.cursor()
    for chunk in _chunks(rows):
        cur.executemany(sql, chunk)


def _count_indicator_keys(
    conn: Any,
    *,
    table: str,
    instrument: Instrument,
    rows: Sequence[IndicatorRow],
) -> int:
    if table.startswith("mirror_"):
        clauses = " OR ".join("(ts_code=%s AND end_date=%s)" for _ in rows)
        params = [
            item
            for row in rows
            for item in (instrument.upstream_code, row.end_date_compact)
        ]
    else:
        clauses = " OR ".join("(instrument_id=%s AND end_date=%s)" for _ in rows)
        params = [
            item for row in rows for item in (instrument.instrument_id, row.end_date)
        ]
    cur = conn.cursor()
    cur.execute(f"SELECT COUNT(*) AS n FROM `{table}` WHERE {clauses}", params)
    return int(cur.fetchone()["n"])


def _count_statement_keys(conn: Any, rows: Sequence[StatementRow]) -> int:
    clauses = " OR ".join(
        "(instrument_id=%s AND report_type=%s AND end_date=%s AND statement_type=%s)"
        for _ in rows
    )
    params = [
        item
        for row in rows
        for item in (
            row.values["instrument_id"],
            row.report_type,
            row.end_date,
            row.statement_type,
        )
    ]
    cur = conn.cursor()
    cur.execute(
        f"SELECT COUNT(*) AS n FROM `fundamental_financial_statement` WHERE {clauses}",
        params,
    )
    return int(cur.fetchone()["n"])


def _select_keyed_rows(
    conn: Any,
    *,
    table: str,
    key_columns: Sequence[str],
    keys: Sequence[Sequence[Any]],
) -> dict[tuple[Any, ...], dict[str, Any]]:
    if not keys:
        return {}
    clause = " AND ".join(f"`{column}`=%s" for column in key_columns)
    clauses = " OR ".join(f"({clause})" for _ in keys)
    params = [item for key in keys for item in key]
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM `{table}` WHERE {clauses}", params)
    selected: dict[tuple[Any, ...], dict[str, Any]] = {}
    for raw in cur.fetchall():
        row = {str(key): _json_value(value) for key, value in dict(raw).items()}
        selected[tuple(row[column] for column in key_columns)] = row
    return selected


def _manifest_table_entry(
    *,
    table: str,
    key_columns: Sequence[str],
    keys: Sequence[Sequence[Any]],
    before: Mapping[tuple[Any, ...], Mapping[str, Any]],
    after: Mapping[tuple[Any, ...], Mapping[str, Any]],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    new_keys: list[list[Any]] = []
    for raw_key in keys:
        key = tuple(_json_value(value) for value in raw_key)
        before_row = dict(before[key]) if key in before else None
        after_row = dict(after[key]) if key in after else None
        if before_row is None:
            new_keys.append(list(key))
        rows.append(
            {
                "key": list(key),
                "before": before_row,
                "before_hash": _row_hash(before_row),
                "after_hash": _row_hash(after_row),
            }
        )
    return {
        "table": table,
        "key_columns": list(key_columns),
        "new_keys": new_keys,
        "rows": rows,
    }


def _watermark_identity(
    *, endpoint: str, instrument: Instrument
) -> tuple[str, str, str]:
    target = (
        INDICATOR_TARGET if endpoint.endswith("fina_indicator") else STATEMENT_TARGET
    )
    return (
        target,
        SOURCE,
        build_watermark_key(
            endpoint, instrument.market, instrument.upstream_code, SOURCE
        ),
    )


def _capture_watermark(conn: Any, identity: Sequence[Any]) -> dict[str, Any] | None:
    rows = _select_keyed_rows(
        conn,
        table="watermark",
        key_columns=("target", "source", "watermark_key"),
        keys=(identity,),
    )
    return rows.get(tuple(_json_value(value) for value in identity))


def _build_manifest_record(
    *,
    conn: Any,
    instrument: Instrument,
    endpoint: str,
    shard_id: str,
    before_tables: Sequence[
        tuple[
            str,
            Sequence[str],
            Sequence[Sequence[Any]],
            Mapping[tuple[Any, ...], Mapping[str, Any]],
        ]
    ],
    before_watermark: Mapping[str, Any] | None,
) -> dict[str, Any]:
    tables = []
    for table, key_columns, keys, before in before_tables:
        after = _select_keyed_rows(
            conn, table=table, key_columns=key_columns, keys=keys
        )
        tables.append(
            _manifest_table_entry(
                table=table,
                key_columns=key_columns,
                keys=keys,
                before=before,
                after=after,
            )
        )
    watermark_id = _watermark_identity(endpoint=endpoint, instrument=instrument)
    after_watermark = _capture_watermark(conn, watermark_id)
    return {
        "shard_id": shard_id,
        "market": instrument.market,
        "symbol": instrument.upstream_code,
        "instrument_id": instrument.instrument_id,
        "endpoint": endpoint,
        "tables": tables,
        "watermark": {
            "table": "watermark",
            "key_columns": ["target", "source", "watermark_key"],
            "key": [_json_value(value) for value in watermark_id],
            "before": dict(before_watermark) if before_watermark else None,
            "before_hash": _row_hash(before_watermark),
            "after_hash": _row_hash(after_watermark),
        },
    }


def _apply_indicator_rows(
    conn: Any,
    *,
    instrument: Instrument,
    endpoint: str,
    rows: Sequence[IndicatorRow],
    covered_through: str,
    fetched_at: str,
    ingest_run_id: str,
    connection_factory: ConnectionFactory,
    write_mirror: bool,
) -> CanonicalWriteResult:
    table = None
    if write_mirror:
        table = f"mirror_{instrument.market.lower()}_fina_indicator"
        mirror_columns = (
            HK_MIRROR_COLUMNS if instrument.market == "HK" else US_MIRROR_COLUMNS
        )
        mirror_values = [
            tuple(
                {**row.mirror, "cached_at": fetched_at}.get(column)
                for column in mirror_columns
            )
            for row in rows
        ]
        _execute_many(
            conn,
            _upsert_sql(table, mirror_columns, {"ts_code", "end_date"}),
            mirror_values,
        )
    sink_result = write_canonical_rows(
        endpoint,
        [
            {
                "instrument_id": instrument.instrument_id,
                "ts_code": instrument.upstream_code,
                **row.canonical,
            }
            for row in rows
        ],
        conn=conn,
        connection_factory=connection_factory,
        mirror_table=table,
        lineage_source=SOURCE,
        fetched_at=fetched_at,
        ingest_run_id=ingest_run_id,
        quality_status="VERIFIED",
    )
    if not sink_result.ok:
        raise FinancialBackfillError(
            f"canonical sink {sink_result.status}: {sink_result.error or 'unknown error'}"
        )
    advance_watermark(
        conn,
        target=INDICATOR_TARGET,
        source=SOURCE,
        watermark_key=build_watermark_key(
            endpoint, instrument.market, instrument.upstream_code, SOURCE
        ),
        last_complete_date=covered_through,
    )
    return sink_result


def write_indicator_rows(
    *,
    instrument: Instrument,
    endpoint: str,
    rows: Sequence[IndicatorRow],
    covered_through: str,
    connection_factory: ConnectionFactory = get_connection,
    replay: bool = False,
    manifest_writer: RepairManifestWriter | None = None,
    shard_id: str = "standalone",
    write_mirror: bool = True,
) -> WriteResult:
    if not rows:
        raise ValueError("refusing to write an empty indicator batch")
    if instrument.market == "A":
        write_mirror = False
    table = (
        f"mirror_{instrument.market.lower()}_fina_indicator" if write_mirror else None
    )
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    ingest_run_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"fin-data:{shard_id}:{endpoint}:{instrument.instrument_id}:{fetched_at}",
        )
    )
    conn = connection_factory()
    manifest_record_id: str | None = None
    try:
        before_mirror = (
            _count_indicator_keys(conn, table=table, instrument=instrument, rows=rows)
            if table
            else 0
        )
        before_canonical = _count_indicator_keys(
            conn,
            table="fundamental_fina_indicator",
            instrument=instrument,
            rows=rows,
        )
        before_tables = []
        before_watermark = None
        if manifest_writer:
            canonical_keys = [(instrument.instrument_id, row.end_date) for row in rows]
            before_tables = [
                (
                    "fundamental_fina_indicator",
                    ("instrument_id", "end_date"),
                    canonical_keys,
                    _select_keyed_rows(
                        conn,
                        table="fundamental_fina_indicator",
                        key_columns=("instrument_id", "end_date"),
                        keys=canonical_keys,
                    ),
                ),
            ]
            if table:
                mirror_keys = [
                    (instrument.upstream_code, row.end_date_compact) for row in rows
                ]
                before_tables.insert(
                    0,
                    (
                        table,
                        ("ts_code", "end_date"),
                        mirror_keys,
                        _select_keyed_rows(
                            conn,
                            table=table,
                            key_columns=("ts_code", "end_date"),
                            keys=mirror_keys,
                        ),
                    ),
                )
            before_watermark = _capture_watermark(
                conn, _watermark_identity(endpoint=endpoint, instrument=instrument)
            )
        try:
            sink_result = _apply_indicator_rows(
                conn,
                instrument=instrument,
                endpoint=endpoint,
                rows=rows,
                covered_through=covered_through,
                fetched_at=fetched_at,
                ingest_run_id=ingest_run_id,
                connection_factory=connection_factory,
                write_mirror=write_mirror,
            )
            if manifest_writer:
                manifest_record_id = manifest_writer.prepare(
                    _build_manifest_record(
                        conn=conn,
                        instrument=instrument,
                        endpoint=endpoint,
                        shard_id=shard_id,
                        before_tables=before_tables,
                        before_watermark=before_watermark,
                    )
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        if manifest_writer and manifest_record_id:
            try:
                manifest_writer.mark_committed(manifest_record_id)
            except OSError:
                # The fsync'd prepared entry still contains both before-images
                # and after hashes and can be reconciled safely by repair tooling.
                pass
        after_mirror = (
            _count_indicator_keys(conn, table=table, instrument=instrument, rows=rows)
            if table
            else 0
        )
        after_canonical = _count_indicator_keys(
            conn,
            table="fundamental_fina_indicator",
            instrument=instrument,
            rows=rows,
        )
        replay_new = 0
        if replay:
            _apply_indicator_rows(
                conn,
                instrument=instrument,
                endpoint=endpoint,
                rows=rows,
                covered_through=covered_through,
                fetched_at=fetched_at,
                ingest_run_id=ingest_run_id,
                connection_factory=connection_factory,
                write_mirror=write_mirror,
            )
            conn.commit()
            replay_mirror = (
                _count_indicator_keys(
                    conn, table=table, instrument=instrument, rows=rows
                )
                if table
                else 0
            )
            replay_canonical = _count_indicator_keys(
                conn,
                table="fundamental_fina_indicator",
                instrument=instrument,
                rows=rows,
            )
            replay_new = (replay_mirror - after_mirror) + (
                replay_canonical - after_canonical
            )
        return WriteResult(
            mirror_upserts=len(rows) if table else 0,
            canonical_upserts=sink_result.written,
            mirror_new_keys=after_mirror - before_mirror,
            canonical_new_keys=after_canonical - before_canonical,
            replay_new_keys=replay_new,
            watermark_advanced=sink_result.ok,
            manifest_record_id=manifest_record_id,
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _apply_statement_rows(
    conn: Any,
    *,
    instrument: Instrument,
    endpoint: str,
    rows: Sequence[StatementRow],
    covered_through: str,
    fetched_at: str,
    ingest_run_id: str,
) -> CanonicalWriteResult:
    sink_result = write_canonical_rows(
        endpoint,
        [
            {
                "instrument_id": instrument.instrument_id,
                "ts_code": instrument.upstream_code,
                **row.values,
            }
            for row in rows
        ],
        conn=conn,
        mirror_table=None,
        lineage_source=SOURCE,
        fetched_at=fetched_at,
        ingest_run_id=ingest_run_id,
        quality_status="VERIFIED",
    )
    if not sink_result.ok:
        raise FinancialBackfillError(
            f"canonical sink {sink_result.status}: {sink_result.error or 'unknown error'}"
        )
    advance_watermark(
        conn,
        target=STATEMENT_TARGET,
        source=SOURCE,
        watermark_key=build_watermark_key(
            endpoint, instrument.market, instrument.upstream_code, SOURCE
        ),
        last_complete_date=covered_through,
    )
    return sink_result


def write_statement_rows(
    *,
    instrument: Instrument,
    endpoint: str,
    rows: Sequence[StatementRow],
    covered_through: str,
    connection_factory: ConnectionFactory = get_connection,
    replay: bool = False,
    manifest_writer: RepairManifestWriter | None = None,
    shard_id: str = "standalone",
) -> WriteResult:
    if not rows:
        raise ValueError("refusing to write an empty statement batch")
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    ingest_run_id = str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"fin-data:{shard_id}:{endpoint}:{instrument.instrument_id}:{fetched_at}",
        )
    )
    conn = connection_factory()
    manifest_record_id: str | None = None
    try:
        before = _count_statement_keys(conn, rows)
        before_tables = []
        before_watermark = None
        if manifest_writer:
            statement_keys = [
                (
                    row.values["instrument_id"],
                    row.report_type,
                    row.end_date,
                    row.statement_type,
                )
                for row in rows
            ]
            before_tables = [
                (
                    "fundamental_financial_statement",
                    ("instrument_id", "report_type", "end_date", "statement_type"),
                    statement_keys,
                    _select_keyed_rows(
                        conn,
                        table="fundamental_financial_statement",
                        key_columns=(
                            "instrument_id",
                            "report_type",
                            "end_date",
                            "statement_type",
                        ),
                        keys=statement_keys,
                    ),
                )
            ]
            before_watermark = _capture_watermark(
                conn, _watermark_identity(endpoint=endpoint, instrument=instrument)
            )
        try:
            sink_result = _apply_statement_rows(
                conn,
                instrument=instrument,
                endpoint=endpoint,
                rows=rows,
                covered_through=covered_through,
                fetched_at=fetched_at,
                ingest_run_id=ingest_run_id,
            )
            if manifest_writer:
                manifest_record_id = manifest_writer.prepare(
                    _build_manifest_record(
                        conn=conn,
                        instrument=instrument,
                        endpoint=endpoint,
                        shard_id=shard_id,
                        before_tables=before_tables,
                        before_watermark=before_watermark,
                    )
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        if manifest_writer and manifest_record_id:
            try:
                manifest_writer.mark_committed(manifest_record_id)
            except OSError:
                pass
        after = _count_statement_keys(conn, rows)
        replay_new = 0
        if replay:
            _apply_statement_rows(
                conn,
                instrument=instrument,
                endpoint=endpoint,
                rows=rows,
                covered_through=covered_through,
                fetched_at=fetched_at,
                ingest_run_id=ingest_run_id,
            )
            conn.commit()
            replay_new = _count_statement_keys(conn, rows) - after
        return WriteResult(
            mirror_upserts=0,
            canonical_upserts=sink_result.written,
            mirror_new_keys=0,
            canonical_new_keys=after - before,
            replay_new_keys=replay_new,
            watermark_advanced=True,
            manifest_record_id=manifest_record_id,
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _is_rate_limit_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "429",
            "频率",
            "限流",
            "rate limit",
            "too many request",
            "每分钟",
        )
    )


def fetch_endpoint(
    endpoint: str,
    instrument: Instrument,
    *,
    start_date: str,
    end_date: str,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | CompositeAdaptiveLimiter,
    fetch_call: FetchCall = tushare_call,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    on_limiter_event: Callable[[dict[str, Any]], None] | None = None,
    on_attempt: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], float]:
    attempt = 0
    while True:
        limiter.wait()
        if hasattr(limiter, "drain_events") and on_limiter_event:
            for event in limiter.drain_events():
                on_limiter_event(event)
        started = time.monotonic()
        if on_attempt:
            on_attempt()
        try:
            value = fetch_call(
                UPSTREAM_APIS.get(endpoint, endpoint),
                ttl=0,
                ts_code=instrument.upstream_code,
                start_date=_compact_date(start_date),
                end_date=_compact_date(end_date),
            )
        except Exception as exc:
            if not _is_rate_limit_error(exc):
                raise
            if not hasattr(limiter, "on_rate_limit") or attempt >= max(
                0, rate_limit_retries
            ):
                raise RateLimitError(
                    f"{endpoint}: rate limit retries exhausted: {exc}"
                ) from exc
            event = limiter.on_rate_limit(
                endpoint=endpoint,
                attempt=attempt,
                error=exc,
                retry_after_s=_retry_after_seconds(exc),
            )
            if on_limiter_event:
                on_limiter_event(event)
            limiter.sleep_backoff(float(event["backoff_s"]))
            attempt += 1
            continue
        return _frame_to_records(value), time.monotonic() - started


def _shift_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(month=2, day=28, year=value.year + years)


def iter_history_windows(
    instrument: Instrument,
    *,
    start_date: str,
    end_date: str,
    years: int = DEFAULT_HISTORY_WINDOW_YEARS,
) -> list[tuple[str, str]]:
    """Build full-history, non-overlapping announcement-date windows."""

    if years <= 0:
        raise ValueError("history window years must be positive")
    start = date.fromisoformat(normalize_date(start_date))
    end = date.fromisoformat(normalize_date(end_date))
    windows: list[tuple[str, str]] = []
    cursor = start
    while cursor <= end:
        window_end = min(end, _shift_years(cursor, years) - timedelta(days=1))
        windows.append((cursor.isoformat(), window_end.isoformat()))
        cursor = window_end + timedelta(days=1)
    return windows


def fetch_endpoint_complete(
    endpoint: str,
    instrument: Instrument,
    *,
    start_date: str,
    end_date: str,
    limiter: FixedIntervalLimiter | GlobalAdaptiveLimiter | CompositeAdaptiveLimiter,
    fetch_call: FetchCall = tushare_call,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    window_years: int = DEFAULT_HISTORY_WINDOW_YEARS,
    on_limiter_event: Callable[[dict[str, Any]], None] | None = None,
    on_attempt: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], float, list[dict[str, Any]]]:
    """Fetch all A-share history, recursively splitting any capped window."""

    collected: list[dict[str, Any]] = []
    elapsed_total = 0.0
    completed_windows: list[dict[str, Any]] = []

    def fetch_window(window_start: str, window_end: str) -> None:
        nonlocal elapsed_total
        rows, elapsed = fetch_endpoint(
            endpoint,
            instrument,
            start_date=window_start,
            end_date=window_end,
            limiter=limiter,
            fetch_call=fetch_call,
            rate_limit_retries=rate_limit_retries,
            on_limiter_event=on_limiter_event,
            on_attempt=on_attempt,
        )
        elapsed_total += elapsed
        limit = ROW_LIMITS[endpoint]
        if len(rows) >= limit:
            left = date.fromisoformat(window_start)
            right = date.fromisoformat(window_end)
            if left >= right:
                raise FinancialBackfillError(
                    f"suspected truncation in one-day window: rows={len(rows)} limit={limit}"
                )
            midpoint = left + (right - left) // 2
            fetch_window(left.isoformat(), midpoint.isoformat())
            fetch_window((midpoint + timedelta(days=1)).isoformat(), right.isoformat())
            return
        collected.extend(rows)
        completed_windows.append(
            {"start_date": window_start, "end_date": window_end, "rows": len(rows)}
        )

    for window_start, window_end in iter_history_windows(
        instrument,
        start_date=start_date,
        end_date=end_date,
        years=window_years,
    ):
        fetch_window(window_start, window_end)
    return collected, elapsed_total, completed_windows


def _retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def load_indicator_context(
    instrument: Instrument,
    *,
    start_date: str,
    end_date: str,
    connection_factory: ConnectionFactory = get_connection,
) -> dict[str, IndicatorRow]:
    """Load the already-completed indicator parent for a statement parent."""
    table = f"mirror_{instrument.market.lower()}_fina_indicator"
    conn = connection_factory()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT * FROM `{table}` WHERE ts_code=%s AND end_date>=%s AND end_date<=%s",
            (
                instrument.upstream_code,
                _compact_date(start_date),
                _compact_date(end_date),
            ),
        )
        raw_rows = [dict(row) for row in cur.fetchall()]
    finally:
        conn.rollback()
        conn.close()
    rows = normalize_indicators(
        raw_rows,
        instrument=instrument,
        start_date=start_date,
        end_date=end_date,
    )
    return {row.end_date: row for row in rows}


def _primary_keys(
    endpoint: str,
    instrument: Instrument,
    rows: Sequence[IndicatorRow] | Sequence[StatementRow],
) -> list[list[Any]]:
    if endpoint.endswith("fina_indicator"):
        return [
            [
                instrument.upstream_code,
                row.end_date_compact,
                instrument.instrument_id,
                row.end_date,
            ]
            for row in rows
            if isinstance(row, IndicatorRow)
        ]
    return [
        [instrument.instrument_id, row.report_type, row.end_date, row.statement_type]
        for row in rows
        if isinstance(row, StatementRow)
    ]


def _watermark_complete(
    *,
    endpoint: str,
    instrument: Instrument,
    end_date: str,
    connection_factory: ConnectionFactory,
) -> bool:
    target, source, watermark_key = _watermark_identity(
        endpoint=endpoint, instrument=instrument
    )
    conn = connection_factory()
    try:
        value = read_watermark(
            conn,
            target=target,
            source=source,
            watermark_key=watermark_key,
        )
        return value is not None and value >= normalize_date(end_date)
    finally:
        conn.rollback()
        conn.close()


def run_backfill(
    instruments: Sequence[Instrument],
    *,
    start_date: str,
    end_date: str,
    dry_run: bool,
    rate_per_min: float = DEFAULT_FINANCE_RATE_PER_MIN,
    replay: bool = False,
    fetch_call: FetchCall = tushare_call,
    connection_factory: ConnectionFactory = get_connection,
    log: Logger | None = print,
    endpoints: Sequence[str] | None = None,
    limiter: FixedIntervalLimiter
    | GlobalAdaptiveLimiter
    | CompositeAdaptiveLimiter
    | None = None,
    endpoint_limiters: Mapping[
        str, FixedIntervalLimiter | GlobalAdaptiveLimiter | CompositeAdaptiveLimiter
    ]
    | None = None,
    rate_limit_retries: int = DEFAULT_RATE_LIMIT_RETRIES,
    history_window_years: int = DEFAULT_HISTORY_WINDOW_YEARS,
    resume: bool = False,
    canonical_only: bool = False,
    manifest_writer: RepairManifestWriter | None = None,
    shard_id: str = "standalone",
    should_yield: Callable[[], str | None] | None = None,
    heartbeat: Callable[[], None] | None = None,
) -> dict[str, Any]:
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    if start_iso > end_iso:
        raise ValueError("start_date must be <= end_date")
    limiter = limiter or GlobalAdaptiveLimiter(rate_per_min=rate_per_min)
    selected_endpoints = tuple(endpoints) if endpoints is not None else None
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "rate_per_min": rate_per_min,
        "history_window_years": history_window_years,
        "resume": resume,
        "canonical_only": canonical_only,
        "start_date": start_iso,
        "end_date": end_iso,
        "instruments": len(instruments),
        "api_calls": 0,
        "api_success": 0,
        "api_latency_ms_total": 0.0,
        "raw_rows": 0,
        "mirror_upserts": 0,
        "canonical_upserts": 0,
        "mirror_new_keys": 0,
        "canonical_new_keys": 0,
        "replay_new_keys": 0,
        "watermarks_advanced": 0,
        "watermarks_skipped_complete": 0,
        "failures": [],
        "batches": [],
        "manifest_records": [],
        "rate_limit_events": [],
        "aborted_rate_limit": False,
        "yielded": None,
    }

    def record_limiter_event(event: dict[str, Any]) -> None:
        report["rate_limit_events"].append(event)
        if log:
            if event["kind"] == "rate_limit_downshift":
                log(
                    f"[rate-downshift] {event['endpoint']} "
                    f"{event['old_rate_per_min']:.0f}→"
                    f"{event['new_rate_per_min']:.0f}/min "
                    f"backoff={event['backoff_s']:.0f}s"
                )
            else:
                log(
                    f"[rate-recovery] {event['old_rate_per_min']:.0f}→"
                    f"{event['new_rate_per_min']:.0f}/min"
                )

    def record_attempt() -> None:
        report["api_calls"] += 1

    for instrument in instruments:
        indicator_context: dict[str, IndicatorRow] = {}
        instrument_endpoints = selected_endpoints or ENDPOINTS[instrument.market]
        invalid = [
            endpoint
            for endpoint in instrument_endpoints
            if endpoint not in ENDPOINTS[instrument.market]
        ]
        if invalid:
            raise ValueError(
                f"endpoints do not belong to {instrument.market}: {invalid}"
            )
        if (
            instrument.market != "A"
            and instrument_endpoints
            and not instrument_endpoints[0].endswith("fina_indicator")
        ):
            indicator_context = load_indicator_context(
                instrument,
                start_date=start_iso,
                end_date=end_iso,
                connection_factory=connection_factory,
            )
        for endpoint in instrument_endpoints:
            status = should_yield() if should_yield else None
            if status:
                report["yielded"] = status
                return _finalize_report(report)
            try:
                if resume and _watermark_complete(
                    endpoint=endpoint,
                    instrument=instrument,
                    end_date=end_iso,
                    connection_factory=connection_factory,
                ):
                    report["watermarks_skipped_complete"] += 1
                    if log:
                        log(
                            f"[resume-skip] {instrument.market} "
                            f"{instrument.upstream_code} {endpoint}"
                        )
                    continue
                active_limiter = (
                    endpoint_limiters.get(endpoint, limiter)
                    if endpoint_limiters
                    else limiter
                )
                window_details: list[dict[str, Any]] = []
                if instrument.market == "A":
                    raw_rows, elapsed, window_details = fetch_endpoint_complete(
                        endpoint,
                        instrument,
                        start_date=start_iso,
                        end_date=end_iso,
                        limiter=active_limiter,
                        fetch_call=fetch_call,
                        rate_limit_retries=rate_limit_retries,
                        window_years=history_window_years,
                        on_limiter_event=record_limiter_event,
                        on_attempt=record_attempt,
                    )
                else:
                    raw_rows, elapsed = fetch_endpoint(
                        endpoint,
                        instrument,
                        start_date=start_iso,
                        end_date=end_iso,
                        limiter=active_limiter,
                        fetch_call=fetch_call,
                        rate_limit_retries=rate_limit_retries,
                        on_limiter_event=record_limiter_event,
                        on_attempt=record_attempt,
                    )
                report["api_latency_ms_total"] += elapsed * 1000
                report["api_success"] += len(window_details) or 1
                report["raw_rows"] += len(raw_rows)
                if not raw_rows:
                    unsupported_note = KNOWN_UPSTREAM_UNSUPPORTED.get(
                        (instrument.market, instrument.upstream_code)
                    )
                    if unsupported_note:
                        raise UpstreamUnsupportedError(unsupported_note)
                    raise FinancialBackfillError("empty response")
                if instrument.market != "A" and len(raw_rows) >= ROW_LIMITS[endpoint]:
                    raise FinancialBackfillError(
                        f"suspected truncation: rows={len(raw_rows)} limit={ROW_LIMITS[endpoint]}"
                    )
                if endpoint.endswith("fina_indicator"):
                    rows: Sequence[IndicatorRow] | Sequence[StatementRow] = (
                        normalize_indicators(
                            raw_rows,
                            instrument=instrument,
                            start_date=start_iso,
                            end_date=end_iso,
                        )
                    )
                    if not rows:
                        raise FinancialBackfillError("no valid indicator rows")
                    indicator_context = {
                        row.end_date: row
                        for row in rows
                        if isinstance(row, IndicatorRow)
                    }
                    mirror_count = (
                        len(rows)
                        if instrument.market != "A" and not canonical_only
                        else 0
                    )
                else:
                    rows = normalize_statements(
                        raw_rows,
                        endpoint=endpoint,
                        instrument=instrument,
                        start_date=start_iso,
                        end_date=end_iso,
                        indicator_context=indicator_context,
                    )
                    if not rows:
                        raise FinancialBackfillError("no valid statement rows")
                    mirror_count = 0
                keys = _primary_keys(endpoint, instrument, rows)
                batch = {
                    "market": instrument.market,
                    "symbol": instrument.upstream_code,
                    "endpoint": endpoint,
                    "raw_rows": len(raw_rows),
                    "mirror_rows": mirror_count,
                    "canonical_rows": len(rows),
                    "windows": window_details,
                    "primary_keys": keys,
                }
                if dry_run:
                    report["mirror_upserts"] += mirror_count
                    report["canonical_upserts"] += len(rows)
                    if log:
                        log(
                            f"[dry-run] {instrument.market} {instrument.upstream_code} "
                            f"{endpoint}: raw={len(raw_rows)} mirror={mirror_count} "
                            f"canonical={len(rows)} keys={json.dumps(keys, ensure_ascii=False)}"
                        )
                elif endpoint.endswith("fina_indicator"):
                    result = write_indicator_rows(
                        instrument=instrument,
                        endpoint=endpoint,
                        rows=rows,
                        covered_through=end_iso,
                        connection_factory=connection_factory,
                        replay=replay,
                        manifest_writer=manifest_writer,
                        shard_id=shard_id,
                        write_mirror=instrument.market != "A" and not canonical_only,
                    )
                    _accumulate_write_result(report, result)
                    if log:
                        log(
                            f"[written] {instrument.market} {instrument.upstream_code} "
                            f"{endpoint}: mirror={result.mirror_upserts} "
                            f"canonical={result.canonical_upserts} "
                            f"new={result.mirror_new_keys + result.canonical_new_keys} "
                            f"replay_new={result.replay_new_keys}"
                        )
                else:
                    result = write_statement_rows(
                        instrument=instrument,
                        endpoint=endpoint,
                        rows=rows,
                        covered_through=end_iso,
                        connection_factory=connection_factory,
                        replay=replay,
                        manifest_writer=manifest_writer,
                        shard_id=shard_id,
                    )
                    _accumulate_write_result(report, result)
                    if log:
                        log(
                            f"[written] {instrument.market} {instrument.upstream_code} "
                            f"{endpoint}: canonical={result.canonical_upserts} "
                            f"new={result.canonical_new_keys} "
                            f"replay_new={result.replay_new_keys}"
                        )
                report["batches"].append(batch)
            except BackfillControlYield as exc:
                report["yielded"] = exc.status
                return _finalize_report(report)
            except RateLimitError as exc:
                _record_failure(report, instrument, endpoint, "rate_limit", exc)
                if log:
                    log(
                        f"[rate-limit-no-watermark] {instrument.upstream_code} "
                        f"{endpoint}: {exc}"
                    )
            except UpstreamUnsupportedError as exc:
                _record_failure(
                    report, instrument, endpoint, "permanent_unsupported", exc
                )
                if log:
                    log(
                        f"[unsupported-no-watermark] {instrument.upstream_code} "
                        f"{endpoint}: {exc}"
                    )
            except MappingConflictError as exc:
                _record_failure(report, instrument, endpoint, "mapping_conflict", exc)
                if log:
                    log(
                        f"[mapping-conflict] {instrument.upstream_code} {endpoint}: {exc}"
                    )
            except FinancialBackfillError as exc:
                _record_failure(report, instrument, endpoint, "empty_or_truncated", exc)
                if log:
                    log(f"[no-watermark] {instrument.upstream_code} {endpoint}: {exc}")
            except Exception as exc:  # noqa: BLE001 - isolate one endpoint/instrument shard
                _record_failure(
                    report, instrument, endpoint, "api_mapping_or_write", exc
                )
                if log:
                    log(
                        f"[failed-no-watermark] {instrument.upstream_code} {endpoint}: {exc}"
                    )
            finally:
                if heartbeat:
                    heartbeat()
    return _finalize_report(report)


def _record_failure(
    report: dict[str, Any],
    instrument: Instrument,
    endpoint: str,
    kind: str,
    exc: Exception,
) -> None:
    report["failures"].append(
        {
            "market": instrument.market,
            "symbol": instrument.upstream_code,
            "endpoint": endpoint,
            "kind": kind,
            "error": str(exc)[:500],
            "retryable": is_retryable_job_error(exc),
            "watermark_advanced": False,
        }
    )


def _accumulate_write_result(report: dict[str, Any], result: WriteResult) -> None:
    report["mirror_upserts"] += result.mirror_upserts
    report["canonical_upserts"] += result.canonical_upserts
    report["mirror_new_keys"] += result.mirror_new_keys
    report["canonical_new_keys"] += result.canonical_new_keys
    report["replay_new_keys"] += result.replay_new_keys
    report["watermarks_advanced"] += int(result.watermark_advanced)
    if result.manifest_record_id:
        report["manifest_records"].append(result.manifest_record_id)


def _finalize_report(report: dict[str, Any]) -> dict[str, Any]:
    successes = int(report["api_success"])
    report["avg_api_latency_ms"] = (
        round(float(report["api_latency_ms_total"]) / successes, 1)
        if successes
        else None
    )
    report.pop("api_latency_ms_total", None)
    report["failure_count"] = len(report["failures"])
    return report


def summarize_shard_reports(
    shard_reports: Sequence[Mapping[str, Any]],
    *,
    run_id: str,
    phases: Sequence[str],
    micro_shard_size: int,
    manifest_paths: Mapping[str, str],
) -> dict[str, Any]:
    count_fields = (
        "instruments",
        "api_calls",
        "api_success",
        "raw_rows",
        "mirror_upserts",
        "canonical_upserts",
        "mirror_new_keys",
        "canonical_new_keys",
        "replay_new_keys",
        "watermarks_advanced",
        "watermarks_skipped_complete",
        "failure_count",
    )
    totals: dict[str, Any] = {
        field: sum(int(report.get(field) or 0) for report in shard_reports)
        for field in count_fields
    }
    totals["aborted_rate_limit"] = any(
        bool(report.get("aborted_rate_limit")) for report in shard_reports
    )
    totals["rate_limit_events"] = [
        event
        for report in shard_reports
        for event in report.get("rate_limit_events", [])
    ]
    totals["failures"] = [
        failure for report in shard_reports for failure in report.get("failures", [])
    ]
    return {
        "run_id": run_id,
        "phases": list(phases),
        "micro_shard_size": micro_shard_size,
        "manifest_paths": dict(manifest_paths),
        "totals": totals,
        "shards": list(shard_reports),
    }


def _report_exit_code(report: Mapping[str, Any]) -> int:
    """Fail closed for both a global abort and any partial shard failure."""
    totals = report.get("totals") or {}
    if totals.get("aborted_rate_limit"):
        return 2
    return 1 if int(totals.get("failure_count") or 0) > 0 else 0


_REPAIR_TABLES = {
    "mirror_hk_fina_indicator",
    "mirror_us_fina_indicator",
    "fundamental_fina_indicator",
    "fundamental_financial_statement",
    "watermark",
}


def _read_manifest_records(
    path: str | os.PathLike[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    prepared: list[dict[str, Any]] = []
    committed: set[str] = set()
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            payload = json.loads(line)
            if payload.get("kind") == "prepared":
                prepared.append(payload)
            elif payload.get("kind") == "committed":
                committed.add(str(payload.get("record_id")))
    return prepared, committed


def _delete_exact(
    conn: Any, *, table: str, key_columns: Sequence[str], key: Sequence[Any]
) -> None:
    where = " AND ".join(f"`{column}`=%s" for column in key_columns)
    cur = conn.cursor()
    cur.execute(f"DELETE FROM `{table}` WHERE {where}", tuple(key))


def _restore_row(
    conn: Any,
    *,
    table: str,
    key_columns: Sequence[str],
    before: Mapping[str, Any],
) -> None:
    columns = tuple(before)
    sql = _upsert_sql(table, columns, set(key_columns))
    cur = conn.cursor()
    cur.execute(sql, tuple(before[column] for column in columns))


def repair_from_manifest(
    manifest_path: str | os.PathLike[str],
    *,
    run_id: str | None = None,
    shard_ids: Sequence[str] | None = None,
    apply: bool = False,
    confirm: str | None = None,
    connection_factory: ConnectionFactory = get_connection,
) -> dict[str, Any]:
    """Plan or apply hash-guarded, key-exact repair in reverse commit order."""
    if apply and confirm != "REPAIR":
        raise ValueError("apply requires confirm='REPAIR'")
    prepared, committed = _read_manifest_records(manifest_path)
    requested_shards = set(shard_ids or ())
    selected = [
        record
        for record in prepared
        if str(record.get("record_id")) in committed
        and (run_id is None or record.get("run_id") == run_id)
        and (not requested_shards or record.get("shard_id") in requested_shards)
    ]
    report: dict[str, Any] = {
        "manifest_path": str(Path(manifest_path)),
        "apply": apply,
        "records": len(selected),
        "rows_restore": 0,
        "new_keys_delete": 0,
        "watermarks_restore": 0,
        "watermarks_delete": 0,
        "conflicts": [],
        "prepared_without_commit_marker": [
            str(record.get("record_id"))
            for record in prepared
            if str(record.get("record_id")) not in committed
        ],
    }
    conn = connection_factory()
    operations: list[tuple[str, Sequence[str], Sequence[Any], Any]] = []
    try:
        for record in reversed(selected):
            for table_entry in reversed(record.get("tables") or []):
                table = str(table_entry["table"])
                if table not in _REPAIR_TABLES:
                    raise ValueError(f"manifest table not allowed: {table}")
                key_columns = tuple(table_entry["key_columns"])
                for row_entry in reversed(table_entry.get("rows") or []):
                    key = tuple(row_entry["key"])
                    current = _select_keyed_rows(
                        conn,
                        table=table,
                        key_columns=key_columns,
                        keys=(key,),
                    ).get(tuple(_json_value(value) for value in key))
                    if _row_hash(current) != row_entry.get("after_hash"):
                        report["conflicts"].append(
                            {
                                "record_id": record["record_id"],
                                "table": table,
                                "key": list(key),
                                "reason": "current row differs from manifest after_hash",
                            }
                        )
                        continue
                    before = row_entry.get("before")
                    operations.append((table, key_columns, key, before))
                    if before is None:
                        report["new_keys_delete"] += 1
                    else:
                        report["rows_restore"] += 1
            watermark = record.get("watermark") or {}
            if watermark:
                table = str(watermark.get("table") or "watermark")
                if table != "watermark":
                    raise ValueError(f"manifest watermark table not allowed: {table}")
                key_columns = tuple(watermark["key_columns"])
                key = tuple(watermark["key"])
                current = _select_keyed_rows(
                    conn,
                    table=table,
                    key_columns=key_columns,
                    keys=(key,),
                ).get(tuple(_json_value(value) for value in key))
                if _row_hash(current) != watermark.get("after_hash"):
                    report["conflicts"].append(
                        {
                            "record_id": record["record_id"],
                            "table": table,
                            "key": list(key),
                            "reason": "current watermark differs from manifest after_hash",
                        }
                    )
                else:
                    before = watermark.get("before")
                    operations.append((table, key_columns, key, before))
                    if before is None:
                        report["watermarks_delete"] += 1
                    else:
                        report["watermarks_restore"] += 1
        if report["conflicts"]:
            conn.rollback()
        elif apply:
            for table, key_columns, key, before in operations:
                if before is None:
                    _delete_exact(
                        conn,
                        table=table,
                        key_columns=key_columns,
                        key=key,
                    )
                else:
                    _restore_row(
                        conn,
                        table=table,
                        key_columns=key_columns,
                        before=before,
                    )
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    report["safe_to_apply"] = not report["conflicts"]
    return report


def load_instruments(
    *,
    market: str,
    codes: Sequence[str] | None,
    limit: int | None,
    connection_factory: ConnectionFactory = get_connection,
) -> list[Instrument]:
    normalized_market = market.upper()
    if normalized_market not in ENDPOINTS:
        raise ValueError(f"unsupported market: {market}")
    conn = connection_factory()
    try:
        cur = conn.cursor()
        if normalized_market == "A":
            equity_sql = (
                "SELECT id,symbol,code,market,currency,list_date FROM core_instruments "
                "WHERE market IN ('SH','SZ','BJ') AND ("
                "UPPER(COALESCE(asset_type,'')) IN ('EQUITY','STOCK','A_STOCK','ASHARE') "
                "OR LOWER(COALESCE(instrument_type,''))='equity') "
                "AND COALESCE(list_status,'')<>'D' "
                "AND UPPER(COALESCE(instrument_type,''))<>'QUARANTINE' "
                "AND LOWER(COALESCE(governance_flag,'active'))<>'quarantine' ORDER BY id"
            )
            legacy_sql = (
                "SELECT id,symbol,code,market,currency,list_date FROM core_instruments "
                "WHERE market IN ('SH','SZ','BJ') AND asset_type='EQUITY' "
                "AND COALESCE(list_status,'')<>'D' "
                "AND UPPER(COALESCE(instrument_type,''))<>'QUARANTINE' ORDER BY id"
            )
            try:
                cur.execute(equity_sql)
            except Exception:
                conn.rollback()
                cur.execute(legacy_sql)
        else:
            from core.us_product_master import (
                GOVERNANCE_EXCLUSION_SQL,
                execute_fetch,
            )

            loaded_rows = execute_fetch(
                cur,
                conn,
                "SELECT id,symbol,code,market,currency,list_date FROM core_instruments "
                "WHERE market=%s"
                f"{GOVERNANCE_EXCLUSION_SQL} ORDER BY id",
                (normalized_market,),
            )
        if normalized_market == "A":
            loaded_rows = list(cur.fetchall())
        available = [
            Instrument(
                instrument_id=int(row["id"]),
                symbol=str(row["symbol"]),
                code=str(row["code"]),
                market=(
                    "A" if normalized_market == "A" else str(row["market"]).upper()
                ),
                currency=str(row["currency"]) if row.get("currency") else None,
                list_date=(
                    normalize_date(row["list_date"]) if row.get("list_date") else None
                ),
            )
            for row in loaded_rows
        ]
    finally:
        conn.rollback()
        conn.close()
    if codes is None:
        return available[:limit] if limit is not None else available
    key = (
        (lambda item: item.symbol.upper())
        if normalized_market in {"A", "HK"}
        else (lambda item: item.code.upper())
    )
    by_code = {key(item): item for item in available}
    requested = [str(code).strip().upper() for code in codes if str(code).strip()]
    missing = [code for code in requested if code not in by_code]
    if missing:
        raise ValueError(
            f"codes missing from core_instruments {normalized_market}: {missing}"
        )
    selected = [by_code[code] for code in requested]
    return selected[:limit] if limit is not None else selected


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("dry-run", "pilot", "full"), required=True)
    parser.add_argument("--markets", default="HK,US", help="comma-separated A,HK,US")
    parser.add_argument(
        "--phase",
        choices=("all", *PHASE_ORDER),
        default="all",
        help="one parent phase; all preserves HK indicator/statements then US order",
    )
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument(
        "--rate-per-min", type=float, default=DEFAULT_FINANCE_RATE_PER_MIN
    )
    parser.add_argument(
        "--endpoint-rate-per-min",
        type=float,
        default=DEFAULT_ENDPOINT_RATE_PER_MIN,
    )
    parser.add_argument(
        "--history-window-years",
        type=int,
        default=DEFAULT_HISTORY_WINDOW_YEARS,
    )
    parser.add_argument(
        "--micro-shard-size", type=int, default=DEFAULT_MICRO_SHARD_SIZE
    )
    parser.add_argument("--hk-limit", type=int)
    parser.add_argument("--us-limit", type=int)
    parser.add_argument("--a-limit", type=int)
    parser.add_argument("--symbols-hk", help="comma-separated override")
    parser.add_argument("--symbols-us", help="comma-separated override")
    parser.add_argument("--symbols-a", help="comma-separated override")
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--canonical-only", action="store_true")
    parser.add_argument("--idempotency-replay", action="store_true")
    parser.add_argument("--confirm-production-write", choices=("PILOT", "FULL"))
    parser.add_argument("--run-id")
    parser.add_argument(
        "--manifest-dir",
        default=os.environ.get(
            "FIN_DATA_BACKFILL_MANIFEST_DIR",
            "/root/.fin-data/tushare-financial-manifests",
        ),
    )
    parser.add_argument("--report-json")
    return parser.parse_args(argv)


def _split_codes(raw: str | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    return tuple(code.strip().upper() for code in raw.split(",") if code.strip())


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    require_mysql_production("sync.tushare_financial_backfill")
    markets = tuple(
        part.strip().upper() for part in args.markets.split(",") if part.strip()
    )
    if not markets or any(market not in ENDPOINTS for market in markets):
        raise SystemExit("--markets must contain only A, HK and/or US")
    if args.micro_shard_size <= 0:
        raise SystemExit("--micro-shard-size must be positive")
    if args.history_window_years <= 0:
        raise SystemExit("--history-window-years must be positive")
    if args.rate_per_min <= 0 or args.endpoint_rate_per_min <= 0:
        raise SystemExit("rate limits must be positive")

    defaults = {
        "dry-run": {"A": 3, "HK": 3, "US": 3},
        "pilot": {"A": 3, "HK": 20, "US": 50},
        "full": {"A": None, "HK": None, "US": None},
    }[args.mode]
    if args.mode == "pilot":
        if args.confirm_production_write != "PILOT":
            raise SystemExit("pilot requires --confirm-production-write PILOT")
        if (
            (args.a_limit or 3) > 3
            or (args.hk_limit or 20) > 20
            or (args.us_limit or 50) > 50
        ):
            raise SystemExit("pilot safety cap is A<=3, HK<=20 and US<=50")
    if args.mode == "full" and args.confirm_production_write != "FULL":
        raise SystemExit("full requires --confirm-production-write FULL")

    overrides = {
        "A": _split_codes(args.symbols_a),
        "HK": _split_codes(args.symbols_hk),
        "US": _split_codes(args.symbols_us),
    }
    limits = {
        "A": args.a_limit if args.a_limit is not None else defaults["A"],
        "HK": args.hk_limit if args.hk_limit is not None else defaults["HK"],
        "US": args.us_limit if args.us_limit is not None else defaults["US"],
    }
    instruments_by_market: dict[str, list[Instrument]] = {}
    for market in markets:
        codes = overrides[market]
        if codes is None and args.mode == "dry-run":
            codes = DRY_RUN_CODES[market]
        elif codes is None and args.mode == "pilot":
            codes = PILOT_CODES[market]
        instruments_by_market[market] = load_instruments(
            market=market, codes=codes, limit=limits[market]
        )

    phases = (
        tuple(phase for phase in PHASE_ORDER if PHASES[phase][0] in markets)
        if args.phase == "all"
        else (args.phase,)
    )
    if any(PHASES[phase][0] not in markets for phase in phases):
        raise SystemExit("--phase market must be included in --markets")
    run_id = args.run_id or datetime.now(timezone.utc).strftime(
        "tushare-financial-%Y%m%dT%H%M%SZ"
    )
    selected_endpoint_names = tuple(
        endpoint for phase in phases for endpoint in PHASES[phase][1]
    )
    endpoint_limiters = build_endpoint_limiters(
        selected_endpoint_names,
        global_rate_per_min=args.rate_per_min,
        endpoint_rate_per_min=args.endpoint_rate_per_min,
    )
    writers: dict[str, RepairManifestWriter] = {}
    shard_reports: list[dict[str, Any]] = []
    for shard in iter_phase_micro_shards(
        instruments_by_market,
        phases=phases,
        micro_shard_size=args.micro_shard_size,
    ):
        writer = None
        if args.mode != "dry-run":
            writer = writers.get(shard.phase)
            if writer is None:
                manifest_path = (
                    Path(args.manifest_dir) / f"{run_id}.{shard.phase}.jsonl"
                )
                writer = RepairManifestWriter(manifest_path, run_id=run_id)
                writers[shard.phase] = writer
        shard_id = f"{shard.phase}-{shard.shard_no:05d}"
        shard_report = run_backfill(
            shard.instruments,
            start_date=args.start,
            end_date=args.end,
            dry_run=args.mode == "dry-run",
            rate_per_min=args.rate_per_min,
            replay=args.idempotency_replay,
            endpoints=shard.endpoints,
            endpoint_limiters=endpoint_limiters,
            history_window_years=args.history_window_years,
            resume=not args.no_resume,
            canonical_only=args.canonical_only or shard.market == "A",
            manifest_writer=writer,
            shard_id=shard_id,
        )
        shard_reports.append(
            {"phase": shard.phase, "shard_id": shard_id, **shard_report}
        )
    report = summarize_shard_reports(
        shard_reports,
        run_id=run_id,
        phases=phases,
        micro_shard_size=args.micro_shard_size,
        manifest_paths={phase: str(writer.path) for phase, writer in writers.items()},
    )
    rendered = json.dumps(
        report, ensure_ascii=False, indent=2, sort_keys=True, default=str
    )
    print(rendered)
    if args.report_json:
        Path(args.report_json).write_text(rendered + "\n", encoding="utf-8")
    return _report_exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
