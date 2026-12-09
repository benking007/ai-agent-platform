"""Readable watch notifications, session boundaries and local DB/API integration."""

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.open_financedb import OpenFinanceDbError
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, watch_hours
from app.auth import get_current_user
from app.automation import router
from app.automation_runner import run_automation_task
from app.db import get_conn, init_db
from app.security_master import lookup_security_name
from app.tests.test_workflow_sentinels import definition
from app.watch_hours import SHANGHAI, infer_market, is_trading_day, watch_session
from app.watch_messages import comparison_detail, format_watch_message, output_metadata
from app.workflow_runner import parse_workflow
from app.workflow_sentinels import compare, evaluate_sentinels, signal_key
from app.workflow_signals import list_signals, poll_watches


def watch_definition(**extra):
    d = definition(gate=False)
    spec = d["params"]["workflow"]["nodes"][0]["data"]
    spec.pop("offHours")
    spec.update(
        scriptKey="tech_snapshot",
        field="change_percent",
        op="lt",
        value=1,
        action="notify_only",
        **extra,
    )
    return d


class MessageTests(unittest.TestCase):
    def setUp(self):
        mock = patch("app.security_master.lookup_security_name", return_value=None)
        self.lookup = mock.start()
        self.addCleanup(mock.stop)

    def message(self, readings, **extra):
        spec = watch_definition()["params"]["workflow"]["nodes"][0]["data"]
        spec.update(extra)
        data = {"name": "贵州茅台", **readings}
        detail = comparison_detail(data, spec, spec["scriptKey"], spec["params"])
        self.assertTrue(compare(data, spec)[1])
        message = format_watch_message("盯盘", spec, detail)
        self.assertIn("【监控命中】贵州茅台（600519.SH）", message)
        return detail, message

    def test_percentage_and_raw_reason(self):
        detail, text = self.message({"change_percent": -7.0523}, value="1%")
        self.assertEqual(
            text,
            "【监控命中】贵州茅台（600519.SH）\n指标：涨跌幅\n条件：小于 1.00%\n当前：-7.05%",
        )
        self.assertEqual(detail["kind"], "number")
        self.assertEqual(detail["current"], -7.0523)
        self.assertTrue(
            {"field", "label", "op", "value", "compareField", "current", "unit", "kind"}
            <= detail.keys()
        )
        self.lookup.assert_not_called()

    def test_number_unit_and_integer_precision(self):
        _, text = self.message(
            {"volume_ratio": 3}, field="volume_ratio", op="gt", value=2
        )
        self.assertIn("指标：量比", text)
        self.assertIn("条件：大于 2.00倍\n当前：3.00倍", text)

    def test_field_comparison_uses_metadata_and_same_reading(self):
        detail, text = self.message(
            {"last": 1272.75, "ma20": "1297.563"},
            field="last",
            compareField="ma20",
            value=0,
        )
        self.assertEqual(detail["kind"], "compare")
        self.assertIn("指标：最新价\n条件：低于 二十日均线", text)
        self.assertIn("当前：1272.75元（二十日均线：1297.56元）", text)

    def test_state_enum(self):
        detail, text = self.message(
            {"macd_cross": "golden"}, field="macd_cross", op="eq", value="golden"
        )
        self.assertEqual(detail["kind"], "state")
        self.assertIn("指标：MACD交叉\n条件：等于 金叉\n当前：金叉", text)

    def test_contains(self):
        detail, text = self.message({}, field="name", op="contains", value="茅台")
        self.assertEqual(detail["kind"], "contains")
        self.assertIn("条件：包含 “茅台”\n当前：贵州茅台", text)

    def test_truthy(self):
        detail, text = self.message({"ready": True}, field="ready", op="truthy")
        self.assertEqual(detail["kind"], "truthy")
        self.assertIn("条件：为真（非空/非零）\n当前：是", text)

    def test_unknown_field_and_missing_name_fallback(self):
        self.lookup.return_value = "贵州茅台"
        _, text = self.message(
            {"name": None, "unknown": 2}, field="unknown", op="gt", value=1
        )
        self.assertIn("指标：unknown\n条件：大于 1.00\n当前：2.00", text)
        self.lookup.assert_called_once_with("600519.SH", "A")

    def test_missing_catalog_name_shows_original_code(self):
        spec = watch_definition()["params"]["workflow"]["nodes"][0]["data"]
        detail = comparison_detail(
            {"change_percent": 0}, spec, "market_quote", spec["params"]
        )
        self.assertTrue(
            format_watch_message("盯盘", spec, detail).startswith(
                "【监控命中】600519.SH\n"
            )
        )

    def test_multi_symbol_uses_task_name(self):
        spec = {
            "scriptKey": "fetch_multi",
            "params": {"symbols": ["600519.SH", "00700.HK"]},
            "field": "count",
            "op": "gt",
            "value": 0,
        }
        detail = comparison_detail({"count": 2}, spec, "fetch_multi", spec["params"])
        self.assertTrue(
            format_watch_message("多标的监控", spec, detail).startswith(
                "【监控命中】多标的监控\n"
            )
        )
        self.lookup.assert_not_called()

    def test_metadata_cache_refresh_and_library_precedence(self):
        with tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as tmp:
            script = Path(tmp) / "main.py"
            path = script.with_name("metadata.json")
            path.write_text(json.dumps({"outputs": [{"path": "x", "label": "一"}]}))
            with (
                patch(
                    "app.workflow_sentinels.resolve_library_script", return_value=script
                ),
                patch.object(Path, "read_text", wraps=path.read_text) as read,
            ):
                self.assertEqual(output_metadata("custom")["x"]["label"], "一")
                output_metadata("custom")
                self.assertEqual(read.call_count, 1)
            path.write_text(
                json.dumps({"outputs": [{"path": "x", "label": "新的中文名"}]})
            )
            with patch(
                "app.workflow_sentinels.resolve_library_script", return_value=script
            ):
                self.assertEqual(output_metadata("custom")["x"]["label"], "新的中文名")
                path.write_text("broken")
                self.assertEqual(output_metadata("custom"), {})


