# -*- coding: utf-8 -*-
"""fetch_multi 自选模式：用户隔离、跨市场路由与基金降级。"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "templates" / "task_scripts" / "fetch_multi.py"


def _load_script():
    script_dir = str(SCRIPT.parent)
    sys.path.insert(0, script_dir)
    try:
        spec = importlib.util.spec_from_file_location("fetch_multi_under_test", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(script_dir)


fetch_multi = _load_script()


class FetchMultiWatchlistTests(unittest.TestCase):
    def _run(self, params: dict, items: list[dict], sdk):
        emitted = Mock()
        with (
            patch.object(fetch_multi, "load_params", return_value=params),
            patch.object(
                fetch_multi, "_watchlist_items", return_value=items
            ) as load_items,
            patch.object(fetch_multi, "load_tasksdk", return_value=sdk),
            patch.object(fetch_multi, "emit", emitted),
            patch.object(
                sys,
                "argv",
                ["fetch_multi.py", "--task-id", "60", "--date", "2026-09-02"],
            ),
        ):
            result = fetch_multi.main()
        return result, emitted, load_items

    def test_watchlist_reader_filters_current_user_in_sqlite(self):
        with tempfile.NamedTemporaryFile(suffix=".db") as db_file:
            conn = sqlite3.connect(db_file.name)
            conn.execute(
                "CREATE TABLE watchlist_item ("
                "id INTEGER PRIMARY KEY, user_id INTEGER, symbol TEXT, name TEXT, "
                "type TEXT, market TEXT, exchange TEXT, group_id INTEGER)"
            )
            conn.executemany(
                "INSERT INTO watchlist_item "
                "(id, user_id, symbol, name, type, market, exchange, group_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (1, 15, "000426", "兴业银锡", "stock", "CN", "XSHE", 1),
                    (2, 98, "600519", "别人的股票", "stock", "CN", "XSHG", 2),
                ],
            )
            conn.commit()
            conn.close()

            def _connect():
                opened = sqlite3.connect(db_file.name)
                opened.row_factory = sqlite3.Row
                return opened

            with patch("app.db.get_conn", side_effect=_connect):
                items = fetch_multi._watchlist_items(15)

        self.assertEqual([item["symbol"] for item in items], ["000426"])

    def test_empty_symbols_loads_current_user_watchlist(self):
        sdk = SimpleNamespace(
            quote=Mock(return_value={"last": 12.3}),
            news=Mock(return_value={"records": []}),
        )
        result, emitted, load_items = self._run(
            {"symbol": None, "symbols": [], "user_id": 15},
            [
                {
                    "symbol": "000426",
                    "name": "兴业银锡",
                    "type": "stock",
                    "market": "CN",
                    "exchange": "XSHE",
                    "group_id": 1,
                }
            ],
            sdk,
        )

        self.assertEqual(result, 0)
        load_items.assert_called_once_with(15)
        sdk.quote.assert_called_once_with("000426", market="A")
        payload = emitted.call_args.kwargs["data"]
        self.assertEqual(payload["mode"], "watchlist")
        self.assertEqual(payload["quotes"][0]["name"], "兴业银锡")

    def test_empty_watchlist_emits_false(self):
        sdk = SimpleNamespace()
        result, emitted, load_items = self._run(
            {"symbol": None, "symbols": None, "user_id": 15}, [], sdk
        )

        self.assertEqual(result, 1)
        load_items.assert_called_once_with(15)
        emitted.assert_called_once_with(False, error="自选股为空，未取到数据")

    def test_watchlist_routes_cn_hk_and_us_markets_per_item(self):
        sdk = SimpleNamespace(
            quote=Mock(
                side_effect=lambda symbol, market: {"symbol": symbol, "last": 1}
            ),
            news=Mock(return_value={}),
        )
        items = [
            {"symbol": "000426", "type": "stock", "market": "CN"},
            {"symbol": "00100", "type": "stock", "market": "HK"},
            {"symbol": "AAPL", "type": "us", "market": "US"},
        ]

        result, emitted, _load_items = self._run(
            {"symbol": "", "symbols": "", "user_id": 15}, items, sdk
        )

        self.assertEqual(result, 0)
        self.assertEqual(
            sdk.quote.call_args_list,
            [
                call("000426", market="A"),
                call("00100", market="HK"),
                call("AAPL", market="US"),
            ],
        )
        self.assertTrue(emitted.call_args.args[0])

    def test_partial_quote_failure_is_collected_when_another_symbol_succeeds(self):
        sdk = SimpleNamespace(
            quote=Mock(side_effect=[RuntimeError("CN quote failed"), {"last": 20.1}]),
            news=Mock(return_value={}),
        )
        items = [
            {"symbol": "000426", "type": "stock", "market": "CN"},
            {"symbol": "00100", "type": "hk", "market": "HK"},
        ]

        result, emitted, _load_items = self._run({"user_id": 15}, items, sdk)

        self.assertEqual(result, 0)
        data = emitted.call_args.kwargs["data"]
        self.assertEqual([item["symbol"] for item in data["quotes"]], ["00100"])
        self.assertEqual(data["errors"][0]["symbol"], "000426")
        self.assertEqual(data["errors"][0]["market"], "A")

    def test_fund_without_sdk_api_is_skipped_without_batch_error(self):
        sdk = SimpleNamespace(news=Mock(return_value={}))
        items = [
            {
                "symbol": "000628",
                "name": "大成高鑫股票A",
                "type": "fund",
                "market": "CN",
            },
        ]

        result, emitted, _load_items = self._run({"user_id": 15}, items, sdk)

        self.assertEqual(result, 0)
        data = emitted.call_args.kwargs["data"]
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["quotes"], [])
        self.assertEqual(
            data["skipped"],
            [{"symbol": "000628", "type": "fund", "reason": "fund_api_unavailable"}],
        )

    def test_fund_uses_tasksdk_nav_when_available(self):
        sdk = SimpleNamespace(
            fund=Mock(return_value={"code": "000628", "nav": 1.234}),
            news=Mock(return_value={}),
        )
        items = [
            {
                "symbol": "000628",
                "name": "大成高鑫股票A",
                "type": "fund",
                "market": "CN",
            }
        ]

        result, emitted, _load_items = self._run({"user_id": 15}, items, sdk)

        self.assertEqual(result, 0)
        sdk.fund.assert_called_once_with(nav="000628")
        data = emitted.call_args.kwargs["data"]
        self.assertEqual(data["skipped"], [])
        self.assertEqual(data["quotes"][0]["last"], 1.234)
        self.assertEqual(data["quotes"][0]["type"], "fund")

    def test_data_plan_fetches_each_enabled_category(self):
        sdk = SimpleNamespace(
            quote=Mock(return_value={"last": 12.3}),
            fundamentals=Mock(return_value={"roe": 18.0}),
            research=Mock(return_value={"records": [{"title": "研报"}]}),
            news=Mock(return_value={"records": [{"title": "快讯"}]}),
            money_flow=Mock(return_value={"records": [{"net": 1}]}),
            kline=Mock(return_value=[{"date": "2026-09-01", "close": 12.3}]),
        )
        plan = {
            "quotes": {"symbols": [], "markets": {}},
            "financials": True,
            "research": True,
            "news": True,
            "moneyflow": True,
            "kline": {"enabled": True, "window": "60d"},
        }
        items = [{"symbol": "000426", "type": "stock", "market": "CN"}]
        with patch.dict(
            os.environ,
            {"MYFUND_DATA_PLAN": json.dumps(plan, ensure_ascii=False)},
            clear=False,
        ):
            result, emitted, _load_items = self._run({"user_id": 15}, items, sdk)

        self.assertEqual(result, 0)
        sdk.fundamentals.assert_called_once_with("000426", market="A")
        sdk.research.assert_called_once_with("000426")
        sdk.news.assert_called_once_with(page_size=20)
        sdk.money_flow.assert_called_once_with("000426")
        sdk.kline.assert_called_once_with("000426", market="A", days=60)
        data = emitted.call_args.kwargs["data"]
        self.assertEqual(data["financials"][0]["data"]["roe"], 18.0)
        self.assertEqual(data["kline"][0]["window"], "60d")

    def test_enabled_categories_are_written_as_run_input_files(self):
        sdk = SimpleNamespace(
            quote=Mock(return_value={"last": 12.3}),
            news=Mock(return_value={"records": []}),
        )
        plan = {
            "quotes": {"symbols": [], "markets": {}},
            "financials": False,
            "research": False,
            "news": True,
            "moneyflow": False,
            "kline": {"enabled": False, "window": "60d"},
        }
        items = [{"symbol": "000426", "type": "stock", "market": "CN"}]
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            os.environ,
            {
                "MYFUND_DATA_PLAN": json.dumps(plan, ensure_ascii=False),
                "MYFUND_RUN_WORKSPACE": temp_dir,
            },
            clear=False,
        ):
            result, emitted, _load_items = self._run({"user_id": 15}, items, sdk)
            files = emitted.call_args.kwargs["data"]["files"]
            self.assertEqual(result, 0)
            self.assertEqual(set(files), {"quotes", "news"})
            for path in files.values():
                self.assertTrue(Path(path).is_file())
                # macOS 的 /var 是 /private/var 的符号链接；比较规范化路径。
                self.assertEqual(
                    Path(path).parent.resolve(),
                    (Path(temp_dir) / "inputs").resolve(),
                )
            quote_file = json.loads(Path(files["quotes"]).read_text(encoding="utf-8"))
            self.assertEqual(quote_file["quotes"][0]["last"], 12.3)

    def test_legacy_w6_task_without_plan_gets_conservative_defaults(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, "task.json").write_text(
                json.dumps(
                    {
                        "task_type": "W6_SCHEDULED_REPORT",
                        "name": "盘前报告",
                        "params": {"symbols": ["600519"]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"MYFUND_TASK_DIR": temp_dir, "MYFUND_DATA_PLAN": ""},
                clear=False,
            ):
                plan = fetch_multi._data_plan({"symbols": ["600519"]})
        self.assertEqual(plan["quotes"]["symbols"], ["600519"])
        self.assertTrue(plan["financials"])
        self.assertTrue(plan["research"])
        self.assertTrue(plan["news"])


if __name__ == "__main__":
    unittest.main()
