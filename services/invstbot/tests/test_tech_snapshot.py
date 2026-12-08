"""Open-finance reads for the technical snapshot. Decimal strings stay strings."""

import importlib.util
import json
import os
import subprocess
import sys
import threading
import unittest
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


class Page:
    def __init__(self, rows):
        self.rows = rows


class FakeClient:
    def __init__(self, rows, realtime=None, errors=None):
        self.rows = rows
        self.realtime = realtime or {}
        self.errors = errors or {}
        self.calls = []

    def get_rows(self, dataset_id, **kwargs):
        self.calls.append(("rows", dataset_id, kwargs))
        if dataset_id in self.errors:
            raise self.errors[dataset_id]
        data = list(self.rows.get(dataset_id, []))
        limit = kwargs.get("limit")
        if isinstance(limit, int):
            data = data[:limit]
        return Page(data)

    def get_realtime(self, dataset_id, codes):
        self.calls.append(("realtime", dataset_id, list(codes)))
        if dataset_id in self.errors:
            raise self.errors[dataset_id]
        if dataset_id not in self.realtime:
            raise tech.OpenFinanceDbError(
                "no snapshot", status=503, error_code="realtime_unavailable"
            )
        return self.realtime[dataset_id]


def live_row(code="600519.SH", **overrides):
    row = {
        "ts_code": code,
        "close": "112.50",
        "pre_close": "100.00",
        "name": "贵州茅台",
        "source_time": "2026-09-18T02:00:00Z",
        "stale": False,
    }
    row.update(overrides)
    return {
        "dataset_id": "rt_k",
        "status": "complete",
        "missing_codes": [],
        "rows": [row],
    }


def bundle(code="600519.SH"):
    return {
        "daily": [
            {
                "ts_code": code,
                "trade_date": "20260917",
                "close": "100.00",
                "pre_close": "99.00",
                "pct_chg": "1.01",
            }
        ],
        "fund_daily": [
            {
                "trade_date": "20260917",
                "close": "3.50",
                "pre_close": "3.40",
                "pct_chg": "2.94",
            }
        ],
        "hk_daily": [
            {
                "trade_date": "20260917",
                "close": "50.00",
                "pre_close": "49.00",
                "pct_chg": "2.04",
            }
        ],
        "us_daily": [
            {
                "trade_date": "20260917",
                "close": "180.00",
                "pre_close": "178.00",
                "pct_change": "1.12",
            }
        ],
        "equity_tech_indicator": [
            {
                "trade_date": "20260917",
                "ma5": "10.50",
                "ma10": "11.00",
                "ma20": "20.00",
                "ma60": "30.00",
                "ma_align": "mixed",
                "price_vs_ma20": "below",
                "ma5_cross_ma20": "none",
                "vol": "1000.5",
                "vol_ma5": "900",
                "vol_ratio_5d": "1.11",
                "vol_state": "normal",
                "macd_dif": "0.10",
                "macd_dea": "0.08",
                "macd_hist": "0.04",
                "macd_cross": "none",
                "kdj_k": "50",
                "kdj_d": "48",
                "kdj_j": "54",
                "kdj_cross": "none",
                "rsi6": "60",
                "rsi14": "55.5",
                "boll_upper": "30.00",
                "boll_mid": "20.00",
                "boll_lower": "10.00",
                "boll_pos": "inside",
                "boll_break": "none",
            }
        ],
        "daily_basic": [
            {
                "turnover_rate": "1.23",
                "volume_ratio": "0.80",
                "pe_ttm": "20.10",
                "pe": "21.20",
                "pb": "3.40",
                "total_mv": "123456.70",
            }
        ],
        "adj_factor": [
            {"trade_date": "20260918", "adj_factor": "1.000"},
            {"trade_date": "20260917", "adj_factor": "1.000"},
        ],
        "fund_adj": [
            {"trade_date": "20260918", "adj_factor": "1"},
            {"trade_date": "20260917", "adj_factor": "1"},
        ],
        "hk_adjfactor": [
            {"trade_date": "20260918", "cum_adjfactor": "1"},
            {"trade_date": "20260917", "cum_adjfactor": "1"},
        ],
        "stock_basic": [{"name": "贵州茅台"}],
        "etf_basic": [{"csname": "沪深300ETF"}],
        "hk_basic": [{"name": "腾讯控股"}],
        "us_basic": [{"name": "Apple"}],
    }