class HoursTests(unittest.TestCase):
    def test_metals_weekly_window_without_equity_calendar(self):
        for code in ("XAUUSD", "xagusd"):
            self.assertEqual(infer_market({"symbol": code}), "GLOBAL")
            self.assertEqual(infer_market({"symbol": code, "market": "US"}), "GLOBAL")
        for stamp, allowed in [
            ("2026-09-21T05:59:59", False),
            ("2026-09-21T06:00:00", True),
            ("2026-09-23T03:00:00", True),
            ("2026-09-25T23:59:59", True),
            ("2026-09-26T05:59:59", True),
            ("2026-09-26T06:00:00", False),
            ("2026-09-27T12:00:00", False),
        ]:
            self.assertEqual(self.at(stamp, "GLOBAL"), allowed, stamp)
        self.client.get_rows.assert_not_called()

    def calendar(self, rows):
        self.client.get_rows.side_effect = None
        self.client.get_rows.return_value = SimpleNamespace(rows=rows)

    def setUp(self):
        watch_hours._calendar_cache.clear()
        self.addCleanup(watch_hours._calendar_cache.clear)
        patched = patch("app.watch_hours.OpenFinanceDbClient")
        self.client_cls = patched.start()
        self.addCleanup(patched.stop)
        self.client = self.client_cls.return_value
        self.calendar([{"cal_date": "20260915", "is_open": 1}])

    def at(self, stamp, market="A"):
        return watch_session(
            {"market": market},
            now=datetime.fromisoformat(stamp).replace(tzinfo=SHANGHAI),
        )[0]

    def test_infer_market_and_explicit_priority(self):
        for symbol, market in [
            ("600519.SH", "A"),
            ("sz000001", "A"),
            ("600519", "A"),
            ("hk00700", "HK"),
            ("00700.HK", "HK"),
            ("700", "HK"),
            ("AAPL", "US"),
            ("BRK.B", "US"),
            ("MSFT.US", "US"),
            ("?", "A"),
            (None, "A"),
        ]:
            self.assertEqual(infer_market({"symbol": symbol}), market)
        self.assertEqual(infer_market({"symbol": "600519.SH", "market": "US"}), "US")

    def test_a_and_hk_sessions_and_boundaries(self):
        for market, hours in {
            "A": ["09:30", "11:30", "13:00", "15:00"],
            "HK": ["09:30", "12:00", "13:00", "16:00"],
        }.items():
            for hour in hours:
                self.assertTrue(self.at(f"2026-09-15T{hour}:00", market))
        for market, hours in {
            "A": ["09:29", "11:31", "12:30", "15:01"],
            "HK": ["09:29", "12:01", "12:59", "16:01"],
        }.items():
            for hour in hours:
                self.assertFalse(self.at(f"2026-09-15T{hour}:00", market))
        self.assertEqual(
            [call.args[0] for call in self.client.get_rows.call_args_list],
            ["trade_cal", "hk_tradecal"],
        )

    def test_closed_calendar_even_on_weekday(self):
        self.calendar([{"cal_date": "20260915", "is_open": "0"}])
        self.assertFalse(self.at("2026-09-15T10:00:00"))

    def test_us_overnight_uses_opening_date(self):
        self.calendar([{"cal_date": "20260918", "is_open": 1}])
        for stamp in [
            "2026-09-18T21:30:00",
            "2026-09-19T00:00:00",
            "2026-09-19T04:00:00",
        ]:
            self.assertTrue(self.at(stamp, "US"))
        self.assertEqual(self.client.get_rows.call_count, 1)
        self.assertEqual(self.client.get_rows.call_args.args[0], "us_tradecal")
        self.assertEqual(self.client.get_rows.call_args.kwargs["start"], "20260918")
        self.assertEqual(self.client.get_rows.call_args.kwargs["end"], "20260918")
        self.assertFalse(self.at("2026-09-19T04:00:01", "US"))

    def test_calendar_failure_weekday_fallback_and_retry(self):
        self.client.get_rows.side_effect = OpenFinanceDbError("offline")
        with patch("app.watch_hours.time.monotonic", return_value=100):
            self.assertTrue(self.at("2026-09-15T10:00:00"))
            self.assertTrue(self.at("2026-09-15T10:01:00"))
        self.assertEqual(self.client.get_rows.call_count, 1)
        with patch("app.watch_hours.time.monotonic", return_value=161):
            self.assertTrue(self.at("2026-09-15T10:02:00"))
        self.assertEqual(self.client.get_rows.call_count, 2)
        self.assertFalse(self.at("2026-09-19T10:00:00"))
        self.assertTrue(self.at("2026-09-19T02:00:00", "US"))
        self.assertFalse(self.at("2026-09-21T02:00:00", "US"))

    def test_malformed_calendar_falls_back_and_old_dates_expire(self):
        for rows in [
            [],
            [{"is_open": "bad"}],
            None,
        ]:
            watch_hours._calendar_cache.clear()
            self.calendar(rows or [])
            self.assertTrue(self.at("2026-09-15T10:00:00"))
        day = datetime(2026, 9, 18, tzinfo=SHANGHAI).date()
        is_trading_day("A", day, today=day)
        self.assertNotIn(("A", "20260915"), watch_hours._calendar_cache)
        self.assertTrue(
            all(
                date >= (day - timedelta(days=1)).strftime("%Y%m%d")
                for _, date in watch_hours._calendar_cache
            )
        )

    def test_evaluator_guard_skips_before_script_comparison_and_cache(self):
        d = watch_definition()
        reason = "非交易时段，已跳过（A 股 09:30-11:30 / 13:00-15:00）"
        with (
            patch("app.workflow_sentinels.watch_session", return_value=(False, reason)),
            patch("app.workflow_sentinels.execute_script") as script,
            patch("app.workflow_sentinels.compare") as comparator,
            patch("app.workflow_sentinels.cache_fields") as cache,
        ):
            result = evaluate_sentinels(d, 1)
        self.assertFalse(result["hit"])
        self.assertEqual(
            result["results"][0],
            {
                "nodeId": "w",
                "ok": True,
                "hit": False,
                "reason": reason,
                "durationMs": 0,
            },
        )
        self.assertIsNone(result["materials"])
        for mock in (script, comparator, cache):
            mock.assert_not_called()

    def test_evaluator_open_session_offhours_and_test_bypass(self):
        for mode in ("open", "offHours", "test"):
            d = watch_definition()
            if mode == "offHours":
                d["params"]["workflow"]["nodes"][0]["data"]["offHours"] = True
            with (
                patch(
                    "app.workflow_sentinels.watch_session",
                    return_value=(mode == "open", "closed"),
                ) as guard,
                patch(
                    "app.workflow_sentinels.execute_script",
                    return_value={
                        "ok": True,
                        "data": {"name": "贵州茅台", "change_percent": 0},
                    },
                ) as script,
                patch("app.workflow_sentinels.cache_fields"),
            ):
                result = evaluate_sentinels(d, 1, bypass_watch_hours=mode == "test")
            self.assertTrue(result["hit"])
            self.assertEqual(script.call_count, 2)
            self.assertEqual(guard.call_count, int(mode == "open"))

    def test_offhours_validation_and_stable_cooldown_key(self):
        d = watch_definition()
        node = d["params"]["workflow"]["nodes"][0]
        original = signal_key(node)
        parse_workflow(d)
        for value in (True, False):
            node["data"]["offHours"] = value
            parse_workflow(d)
            self.assertEqual(signal_key(node), original)
        for value in (0, 1, "false", None):
            node["data"]["offHours"] = value
            with self.assertRaisesRegex(ValueError, "offHours"):
                parse_workflow(d)

    def test_real_guard_controls_execution_including_calendar_outage(self):
        for stamp, opened, failure, expected in (
            ("2026-09-15T10:00:00", 1, False, True),
            ("2026-09-15T12:30:00", 1, False, False),
            ("2026-09-15T10:00:00", 0, False, False),
            ("2026-09-15T10:00:00", 1, True, True),
            ("2026-09-19T10:00:00", 0, True, False),
        ):
            with self.subTest(stamp=stamp, opened=opened, failure=failure):
                watch_hours._calendar_cache.clear()
                if failure:
                    self.client.get_rows.side_effect = OpenFinanceDbError("offline")
                else:
                    self.calendar([{"cal_date": "20260915", "is_open": opened}])
                with (
                    patch("app.watch_hours.datetime") as clock,
                    patch(
                        "app.workflow_sentinels.execute_script",
                        return_value={
                            "ok": True,
                            "data": {"name": "贵州茅台", "change_percent": 0},
                        },
                    ) as script,
                    patch("app.workflow_sentinels.cache_fields"),
                ):
                    clock.now.return_value = datetime.fromisoformat(stamp).replace(
                        tzinfo=SHANGHAI
                    )
                    result = evaluate_sentinels(watch_definition(), 1)
                self.assertIs(result["hit"], expected)
                self.assertEqual(script.call_count, 2 if expected else 0)


class WatchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if config.DB_ENGINE != "mysql" or config.MYFUND_DB_NAME != "myfund_test_local":
            raise AssertionError("Run via run_tests.sh against myfund_test_local only")
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, ?, ?)",
                ("watch_message_test", "unused"),
            )
            conn.execute(
                "INSERT INTO security_master (symbol, ts_code, name, market, asset_type, source, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("600519", "600519.SH", "贵州茅台", "A", "stock", "test", 1),
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def setUp(self):
        with get_conn() as conn:
            conn.execute("UPDATE automation_task SET enabled = 0")
        self.enterContext(patch("app.points.get_balance", return_value=1000))

    def create(self, d=None):
        d = d or watch_definition()
        response = self.client.post(
            "/api/automations",
            json={
                "name": "茅台监控",
                "task_type": "workflow",
                "source": "workflow",
                "schedule_type": "interval",
                "schedule_value": "60s",
                "params": d["params"],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_exact_local_security_lookup_and_normalization(self):
        for symbol in ("600519.SH", "sh600519", "600519"):
            self.assertEqual(lookup_security_name(symbol, "A"), "贵州茅台")
        self.assertIsNone(lookup_security_name("60051", "A"))

    def test_preview_bypasses_guard_and_matches_delivered_body_and_history(self):
        task = self.create()
        readings = {"change_percent": -7.0523}
        with (
            patch(
                "app.workflow_sentinels.watch_session", return_value=(False, "closed")
            ) as guard,
            patch(
                "app.workflow_sentinels.execute_script",
                return_value={"ok": True, "data": readings},
            ),
            patch("app.notify.send_notification", return_value={"ok": True}) as send,
        ):
            response = self.client.post(f"/api/automations/{task['id']}/watch/test")
            self.assertEqual(response.status_code, 200, response.text)
            preview = response.json()["results"][0]
            self.assertIn("贵州茅台（600519.SH）", preview["notificationText"])
            guard.assert_not_called()
            self.assertEqual(list_signals(task["id"], 50, 0)["states"], [])
            send.assert_not_called()
            guard.return_value = (True, "")
            asyncio.run(poll_watches())
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2]["body"], preview["notificationText"])
        signals = list_signals(task["id"], 50, 0)
        self.assertEqual(signals["total"], 1)
        self.assertEqual(
            signals["signals"][0]["reason"], "change_percent lt 1：命中（读数 -7.0523）"
        )
        self.assertEqual(signals["signals"][0]["reason"], preview["reason"])

    def test_closed_poll_does_not_consume_cooldown_or_notify(self):
        task = self.create()
        with (
            patch(
                "app.workflow_sentinels.watch_session", return_value=(False, "closed")
            ),
            patch("app.workflow_sentinels.execute_script") as script,
            patch("app.notify.send_notification") as send,
        ):
            asyncio.run(poll_watches())
        script.assert_not_called()
        send.assert_not_called()
        signals = list_signals(task["id"], 50, 0)
        self.assertEqual(signals["total"], 0)
        self.assertEqual(signals["states"][0]["fire_count"], 0)
        self.assertIsNone(signals["states"][0]["last_fired_at"])

    def test_offhours_save_update_and_enable(self):
        task = self.create()
        d = watch_definition(offHours=True)
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"params": d["params"]}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(
            response.json()["definition"]["params"]["workflow"]["nodes"][0]["data"][
                "offHours"
            ]
        )
        bad = watch_definition(offHours="true")
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"params": bad["params"]}
        )
        self.assertEqual(response.status_code, 422)

    def test_scheduled_workflow_records_no_hit_without_script_or_notification(self):
        d = watch_definition()
        workflow = d["params"]["workflow"]
        # 双触发规则：含数据支线的混合图在定时触发时会跳过 watch；本用例验证纯监听图
        # 在非交易时段的定时运行仍记录 no_hit，故收敛为 watch → prompt → output。
        workflow["nodes"] = [n for n in workflow["nodes"] if n["type"] != "data_script"]
        workflow["edges"] = [
            {"id": "e0", "source": "w", "target": "p"},
            {"id": "e1", "source": "p", "target": "o"},
        ]
        workflow["nodes"][0]["data"]["action"] = "trigger_run"
        task = self.create(d)
        reason = "非交易时段，已跳过（A 股 09:30-11:30 / 13:00-15:00）"
        with (
            tempfile.TemporaryDirectory(dir=config.SERVICE_DIR) as tmp,
            patch.object(config, "ARTIFACTS_ROOT", Path(tmp)),
            patch.object(config, "OBSERVABILITY_DIR", Path(tmp) / "obs"),
            patch("app.workflow_sentinels.watch_session", return_value=(False, reason)),
            patch("app.workflow_sentinels.execute_script") as script,
            patch("app.workflow.harness.render_workflow_report") as writer,
            patch("app.notify.send_notification") as send,
        ):
            result = run_automation_task(task["id"], "schedule")
        self.assertEqual(result["status"], "no_hit", result)
        for mock in (script, writer, send):
            mock.assert_not_called()
        run = self.client.get(
            "/api/automations/runs/lookup", params={"run_id": result["run_id"]}
        ).json()["run"]
        self.assertEqual(run["sentinel_results"][0]["reason"], reason)
