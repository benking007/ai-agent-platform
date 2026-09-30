"""Private, read-only HKEX quote access through a local Futu OpenD gateway.

This module deliberately never imports or calls Futu trade contexts.  It accepts
only a configured HK watchlist, so HTTP callers cannot consume quote rights for
arbitrary symbols or turn a personal entitlement into a general quote service.
"""

from __future__ import annotations

import importlib
import os
import re
import socket
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Any, Iterable
from zoneinfo import ZoneInfo

HK_TZ = ZoneInfo("Asia/Hong_Kong")
_DEFAULT_PORT = 11111
_DEFAULT_MAX_SYMBOLS = 100
_DEFAULT_MAX_DELAY_SECONDS = 60.0
_DEFAULT_CONNECT_TIMEOUT_SECONDS = 1.0
_HK_CODE_RE = re.compile(r"^HK\.(\d{5})$")
_HK_RAW_RE = re.compile(r"^(?:HK[._-]?)?(\d{1,5})(?:\.HK)?$", re.IGNORECASE)


class FutuProviderError(RuntimeError):
    """Sanitized provider failure suitable for an API error response."""

    error_code = "futu_provider_error"


class FutuProviderDisabled(FutuProviderError):
    error_code = "futu_provider_disabled"


class FutuConfigurationError(FutuProviderError):
    error_code = "futu_provider_misconfigured"


class FutuUnavailable(FutuProviderError):
    error_code = "futu_provider_unavailable"


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise FutuConfigurationError(f"invalid {name}") from exc


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise FutuConfigurationError(f"invalid {name}") from exc


def normalize_hk_symbol(value: str) -> str:
    """Return Futu's canonical ``HK.00700`` representation."""

    raw = str(value or "").strip().upper()
    matched = _HK_CODE_RE.fullmatch(raw)
    if matched:
        return raw
    matched = _HK_RAW_RE.fullmatch(raw)
    if not matched:
        raise FutuConfigurationError("invalid HK symbol")
    return f"HK.{int(matched.group(1)):05d}"


def _watchlist_from_env() -> tuple[str, ...]:
    symbols: list[str] = []
    for item in os.getenv("FIN_DATA_FUTU_SYMBOLS", "").split(","):
        raw = item.strip()
        if not raw:
            continue
        symbol = normalize_hk_symbol(raw)
        if symbol not in symbols:
            symbols.append(symbol)
    return tuple(symbols)


@dataclass(frozen=True)
class FutuQuoteConfig:
    enabled: bool
    host: str
    port: int
    watchlist: tuple[str, ...]
    max_symbols: int
    max_delay_seconds: float
    connect_timeout_seconds: float = _DEFAULT_CONNECT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls) -> "FutuQuoteConfig":
        enabled = _bool_env("FIN_DATA_FUTU_ENABLED", False)
        host = os.getenv("FIN_DATA_FUTU_HOST", "127.0.0.1").strip() or "127.0.0.1"
        # Do not permit a remote OpenD by accident: quote rights remain on the
        # same host, bound by the OpenD configuration to loopback.
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise FutuConfigurationError("FIN_DATA_FUTU_HOST must be loopback")
        port = _int_env("FIN_DATA_FUTU_PORT", _DEFAULT_PORT)
        max_symbols = _int_env("FIN_DATA_FUTU_MAX_SYMBOLS", _DEFAULT_MAX_SYMBOLS)
        max_delay_seconds = _float_env(
            "FIN_DATA_FUTU_MAX_DELAY_SECONDS", _DEFAULT_MAX_DELAY_SECONDS
        )
        connect_timeout_seconds = _float_env(
            "FIN_DATA_FUTU_CONNECT_TIMEOUT_SECONDS",
            _DEFAULT_CONNECT_TIMEOUT_SECONDS,
        )
        if not 1 <= port <= 65535:
            raise FutuConfigurationError("FIN_DATA_FUTU_PORT out of range")
        if not 1 <= max_symbols <= _DEFAULT_MAX_SYMBOLS:
            raise FutuConfigurationError("FIN_DATA_FUTU_MAX_SYMBOLS must be 1..100")
        if max_delay_seconds <= 0:
            raise FutuConfigurationError("FIN_DATA_FUTU_MAX_DELAY_SECONDS must be positive")
        if not 0 < connect_timeout_seconds <= 5:
            raise FutuConfigurationError(
                "FIN_DATA_FUTU_CONNECT_TIMEOUT_SECONDS must be in (0, 5]"
            )
        watchlist = _watchlist_from_env()
        if len(watchlist) > max_symbols:
            raise FutuConfigurationError("Futu watchlist exceeds FIN_DATA_FUTU_MAX_SYMBOLS")
        if enabled and not watchlist:
            raise FutuConfigurationError("FIN_DATA_FUTU_SYMBOLS is required when enabled")
        return cls(
            enabled=enabled,
            host=host,
            port=port,
            watchlist=watchlist,
            max_symbols=max_symbols,
            max_delay_seconds=max_delay_seconds,
            connect_timeout_seconds=connect_timeout_seconds,
        )


