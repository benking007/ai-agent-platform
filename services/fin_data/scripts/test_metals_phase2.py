"""Offline regression tests; DB writes are mocked, source fixtures are frozen."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import gold_pm_db
from scripts.collect_metals import (
    Collector,
    MembersEndDateLag,
    members_missing_is_end_lag,
    windows,
)
from scripts.metals_store import (
    build_warehouse_rows,
    flow_rows,
    insert_missing,
    metadata,
    positions,
    store_holdings,
    warehouse_flags,
)
from services.ishares_metals import parse_tonnes

FIXTURES = ROOT / "docs/metals_phase1_samples"


def _members_collector(directory, end):
    return Collector(
        SimpleNamespace(
            state=Path(directory),
            resume=False,
            max_seconds=60,
            end=end,
            only="",
            start=end,
            fx_start=end,
        )
    )


def _holding(trade_date, broker="A"):
    return {
        "trade_date": trade_date,
        "broker": broker,
        "vol": 1,
        "long_hld": 100,
        "short_hld": 20,
        "long_chg": 0,
        "short_chg": 0,
    }


def _patch_members(*, mapping, holdings):
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = mapping

    def fake_fetch(_api, _start, _end, _cap, **params):
        return list(holdings.get(params["symbol"], []))

    stack = ExitStack()
    stack.enter_context(patch("scripts.collect_metals.connect", return_value=conn))
    stack.enter_context(patch.object(Collector, "fetch", side_effect=fake_fetch))
    stack.enter_context(patch("scripts.collect_metals.upsert", return_value=0))
    return stack


class MetalsTests(unittest.TestCase):
    def test_warehouse_aggregate_and_alias_are_not_additive(self):
        self.assertIn("aggregate_do_not_sum_with_details", warehouse_flags("合计"))
        self.assertIn("aggregate_do_not_sum_with_details", warehouse_flags("总计"))
        self.assertIn(
            "duplicate_alias_do_not_sum",
            warehouse_flags("上期所交割库", duplicate_alias=True),
        )
        self.assertEqual(
            warehouse_flags("中工美供应链"), ["registered_receipts_not_inventory"]
        )

    def test_warehouse_rows_keep_nulls_and_mark_aggregates(self):
        raw = [
            {
                "trade_date": "20140611",
                "warehouse": "中储吴淞",
                "vol": 136152,
                "vol_chg": 1777,
                "unit": "千克",
            },
            {
                "trade_date": "20140611",
                "warehouse": "合计",
                "vol": None,
                "vol_chg": None,
                "unit": "千克",
            },
        ]
        rows = build_warehouse_rows(raw, "AG")
        self.assertEqual(rows[0]["trade_date"], date(2014, 6, 11))
        self.assertEqual(rows[0]["unit"], "kg")
        self.assertEqual(rows[0]["quantity"], 136152)
        self.assertIsNone(rows[1]["quantity"])
        self.assertIsNone(rows[1]["change_qty"])
        self.assertIn(
            "aggregate_do_not_sum_with_details",
            json.loads(rows[1]["quality_flags"]),
        )
        with self.assertRaises(ValueError):
            build_warehouse_rows([{"trade_date": "20140611", "vol": 1}], "AG")

    def test_insert_missing_skips_existing_primary_keys(self):
        fresh = {
            "source": "tushare.fut_wsr",
            "trade_date": date(2014, 6, 11),
            "metal": "AG",
            "warehouse_id": "abc",
            "metric": "warehouse_receipts",
            "quantity": 1,
        }
        existed = {
            "source": "tushare.fut_wsr",
            "trade_date": date(2024, 9, 2),
            "metal": "AG",
            "warehouse_id": "old",
            "metric": "warehouse_receipts",
            "quantity": 9,
        }
        existing = [
            {
                "source": "tushare.fut_wsr",
                "trade_date": date(2024, 9, 2),
                "metal": "AG",
                "warehouse_id": "old",
                "metric": "warehouse_receipts",
            }
        ]
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = existing
        conn.executemany.return_value.rowcount = 1
        with patch("scripts.metals_store.connect", return_value=conn):
            self.assertEqual(
                insert_missing("metal_warehouse_daily", [existed, fresh]), 1
            )
        written = conn.executemany.call_args[0][1]
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][2], "AG")
        self.assertEqual(written[0][3], "abc")
        conn.commit.assert_called_once()

    def test_capped_response_splits_and_single_day_cap_fails(self):
        def frame(rows):
            result = MagicMock()
            result.to_json.return_value = json.dumps(rows)
            return result

        rows = [{"trade_date": "20260909"}, {"trade_date": "20260910"}]
        with tempfile.TemporaryDirectory() as directory:
            runner = Collector(
                SimpleNamespace(state=Path(directory), resume=False, max_seconds=60)
            )
            with (
                patch("scripts.collect_metals.time.sleep"),
                patch(
                    "scripts.collect_metals.call",
                    side_effect=[frame(rows), frame(rows[:1]), frame(rows[1:])],
                ) as upstream,
            ):
                self.assertEqual(
                    runner.fetch("fut_holding", date(2026, 9, 9), date(2026, 9, 10), 2),
                    rows,
                )
                self.assertEqual(upstream.call_count, 3)
            with (
                patch("scripts.collect_metals.time.sleep"),
                patch("scripts.collect_metals.call", return_value=frame(rows)),
                self.assertRaises(ValueError),
            ):
                runner.fetch("fut_holding", date(2026, 9, 9), date(2026, 9, 9), 2)

    def test_resume_recomputes_derived_flows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "checkpoint.json").write_text(
                json.dumps({"flow/GLD": {"status": "ok", "rows": 0}})
            )
            runner = Collector(SimpleNamespace(state=path, resume=True, max_seconds=60))
            runner.job("flow/GLD", lambda: 10)
            self.assertEqual(runner.state["flow/GLD"]["rows"], 10)

    def test_windows_include_boundaries_no_overlap(self):
        parts = list(windows(date(2024, 9, 1), date(2026, 9, 10)))
        self.assertEqual(parts[0][0], date(2024, 9, 1))
        self.assertEqual(parts[-1][1], date(2026, 9, 10))
        self.assertTrue(all((b[0] - a[1]).days == 1 for a, b in pairwise(parts)))

    def test_rank_sides_independently_and_missing_is_null(self):
        raw = [
            {
                "trade_date": "20260910",
                "broker": "A",
                "vol": 0,
                "long_hld": 100,
                "short_hld": 20,
                "long_chg": 0,
                "short_chg": -2,
            },
            {
                "trade_date": "20260910",
                "broker": "B",
                "vol": 10,
                "long_hld": 50,
                "short_hld": 200,
            },
            {
                "trade_date": "20260910",
                "broker": "C",
                "long_hld": 0,
                "short_hld": 100,
                "long_chg": 0,
            },
        ]
        a, b, c = positions(raw, "AU", "AU2610", "contract")
        self.assertEqual((a["long_rank"], a["short_rank"]), (1, 3))
        self.assertEqual((b["long_rank"], b["short_rank"]), (2, 1))
        self.assertEqual(a["long_chg"], 0)
        self.assertIsNone(c["long_hld"])
        self.assertIsNone(c["long_chg"])
        self.assertIsNone(positions(raw, "AU", "AU", "product")[0]["long_rank"])

    def test_slv_modern_and_legacy_bind_tonnes_date(self):
        for name in ("slv.html", "slv_legacy_ajax.html"):
            self.assertEqual(
                parse_tonnes((FIXTURES / "etf_raw" / name).read_text()),
                (15316.88, "2026-09-10"),
            )

    def test_slv_never_borrows_unrelated_date(self):
        value = {"label": "Tonnes in Trust", "formattedValue": "15,316.88"}
        self.assertEqual(
            parse_tonnes('{"formattedAsOfDate":"Sep 09, 2026"}' + json.dumps(value)),
            (None, None),
        )

    def test_snapshot_observation_date_and_override_guard(self):
        observed = datetime(2026, 9, 11, 16, 1, tzinfo=timezone.utc)
        self.assertEqual(
            gold_pm_db.resolve_snapshot_date(
                gld={"date": "2026-09-09"}, observed_at=observed
            ),
            "2026-09-12",
        )
        with self.assertRaises(ValueError):
            gold_pm_db.resolve_snapshot_date(
                override="2026-09-09", observed_at=observed
            )

    def test_snapshot_keeps_etf_date_and_observation_separate(self):
        observed = datetime(2026, 9, 11, 6, 0, tzinfo=timezone.utc)
        with (
            patch.object(gold_pm_db, "upsert_etf_holdings") as etf,
            patch.object(gold_pm_db, "upsert_snapshot") as snap,
        ):
            gold_pm_db.persist_live_bundle(
                gld={"date": "2026-09-09", "tons": 1050}, observed_at=observed
            )
        self.assertEqual(etf.call_args.args[0][0]["trade_date"], "2026-09-09")
        row = snap.call_args.args[0]
        self.assertEqual(row["trade_date"], "2026-09-11")
        self.assertEqual(row["collected_at"], datetime(2026, 9, 11, 14, 0))  # noqa: DTZ001 -- legacy DB stores naive Beijing time

    def test_live_metrics_reject_old_date_before_sql(self):
        sys.path.insert(0, str(ROOT / "crawl"))
        from crawl.crawl_gold_pm import _upsert_snapshot_metrics

        with patch("core.db.get_connection") as db, self.assertRaises(ValueError):
            _upsert_snapshot_metrics(
                "2026-09-09",
                gsr=70,
                xau_usd=4300,
                xag_usd=60,
                tips_10y=None,
                observed_at=datetime(2026, 9, 11, tzinfo=timezone.utc),
            )
        db.assert_not_called()

    def test_missing_price_and_split_are_not_fabricated_flows(self):
        rows = [
            {
                "source": "test",
                "instrument_id": 3,
                "ticker": "IAU",
                "revision": 1,
                "as_of": "2026-09-03",
                "tons": 100,
                "shares": 100,
                "nav_per_share": 80,
            },
            {
                "source": "test",
                "instrument_id": 3,
                "ticker": "IAU",
                "revision": 1,
                "as_of": "2026-09-04",
                "tons": 101,
                "shares": 102,
                "nav_per_share": 82,
            },
        ]
        flows = flow_rows(rows, {})
        self.assertIsNone(flows[0]["flow_usd"])
        self.assertIsNone(flows[2]["flow_usd"])
        self.assertEqual(flows[3]["flow_usd"], 164)
        rows[1].update(shares=50, nav_per_share=160)
        split = flow_rows(rows, {})[-1]
        self.assertIsNone(split["flow_usd"])
        self.assertIn("split_suspected_unverified", split["quality_flags"])

    def test_holdings_identical_replay_and_revision(self):
        base = {
            "source": "issuer",
            "instrument_id": 1,
            "as_of": "2026-09-10",
            "tons": 100.0,
            "ounces": None,
            "nav_usd": None,
        }
        first = metadata(base)
        old = {**base, "revision": 1, "raw_hash": first["raw_hash"]}
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [old]
        with (
            patch("scripts.metals_store.connect", return_value=conn),
            patch("scripts.metals_store.upsert", return_value=1) as put,
        ):
            store_holdings([first])
            self.assertEqual(put.call_args.args[1], [])
            store_holdings([metadata({**base, "tons": 101.0})])
            self.assertEqual(put.call_args.args[1][0]["revision"], 2)

    def test_failure_does_not_block_next_job_or_checkpoint_it_successful(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = Collector(
                SimpleNamespace(state=Path(directory), resume=False, max_seconds=60)
            )
            runner.job("bad", MagicMock(side_effect=ValueError("private error")))
            runner.job("good", lambda: 7)
            self.assertEqual(runner.state["bad"]["status"], "error")
            self.assertEqual(runner.state["good"]["rows"], 7)

    def test_members_missing_only_end_is_soft_lag(self):
        end = date(2026, 10, 22)
        self.assertTrue(members_missing_is_end_lag(["2026-10-22"], end))
        self.assertTrue(members_missing_is_end_lag(["2026-10-22", "2026-10-22"], end))
        self.assertTrue(members_missing_is_end_lag([end], "2026-10-22"))

    def test_members_missing_historical_or_mixed_is_hard(self):
        end = date(2026, 10, 22)
        self.assertFalse(members_missing_is_end_lag(["2026-10-21"], end))
        self.assertFalse(
            members_missing_is_end_lag(["2026-10-21", "2026-10-22"], end)
        )
        self.assertFalse(members_missing_is_end_lag(["2026-10-22"], date(2026, 10, 21)))
        self.assertFalse(members_missing_is_end_lag([], end))
        self.assertFalse(members_missing_is_end_lag(["2026-10-22"], None))

    def test_members_job_end_date_lag_is_soft_and_does_not_exit_2(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            with _patch_members(
                mapping=[
                    {"trade_date": date(2026, 10, 21), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 22), "contract_code": "AU2612.SHF"},
                ],
                holdings={"AU2612": [_holding("2026-10-21")], "AU": []},
            ):
                runner.job(
                    "members/AU/2026-10-09/2026-10-22",
                    lambda: runner.members(
                        "AU", date(2026, 10, 9), date(2026, 10, 22)
                    ),
                )
            key = "members/AU/2026-10-09/2026-10-22"
            self.assertEqual(runner.failures, [])
            self.assertEqual(runner.soft_failures, [key])
            self.assertEqual(runner.state[key]["status"], "soft")
            self.assertEqual(runner.state[key]["error_type"], "MembersEndDateLag")
            self.assertEqual(runner.run(), 0)

    def test_members_job_historical_gap_is_hard_and_exits_2(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            with _patch_members(
                mapping=[
                    {"trade_date": date(2026, 10, 20), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 21), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 22), "contract_code": "AU2612.SHF"},
                ],
                holdings={
                    "AU2612": [_holding("2026-10-21"), _holding("2026-10-22")],
                    "AU": [],
                },
            ):
                runner.job(
                    "members/AU/2026-10-09/2026-10-22",
                    lambda: runner.members(
                        "AU", date(2026, 10, 9), date(2026, 10, 22)
                    ),
                )
            key = "members/AU/2026-10-09/2026-10-22"
            self.assertEqual(runner.failures, [key])
            self.assertEqual(runner.soft_failures, [])
            self.assertEqual(runner.state[key]["status"], "error")
            self.assertEqual(runner.run(), 2)

    def test_members_mixed_end_and_historical_gap_is_hard(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            with _patch_members(
                mapping=[
                    {"trade_date": date(2026, 10, 21), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 22), "contract_code": "AU2612.SHF"},
                ],
                holdings={"AU2612": [], "AU": []},
            ):
                with self.assertRaises(ValueError) as raised:
                    runner.members("AU", date(2026, 10, 9), date(2026, 10, 22))
            self.assertEqual(
                str(raised.exception), "Missing main-contract membership dates"
            )

    def test_members_complete_window_is_success(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            with _patch_members(
                mapping=[
                    {"trade_date": date(2026, 10, 21), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 22), "contract_code": "AU2612.SHF"},
                ],
                holdings={
                    "AU2612": [_holding("2026-10-21"), _holding("2026-10-22")],
                    "AU": [_holding("2026-10-21")],
                },
            ):
                runner.job(
                    "members/AU/2026-10-09/2026-10-22",
                    lambda: runner.members(
                        "AU", date(2026, 10, 9), date(2026, 10, 22)
                    ),
                )
            key = "members/AU/2026-10-09/2026-10-22"
            self.assertEqual(runner.failures, [])
            self.assertEqual(runner.soft_failures, [])
            self.assertEqual(runner.state[key]["status"], "ok")
            self.assertEqual(runner.state[key]["rows"], 3)
            self.assertEqual(runner.run(), 0)

    def test_members_end_lag_raises_typed_soft_error(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            with _patch_members(
                mapping=[
                    {"trade_date": date(2026, 10, 21), "contract_code": "AU2612.SHF"},
                    {"trade_date": date(2026, 10, 22), "contract_code": "AU2612.SHF"},
                ],
                holdings={"AU2612": [_holding("2026-10-21")], "AU": []},
            ):
                with self.assertRaises(MembersEndDateLag):
                    runner.members("AU", date(2026, 10, 9), date(2026, 10, 22))

    def test_soft_members_do_not_mask_other_hard_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = _members_collector(directory, date(2026, 10, 22))
            runner.job(
                "members/AU/x/y",
                MagicMock(side_effect=MembersEndDateLag("end lag")),
            )
            runner.job("warehouse/AU/x/y", MagicMock(side_effect=ValueError("wsr")))
            self.assertEqual(runner.soft_failures, ["members/AU/x/y"])
            self.assertEqual(runner.failures, ["warehouse/AU/x/y"])
            self.assertEqual(runner.run(), 2)

    def test_slv_live_fallback_and_conflict_retains_official_response(self):
        from composite_routes import gold_market_extra as gme

        client = AsyncMock()
        client.get.side_effect = [
            SimpleNamespace(
                is_success=True, text="<html>new layout unavailable</html>"
            ),
            SimpleNamespace(
                text=(FIXTURES / "etf_raw/slv_legacy_ajax.html").read_text(),
                raise_for_status=lambda: None,
            ),
        ]
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = client
        with (
            patch.object(gme, "_cached_or", return_value=None),
            patch.object(gme, "_store"),
            patch.object(gme.httpx, "AsyncClient", factory),
            patch.object(
                gold_pm_db, "get_etf_holding", return_value={"tons": 15339.36}
            ),
            patch.object(gold_pm_db, "get_prev_etf_tons", return_value=15339.36),
            patch.object(gold_pm_db, "upsert_etf_holdings") as put,
            self.assertLogs(gme.log, level="WARNING"),
        ):
            result = asyncio.run(gme._fetch_slv())
        self.assertEqual(result["tons"], 15316.88)
        self.assertEqual(result["as_of"], "2026-09-10")
        self.assertEqual(put.call_args.args[0][0]["trade_date"], "2026-09-10")
        self.assertEqual(client.get.await_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
