"""Versioned, validated policy for fund estimation and NAV source selection."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import tempfile
import threading
from collections.abc import Mapping
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "fund_strategy_policy.v1.json"
)
MANAGED_POLICY_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "fund_strategy_policy.v1.json"
)
POLICY_PATH_ENV = "MYFUND_FUND_STRATEGY_POLICY_PATH"

_CACHE_LOCK = threading.RLock()
_CACHE: tuple[str, int, dict[str, Any], dict[str, Any]] | None = None


def clear_fund_strategy_policy_cache() -> None:
    """Clear the process-local policy cache (primarily for tests/admin reloads)."""

    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("fund strategy policy root must be an object")
    return data


def _merge_policy(
    defaults: Any,
    override: Any,
    *,
    path: str,
    missing: list[str],
) -> Any:
    if isinstance(defaults, Mapping):
        if not isinstance(override, Mapping):
            raise TypeError(f"{path or 'policy'} must be an object")
        unknown = sorted(set(override) - set(defaults))
        if unknown:
            joined = ", ".join(f"{path}.{key}" if path else key for key in unknown)
            raise ValueError(f"unknown fund strategy policy fields: {joined}")
        merged: dict[str, Any] = {}
        for key, default_value in defaults.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key not in override:
                missing.append(child_path)
                merged[str(key)] = copy.deepcopy(default_value)
            else:
                merged[str(key)] = _merge_policy(
                    default_value,
                    override[key],
                    path=child_path,
                    missing=missing,
                )
        return merged
    return copy.deepcopy(override)


def _validate_like(default: Any, value: Any, path: str) -> None:
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise TypeError(f"{path} must be boolean")
        return
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{path} must be numeric")
        if not math.isfinite(float(value)):
            raise ValueError(f"{path} must be finite")
        return
    if isinstance(default, str):
        if not isinstance(value, str):
            raise TypeError(f"{path} must be a string")
        return
    if isinstance(default, Mapping):
        if not isinstance(value, Mapping):
            raise TypeError(f"{path} must be an object")
        unknown = sorted(set(value) - set(default))
        if unknown:
            raise ValueError(
                f"unknown fund strategy policy fields under {path}: "
                + ", ".join(str(key) for key in unknown)
            )
        for key, default_value in default.items():
            child_path = f"{path}.{key}" if path else str(key)
            _validate_like(default_value, value[key], child_path)
        return
    if isinstance(default, list):
        if not isinstance(value, list):
            raise TypeError(f"{path} must be an array")
        if default:
            prototype = default[0]
            for index, item in enumerate(value):
                _validate_like(prototype, item, f"{path}[{index}]")
        return
    if default is None and value is not None:
        allowed_nullable = {
            "nav_source_policy.live_cache_max_stale_seconds",
            "backtest.as_of",
        }
        if path not in allowed_nullable:
            raise ValueError(f"{path} must be null")
        if path.endswith("max_stale_seconds"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{path} must be null or numeric")
        elif not isinstance(value, str):
            raise ValueError(f"{path} must be null or a string")


def _require_ratio(value: Any, path: str) -> None:
    number = float(value)
    if number < 0.0 or number > 1.0:
        raise ValueError(f"{path} must be between 0 and 1")


def _parse_clock(value: Any, path: str) -> time:
    try:
        hour, minute = (int(part) for part in str(value).split(":", 1))
        return time(hour, minute)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} must be HH:MM") from exc


def validate_fund_strategy_policy(policy: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a fully merged policy and return a detached plain dict."""

    defaults = _read_json(DEFAULT_POLICY_PATH)
    _validate_like(defaults, policy, "")
    out = copy.deepcopy(dict(policy))
    if int(out["schema_version"]) != 1:
        raise ValueError("schema_version must be 1")
    if not str(out["policy_version"]).strip():
        raise ValueError("policy_version must not be empty")
    if not str(out["source"]).strip():
        raise ValueError("source must not be empty")

    strategies = out["fund_strategy_policy"]["strategies"]
    for strategy, settings in strategies.items():
        for name, value in settings["default_positions"].items():
            _require_ratio(
                value,
                f"fund_strategy_policy.strategies.{strategy}.default_positions.{name}",
            )
        for key, value in settings.items():
            if "confidence" in key:
                _require_ratio(
                    value, f"fund_strategy_policy.strategies.{strategy}.{key}"
                )
    passive = strategies["passive"]
    for name, value in passive["feeder_positions"].items():
        _require_ratio(
            value, f"fund_strategy_policy.strategies.passive.feeder_positions.{name}"
        )
    for name, value in passive["stock_weight"].items():
        _require_ratio(
            value, f"fund_strategy_policy.strategies.passive.stock_weight.{name}"
        )
    for strategy, key in (
        ("etf_linkage", "tracking_coefficient"),
        ("enhanced", "theta"),
        ("sector", "industry_market_coefficient"),
        ("equity", "holdings_decay_floor"),
        ("equity", "coverage_full_threshold"),
        ("equity", "market_adjustment_max"),
        ("bond", "tracking_coefficient"),
        ("gold", "minimum_gold_weight"),
        ("qdii", "fallback_equity_weight"),
        ("qdii", "maximum_fx_weight"),
    ):
        _require_ratio(
            strategies[strategy][key],
            f"fund_strategy_policy.strategies.{strategy}.{key}",
        )

    rules = out["classification_rules"]
    priority = rules["priority"]
    default_priority = defaults["classification_rules"]["priority"]
    if len(priority) != len(set(priority)) or set(priority) != set(default_priority):
        raise ValueError(
            "classification_rules.priority must contain every known rule once"
        )
    thresholds = rules["thresholds"]
    for key, value in thresholds.items():
        if float(value) < 0.0 or float(value) > 100.0:
            raise ValueError(f"classification_rules.thresholds.{key} must be 0..100")
    if float(thresholds["bond_stock_max_pct"]) > float(
        thresholds["bond_position_min_pct"]
    ):
        raise ValueError("bond stock maximum must not exceed bond position minimum")

    registry = out["benchmark_proxy_registry"]
    if registry["unmatched_behavior"] != "gap":
        raise ValueError("benchmark_proxy_registry.unmatched_behavior must be 'gap'")
    for row in registry["aliases"]:
        if not row["keywords"] or not row["symbol"]:
            raise ValueError("benchmark aliases require keywords and symbol")
    for row in registry["style_rules"]:
        _require_ratio(
            row["minimum_share"], "benchmark_proxy_registry.style_rules.minimum_share"
        )

    stats = out["statistical_policy"]
    if int(stats["error_window"]) < 1 or int(stats["bias_apply_min_samples"]) < 1:
        raise ValueError("statistical sample sizes must be positive")
    if int(stats["beta_min_samples"]) < 2:
        raise ValueError("statistical_policy.beta_min_samples must be at least 2")
    if float(stats["beta_clip_min"]) > float(stats["beta_clip_max"]):
        raise ValueError("statistical beta clip bounds are inverted")
    for key in (
        "confidence_age_penalty",
        "confidence_mae_floor",
        "confidence_hit_base",
        "confidence_hit_weight",
    ):
        _require_ratio(stats[key], f"statistical_policy.{key}")

    calendar = out["trading_calendar"]
    try:
        coverage_start = date.fromisoformat(str(calendar["coverage_start"]))
        coverage_end = date.fromisoformat(str(calendar["coverage_end"]))
        for holiday in calendar["holidays"]:
            date.fromisoformat(str(holiday))
    except ValueError as exc:
        raise ValueError("trading_calendar dates must be ISO YYYY-MM-DD") from exc
    if coverage_start > coverage_end:
        raise ValueError("trading_calendar coverage dates are inverted")
    timezone_hours = float(calendar["timezone_offset_hours"])
    if timezone_hours < -12.0 or timezone_hours > 14.0:
        raise ValueError("trading_calendar.timezone_offset_hours is invalid")
    for index, session in enumerate(calendar["sessions"]):
        if len(session) != 2:
            raise ValueError("trading_calendar.sessions entries require start and end")
        start = _parse_clock(session[0], f"trading_calendar.sessions[{index}][0]")
        end = _parse_clock(session[1], f"trading_calendar.sessions[{index}][1]")
        if start > end:
            raise ValueError("trading_calendar session bounds are inverted")
    for key, value in calendar["estimate_cache_ttl_seconds"].items():
        if int(value) < 1:
            raise ValueError(f"estimate cache TTL {key} must be positive")

    assets = out["underlying_assets"]
    if not assets["quote_basket"] or not assets["fx_symbols"]:
        raise ValueError("underlying asset quote and FX baskets must not be empty")
    if int(assets["industry_history_lookback_days"]) < 1:
        raise ValueError("industry history lookback must be positive")
    nav = out["nav_source_policy"]
    if set(nav["source_priority"]) != {"ifund", "tushare"}:
        raise ValueError(
            "nav_source_policy.source_priority must contain ifund and tushare"
        )
    expected_selection = {"latest_date", "source_priority", "quality"}
    if set(nav["selection_order"]) != expected_selection:
        raise ValueError("nav_source_policy.selection_order is invalid")
    for key in (
        "primary_min_history_rows",
        "history_limit",
        "unit_nav_fallback_limit",
    ):
        if int(nav[key]) < 1:
            raise ValueError(f"nav_source_policy.{key} must be positive")
    if float(nav["live_cache_ttl_seconds"]) <= 0:
        raise ValueError("nav_source_policy.live_cache_ttl_seconds must be positive")
    max_stale = nav["live_cache_max_stale_seconds"]
    if max_stale is not None and float(max_stale) < float(
        nav["live_cache_ttl_seconds"]
    ):
        raise ValueError("live cache maximum age must be at least its fresh TTL")
    return out