def open_fixture(path, last=112):
    """Loopback body for the open client. last stays a JSON number."""
    if "/v1/realtime/" in path:
        dataset = path.rstrip("/").split("/")[-1]
        return {
            "dataset_id": dataset,
            "status": "complete",
            "missing_codes": [],
            "rows": [
                {
                    "ts_code": "600519.SH",
                    "close": last,
                    "pre_close": 100,
                    "name": "贵州茅台",
                    "source_time": "2026-09-18T02:00:00Z",
                    "stale": False,
                }
            ],
        }
    dataset = path.split("/v1/datasets/")[1].split("/")[0]
    rows = {
        "daily": [
            {
                "trade_date": "20260917",
                "close": "100.00",
                "pre_close": "99.00",
                "pct_chg": "1.01",
            }
        ],
        "equity_tech_indicator": [
            {
                "trade_date": "20260917",
                "ma5": 111.8,
                "ma20": "20",
                "boll_upper": "30",
                "boll_mid": "20",
                "boll_lower": "10",
                "price_vs_ma20": "below",
                "boll_pos": "inside",
                "boll_break": "none",
            }
        ],
        "daily_basic": [{"pe_ttm": "20.1"}],
        "adj_factor": [
            {"trade_date": "20260917", "adj_factor": "1"},
            {"trade_date": "20260916", "adj_factor": "1"},
        ],
        "stock_basic": [{"name": "贵州茅台"}],
    }.get(dataset, [])
    return {"dataset_id": dataset, "rows": rows}


