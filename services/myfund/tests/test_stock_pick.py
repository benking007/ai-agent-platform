# -*- coding: utf-8 -*-
"""选股宝：因子交集、趋势方向九格、注册表与站内目录排除。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_NAME"] = "myfund_test"
os.environ["MYFUND_DB_HOST"] = "127.0.0.1"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_EXT_PAY_MODE", "direct")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import agent_tools as at
from app.ext_pick import PICK_LIMIT, label_bars, router, run_pick, universe_query
from app.skillpay_registry import (
    ANALYSIS_GOODS_NAME,
    ANALYSIS_RESOURCE_ID,
    SKILLPAY_SKILLS,
    BillingScheme,
    DbFailurePolicy,
    Delivery,
    IdentityScheme,
    analysis_remote_url,
    is_product_skill,
    skill_by_id,
)
from app.skills_files import list_skills_files

ANALYSIS_SKU = "S0806000207837813"
DATE = "20260918"
DIVIDEND_KEYS = (
    "dividend_yield_3y_avg",
    "earnings_to_price",
    "book_to_market",
    "ocf_to_market",
    "debt_asset_ratio",
)


def _item(code: str, name: str, value, pct) -> dict:
    return {
        "ts_code": code,
        "name": name,
        "factor_value": value,
        "pct_rank": pct,
    }


def _stock_lines(text: str) -> list[str]:
    return text.split("股票清单\n", 1)[1].splitlines()


def _false_break_bars(count: int = 120) -> list[dict]:
    bars = []
    for index in range(count):
        close = float(300 - index)
        bars.append(
            {
                "date": f"2024-06-{(index % 28) + 1:02d}",
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "vol": 100.0,
            }
        )
    spike = count - 2
    bars[spike]["open"] = 400.0
    bars[spike]["high"] = 400.0
    bars[spike]["low"] = 400.0
    bars[spike]["close"] = 400.0
    return bars


def _labeled(
    code: str,
    name: str,
    medium: str,
    recent: str,
    *,
    phase: str = "phase_ongoing",
    volprice: str = "vol_price_neutral",
    patterns: dict | None = None,
) -> dict:
    return {
        "ts_code": code,
        "name": name,
        "medium": medium,
        "recent": recent,
        "phase": phase,
        "volprice": volprice,
        "patterns": patterns or {},
    }


class DividendIntersectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_intersection_drops_missing_and_keeps_full_market_percentile(self):
        table = {
            "600000.SH": ("甲", 0.91, 0.10, 20),
            "000002.SZ": ("丙", 0.88, 0.15, 30),
            "300001.SZ": ("庚", 0.80, 0.20, 15),
            "000003.SZ": ("丁", 0.90, 0.95, 1),
            "000008.SZ": ("戊", 0.92, None, None),
            "000007.SZ": ("己", 0.40, 0.05, 5),
            "00700.HK": ("港", 0.99, 0.01, 1),
        }
        calls: list[tuple[str, str]] = []

        async def fetcher(factor_key: str, trade_date: str):
            calls.append((factor_key, trade_date))
            rows = []
            for code, (name, high, debt, debt_value) in table.items():
                if factor_key == "debt_asset_ratio":
                    rows.append(_item(code, name, debt_value, debt))
                else:
                    rows.append(_item(code, name, high, high))
            return rows

        text = await run_pick(
            {"angle": "红利价值", "trade_date": DATE, "limit": 100},
            factor_fetcher=fetcher,
        )
        self.assertEqual([key for key, _day in calls], list(DIVIDEND_KEYS))
        self.assertTrue(all(day == DATE for _key, day in calls))
        self.assertEqual(
            _stock_lines(text),
            ["000002 丙", "300001 庚", "600000 甲"],
        )
        for absent in ("丁", "戊", "己", "港", "000003", "000008", "000007", "00700"):
            self.assertNotIn(absent, text)
        self.assertIn("股息率、盈利收益率、净资产/市值、现金流市值比、资产负债率。", text)
        self.assertIn("这份清单不是买卖建议。", text)
        self.assertNotIn("tushare", text.casefold())
        self.assertNotIn("/api/", text)
        self.assertNotIn("pct_rank", text)
        self.assertNotIn("夏普", text)

    async def test_factor_list_stops_at_thirty_by_code(self):
        async def fetcher(factor_key: str, trade_date: str):
            self.assertIn(factor_key, DIVIDEND_KEYS)
            self.assertEqual(trade_date, DATE)
            return [
                _item(f"{index:06d}.SZ", f"甲{index}", 1, 0.9 if factor_key != "debt_asset_ratio" else 0.1)
                for index in range(1, 41)
            ]

        text = await run_pick(
            {"angle": "红利价值", "trade_date": DATE, "limit": 100},
            factor_fetcher=fetcher,
        )
        lines = _stock_lines(text)
        self.assertEqual(len(lines), PICK_LIMIT)
        self.assertEqual(lines[0], "000001 甲1")
        self.assertEqual(lines[-1], "000030 甲30")
        self.assertNotIn("000031", text)

    async def test_failed_fetch_does_not_invent_a_list(self):
        async def fetcher(factor_key: str, trade_date: str):
            raise RuntimeError("upstream /api/v1/tushare/factor/value")

        text = await run_pick(
            {"angle": "红利价值", "trade_date": DATE},
            factor_fetcher=fetcher,
        )
        self.assertEqual(text, "这次没能算完清单，请稍后再试。")
        self.assertNotIn("tushare", text.casefold())
        self.assertNotIn("/api/", text)
        self.assertNotIn("股票清单", text)


class OtherFactorAngleTests(unittest.IsolatedAsyncioTestCase):
    async def test_growth_requires_positive_growth_and_full_intersection(self):
        keys = ("yoy_net_profit", "yoy_revenue", "roe_ttm", "pegh5")
        specs = {
            "600001.SH": {"name": "正", "profit": 12.0, "revenue": 8.0, "roe": 0.9, "peg": 0.9},
            "600002.SH": {"name": "负利", "profit": -5.0, "revenue": 8.0, "roe": 0.99, "peg": 0.99},
            "600003.SH": {"name": "零利", "profit": 0.0, "revenue": 9.0, "roe": 0.99, "peg": 0.99},
            "600004.SH": {"name": "缺收", "profit": 15.0, "revenue": None, "roe": 0.9, "peg": 0.9},
            "600005.SH": {"name": "偏贵", "profit": 11.0, "revenue": 7.0, "roe": 0.9, "peg": 0.2},
        }

        async def fetcher(factor_key: str, trade_date: str):
            self.assertEqual(trade_date, DATE)
            self.assertIn(factor_key, keys)
            rows = []
            for code, spec in specs.items():
                if factor_key == "yoy_net_profit":
                    rows.append(_item(code, spec["name"], spec["profit"], 0.95))
                elif factor_key == "yoy_revenue":
                    rows.append(_item(code, spec["name"], spec["revenue"], 0.95 if spec["revenue"] is not None else None))
                elif factor_key == "roe_ttm":
                    rows.append(_item(code, spec["name"], spec["roe"], spec["roe"]))
                else:
                    rows.append(_item(code, spec["name"], 1, spec["peg"]))
            return rows

        text = await run_pick(
            {"angle": "成长性价比", "trade_date": DATE},
            factor_fetcher=fetcher,
        )
        self.assertEqual(_stock_lines(text), ["600001 正"])
        for name in ("负利", "零利", "缺收", "偏贵"):
            self.assertNotIn(name, "\n".join(_stock_lines(text)))
        self.assertIn("净利增速、营收增速、净资产收益率、五年成长性价比。", text)

    async def test_momentum_uses_only_the_four_ranked_factors(self):
        calls: list[str] = []

        async def fetcher(factor_key: str, trade_date: str):
            calls.append(factor_key)
            return [_item("600000.SH", "甲", 1, 0.9)]

        text = await run_pick(
            {"angle": "趋势动量", "trade_date": DATE},
            factor_fetcher=fetcher,
        )
        self.assertEqual(
            calls, ["return_252d", "return_63d", "rsrs", "avg_turnover_21d"]
        )
        self.assertNotIn("moneyflow_net", calls)
        self.assertNotIn("margin_balance", calls)
        self.assertIn("600000 甲", text)
        self.assertIn("年动量、60日动量、阻力支撑相对强度、换手率。", text)

    async def test_low_vol_names_the_ratio_without_sharpe(self):
        async def fetcher(factor_key: str, trade_date: str):
            low = factor_key in {"return_std_21d", "beta_250d_000300"}
            return [_item("600000.SH", "甲", 1, 0.1 if low else 0.9)]

        text = await run_pick(
            {"angle": "低波质量", "trade_date": DATE},
            factor_fetcher=fetcher,
        )
        self.assertIn("波动率、相对沪深300的贝塔、60日收益波动比、净资产收益率、毛利率。", text)
        self.assertNotIn("夏普", text)
        self.assertEqual(_stock_lines(text), ["600000 甲"])

    async def test_names_come_from_the_a_share_list_when_rows_have_none(self):
        async def fetcher(factor_key: str, trade_date: str):
            return [_item("600000.SH", "", 1, 0.9 if factor_key != "debt_asset_ratio" else 0.1)]

        async def universe():
            return [{"ts_code": "600000.SH", "name": "示例甲"}]

        text = await run_pick(
            {"angle": "红利价值", "trade_date": DATE},
            factor_fetcher=fetcher,
            universe_loader=universe,
        )
        self.assertEqual(_stock_lines(text), ["600000 示例甲"])


class TrendDirectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_nine_cell_round_robin_skips_empty_cells(self):
        rows = [
            _labeled("000004.SZ", "丁", "medium_up", "recent_strong"),
            _labeled("000001.SZ", "甲", "medium_up", "recent_strong"),
            _labeled("000002.SZ", "乙", "medium_up", "recent_strong"),
            _labeled("000010.SZ", "戊", "medium_up", "recent_unclear"),
            _labeled(
                "000020.SZ",
                "下降票",
                "medium_down",
                "recent_weak",
                patterns={"pat_breakdown_false": True, "pat_weak_volume": True},
            ),
            _labeled("000031.SZ", "辛", "medium_flat", "recent_unclear"),
            _labeled("000030.SZ", "庚", "medium_flat", "recent_unclear"),
            _labeled("00700.HK", "港", "medium_down", "recent_weak"),
            _labeled("510050.SH", "基", "medium_down", "recent_weak"),
        ]
        text = await run_pick({"angle": "趋势方向"}, labeled_rows=rows)
        lines = _stock_lines(text)
        self.assertEqual(
            lines[0],
            "代码  名称  中期方向  近期走势  变化过程  量价强弱  形态信号",
        )
        codes = [line.split()[0] for line in lines[1:]]
        self.assertEqual(
            codes,
            ["000001", "000010", "000020", "000030", "000002", "000031", "000004"],
        )
        down = next(line for line in lines if line.startswith("000020"))
        self.assertIn("下降", down)
        self.assertIn("假突破", down)
        self.assertIn("上涨量能不足", down)
        self.assertLess(down.index("假突破"), down.index("上涨量能不足"))
        self.assertNotIn("00700", text)
        self.assertNotIn("510050", text)
        self.assertIn("全 A 股", text)
        self.assertNotIn("000300", text)
        self.assertNotIn("连红", text)

    async def test_real_down_false_break_survives_full_pool_cap(self):
        labeled = label_bars("000088.SZ", "假突破下降", _false_break_bars())
        self.assertIsNotNone(labeled)
        assert labeled is not None
        self.assertEqual(labeled["medium"], "medium_down")
        self.assertTrue(labeled["patterns"]["pat_breakdown_false"])
        rows = [
            _labeled(f"{600000 + index:06d}.SH", f"上{index}", "medium_up", "recent_strong")
            for index in range(30)
        ]
        rows.append(labeled)
        text = await run_pick({"angle": "趋势方向"}, labeled_rows=rows)
        lines = [line for line in _stock_lines(text) if not line.startswith("代码")]
        self.assertEqual(len(lines), 30)
        self.assertTrue(any(line.startswith("000088") and "下降" in line and "假突破" in line for line in lines))
        self.assertNotIn("600029", text)
        self.assertIn("600000", text)

    async def test_thirty_cap_across_nine_cells_does_not_backfill(self):
        rows = []
        for cell, (medium, recent) in enumerate(
            (m, r)
            for m in ("medium_up", "medium_down", "medium_flat")
            for r in ("recent_strong", "recent_weak", "recent_unclear")
        ):
            for seq in range(10):
                code = f"{600000 + cell * 100 + seq:06d}.SH"
                patterns = {"pat_breakdown_false": True} if medium == "medium_down" else {}
                rows.append(_labeled(code, f"格{cell}", medium, recent, patterns=patterns))
        text = await run_pick({"angle": "趋势方向"}, labeled_rows=rows)
        lines = [line for line in _stock_lines(text) if not line.startswith("代码")]
        self.assertEqual(len(lines), 30)
        codes = [line.split()[0] for line in lines]
        self.assertEqual(sum(code.startswith("6000") for code in codes), 4)
        self.assertEqual(sum(code.startswith("6008") for code in codes), 3)
        self.assertIn("600003", codes)
        self.assertNotIn("600004", codes)
        self.assertIn("600802", codes)
        self.assertNotIn("600803", codes)
        self.assertTrue(any("下降" in line and "假突破" in line for line in lines))

    async def test_specific_value_intersects_then_sorts_by_code(self):
        rows = [
            _labeled("000003.SZ", "丙", "medium_down", "recent_strong"),
            _labeled(
                "000001.SZ",
                "甲",
                "medium_down",
                "recent_weak",
                patterns={"pat_breakdown_false": True},
            ),
            _labeled(
                "000004.SZ",
                "丁",
                "medium_up",
                "recent_strong",
                patterns={"pat_breakdown_false": True},
            ),
            _labeled("000002.SZ", "乙", "medium_down", "recent_weak"),
        ]
        rows.extend(
            _labeled(
                f"{601000 + index:06d}.SH",
                f"降{index}",
                "medium_down",
                "recent_weak",
                patterns={"pat_breakdown_false": True},
            )
            for index in range(40)
        )
        text = await run_pick(
            {"angle": "趋势方向", "中期方向": "下降", "形态信号": "假突破"},
            labeled_rows=rows,
        )
        lines = _stock_lines(text)
        self.assertNotIn("中期方向", lines[0])
        self.assertNotIn("形态信号", lines[0])
        self.assertIn("近期走势", lines[0])
        self.assertIn("中期方向只留下下降", text.split("股票清单", 1)[0])
        self.assertIn("形态信号只留下假突破", text.split("股票清单", 1)[0])
        codes = [line.split()[0] for line in lines[1:]]
        self.assertEqual(len(codes), 30)
        self.assertEqual(codes[0], "000001")
        self.assertNotIn("000002", codes)
        self.assertNotIn("000003", codes)
        self.assertNotIn("000004", codes)
        self.assertEqual(codes[1], "601000")
        self.assertNotIn("601029", text)

    async def test_short_history_and_zero_volume_are_left_out(self):
        async def universe():
            return [
                {"ts_code": "000001.SZ", "name": "短"},
                {"ts_code": "000002.SZ", "name": "无量"},
            ]

        async def bars(ts_code: str):
            if ts_code == "000001.SZ":
                return _false_break_bars(10)
            quiet = _false_break_bars()
            for bar in quiet:
                bar["vol"] = 0.0
            return quiet

        text = await run_pick(
            {"angle": "趋势方向"},
            universe_loader=universe,
            bars_loader=bars,
        )
        self.assertIn("没有同时满足的股票", text)
        self.assertNotIn("000001", text)
        self.assertNotIn("000002", text)

    async def test_pool_query_is_all_a_shares(self):
        query = universe_query()
        blob = json.dumps(query["params"], ensure_ascii=False)
        self.assertNotIn("000300", blob)
        self.assertNotIn("consecutive", blob)
        self.assertGreaterEqual(query["params"]["limit"], 5000)
        self.assertTrue(query["path"].endswith("/stock/basic"))
        self.assertNotIn("kline/top", query["path"])

    async def test_close_confirm_is_not_its_own_angle(self):
        text = await run_pick({"angle": "收盘确认"})
        self.assertIn("没有单独的收盘确认", text)
        self.assertIn("趋势方向", text)
        self.assertNotIn("股票清单", text)

    async def test_unnamed_angle_lists_five_names_only(self):
        text = await run_pick({})
        for name in ("红利价值", "成长性价比", "趋势动量", "低波质量", "趋势方向"):
            self.assertIn(name, text)
        self.assertNotIn("股票清单", text)
        self.assertNotIn("收盘确认", text)

    async def test_other_assets_get_no_list(self):
        for market in ("港股", "基金", "黄金", "白银"):
            text = await run_pick({"angle": "红利价值", "market": market})
            self.assertIn("只覆盖 A 股", text)
            self.assertNotIn("股票清单", text)


class RegistryAndCatalogTests(unittest.TestCase):
    def test_registry_does_not_reuse_analysis_product(self):
        row = skill_by_id("myfund-stock-pick")
        analysis = skill_by_id("myfund-stock-analysis")
        self.assertIsNotNone(row)
        self.assertIsNotNone(analysis)
        assert row is not None and analysis is not None and row.product and analysis.product
        self.assertEqual(
            [item.skill_id for item in SKILLPAY_SKILLS],
            ["myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"],
        )
        self.assertEqual(row.package_dir, "skills/myfund-stock-pick")
        self.assertNotEqual(row.package_dir, "skills/stock-screen")
        self.assertEqual(row.server_entry, "app.ext_pick.run_pick")
        self.assertNotEqual(row.server_entry, analysis.server_entry)
        self.assertEqual(row.identity, IdentityScheme.NONE)
        self.assertEqual(row.billing, BillingScheme.PLATFORM_PRODUCT)
        self.assertIsNone(row.product.sku_id)
        self.assertNotEqual(row.product.sku_id, analysis.product.sku_id)
        self.assertNotEqual(row.product.sku_label(), ANALYSIS_SKU)
        self.assertEqual(row.product.delivery, Delivery.SUBSCRIPTION_CLOUD)
        self.assertFalse(row.product.listed)
        self.assertEqual(row.goods_name, "选股宝")
        self.assertNotEqual(row.goods_name, ANALYSIS_GOODS_NAME)
        self.assertIsNone(row.channel_db_failure)
        self.assertNotEqual(row.channel_db_failure, DbFailurePolicy.ALLOW)
        self.assertTrue((row.package_path() / "SKILL.md").is_file())
        package = "\n".join(
            path.read_text(encoding="utf-8")
            for path in row.package_path().rglob("*")
            if path.is_file()
        )
        remote = analysis_remote_url()
        for banned in (
            ANALYSIS_SKU,
            ANALYSIS_RESOURCE_ID,
            ANALYSIS_GOODS_NAME,
            remote,
            "tushare",
            "/api/",
            "夏普",
        ):
            self.assertNotIn(banned, package)
        self.assertIn("name: myfund-stock-pick", package)
        self.assertIn("近端只取回这三块结果", package)
        source = (ROOT / "app" / "ext_pick.py").read_text(encoding="utf-8")
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        payment = (ROOT / "app" / "payment.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(ext_pick_router)", main)
        self.assertNotIn("skillpay_registry", main)
        self.assertNotIn("import payment", source)
        self.assertNotIn("payment_callback", source)
        self.assertNotIn("fulfill_paid", source)
        self.assertNotIn("ext_watch_install", source)
        self.assertNotIn("myfund-stock-pick", payment)
        self.assertIn("await run_pick(", source)
        screen = (ROOT / "skills" / "stock-screen" / "SKILL.md").read_bytes()
        committed = subprocess.check_output(
            ["git", "show", "origin/main:services/myfund/skills/stock-screen/SKILL.md"],
            cwd=REPO,
        )
        self.assertEqual(screen, committed)

    def test_in_site_catalog_omits_the_package(self):
        at.invalidate_skill_cache()
        names = {item["name"] for item in at.list_skill_catalog()}
        self.assertNotIn("myfund-stock-pick", names)
        self.assertIn("stock-screen", names)
        self.assertIsNone(at.resolve_skill_path("myfund-stock-pick"))
        self.assertTrue(is_product_skill("myfund-stock-pick"))
        listed = [item["name"] for item in list_skills_files({})["items"]]
        self.assertNotIn("myfund-stock-pick", listed)
        self.assertIn("stock-screen", listed)

    def test_route_returns_only_the_text_from_the_domain_function(self):
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)

        async def fake_run(payload):
            self.assertEqual(payload["angle"], "红利价值")
            return "方法论\n甲\n\n因子\n乙\n\n股票清单\n600000 甲"

        import app.ext_pick as ext_pick

        original = ext_pick.run_pick
        ext_pick.run_pick = fake_run
        try:
            response = client.post("/ext/v1/pick", json={"angle": "红利价值"})
        finally:
            ext_pick.run_pick = original
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"text"})
        self.assertIn("股票清单", response.json()["text"])
        self.assertNotIn("tushare", response.text.casefold())


class NearSideClientTests(unittest.TestCase):
    def test_client_posts_the_angle_and_prints_only_the_text(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        seen: dict[str, object] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length)
                seen["path"] = self.path
                seen["body"] = json.loads(raw.decode("utf-8"))
                payload = json.dumps(
                    {"text": "方法论\n甲\n\n因子\n乙\n\n股票清单\n600000 甲"},
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        script = ROOT / "skills" / "myfund-stock-pick" / "scripts" / "myfund_stock_pick.py"
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "--server",
                    f"http://{host}:{port}",
                    "--angle",
                    "趋势方向",
                    "--medium",
                    "下降",
                    "--pattern",
                    "假突破",
                ],
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "MYFUND_STOCK_PICK_HTTP_CMD": ""},
            )
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "方法论\n甲\n\n因子\n乙\n\n股票清单\n600000 甲\n")
        self.assertEqual(seen["path"], "/ext/v1/pick")
        self.assertEqual(
            seen["body"],
            {"angle": "趋势方向", "medium": "下降", "pattern": "假突破"},
        )
        self.assertNotIn("tushare", result.stdout.casefold())
        self.assertNotIn("tushare", result.stderr.casefold())


if __name__ == "__main__":
    unittest.main()
