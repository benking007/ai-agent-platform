"""Fixed OHLC fixtures, independent numerical oracles and sentinel protocol."""

import importlib.util
import json
import os
import subprocess
import sys
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "templates/task_scripts/tech_snapshot.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    SPEC = importlib.util.spec_from_file_location("tech_snapshot", SCRIPT)
    tech = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(tech)


def candles(closes):
    return [
        {
            "trade_date": (date(2026, 1, 1) + timedelta(days=i)).strftime("%Y%m%d"),
            "open": value - 0.5,
            "high": value + 2,
            "low": value - 1,
            "close": value,
            "pre_close": closes[i - 1] if i else value,
            "vol": 100 + i * 10,
        }
        for i, value in enumerate(closes)
    ]


FIXED = candles([100 + i / 5 + [0, 2, -1, 3, -2][i % 5] for i in range(60)])
QUOTE = {
    "name": "固定样本",
    "last": 112,
    "prev_close": 109.8,
    "time": "2026-03-02T10:00:00+08:00",
}
BASIC = {
    "trade_date": "20260301",
    "turnover_rate": 1.23,
    "volume_ratio": 0.8,
    "pe_ttm": 20.1,
    "pe": 21.2,
    "pb": 3.4,
    "total_mv": 123456.7,
}


class TechSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("DB_ENGINE") != "mysql"
        ):
            raise AssertionError("Use run_tests.sh against myfund_test_local only")

    def snapshot(self, daily=None, quote=None, basic=None, factors=None, **params):
        daily = FIXED if daily is None else daily
        quote = QUOTE if quote is None else quote
        basic = (
            [BASIC, {**BASIC, "trade_date": "20260228", "pe": 999}]
            if basic is None
            else basic
        )
        if factors is None:
            factors = [
                {
                    "trade_date": row["trade_date"],
                    "adj_factor": row.get("adj_factor", 1.0),
                }
                for row in daily
            ]

        def get(path, _params):
            if path.endswith(("/quote/daily", "/etf/daily")):
                return {"items": list(reversed(daily))}
            if path.endswith(("/adj-factor", "/etf/adj")):
                return {"items": list(factors)}
            if path.endswith("/daily-basic"):
                return {"items": basic}
            return {"items": [quote]} if path.endswith("/quotes") else quote

        with patch.object(tech, "fetch_json", side_effect=get):
            return tech.snapshot(params.pop("symbol", "600519.SH"), **params)

    def test_fixed_numeric_oracle(self):
        data = self.snapshot()
        # Independently evaluated with 45-digit Decimal weighted sums (EMA/RSI)
        # and population variance; literals deliberately do not call production helpers.
        expected = {
            "ma5": 111.8,
            "ma10": 111.3,
            "ma20": 110.3,
            "ma60": 106.3,
            "macd_dif": 1.3080703743204398,
            "macd_dea": 1.3697669953444556,
            "macd_hist": -0.1233932420480316,
            "kdj_k": 47.37182248967524,
            "kdj_d": 52.10748348380957,
            "kdj_j": 37.90050050140658,
            "rsi6": 46.38141240532739,
            "rsi14": 50.30558569701493,
            "boll_upper": 114.55675933075855,
            "boll_mid": 110.3,
            "boll_lower": 106.04324066924144,
            "vol": 690,
            "vol_ma5": 670,
            "vol_ratio_5d": 69 / 67,
        }
        for key, value in expected.items():
            with self.subTest(field=key):
                self.assertAlmostEqual(data[key], value, places=9)
        self.assertEqual(data["ma_align"], "golden")
        self.assertEqual(data["price_vs_ma20"], "above")
        self.assertEqual(data["vol_state"], "normal")
        self.assertEqual(data["boll_pos"], "inside")
        self.assertEqual(data["boll_break"], "none")
        self.assertEqual(data["adj"], "qfq")

    def test_latest_candle_crosses_and_no_repeated_cross(self):
        def centered(closes):
            sample = candles(closes)
            for row in sample:
                row["high"] = row["close"] + 1
            return sample

        for last, expected in ((110, "golden"), (90, "dead"), (100, "none")):
            with self.subTest(last=last):
                data = self.snapshot(centered([100] * 60 + [last]))
                for key in ("ma5_cross_ma20", "macd_cross", "kdj_cross"):
                    self.assertEqual(data[key], expected, key)
                if last != 100:
                    continued = self.snapshot(centered([100] * 60 + [last, last]))
                    for key in ("ma5_cross_ma20", "macd_cross", "kdj_cross"):
                        self.assertEqual(continued[key], "none", key)

    def test_ma_alignment_and_equal_price(self):
        for values, alignment in (
            (list(range(100, 160)), "golden"),
            (list(range(160, 100, -1)), "bear"),
            ([100] * 60, "mixed"),
        ):
            with self.subTest(alignment=alignment):
                data = self.snapshot(candles(values), quote={"last": 100})
                self.assertEqual(data["ma_align"], alignment)
                self.assertEqual(data["price_vs_ma20"], "below")

    def test_volume_thresholds_include_latest_bar(self):
        for volume, state in ((120, "heavy"), (56, "light"), (80, "normal")):
            sample = candles([100] * 60)
            # Keep the inclusive five-bar mean exactly 80 at both boundaries.
            for row in sample[-5:-1]:
                row["vol"] = (400 - volume) / 4
            sample[-1]["vol"] = volume
            with self.subTest(volume=volume):
                data = self.snapshot(sample)
                self.assertEqual(data["vol_ma5"], 80)
                self.assertEqual(data["vol_state"], state)

    def test_boll_positions_breakouts_and_touch(self):
        # Alternating 99/101 gives mean=100 and population stdev=1 exactly.
        sample = candles([99, 101] * 30)
        for last, position, breakout in (
            (103, "upper", "up"),
            (102, "upper", "none"),
            (100, "mid", "none"),
            (101, "inside", "none"),
            (98, "lower", "none"),
            (97, "lower", "down"),
        ):
            with self.subTest(last=last):
                data = self.snapshot(sample, {"last": last})
                self.assertEqual(data["boll_upper"], 102)
                self.assertEqual(data["boll_lower"], 98)
                self.assertEqual(
                    (data["boll_pos"], data["boll_break"]), (position, breakout)
                )

    def test_realtime_priority_and_latest_basic(self):
        data = self.snapshot(
            basic=[{**BASIC, "trade_date": "20260201", "pe": 999}, BASIC]
        )
        self.assertEqual(data["last"], 112)
        self.assertEqual(data["prev_close"], 109.8)
        self.assertAlmostEqual(data["change_percent"], 2.0036429872495454)
        self.assertEqual(data["price_source"], "realtime")
        self.assertEqual(data["as_of"], QUOTE["time"])
        for field in tech.BASIC_FIELDS:
            self.assertEqual(data[field], BASIC[field])
        self.assertEqual(data["adj"], "qfq")

    def test_daily_fallback_and_stale_or_invalid_quotes(self):
        for quote in (
            {},
            {"last": 0},
            {"last": "NaN"},
            {"last": 120, "time": "2026-01-01T12:00:00+08:00"},
        ):
            with self.subTest(quote=quote):
                data = self.snapshot(quote=quote)
                self.assertEqual(data["price_source"], "daily")
                self.assertEqual(data["last"], FIXED[-1]["close"])
                self.assertEqual(data["prev_close"], FIXED[-1]["pre_close"])
                self.assertEqual(data["as_of"], "2026-03-01")

    def test_missing_daily_fails_closed(self):
        with self.assertRaises(ValueError):
            self.snapshot(daily=[])

    def test_all_sources_missing_fails_closed(self):
        with self.assertRaises(ValueError):
            self.snapshot(daily=[], quote={}, basic=[])

    def test_warmup_is_per_indicator(self):
        for count in (1, 5, 9, 14, 20, 26, 34, 35, 59, 60):
            with self.subTest(count=count):
                data = self.snapshot(FIXED[:count])
                for key, required in (
                    ("ma5", 5),
                    ("ma60", 60),
                    ("rsi6", 7),
                    ("rsi14", 15),
                    ("boll_upper", 20),
                    ("macd_dif", 26),
                    ("macd_dea", 34),
                    ("macd_cross", 35),
                    ("kdj_k", 9),
                    ("kdj_cross", 10),
                    ("ma5_cross_ma20", 21),
                ):
                    self.assertEqual(data[key] is None, count < required, key)

    def test_flat_and_one_way_prices_no_zero_division(self):
        for values, expected in (
            ([100] * 60, 50),
            (list(range(100, 160)), 100),
            (list(range(160, 100, -1)), 0),
        ):
            sample = candles(values)
            for row in sample:
                row.update(high=row["close"], low=row["close"], vol=0)
            data = self.snapshot(sample)
            self.assertEqual(data["rsi6"], expected)
            self.assertEqual(data["rsi14"], expected)
            self.assertIsNone(data["vol_ratio_5d"])
            self.assertIsNone(data["vol_state"])
            if expected == 50:
                self.assertEqual(
                    [data[f"kdj_{key}"] for key in ("k", "d", "j")], [50] * 3
                )

    def test_bad_bar_does_not_bridge_gap_or_poison_other_groups(self):
        sample = [dict(row) for row in FIXED]
        sample[-3]["close"] = "NaN"
        sample[-1]["high"] = None
        data = self.snapshot(sample)
        self.assertIsNone(data["ma5"])
        self.assertIsNone(data["macd_dif"])
        self.assertIsNone(data["kdj_k"])
        self.assertEqual(data["vol"], 690)
        self.assertEqual(data["last"], 112)

    def test_listed_etf_uses_etf_daily_and_adj_not_stock(self):
        calls = []

        def get(path, params):
            calls.append((path, params))
            if path.endswith("/etf/daily"):
                return {"items": FIXED}
            if path.endswith("/etf/adj"):
                return {
                    "items": [
                        {"trade_date": row["trade_date"], "adj_factor": 1.0}
                        for row in FIXED
                    ]
                }
            return {"items": [QUOTE]} if path.endswith("/quotes") else {}

        with patch.object(tech, "fetch_json", side_effect=get):
            data = tech.snapshot("510300.SH")
        self.assertIn(
            ("/api/v1/findata/etf/daily", {"ts_code": "510300.SH", "limit": 120}),
            calls,
        )
        self.assertIn(
            ("/api/v1/findata/etf/adj", {"ts_code": "510300.SH", "limit": 120}),
            calls,
        )
        self.assertFalse(any("/stock/quote/" in path for path, _ in calls))
        self.assertFalse(any(path.endswith("/daily-basic") for path, _ in calls))
        self.assertEqual(data["adj"], "qfq")
        self.assertEqual(data["last"], 112)

        with patch.object(tech, "fetch_json", side_effect=get):
            tech.snapshot("159915.SZ")
        self.assertIn(
            ("/api/v1/findata/etf/daily", {"ts_code": "159915.SZ", "limit": 120}),
            calls,
        )

    def test_hk_us_endpoints_and_basic_degradation(self):
        for market, symbol, code, web in (
            ("HK", "00700.HK", "00700.HK", "700"),
            ("US", "BRK.B", "BRK.B", "BRK.B"),
        ):
            with self.subTest(market=market):
                calls = []

                def get(path, params, calls=calls):
                    calls.append((path, params))
                    if path.endswith("/daily"):
                        return {"items": FIXED}
                    if path.endswith("/adj-factor"):
                        return {
                            "items": [
                                {
                                    "trade_date": row["trade_date"],
                                    "adj_factor": 1.0,
                                }
                                for row in FIXED
                            ]
                        }
                    return {
                        "price": 112,
                        "previous_close": 110,
                        "change_pct": 1.8,
                        "name": "Fixture",
                        "time": QUOTE["time"],
                    }

                with patch.object(tech, "fetch_json", side_effect=get):
                    data = tech.snapshot(symbol, market)
                self.assertIn(
                    (
                        f"/api/v1/findata/{market.lower()}/quote/daily",
                        {"ts_code": code, "limit": 120},
                    ),
                    calls,
                )
                self.assertIn(
                    (
                        f"/api/v1/findata/{market.lower()}/quote/adj-factor",
                        {"ts_code": code, "limit": 120},
                    ),
                    calls,
                )
                self.assertIn(
                    ("/api/v1/web/quote", {"symbol": web, "market": market}), calls
                )
                self.assertEqual(len(calls), 3)
                self.assertEqual(data["last"], 112)
                self.assertEqual(data["vol"], 6.9)
                for key in tech.BASIC_FIELDS:
                    self.assertIsNone(data[key])

    def test_fetch_failures_and_invalid_params(self):
        with patch.object(tech, "urlopen", side_effect=TimeoutError):
            self.assertEqual(tech.fetch_json("/daily", {}), {})
        for params in (
            {"symbol": ""},
            {"symbol": "x!"},
            {"symbol": "600519.SH", "market": "CN"},
            {"symbol": "600519.SH", "days": 0},
            {"symbol": "600519.SH", "days": 1.5},
        ):
            with self.subTest(params=params), self.assertRaises(ValueError):
                tech.snapshot(**params)

    def test_qfq_scales_history_and_incomplete_factor_fails(self):
        sample = candles([100] * 59 + [50])
        factors = [
            {
                "trade_date": row["trade_date"],
                # 最新因子更大：历史收盘 100 → 前复权 50，均线不被除权缺口拉歪。
                "adj_factor": 1.0 if index < 59 else 2.0,
            }
            for index, row in enumerate(sample)
        ]
        data = self.snapshot(sample, quote={"last": 50}, factors=factors)
        self.assertEqual(data["adj"], "qfq")
        self.assertAlmostEqual(data["ma5"], 50.0, places=6)
        with self.assertRaises(ValueError):
            self.snapshot(sample, factors=factors[:-1])

    def test_qfq_scales_intraday_last_after_split(self):
        daily = candles([100] * 60)
        yesterday = daily[-1]["trade_date"]
        today = (date(2026, 1, 1) + timedelta(days=60)).strftime("%Y%m%d")
        factors = [
            {"trade_date": row["trade_date"], "adj_factor": 1.0} for row in daily
        ] + [{"trade_date": today, "adj_factor": 2.0}]
        data = self.snapshot(
            daily,
            quote={
                "last": 50,
                "time": f"{today[:4]}-{today[4:6]}-{today[6:]}T10:00:00+08:00",
            },
            factors=factors,
        )
        self.assertAlmostEqual(data["last"], 100.0, places=6)
        self.assertEqual(data["price_source"], "realtime")
        # 当日因子未到：按无新除权保留现价（盘中常态），不退回昨收。
        unscaled = self.snapshot(
            daily,
            quote={
                "last": 50,
                "time": f"{today[:4]}-{today[4:6]}-{today[6:]}T10:00:00+08:00",
            },
            factors=factors[:-1],
        )
        self.assertEqual(unscaled["price_source"], "realtime")
        self.assertAlmostEqual(unscaled["last"], 50.0, places=6)
        self.assertEqual(yesterday, daily[-1]["trade_date"])

    def test_metadata_matches_frozen_flat_output(self):
        metadata = json.loads(SCRIPT.with_suffix(".json").read_text())
        data = self.snapshot()
        self.assertEqual(metadata["title"], "技术指标快照")
        self.assertEqual(metadata["titleEn"], "Technical snapshot")
        self.assertEqual(metadata["paramsSchema"]["required"], ["symbol"])
        self.assertEqual(len(metadata["outputs"]), 39)
        output_paths = {field["path"] for field in metadata["outputs"]}
        self.assertEqual(output_paths, set(tech.FIELDS))
        self.assertTrue(output_paths.issubset(set(data)))
        self.assertEqual(data["adj"], "qfq")
        self.assertTrue(str(data.get("adj_basis") or "").isdigit())
        for field in metadata["outputs"]:
            self.assertEqual(
                set(field),
                {"path", "label", "labelEn", "type", "unit", "example", "role"}
                | ({"options"} if field["role"] == "state" else set()),
            )
            self.assertTrue(field["label"])
            self.assertTrue(field["labelEn"])
            self.assertIsInstance(
                data[field["path"]], str if field["type"] == "string" else (int, float)
            )

    def test_isolated_cli_and_real_sentinel_runner(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                calls.append((parsed.path, parse_qs(parsed.query)))
                payload = (
                    {"items": list(reversed(FIXED))}
                    if parsed.path.endswith("/quote/daily")
                    else {
                        "items": [
                            {"trade_date": row["trade_date"], "adj_factor": 1.0}
                            for row in FIXED
                        ]
                    }
                    if parsed.path.endswith("/adj-factor")
                    else {"items": [BASIC]}
                    if parsed.path.endswith("/daily-basic")
                    else {"items": [QUOTE]}
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                result = subprocess.run(
                    [
                        sys.executable,
                        "-S",
                        str(SCRIPT),
                        "--task-id",
                        "0",
                        "--params",
                        '{"symbol":"600519.SH"}',
                    ],
                    cwd=ROOT,
                    env={"FIN_DATA_BASE_URL": base},
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=True,
                )
                self.assertEqual(len(result.stdout.splitlines()), 1)
                self.assertTrue(json.loads(result.stdout)["ok"])
                self.assertEqual(json.loads(result.stdout)["data"]["last"], 112)
                from app.scripts_runner import run_script

                with patch.dict(os.environ, {"MYFUND_FIN_DATA_BASE": base}):
                    sentinel = run_script(
                        SCRIPT,
                        {
                            "task_id": 0,
                            "_workflow_params": {"symbol": "600519.SH"},
                            "_runtime_timeout_sec": 10,
                            "retry": 0,
                        },
                    )
                self.assertTrue(sentinel["ok"], sentinel)
                self.assertEqual(sentinel["data"], json.loads(result.stdout)["data"])
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertIn(("/api/v1/realtime/quotes", {"symbols": ["sh600519"]}), calls)

    def test_quote_fetch_retries_timeout_and_degrades_to_cache(self):
        import io

        class _Body:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode()

            def read(self, *_args):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        payload = {"items": [{"symbol": "sh600519", "last": 3}]}
        tech._QUOTE_CACHE.clear()
        stderr = io.StringIO()
        with (
            patch.object(tech, "urlopen", side_effect=[TimeoutError, _Body(payload)]) as mocked,
            patch.object(tech.time, "sleep") as sleeper,
            patch.object(tech.sys, "stderr", stderr),
        ):
            got = tech.fetch_json("/api/v1/realtime/quotes", {"symbols": "sh600519"})
        self.assertEqual(got["items"][0]["last"], 3)
        self.assertEqual(mocked.call_count, 2)
        sleeper.assert_called_once()
        self.assertIn("retry", stderr.getvalue())

        stderr = io.StringIO()
        with (
            patch.object(tech, "urlopen", side_effect=TimeoutError) as mocked,
            patch.object(tech.time, "sleep") as sleeper,
            patch.object(tech.sys, "stderr", stderr),
        ):
            degraded = tech.fetch_json(
                "/api/v1/realtime/quotes", {"symbols": "sh600519"}
            )
        self.assertEqual(degraded["items"][0]["last"], 3)
        self.assertEqual(mocked.call_count, tech._QUOTE_ATTEMPTS)
        self.assertEqual(sleeper.call_count, tech._QUOTE_ATTEMPTS - 1)
        self.assertIn("degraded to last good quote cache", stderr.getvalue())
        degraded["items"][0]["last"] = 99
        with (
            patch.object(tech, "urlopen", side_effect=TimeoutError),
            patch.object(tech.time, "sleep"),
        ):
            again = tech.fetch_json(
                "/api/v1/realtime/quotes", {"symbols": "sh600519"}
            )
            other = tech.fetch_json("/api/v1/realtime/quotes", {"symbols": "other"})
        self.assertEqual(again["items"][0]["last"], 3)
        self.assertEqual(other, {})

        with (
            patch.object(tech, "urlopen", side_effect=TimeoutError) as mocked,
            patch.object(tech.time, "sleep") as sleeper,
        ):
            self.assertEqual(tech.fetch_json("/daily", {}), {})
        self.assertEqual(mocked.call_count, 1)
        sleeper.assert_not_called()