class FutuHKQuoteProvider:
    """Snapshot client for a pre-authorized local Futu OpenD watchlist."""

    def __init__(self, config: FutuQuoteConfig | None = None) -> None:
        self.config = config or FutuQuoteConfig.from_env()
        self._request_lock = Lock()

    @staticmethod
    def _api() -> Any:
        try:
            return importlib.import_module("futu")
        except ImportError as exc:
            raise FutuUnavailable("futu-api package is not installed") from exc

    def _selected_symbols(self, requested: Iterable[str] | None) -> list[str]:
        if not self.config.enabled:
            raise FutuProviderDisabled("Futu provider is disabled")
        selected = list(self.config.watchlist) if requested is None else [
            normalize_hk_symbol(symbol) for symbol in requested
        ]
        selected = list(dict.fromkeys(selected))
        if not selected:
            raise FutuConfigurationError("at least one HK watchlist symbol is required")
        disallowed = [symbol for symbol in selected if symbol not in self.config.watchlist]
        if disallowed:
            raise FutuConfigurationError("requested symbol is outside the Futu watchlist")
        if len(selected) > self.config.max_symbols:
            raise FutuConfigurationError("requested symbols exceed the Futu watchlist limit")
        return selected

    def _assert_opend_reachable(self) -> None:
        """Fail in at most a second when local OpenD is absent.

        The vendor SDK retries a refused TCP connection repeatedly.  Probing the
        loopback listener first keeps health checks responsive while OpenD is
        intentionally stopped or awaiting the user's interactive login.
        """

        try:
            with socket.create_connection(
                (self.config.host, self.config.port),
                timeout=self.config.connect_timeout_seconds,
            ):
                return
        except OSError as exc:
            raise FutuUnavailable("Futu OpenD is not listening on loopback") from exc

    @staticmethod
    def _records(data: Any) -> list[dict[str, Any]]:
        if hasattr(data, "to_dict"):
            try:
                rows = data.to_dict(orient="records")
            except TypeError:
                rows = data.to_dict("records")
            if isinstance(rows, list):
                return [dict(row) for row in rows if isinstance(row, dict)]
        if isinstance(data, list):
            return [dict(row) for row in data if isinstance(row, dict)]
        return []

    @staticmethod
    def _number(value: Any) -> float | None:
        if value is None or value == "":
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed == parsed else None

    @staticmethod
    def _observed_at(row: dict[str, Any]) -> datetime | None:
        date_value = str(row.get("data_date") or "").strip()
        time_value = str(row.get("data_time") or "").strip()
        if not date_value or not time_value:
            return None
        try:
            return datetime.fromisoformat(f"{date_value}T{time_value}").replace(tzinfo=HK_TZ)
        except ValueError:
            return None

    def _item(self, row: dict[str, Any], fetched_at: datetime) -> dict[str, Any] | None:
        try:
            code = normalize_hk_symbol(str(row.get("code") or ""))
        except FutuConfigurationError:
            return None
        observed_at = self._observed_at(row)
        delay_seconds = (
            max(0.0, (fetched_at - observed_at).total_seconds())
            if observed_at is not None
            else None
        )
        last = self._number(row.get("last_price"))
        previous_close = self._number(row.get("prev_close_price"))
        change_percent = (
            ((last - previous_close) / previous_close) * 100
            if last is not None and previous_close not in (None, 0)
            else None
        )
        stale = (
            last is None
            or observed_at is None
            or delay_seconds is None
            or delay_seconds > self.config.max_delay_seconds
        )
        return {
            "symbol": code,
            "name": str(row.get("name") or ""),
            "last": last,
            "prev_close": previous_close,
            "open": self._number(row.get("open_price")),
            "high": self._number(row.get("high_price")),
            "low": self._number(row.get("low_price")),
            "volume": self._number(row.get("volume")),
            "turnover": self._number(row.get("turnover")),
            "change_percent": change_percent,
            "observation_time": observed_at.isoformat() if observed_at else None,
            "fetched_at": fetched_at.isoformat(),
            "delay_seconds": round(delay_seconds, 3) if delay_seconds is not None else None,
            "stale": stale,
            "market_state": "suspended" if bool(row.get("suspension")) else "unknown",
            "source": "futu.hk_lv1",
            "feed": "Futu OpenD",
            "entitlement_scope": "private_internal",
        }

    def fetch(self, requested: Iterable[str] | None = None) -> dict[str, Any]:
        """Fetch a current snapshot for configured symbols; never sends orders."""

        symbols = self._selected_symbols(requested)
        self._assert_opend_reachable()
        api = self._api()
        context = None
        with self._request_lock:
            try:
                context = api.OpenQuoteContext(host=self.config.host, port=self.config.port)
                ret, detail = context.subscribe(
                    symbols,
                    [api.SubType.QUOTE],
                    is_first_push=False,
                    subscribe_push=False,
                )
                if ret != api.RET_OK:
                    raise FutuUnavailable("OpenD rejected HK quote subscription")
                ret, data = context.get_stock_quote(symbols)
                if ret != api.RET_OK:
                    raise FutuUnavailable("OpenD quote snapshot failed")
            except FutuProviderError:
                raise
            except Exception as exc:  # noqa: BLE001 - SDK boundary
                raise FutuUnavailable("Futu OpenD is unreachable or not logged in") from exc
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception:  # noqa: BLE001 - cleanup only
                        pass
        fetched_at = datetime.now(HK_TZ)
        items = [item for row in self._records(data) if (item := self._item(row, fetched_at))]
        returned = {item["symbol"] for item in items}
        missing = [symbol for symbol in symbols if symbol not in returned]
        return {
            "status": "partial" if missing else "ok",
            "source": "futu.hk_lv1",
            "feed": "Futu OpenD",
            "entitlement_scope": "private_internal",
            "requested_symbols": symbols,
            "returned_count": len(items),
            "missing_symbols": missing,
            "fetched_at": fetched_at.isoformat(),
            "items": items,
        }

    def probe(self) -> dict[str, Any]:
        """Probe the local quote gateway without placing an order or subscription."""

        base = {
            "enabled": self.config.enabled,
            "host": self.config.host,
            "port": self.config.port,
            "watchlist_size": len(self.config.watchlist),
            "max_symbols": self.config.max_symbols,
            "connect_timeout_seconds": self.config.connect_timeout_seconds,
            "entitlement_scope": "private_internal",
        }
        if not self.config.enabled:
            return {"status": "disabled", **base}
        try:
            self._assert_opend_reachable()
            api = self._api()
            context = api.OpenQuoteContext(host=self.config.host, port=self.config.port)
            try:
                ret, data = context.query_subscription()
            finally:
                context.close()
            if ret != api.RET_OK:
                return {"status": "degraded", "reason": "opend_not_ready", **base}
            remaining = data.get("remain") if isinstance(data, dict) else None
            return {"status": "ready", "remaining_subscription_quota": remaining, **base}
        except FutuProviderError as exc:
            return {"status": "degraded", "reason": exc.error_code, **base}
        except Exception:  # noqa: BLE001 - SDK boundary
            return {"status": "degraded", "reason": "opend_unreachable", **base}


_provider: FutuHKQuoteProvider | None = None
_provider_lock = Lock()


def get_futu_hk_provider() -> FutuHKQuoteProvider:
    global _provider
    with _provider_lock:
        if _provider is None:
            _provider = FutuHKQuoteProvider()
        return _provider


def reset_futu_hk_provider_for_tests() -> None:
    global _provider
    with _provider_lock:
        _provider = None


__all__ = [
    "FutuConfigurationError",
    "FutuHKQuoteProvider",
    "FutuProviderDisabled",
    "FutuProviderError",
    "FutuQuoteConfig",
    "FutuUnavailable",
    "get_futu_hk_provider",
    "normalize_hk_symbol",
    "reset_futu_hk_provider_for_tests",
]
