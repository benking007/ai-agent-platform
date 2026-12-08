"""Security inputs, CLI leading zeros and all eight public script entry points."""

import importlib.util
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1] / "templates/task_scripts"
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from _common import apply_cli_params, is_listed_fund, normalize_security

SCRIPTS = (
    "tech_snapshot",
    "market_quote",
    "fetch_quote",
    "fetch_kline",
    "fetch_moneyflow",
    "fetch_news",
    "fetch_industry",
    "fetch_multi",
)


def load_script(name, sdk):
    with (
        patch.dict(sys.modules, {"tasksdk": sdk}),
        patch.object(sys, "path", [str(ROOT), *sys.path]),
    ):
        spec = importlib.util.spec_from_file_location(
            f"security_test_{name}", ROOT / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class SecurityNormalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("DB_ENGINE") != "mysql"
        ):
            raise AssertionError("Use run_tests.sh against myfund_test_local only")

    def test_all_supported_input_forms(self):
        cases = {
            "600519": ("600519.SH", "A"),
            "600519.SH": ("600519.SH", "A"),
            "sh600519": ("600519.SH", "A"),
            "  Sh600519  ": ("600519.SH", "A"),
            "000001": ("000001.SZ", "A"),
            "300750": ("300750.SZ", "A"),
            "sz000001": ("000001.SZ", "A"),
            "000001.sz": ("000001.SZ", "A"),
            "430047": ("430047.BJ", "A"),
            "830799": ("830799.BJ", "A"),
            "920001": ("920001.BJ", "A"),
            "bj430047": ("430047.BJ", "A"),
            "430047.bj": ("430047.BJ", "A"),
            "510300": ("510300.SH", "A"),
            "159915": ("159915.SZ", "A"),
            "00700": ("00700.HK", "HK"),
            "00700.HK": ("00700.HK", "HK"),
            "0700": ("00700.HK", "HK"),
            "700": ("00700.HK", "HK"),
            "700.hk": ("00700.HK", "HK"),
            "hk00700": ("00700.HK", "HK"),
            "HK700": ("00700.HK", "HK"),
            "AAPL": ("AAPL", "US"),
            "aapl.us": ("AAPL", "US"),
            " aApL ": ("AAPL", "US"),
            "BRK.B": ("BRK.B", "US"),
            "brk.b.us": ("BRK.B", "US"),
            "brk-b": ("BRK-B", "US"),
            "X": ("X", "US"),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(normalize_security(value), expected)
                self.assertEqual(normalize_security(expected[0], expected[1]), expected)

    def test_explicit_market_wins_and_is_case_insensitive(self):
        for value, market, expected in (
            ("00700", "a", ("000700.SZ", "A")),
            ("0700", "A", ("000700.SZ", "A")),
            ("00700.HK", "A", ("000700.SZ", "A")),
            ("700", "hk", ("00700.HK", "HK")),
            ("aapl.us", "us", ("AAPL", "US")),
        ):
            with self.subTest(value=value, market=market):
                self.assertEqual(normalize_security(value, market), expected)
        with self.assertRaises(ValueError):
            normalize_security("AAPL", "A")

    def test_invalid_values_are_rejected(self):
        for value, market in (
            (None, None),
            ("", None),
            ("  ", None),
            ("茅台", None),
            ("sh600519.SZ", None),
            ("1234567", None),
            ("AAPL!", None),
            ("AAPL", "CN"),
            ("600519", "HK"),
            ("６００５１９", None),
        ):
            with (
                self.subTest(value=value, market=market),
                self.assertRaises(ValueError),
            ):
                normalize_security(value, market)

    def test_cli_security_values_keep_leading_zeros(self):
        params = apply_cli_params(
            {}, ["symbol=00700", "symbols=00700,000001", "days=250", "enabled=true"]
        )
        self.assertEqual(
            params,
            {
                "symbol": "00700",
                "symbols": "00700,000001",
                "days": 250,
                "enabled": True,
            },
        )
        script = load_script("fetch_quote", SimpleNamespace())
        self.assertEqual(
            script._apply_cli_params({}, ["symbol=000001"])["symbol"], "000001"
        )

    def run_entry(self, key, params, sdk):
        module = load_script(key, sdk)
        stdout = io.StringIO()
        with (
            patch.dict(sys.modules, {"tasksdk": sdk}),
            patch.dict(
                os.environ,
                {
                    "MYFUND_TASK_PARAMS": "{}",
                    "MYFUND_TASK_DIR": "",
                    "MYFUND_DATA_PLAN": "",
                },
            ),
            patch.object(
                sys, "argv", [key, "--task-id", "0", "--params", json.dumps(params)]
            ),
            redirect_stdout(stdout),
        ):
            module.main()
        self.assertEqual(len(stdout.getvalue().splitlines()), 1)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["ok"], payload)
        return payload

    def test_quote_kline_moneyflow_and_industry_entries_infer_market(self):
        for key, function in (
            ("market_quote", "quote"),
            ("fetch_quote", "quote"),
            ("fetch_kline", "kline"),
            ("fetch_moneyflow", "money_flow"),
            ("fetch_industry", "quote"),
        ):
            for symbol, expected, market in (
                ("sh600519", "600519.SH", "A"),
                ("0700", "00700.HK", "HK"),
                ("aapl.us", "AAPL", "US"),
            ):
                sdk = SimpleNamespace(
                    quote=Mock(return_value={"last": 1}),
                    kline=Mock(return_value=[]),
                    money_flow=Mock(return_value={"records": []}),
                    news=Mock(return_value={"records": []}),
                )
                with self.subTest(script=key, symbol=symbol):
                    self.run_entry(key, {"symbol": symbol}, sdk)
                    actual = getattr(sdk, function).call_args
                    self.assertEqual(actual.args[0], expected)
                    self.assertEqual(actual.kwargs["market"], market)

    def test_invalid_input_stays_in_single_line_error_protocol(self):
        for key in (
            "market_quote",
            "fetch_quote",
            "fetch_kline",
            "fetch_moneyflow",
            "fetch_industry",
            "fetch_news",
        ):
            sdk = SimpleNamespace()
            module = load_script(key, sdk)
            stdout = io.StringIO()
            with (
                self.subTest(script=key),
                patch.dict(sys.modules, {"tasksdk": sdk}),
                patch.dict(
                    os.environ, {"MYFUND_TASK_PARAMS": "{}", "MYFUND_TASK_DIR": ""}
                ),
                patch.object(
                    sys,
                    "argv",
                    [key, "--task-id", "0", "--params", '{"symbol":"invalid!"}'],
                ),
                redirect_stdout(stdout),
            ):
                module.main()
            self.assertEqual(len(stdout.getvalue().splitlines()), 1)
            self.assertFalse(json.loads(stdout.getvalue())["ok"])

    def test_news_optional_context_preserves_global_feed(self):
        sdk = SimpleNamespace(
            news=Mock(return_value={"records": [], "count": 0, "source": "fixture"})
        )
        payload = self.run_entry("fetch_news", {"symbol": "0700", "page_size": 3}, sdk)
        sdk.news.assert_called_once_with(page_size=3)
        self.assertEqual(set(payload["data"]), {"records", "count", "source"})

    def test_multi_infers_every_symbol_independently(self):
        sdk = SimpleNamespace(quote=Mock(return_value={"last": 1}))
        self.run_entry("fetch_multi", {"symbols": ["sh600519", "0700", "aapl.us"]}, sdk)
        self.assertEqual(
            sdk.quote.call_args_list,
            [
                call("600519.SH", market="A"),
                call("00700.HK", market="HK"),
                call("AAPL", market="US"),
            ],
        )

    def test_multi_global_explicit_market_wins_over_inference(self):
        sdk = SimpleNamespace(quote=Mock(return_value={"last": 1}))
        self.run_entry(
            "fetch_multi", {"symbols": ["00700", "0701"], "market": "A"}, sdk
        )
        self.assertEqual(
            sdk.quote.call_args_list,
            [call("000700.SZ", market="A"), call("000701.SZ", market="A")],
        )

    def test_multi_plan_market_is_explicit_and_wins_over_global(self):
        module = load_script("fetch_multi", SimpleNamespace())
        raw = {"quotes": {"symbols": ["0700"], "markets": {"0700": "HK"}}}
        with patch.dict(
            os.environ, {"MYFUND_TASK_DIR": "", "MYFUND_DATA_PLAN": json.dumps(raw)}
        ):
            plan = module._data_plan({"market": "A"})
        self.assertEqual(plan["quotes"]["markets"], {"0700": "HK"})

    def test_listed_fund_prefixes_match_identity_bare_etf(self):
        self.assertTrue(is_listed_fund("510300"))
        self.assertTrue(is_listed_fund("510300.SH"))
        self.assertTrue(is_listed_fund("159915.SZ"))
        self.assertFalse(is_listed_fund("600519.SH"))
        self.assertFalse(is_listed_fund("000001.SZ"))
        self.assertFalse(is_listed_fund("00700.HK"))

    def test_tech_snapshot_infers_dataset_and_canonical_code(self):
        module = load_script("tech_snapshot", SimpleNamespace())
        for value, dataset, code, realtime in (
            ("sh600519", "daily", "600519.SH", "rt_k"),
            ("510300", "fund_daily", "510300.SH", "rt_etf_k"),
            ("159915", "fund_daily", "159915.SZ", "rt_etf_k"),
            ("0700", "hk_daily", "00700.HK", "rt_hk_k"),
            ("aapl.us", "us_daily", "AAPL", None),
        ):
            client = Mock()
            client.get_rows.return_value = SimpleNamespace(rows=[])
            client.get_realtime.return_value = {"rows": [], "missing_codes": [code]}
            with (
                self.subTest(value=value),
                patch.object(module, "OpenFinanceDbClient", return_value=client),
            ):
                with self.assertRaises(ValueError):
                    module.snapshot(value)
            self.assertEqual(client.get_rows.call_args_list[0].args[0], dataset)
            self.assertEqual(client.get_rows.call_args_list[0].kwargs["code"], code)
            if realtime is None:
                client.get_realtime.assert_not_called()
            else:
                client.get_realtime.assert_called_with(realtime, [code])

    def test_all_eight_metadata_schemas_mark_security_and_auto_market(self):
        for key in SCRIPTS:
            with self.subTest(script=key):
                props = json.loads((ROOT / f"{key}.json").read_text())["paramsSchema"][
                    "properties"
                ]
                field = "symbols" if key == "fetch_multi" else "symbol"
                self.assertEqual(props[field]["format"], "security")
                self.assertEqual(props["market"]["autoFrom"], "symbol")
                self.assertNotIn("default", props["market"])
