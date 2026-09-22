from __future__ import annotations

import asyncio


def test_precious_metals_repairs_range_and_rejects_crossed_market():
    from services.realtime_precious_metals import _parse_one

    item = _parse_one(
        "hf_XAU",
        ["120", "100", "90", "110", "105", "95", "12:00", "99", "98"],
        {"name": "伦敦金", "unit": "美元/盎司", "type": "现货黄金"},
    )

    assert item is not None
    assert item["high_price"] == 120
    assert item["low_price"] == 90
    assert item["bid_price"] is None
    assert item["ask_price"] is None
    assert item["change"] == 21
    assert item["change_percent"] == 21.21
    assert item["change_from_open"] == 20
    assert item["change_percent_from_open"] == 20.0
    assert item["last_close"] == 99
    assert item["field_flags"]["day_range"]["status"] == "corrected"
    assert item["field_flags"]["bid_ask"]["trusted"] is False


def test_realtime_sge_uses_existing_jin_fallback(monkeypatch):
    from services import realtime_sge_em as sge

    item = {
        "product_key": "AU9999",
        "ts_code": "AU9999",
        "current_price": 965.95,
    }
    monkeypatch.setattr(sge, "_fetch_batch", lambda *args, **kwargs: None)
    monkeypatch.setattr(sge, "_fetch_hjj_sge", lambda keys: {"AU9999": item})
    sge._SGE_CACHE.clear()

    result = sge.fetch_realtime_sge(["AU9999"])

    assert result["success"] is True
    assert result["data"]["AU9999"]["current_price"] == 965.95
    assert result.get("failed_products") is None
    assert "fallback" in result["source"]


def test_ulist_parses_f18_as_last_close():
    from services.realtime_sge_em import PRODUCT_MAP, _parse_ulist_item

    item = _parse_ulist_item(
        {"f2": 93960, "f3": -141, "f17": 94650, "f18": 95299},
        PRODUCT_MAP["AU9999"],
        "AU9999",
    )

    assert item is not None
    assert item["current_price"] == 939.6
    assert item["last_close"] == 952.99
    assert item["change"] == round(939.6 - 952.99, 4)
    assert item["field_flags"]["last_close"]["status"] == "source_value"


def test_ulist_overlays_jin_last_close_when_f18_missing(monkeypatch):
    from services import realtime_sge_em as sge

    monkeypatch.setattr(
        sge,
        "_fetch_batch",
        lambda *args, **kwargs: [{"f12": "AU9999", "f2": 93960, "f3": -141, "f17": 94650}],
    )
    monkeypatch.setattr(
        sge,
        "_fetch_hjj_sge",
        lambda keys: {"AU9999": {"last_close": 952.99}},
    )
    sge._SGE_CACHE.clear()

    result = sge.fetch_realtime_sge(["AU9999"])
    row = result["data"]["AU9999"]

    assert row["last_close"] == 952.99
    assert row["change"] == round(939.6 - 952.99, 4)
    assert row["field_flags"]["last_close"]["status"] == "jin.js_overlay"


def test_ulist_implies_last_close_from_pct_when_sources_miss(monkeypatch):
    from services import realtime_sge_em as sge

    monkeypatch.setattr(
        sge,
        "_fetch_batch",
        lambda *args, **kwargs: [{"f12": "AU9999", "f2": 93960, "f3": -141, "f17": 94650}],
    )
    monkeypatch.setattr(sge, "_fetch_hjj_sge", lambda keys: {})
    sge._SGE_CACHE.clear()

    result = sge.fetch_realtime_sge(["AU9999"])
    row = result["data"]["AU9999"]
    implied = sge._imply_last_close(939.6, -1.41)

    assert row["last_close"] == implied
    assert implied == round(939.6 / (1 - 0.0141), 4)
    assert row["field_flags"]["last_close"]["status"] == "implied_from_pct"


def test_jin_sge_fallback_parses_au9999_fields(monkeypatch):
    from services import realtime_sge_em as sge

    class Response:
        encoding = "utf-8"
        text = (
            'var hq_str_SGE_AU9999="AU9999,黄金99,Au99.99,965.95,966.56,'
            "957.50,958.20,975.00,958.20,957.50,965.00,965.94,100,199,"
            '502998,486183424000,2026-09-04 15:30:02,0.88%";'
        )

        def raise_for_status(self):
            return None

    monkeypatch.setattr(sge.requests, "get", lambda *args, **kwargs: Response())

    result = sge._fetch_hjj_sge(["AU9999"])["AU9999"]

    assert result["current_price"] == 965.95
    assert result["open_price"] == 958.2
    assert result["high_price"] == 975.0
    assert result["low_price"] == 958.2
    assert result["last_close"] == 957.5
    assert result["date"] == "2026-09-04"
    assert result["update_time"] == "15:30:02"


