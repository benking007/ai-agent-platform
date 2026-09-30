"""Regression tests for the private, read-only Futu HK quote provider."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import futu_hk_realtime_routes
from services.futu_hk_quotes import (
    FutuConfigurationError,
    FutuHKQuoteProvider,
    FutuProviderDisabled,
    FutuQuoteConfig,
    normalize_hk_symbol,
)


class _Frame:
    def __init__(self, rows):
        self.rows = rows

    def to_dict(self, orient="records"):
        assert orient == "records"
        return self.rows


class _FakeContext:
    calls: list[tuple] = []

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.closed = False

    def subscribe(self, codes, subtypes, **kwargs):
        self.calls.append(("subscribe", codes, subtypes, kwargs))
        return 0, None

    def get_stock_quote(self, codes):
        self.calls.append(("get", codes))
        return 0, _Frame(
            [
                {
                    "code": "HK.00700",
                    "name": "Tencent",
                    "data_date": "2026-09-30",
                    "data_time": "10:00:00",
                    "last_price": 500.0,
                    "prev_close_price": 490.0,
                    "open_price": 493.0,
                    "high_price": 501.0,
                    "low_price": 490.0,
                    "volume": 123.0,
                    "turnover": 456.0,
                    "suspension": False,
                }
            ]
        )

    def query_subscription(self):
        return 0, {"remain": 99}

    def close(self):
        self.closed = True


class _FakeFutu:
    RET_OK = 0

    class SubType:
        QUOTE = "QUOTE"

    OpenQuoteContext = _FakeContext


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("700", "HK.00700"),
        ("00700", "HK.00700"),
        ("hk00700", "HK.00700"),
        ("0700.HK", "HK.00700"),
        ("HK.00700", "HK.00700"),
    ],
)
def test_normalize_hk_symbol(raw, expected):
    assert normalize_hk_symbol(raw) == expected


@pytest.mark.parametrize("raw", ["", "AAPL", "HK.070000", "HK.ABCDE"])
def test_normalize_hk_symbol_rejects_invalid_codes(raw):
    with pytest.raises(FutuConfigurationError):
        normalize_hk_symbol(raw)


def test_disabled_provider_does_not_import_sdk(monkeypatch):
    provider = FutuHKQuoteProvider(
        FutuQuoteConfig(False, "127.0.0.1", 11111, (), 100, 60.0)
    )
    monkeypatch.setattr(provider, "_api", lambda: pytest.fail("SDK imported while disabled"))

    assert provider.probe()["status"] == "disabled"
    with pytest.raises(FutuProviderDisabled):
        provider.fetch()


def test_probe_fails_before_sdk_when_opend_is_absent(monkeypatch):
    provider = FutuHKQuoteProvider(
        FutuQuoteConfig(True, "127.0.0.1", 11111, ("HK.00700",), 100, 60.0)
    )

    def _refused(*args, **kwargs):
        raise ConnectionRefusedError("expected test refusal")

    monkeypatch.setattr("services.futu_hk_quotes.socket.create_connection", _refused)
    monkeypatch.setattr(provider, "_api", lambda: pytest.fail("SDK retried an absent OpenD"))

    assert provider.probe()["reason"] == "futu_provider_unavailable"


def test_fetch_subscribes_only_configured_watchlist(monkeypatch):
    _FakeContext.calls.clear()
    provider = FutuHKQuoteProvider(
        FutuQuoteConfig(True, "127.0.0.1", 11111, ("HK.00700", "HK.00005"), 100, 60.0)
    )
    monkeypatch.setattr(provider, "_api", lambda: _FakeFutu)
    monkeypatch.setattr(provider, "_assert_opend_reachable", lambda: None)
    monkeypatch.setattr(
        "services.futu_hk_quotes.datetime",
        type(
            "FrozenDateTime",
            (datetime,),
            {"now": classmethod(lambda cls, tz=None: datetime(2026, 9, 30, 10, 0, 10, tzinfo=tz))},
        ),
    )

    result = provider.fetch(["700"])

    assert result["status"] == "ok"
    assert result["requested_symbols"] == ["HK.00700"]
    assert result["items"][0]["source"] == "futu.hk_lv1"
    assert result["items"][0]["entitlement_scope"] == "private_internal"
    assert result["items"][0]["delay_seconds"] == 10.0
    assert _FakeContext.calls[0] == (
        "subscribe",
        ["HK.00700"],
        ["QUOTE"],
        {"is_first_push": False, "subscribe_push": False},
    )


def test_fetch_rejects_unconfigured_symbol(monkeypatch):
    provider = FutuHKQuoteProvider(
        FutuQuoteConfig(True, "127.0.0.1", 11111, ("HK.00700",), 100, 60.0)
    )
    monkeypatch.setattr(provider, "_api", lambda: pytest.fail("SDK contacted for non-watchlist symbol"))

    with pytest.raises(FutuConfigurationError, match="outside"):
        provider.fetch(["00005"])


@pytest.fixture
def route_client(monkeypatch):
    class _Provider:
        def probe(self):
            return {"status": "ready", "enabled": True}

        def fetch(self, requested):
            return {"status": "ok", "requested": requested, "source": "futu.hk_lv1"}

    monkeypatch.setattr(futu_hk_realtime_routes, "get_futu_hk_provider", lambda: _Provider())
    app = FastAPI()
    app.include_router(futu_hk_realtime_routes.router)
    with TestClient(app) as client:
        yield client


def test_route_returns_only_requested_watchlist_symbols(route_client):
    response = route_client.get("/api/v1/realtime/hk-futu/quotes?symbols=700,00005")
    assert response.status_code == 200
    assert response.json()["requested"] == ["700", "00005"]


def test_route_health_is_safe_without_quote_payload(route_client):
    response = route_client.get("/api/v1/realtime/hk-futu/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "enabled": True}
