"""Offline regression tests for pagination, point-in-time alignment and safe reruns."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import build_clean as build
import fetch_data as fetch
import pandas as pd


class PipelineTests(unittest.TestCase):
    def test_short_share_page_does_not_end_history(self):
        client = MagicMock()
        client.get.side_effect = [
            [{"trade_date": "20260909", "ts_code": "518880.SH"}],
            [{"trade_date": "20130729", "ts_code": "518880.SH"}],
            [],
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            rows = fetch.fetch_http(
                client, "etf_share_size", "2013-07-01", "2026-09-10"
            )
        self.assertEqual(len(rows), 2)
        self.assertEqual(client.get.call_args_list[1].args[1]["end_date"], "20260908")
        self.assertEqual(client.get.call_count, 3)

    def test_response_at_cap_is_split_inclusive_without_losing_boundary(self):
        client = MagicMock()
        client.get.side_effect = [
            [{"trade_date": "20260909", "ts_code": "518880.SH"}] * 500,
            [{"trade_date": "20260908", "ts_code": "518880.SH"}],
            [{"trade_date": "20260909", "ts_code": "518880.SH"}],
        ]
        rows = fetch.fetch_window(client, "etf_daily", "2026-09-08", "2026-09-09")
        self.assertEqual([r["date"] for r in rows], ["2026-09-08", "2026-09-09"])

    def test_three_backoff_retries_and_failure(self):
        with (
            patch.object(fetch, "urlopen", side_effect=URLError("offline")) as request,
            patch.object(fetch.time, "sleep") as sleep,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "exhausted three retries"),
        ):
            fetch.Client("http://localhost:8000").get("etf/daily", {})
        self.assertEqual(request.call_count, 4)
        delays = [call.args[0] for call in sleep.call_args_list]
        self.assertTrue(all(delay in delays for delay in (1, 2, 4)))

    def test_http_200_error_payload_is_retried(self):
        def response(*args, **kwargs):
            return io.BytesIO(b'{"success":false,"error":"no permission"}')

        with (
            patch.object(fetch, "urlopen", side_effect=response) as request,
            patch.object(fetch.time, "sleep"),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(RuntimeError),
        ):
            fetch.Client("http://localhost:8000").get("fund/nav", {})
        self.assertEqual(request.call_count, 4)

    def test_foreign_alignment_has_no_future_or_missing_seed_fill(self):
        source = pd.DataFrame(
            {"bid_close": [100.0, 101.0, 999.0]},
            index=pd.to_datetime(["2026-09-03", "2026-09-06", "2026-09-07"]),
        )
        calendar = pd.to_datetime(
            ["2026-09-03", "2026-09-04", "2026-09-07", "2026-09-09"]
        )
        aligned = build.foreign_align(source, "bid_close", calendar, 1)
        self.assertTrue(aligned.iloc[0]["missing"])
        self.assertFalse(aligned.iloc[0]["filled"])
        self.assertEqual(aligned.loc["2026-09-07", "value"], 101)
        self.assertFalse(aligned.loc["2026-09-07", "filled"])
        self.assertTrue(aligned.loc["2026-09-09", "filled"])
        self.assertEqual(aligned.loc["2026-09-09", "age_days"], 1)

    def test_conversion_uses_gross_ratio_even_when_gold_is_flat(self):
        days = pd.to_datetime(["2013-07-23", "2013-07-24"])
        frames = {
            name: pd.DataFrame(
                {field: [100.0, 100.0] for field in build.FIELDS[name]}, index=days
            )
            for name in build.LABELS
        }
        frames["etf_nav"]["unit_nav"] = [1.0, 2.6]
        frames["etf_share_size"]["total_share"] = [100.0, 70.0]
        flags, diagnostics = build.detect_flags(frames)
        self.assertAlmostEqual(diagnostics["nav_gold_deviation"].iloc[1], 1.6)
        self.assertIn("nav_gold_gross_ratio_deviation_gt3pct", set(flags["rule"]))
        self.assertIn("share_change_gt20pct", set(flags["rule"]))

    def test_env_file_quotes_and_explicit_config_win(self):
        with tempfile.TemporaryDirectory(dir=fetch.ROOT) as directory:
            path = Path(directory) / "db.env"
            path.write_text('DB_PASSWORD="abc\\$def"\nDB_TYPE=mysql\n')
            with patch.dict(fetch.os.environ, {"DB_PASSWORD": "stale"}):
                result = fetch.db_settings(path)
            self.assertEqual(result["DB_PASSWORD"], "abc\\$def")

    def test_incremental_rerun_preserves_bytes_and_fetches_only_new_dates(self):
        with tempfile.TemporaryDirectory(dir=fetch.ROOT) as directory:
            root = Path(directory)
            rows = [
                {
                    "date": "2013-07-29",
                    "trade_date": "20130729",
                    "ts_code": "518880.SH",
                    "total_share": 100.0,
                    "total_size": 200.0,
                }
            ]
            with (
                patch.object(fetch, "ROOT", root),
                patch.object(
                    fetch.sys,
                    "argv",
                    [
                        "fetch_data",
                        "--only",
                        "etf_share_size",
                        "--end-date",
                        "20130730",
                    ],
                ),
                patch.object(fetch, "fetch_http", side_effect=[rows, []]) as request,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(fetch.main(), 0)
                path = root / "data/raw/etf_share_size.csv"
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                self.assertEqual(fetch.main(), 0)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
            self.assertEqual(request.call_args_list[1].args[2], "2013-07-30")
            meta = json.loads(path.with_suffix(".meta.json").read_text())
            self.assertEqual(meta["runs"][-1]["added"], 0)

    def test_failed_refresh_preserves_successful_raw(self):
        with tempfile.TemporaryDirectory(dir=fetch.ROOT) as directory:
            root = Path(directory)
            path = root / "data/raw/etf_share_size.csv"
            rows = [{"date": "2013-07-29", "total_share": "100", "total_size": "200"}]
            digest = fetch.save_raw(path, rows)
            fetch.write_json(
                path.with_suffix(".meta.json"),
                {"history_complete": True, "sha256": digest},
            )
            before = path.read_bytes()
            with (
                patch.object(fetch, "ROOT", root),
                patch.object(
                    fetch.sys,
                    "argv",
                    [
                        "fetch_data",
                        "--only",
                        "etf_share_size",
                        "--end-date",
                        "20130730",
                    ],
                ),
                patch.object(
                    fetch, "fetch_http", side_effect=RuntimeError("unavailable")
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(fetch.main(), 1)
            self.assertEqual(path.read_bytes(), before)
            self.assertIn(
                "last_error", json.loads(path.with_suffix(".meta.json").read_text())
            )

    def test_mysql_queries_are_enclosed_in_read_only_transaction(self):
        import pymysql

        connection = MagicMock()
        cursor = connection.cursor.return_value
        cursor.fetchone.return_value = {"n": 1}
        cursor.fetchall.return_value = [
            {"trade_date": "2004-11-18", "product": "GLD", "tons": 8.09}
        ]
        settings = {
            "DB_TYPE": "mysql",
            "DB_HOST": "localhost",
            "DB_USER": "test",
            "DB_PASSWORD": "test",
            "DB_NAME": "test",
        }
        with (
            patch.object(fetch, "db_settings", return_value=settings),
            patch.object(pymysql, "connect", return_value=connection),
        ):
            rows, _ = fetch.fetch_gld("2004-11-18", "2004-11-18", Path("unused"))
        self.assertEqual(len(rows), 1)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(
            statements[:2],
            ["SET SESSION TRANSACTION READ ONLY", "START TRANSACTION READ ONLY"],
        )
        self.assertTrue(
            all(statement.startswith("SELECT") for statement in statements[2:])
        )
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
