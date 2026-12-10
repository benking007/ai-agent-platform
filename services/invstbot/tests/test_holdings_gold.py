# -*- coding: utf-8 -*-
"""录入弹窗的 AU9999 / AUTD 读 rt_precious，不打 fin-data。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"

from app import holdings as holdings_module  # noqa: E402


def _row(code: str, **extra):
    body = {
        "ts_code": code,
        "current_price": "500",
        "last_close": "490",
        "open": "480",
        "change_percent": "2.0408",
        "date": "2026-12-09",
        "update_time": "15:30:00",
        "stale": False,
    }
    body.update(extra)
    return body


class HoldingPreciousQuoteTests(unittest.TestCase):
    def setUp(self):
        holdings_module._SGE_QUOTE_CACHE.update({"expires_at": 0.0, "value": None})
        holdings_module._AUTD_QUOTE_CACHE.update({"expires_at": 0.0, "value": None})

    def test_autd_reads_rt_precious_against_last_close(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {"rows": [_row("AUTD")], "missing_codes": []}

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch(
                "app.holdings.httpx.AsyncClient",
                side_effect=AssertionError("fin-data"),
            ),
        ):
            got = asyncio.run(holdings_module._fetch_autd_quote())
        self.assertEqual(calls, [("rt_precious", ["AUTD"])])
        self.assertEqual(got["price"], "500")
        self.assertEqual(got["prev_close"], "490")
        self.assertEqual(got["change_pct"], "2.0408")
        self.assertEqual(got["quote_time"], "2026-12-09T15:30:00+08:00")
        self.assertEqual(got["source"], "open_financedb:rt_precious")
        self.assertNotIn("AU9999", str(calls))

    def test_missing_change_percent_uses_last_close_not_open(self):
        def fake_rt(self, dataset_id, codes):
            self_codes = list(codes)
            if self_codes != ["AUTD"]:
                raise AssertionError(self_codes)
            return {
                "rows": [
                    _row(
                        "AUTD",
                        current_price="995",
                        last_close="995.1",
                        open="900",
                        change_percent=None,
                    )
                ],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
        ):
            got = holdings_module._holding_quote_from_precious("AUTD")
        self.assertEqual(
            got["change_pct"],
            holdings_module._pct_vs_last_close("995", "995.1"),
        )
        self.assertNotEqual(
            got["change_pct"],
            holdings_module._pct_vs_last_close("995", "900"),
        )

    def test_au9999_reads_rt_precious_and_does_not_use_autd(self):
        calls = []

        def fake_rt(self, dataset_id, codes):
            calls.append((dataset_id, list(codes)))
            return {"rows": [_row("AU9999", current_price="560.2")], "missing_codes": []}

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch(
                "app.holdings.httpx.AsyncClient",
                side_effect=AssertionError("fin-data"),
            ),
        ):
            got = asyncio.run(holdings_module._fetch_sge_quote())
        self.assertEqual(calls, [("rt_precious", ["AU9999"])])
        self.assertEqual(got["price"], "560.2")
        self.assertEqual(got["source"], "open_financedb:rt_precious")

    def test_au9999_failure_uses_short_negative_cache_without_fin_data(self):
        calls = {"n": 0}

        def fake_rt(self, dataset_id, codes):
            calls["n"] += 1
            raise RuntimeError(f"{dataset_id} down")

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
            patch(
                "app.holdings.httpx.AsyncClient",
                side_effect=AssertionError("fin-data"),
            ),
        ):
            first = asyncio.run(holdings_module._fetch_sge_quote())
            second = asyncio.run(holdings_module._fetch_sge_quote())
        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(calls["n"], 1)

    def test_stale_autd_is_missing_and_not_replaced_by_au9999(self):
        def fake_rt(self, dataset_id, codes):
            if list(codes) != ["AUTD"]:
                raise AssertionError(list(codes))
            return {
                "rows": [_row("AUTD", stale=True), _row("AU9999")],
                "missing_codes": [],
            }

        with (
            patch.dict(os.environ, {"FINANCEDB_API_KEY": "fixture-open-key"}),
            patch("app.quotes.OpenFinanceDbClient.get_realtime", new=fake_rt),
        ):
            self.assertIsNone(holdings_module._holding_quote_from_precious("AUTD"))