class TechSnapshotTests(unittest.TestCase):
    def snapshot(self, rows=None, realtime=None, errors=None, **params):
        client = FakeClient(bundle() if rows is None else rows, realtime, errors)
        symbol = params.pop("symbol", "600519.SH")
        with patch.object(tech, "OpenFinanceDbClient", return_value=client):
            data = tech.snapshot(symbol, **params)
        return data, client

    def test_copies_decimal_strings_and_overlays_live_close(self):
        data, client = self.snapshot(realtime={"rt_k": live_row()})
        self.assertIs(type(data["ma20"]), str)
        self.assertEqual(data["ma20"], "20.00")
        self.assertEqual(data["rsi14"], "55.5")
        self.assertEqual(data["pe_ttm"], "20.10")
        self.assertIs(type(data["last"]), str)
        self.assertEqual(data["last"], "112.50")
        self.assertEqual(data["change_percent"], "12.5")
        self.assertEqual(data["price_source"], "realtime")
        self.assertEqual(data["price_vs_ma20"], "above")
        self.assertEqual(data["boll_pos"], "upper")
        self.assertEqual(data["boll_break"], "up")
        self.assertEqual(data["adj"], "qfq")
        datasets = [call[1] for call in client.calls if call[0] == "rows"]
        self.assertIn("equity_tech_indicator", datasets)
        self.assertIn("daily_basic", datasets)
        self.assertNotIn("us_daily", datasets)
        equity = next(call for call in client.calls if call[1] == "equity_tech_indicator")
        self.assertEqual(equity[2]["limit"], 1)
        self.assertEqual(client.calls[0], ("realtime", "rt_k", ["600519.SH"]))

    def test_days_does_not_recompute_or_widen_the_read(self):
        _, client = self.snapshot(realtime={"rt_k": live_row()}, days=20)
        equity = next(call for call in client.calls if call[1] == "equity_tech_indicator")
        self.assertEqual(equity[2]["limit"], 1)

    def test_stale_and_missing_codes_fall_back_to_daily_strings(self):
        stale = live_row(stale=True)
        data, client = self.snapshot(realtime={"rt_k": stale})
        self.assertEqual(data["price_source"], "daily")
        self.assertEqual(data["last"], "100.00")
        self.assertEqual(data["prev_close"], "99.00")
        self.assertIs(type(data["change_percent"]), str)
        self.assertEqual(data["change_percent"], "1.01")
        self.assertEqual(data["price_vs_ma20"], "below")
        self.assertFalse(any(call[1] == "adj_factor" for call in client.calls))

        missing = live_row()
        missing["missing_codes"] = ["600519.SH"]
        missing["rows"] = []
        data, _ = self.snapshot(realtime={"rt_k": missing})
        self.assertEqual(data["price_source"], "daily")
        self.assertEqual(data["last"], "100.00")

    def test_ex_rights_day_does_not_compare_live_close(self):
        rows = bundle()
        rows["adj_factor"] = [
            {"trade_date": "20260918", "adj_factor": "2.000"},
            {"trade_date": "20260917", "adj_factor": "1.000"},
        ]
        data, _ = self.snapshot(rows=rows, realtime={"rt_k": live_row()})
        self.assertEqual(data["price_source"], "realtime")
        self.assertEqual(data["last"], "112.50")
        self.assertEqual(data["price_vs_ma20"], "below")
        self.assertEqual(data["boll_pos"], "inside")
        self.assertEqual(data["boll_break"], "none")

    def test_us_reads_daily_only(self):
        data, client = self.snapshot(symbol="AAPL")
        self.assertEqual(data["last"], "180.00")
        self.assertEqual(data["prev_close"], "178.00")
        self.assertEqual(data["change_percent"], "1.12")
        self.assertEqual(data["price_source"], "daily")
        self.assertEqual(data["name"], "Apple")
        self.assertFalse(any(call[0] == "realtime" for call in client.calls))
        self.assertFalse(any(call[1] == "daily_basic" for call in client.calls))
        self.assertEqual(data["price_vs_ma20"], "below")

    def test_listed_fund_and_hk_use_their_realtime_tables(self):
        fund, fund_client = self.snapshot(
            symbol="510300.SH",
            realtime={
                "rt_etf_k": live_row(
                    "510300.SH", name=None, close="4.00", pre_close="3.50"
                )
            },
        )
        self.assertEqual(fund["name"], "沪深300ETF")
        self.assertEqual(fund["change_percent"], _expected_pct("4.00", "3.50"))
        self.assertIn(("realtime", "rt_etf_k", ["510300.SH"]), fund_client.calls)
        self.assertFalse(any(call[1] == "daily_basic" for call in fund_client.calls))
        self.assertTrue(any(call[1] == "fund_daily" for call in fund_client.calls))
        fund_name = next(call for call in fund_client.calls if call[1] == "etf_basic")
        self.assertEqual(fund_name[2]["fields"], "csname,cname")

        hk, hk_client = self.snapshot(
            symbol="00700.HK",
            realtime={"rt_hk_k": live_row("00700.HK", name=None, close="60", pre_close="50")},
        )
        self.assertEqual(hk["name"], "腾讯控股")
        self.assertIn(("realtime", "rt_hk_k", ["00700.HK"]), hk_client.calls)
        self.assertTrue(any(call[1] == "hk_adjfactor" for call in hk_client.calls))
        hk_name = next(call for call in hk_client.calls if call[1] == "hk_basic")
        self.assertEqual(hk_name[2]["fields"], "name")

    def test_empty_tech_or_price_fails_closed_and_hides_the_key(self):
        rows = bundle()
        rows["equity_tech_indicator"] = []
        with self.assertRaises(ValueError) as raised:
            self.snapshot(rows=rows, realtime={"rt_k": live_row()})
        self.assertIn("equity_tech_indicator", str(raised.exception))

        rows = bundle()
        rows["daily"] = []
        with self.assertRaises(ValueError):
            self.snapshot(rows=rows, realtime={})

        denied = tech.OpenFinanceDbError(
            "denied fixture-open-key", status=403, error_code="dataset_forbidden"
        )
        with self.assertRaises(ValueError) as raised:
            self.snapshot(
                realtime={"rt_k": live_row()},
                errors={"equity_tech_indicator": denied},
            )
        message = str(raised.exception)
        self.assertIn("equity_tech_indicator", message)
        self.assertIn("403", message)
        self.assertNotIn("fixture-open-key", message)

    def test_metadata_matches_flat_output(self):
        metadata = json.loads(SCRIPT.with_suffix(".json").read_text())
        data, _ = self.snapshot(realtime={"rt_k": live_row()})
        self.assertEqual(len(metadata["outputs"]), 39)
        self.assertEqual(
            {field["path"] for field in metadata["outputs"]}, set(tech.FIELDS)
        )
        self.assertTrue({field["path"] for field in metadata["outputs"]} <= set(data))
        for field in metadata["outputs"]:
            value = data[field["path"]]
            if field["type"] == "string":
                self.assertIsInstance(value, str)
            else:
                self.assertTrue(value is None or type(value) in (int, float, str))
                self.assertNotIsInstance(value, bool)

    def test_cli_reads_the_open_loopback(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                calls.append((parsed.path, parse_qs(parsed.query)))
                payload = open_fixture(parsed.path)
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
                env = os.environ.copy()
                env["FINANCEDB_BASE_URL"] = base
                env["FINANCEDB_API_KEY"] = "fixture-open-key"
                result = subprocess.run(
                    [
                        sys.executable,
                        str(SCRIPT),
                        "--task-id",
                        "0",
                        "--params",
                        '{"symbol":"600519.SH"}',
                    ],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        body = json.loads(result.stdout)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["last"], 112)
        self.assertEqual(body["data"]["ma5"], 111.8)
        self.assertIn(("/v1/realtime/rt_k", {"codes": ["600519.SH"]}), calls)
        self.assertNotIn("fixture-open-key", result.stdout + result.stderr)


def _expected_pct(close, prev):
    from decimal import Decimal

    result = (Decimal(close) / Decimal(prev) - Decimal(1)) * Decimal(100)
    text = format(result, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