def test_cross_ratio_interpretation_uses_top_level_basis_and_value():
    from composite_routes import gold_cross_ratios as ratios

    payload = {
        "ratios": {
            "gold_copper": {"available": False},
            "gold_oil": {
                "available": True,
                "value": 48.6554,
                "basis": ratios.NOTE_OIL_INTL,
            },
            "gold_platinum": {"available": False},
        }
    }

    result = ratios._attach_interpretation(payload)

    assert "48.6554" in result["interpretation"][0]
    assert ratios.NOTE_OIL_INTL in result["interpretation"][0]
    assert "43.8" not in result["interpretation"][0]


def test_move_attribution_is_honest_when_minute_window_is_unavailable(monkeypatch):
    from composite_routes import gold_news_sentiment as sentiment

    async def fake_news(*args, **kwargs):
        return {"items": []}

    async def fake_observation():
        return {
            "available": True,
            "current_price": 4469.0,
            "window_verified": False,
            "reason": "minute_price_history_unavailable",
        }

    async def fake_fetch(path, params):
        assert path.endswith("gold-context")
        return {
            "real_rate_tips_10y": {
                "available": True,
                "flag": "MID",
                "note": "static",
                "as_of": "2026-09-02",
            }
        }

    monkeypatch.setattr(sentiment, "collect_gold_news_sentiment", fake_news)
    monkeypatch.setattr(sentiment, "_current_gold_observation", fake_observation)
    monkeypatch.setattr(sentiment, "fetch_json", fake_fetch)

    result = asyncio.run(sentiment.gold_move_attribution(0.5, "up", 60))

    assert result["triggered"] is False
    assert result["move_pct"] is None
    assert result["news_triggered"] is False
    assert result["evidence"][0]["evidence_type"] == "static_macro"
    assert result["evidence"][0]["causal"] is False


def test_market_extra_attaches_canonical_dxy_and_tips(monkeypatch):
    from composite_routes import gold_market_extra as extra

    def fake_latest(metric):
        if metric == "dxy":
            return {
                "available": True,
                "value": 98.96,
                "change": -0.04,
                "as_of": "2026-09-03",
                "raw_source": "gold-market-extra",
                "collected_at": "2026-09-04 16:09:21",
            }
        return {
            "available": True,
            "value": 2.45,
            "change": 0.01,
            "as_of": "2026-09-02",
        }

    monkeypatch.setattr(extra, "latest_reference", fake_latest)
    payload = {
        "etf": {"gld": {}, "slv": {}},
        "dxy": {"available": True, "value": 99.75},
        "warehouse": {},
    }

    result = asyncio.run(extra._attach_reference_metrics(payload))

    assert result["dxy"]["value"] == 98.96
    assert result["dxy"]["source"] == extra.DXY_SOURCE
    assert result["tips_10y"]["value"] == 2.45
    assert result["tips_10y"]["source"] == extra.TIPS_SOURCE


def test_macro_external_overrides_stale_dxy_replica(monkeypatch):
    from composite_routes import macro_dashboard

    monkeypatch.setattr(
        macro_dashboard,
        "latest_reference",
        lambda metric: {
            "available": True,
            "value": 98.96,
            "as_of": "2026-09-03",
        },
    )
    items = [
        {
            "indicator": "dxy",
            "latest": {"date": "2026-09-02", "value": 99.13},
            "points": [{"date": "2026-09-02", "value": 99.13}],
        },
        {"indicator": "dxy_fred", "latest": {"date": "2026-08-28", "value": 118.7}},
    ]

    result = macro_dashboard._prefer_dxy(items)
    dxy = next(item for item in result if item["indicator"] == "dxy")
    fred = next(item for item in result if item["indicator"] == "dxy_fred")

    assert dxy["latest"] == {"date": "2026-09-03", "value": 98.96}
    assert dxy["source"] == macro_dashboard.DXY_SOURCE
    assert dxy["replica_check"]["consistent"] is False
    assert fred["role"] == "fallback_not_same_index"