def merge_fund_strategy_policy(override: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively fill omitted fields from the bundled policy, then validate."""

    if not isinstance(override, Mapping):
        raise TypeError("fund strategy policy root must be an object")
    defaults = _read_json(DEFAULT_POLICY_PATH)
    effective = _merge_policy(
        defaults,
        override,
        path="",
        missing=[],
    )
    return validate_fund_strategy_policy(effective)


def load_fund_strategy_policy(path: str | Path | None = None) -> dict[str, Any]:
    """Strictly load a policy, merging missing override fields from bundled defaults."""

    default_policy = _read_json(DEFAULT_POLICY_PATH)
    selected = Path(path) if path is not None else DEFAULT_POLICY_PATH
    selected = selected.expanduser().resolve()
    override = _read_json(selected)
    missing: list[str] = []
    effective = _merge_policy(default_policy, override, path="", missing=missing)
    if selected != DEFAULT_POLICY_PATH.resolve() and missing:
        preview = ", ".join(missing[:12])
        suffix = " ..." if len(missing) > 12 else ""
        logger.warning(
            "fund strategy policy missing %d fields; using bundled defaults: %s%s",
            len(missing),
            preview,
            suffix,
        )
    return validate_fund_strategy_policy(effective)


def configured_fund_strategy_policy_path() -> Path:
    """Resolve the configured override, managed override, or bundled default."""

    raw_path = str(os.getenv(POLICY_PATH_ENV) or "").strip()
    if raw_path:
        return Path(raw_path).expanduser().resolve()
    if MANAGED_POLICY_PATH.is_file():
        return MANAGED_POLICY_PATH.resolve()
    return DEFAULT_POLICY_PATH.resolve()


def writable_fund_strategy_policy_path() -> Path:
    """Resolve the admin write target without ever selecting the bundled file."""

    raw_path = str(os.getenv(POLICY_PATH_ENV) or "").strip()
    selected = (
        Path(raw_path).expanduser().resolve()
        if raw_path
        else MANAGED_POLICY_PATH.resolve()
    )
    if selected == DEFAULT_POLICY_PATH.resolve():
        raise ValueError(
            f"{POLICY_PATH_ENV} 不能指向仓内默认策略文件，请改为运营覆盖路径"
        )
    return selected


def _policy_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def get_fund_strategy_policy_snapshot(*, force: bool = False) -> dict[str, Any]:
    """Return the active policy together with cache/source metadata."""

    global _CACHE
    selected = configured_fund_strategy_policy_path()
    mtime_ns = _policy_mtime_ns(selected)
    cache_key = str(selected)
    with _CACHE_LOCK:
        if not force and _CACHE and _CACHE[0] == cache_key and _CACHE[1] == mtime_ns:
            return {
                "policy": copy.deepcopy(_CACHE[2]),
                "meta": copy.deepcopy(_CACHE[3]),
            }
        effective_source = selected
        try:
            policy = load_fund_strategy_policy(selected)
        except Exception as exc:
            if selected == DEFAULT_POLICY_PATH.resolve():
                raise
            logger.warning(
                "fund strategy policy override %s invalid; using bundled policy: %s",
                selected,
                exc,
            )
            effective_source = DEFAULT_POLICY_PATH.resolve()
            policy = load_fund_strategy_policy(effective_source)
        meta = {
            "source_path": str(effective_source),
            "is_override": effective_source != DEFAULT_POLICY_PATH.resolve(),
            "loaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "schema_version": int(policy["schema_version"]),
        }
        _CACHE = (cache_key, mtime_ns, policy, meta)
        return {
            "policy": copy.deepcopy(policy),
            "meta": copy.deepcopy(meta),
        }


def get_fund_strategy_policy(*, force: bool = False) -> dict[str, Any]:
    """Return the active policy; an invalid external override safely falls back."""

    return get_fund_strategy_policy_snapshot(force=force)["policy"]


def _write_policy_atomically(path: Path, policy: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(policy, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def save_fund_strategy_policy_override(
    override: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and atomically persist the complete managed override snapshot."""

    effective = merge_fund_strategy_policy(override)
    target = writable_fund_strategy_policy_path()
    _write_policy_atomically(target, effective)
    clear_fund_strategy_policy_cache()
    return get_fund_strategy_policy_snapshot(force=True)


def policy_calendar_status(policy: Mapping[str, Any], data_as_of: date | None) -> str:
    calendar = policy["trading_calendar"]
    if data_as_of is None:
        return "data_date_unknown"
    start = date.fromisoformat(str(calendar["coverage_start"]))
    end = date.fromisoformat(str(calendar["coverage_end"]))
    if data_as_of < start or data_as_of > end:
        return "calendar_out_of_range"
    if not calendar["coverage_complete"]:
        return "degraded_static_calendar"
    return "complete"


def policy_parameter_snapshot(
    policy: Mapping[str, Any],
    strategy: str,
    *,
    data_as_of: date | None,
) -> dict[str, Any]:
    """Compact immutable-in-response snapshot of parameters that drove one result."""

    strategies = policy["fund_strategy_policy"]["strategies"]
    return {
        "strategy": strategy,
        "policy_source": policy["source"],
        "strategy_parameters": copy.deepcopy(strategies.get(strategy)),
        "classification_version": policy["classification_rules"]["version"],
        "classification_thresholds": copy.deepcopy(
            policy["classification_rules"]["thresholds"]
        ),
        "benchmark_registry_version": policy["benchmark_proxy_registry"]["version"],
        "statistical_policy": copy.deepcopy(policy["statistical_policy"]),
        "trading_calendar_version": policy["trading_calendar"]["version"],
        "underlying_assets_version": policy["underlying_assets"]["version"],
        "nav_source_policy_version": policy["nav_source_policy"]["version"],
        "data_as_of": data_as_of.isoformat() if data_as_of else None,
        "calendar_status": policy_calendar_status(policy, data_as_of),
    }
