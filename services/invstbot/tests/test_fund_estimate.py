# -*- coding: utf-8 -*-
"""净值估算引擎：策略路由 / 收益率边界 / 缓存过期 / 降级。"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db_path = os.environ.get("DB_PATH")
_prev_db_engine = os.environ.get("DB_ENGINE")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_ENGINE"] = "sqlite"
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ALLOW_LEGACY_REGISTER"] = "1"
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
    from app import config

    config.DB_ENGINE = "sqlite"
    config.DB_PATH = _db.name
    config.ALLOW_LEGACY_REGISTER = True


def tearDownModule():
    if _prev_db_path is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db_path


from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app import fund_nav  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402

config.DB_ENGINE = "sqlite"
config.DB_PATH = _db.name
config.ALLOW_LEGACY_REGISTER = True
from app.fund_estimate import (  # noqa: E402
    FundDataClient,
    apply_strategy,
    classify_strategy,
    clear_realtime_quotes_cache,
    compute_period_returns,
    empty_estimate,
    est_stale_seconds,
    estimate,
    holdings_age_days,
    insert_estimate_error,
    maybe_write_estimate_error,
    is_est_stale,
    load_estimate_error_stats,
    load_nav_history,
    merge_full_holdings,
    parse_index_symbol,
    read_estimate_cache,
    read_gold_close_cache,
    regress_fund_beta,
    to_etf_qq_symbol,
    upsert_estimate_cache,
    upsert_gold_close_cache,
)
from app.fund_strategy_policy import (  # noqa: E402
    get_fund_strategy_policy,
    load_fund_strategy_policy,
)
from app.main import app  # noqa: E402
from app.quotes import now_iso  # noqa: E402


def _q(symbol: str, change_percent: float) -> dict:
    return {
        "symbol": symbol,
        "last": 100.0,
        "change_percent": change_percent,
        "time": "2026-08-29T14:00:00+08:00",
    }


class ClassifyTests(unittest.TestCase):
    def test_passive_hs300_feeder(self):
        self.assertEqual(
            classify_strategy(name="华夏沪深300ETF联接A", benchmark="沪深300指数收益率×95%"),
            "passive",
        )

    def test_enhanced(self):
        self.assertEqual(classify_strategy(name="浙商中证500增强A"), "enhanced")

    def test_sector_baijiu(self):
        self.assertEqual(
            classify_strategy(
                name="招商中证白酒指数(LOF)A",
                ai={"fund_kind": "sector"},
            ),
            "sector",
        )

    def test_equity_fallback_mixed(self):
        self.assertEqual(
            classify_strategy(
                name="华夏成长混合",
                ai={"fund_kind": "sector"},
                position_stock=67.37,
                holdings=[{"holding_type": "stock", "hold_ratio": 6.45}],
            ),
            "equity",
        )

    def test_bond_pure(self):
        self.assertEqual(classify_strategy(name="华夏纯债债券A"), "bond")

    def test_money(self):
        self.assertEqual(classify_strategy(name="天弘余额宝货币"), "money")

    def test_gold(self):
        self.assertEqual(
            classify_strategy(name="华安黄金ETF联接A", benchmark="AU99.99收益率×95%"),
            "gold",
        )

    def test_gold_shanghai_jin(self):
        # 上海金 ETF 联接：iFund 权威类型「指数型-其他」+ 基准 Au99.99 → gold（15:00 收盘口径 AU9999）
        self.assertEqual(
            classify_strategy(
                name="广发上海金ETF联接A",
                benchmark="上海黄金交易所Au99.99现货实盘合约收益率×95%",
                fund_class="指数型-其他",
            ),
            "gold",
        )

    def test_qdii(self):
        self.assertEqual(classify_strategy(name="华夏全球股票(QDII)(人民币)"), "qdii")

    def test_qdii_benchmark_hk_not_qdii(self):
        # 基准含「恒生指数×10%」的纯 A 股基金不应误判为 QDII（000628 案例）
        self.assertEqual(
            classify_strategy(
                name="大成高鑫股票A",
                fund_type="non_stock",
                benchmark="中证800指数收益率×80%＋恒生指数收益率×10%+中证综合债指数收益率×10%",
                ai={"fund_kind": "subjective"},
            ),
            "equity",
        )

    def test_qdii_hang_seng_named(self):
        # 名称含恒生（投资港股的 QDII）仍应判 qdii
        self.assertEqual(classify_strategy(name="华夏恒生ETF联接A"), "qdii")

    def test_fof(self):
        self.assertEqual(classify_strategy(name="南方全天候策略(FOF)A"), "fof")


class FormulaTests(unittest.TestCase):
    def test_as_frac_treats_official_positions_as_percent(self):
        from app.fund_estimate import _as_frac

        self.assertAlmostEqual(_as_frac(80), 0.8)
        self.assertAlmostEqual(_as_frac(1.2), 0.012)
        self.assertAlmostEqual(_as_frac(67.37), 0.6737)
        self.assertEqual(_as_frac(None), 0.0)

    def test_passive_uses_index_weight(self):
        quotes = {"sh000300": _q("sh000300", 1.0)}
        out = apply_strategy(
            "passive",
            name="华夏沪深300ETF联接A",
            benchmark="沪深300",
            holdings=[],
            quotes=quotes,
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000051",
            source="tushare",
        )
        self.assertEqual(out["strategy"], "passive")
        self.assertAlmostEqual(out["est_change_pct"], 0.92, places=4)
        self.assertAlmostEqual(out["est_nav"], 1.0092, places=4)
        self.assertIsNone(out["error"])

    def test_money_daily_from_weekly_yield(self):
        out = apply_strategy(
            "money",
            name="天弘余额宝货币",
            benchmark="",
            holdings=[],
            quotes={},
            position_stock=None,
            position_bond=None,
            position_cash=80.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000198",
            source="ifund",
            weekly_yield=1.46,
        )
        self.assertAlmostEqual(out["est_change_pct"], 1.46 / 365.0, places=4)

    def test_equity_time_decay_and_top10(self):
        holdings = [
            {
                "asset_code": "600519",
                "hold_ratio": 8.0,
                "holding_type": "stock",
                "sw_l1": "食品饮料",
                "quarter": "2026Q2",
            }
        ]
        quotes = {
            "sh600519": _q("sh600519", 2.0),
            "sh000300": _q("sh000300", 1.0),
        }
        out = apply_strategy(
            "equity",
            name="华夏成长混合",
            benchmark="中证800成长",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.2,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
        )
        self.assertEqual(out["strategy"], "equity")
        self.assertIsNotNone(out["est_change_pct"])
        self.assertGreaterEqual(out["alpha"], 0.4)
        self.assertLessEqual(out["alpha"], 1.0)

    def test_bond_convertible_uses_cb_index(self):
        out = apply_strategy(
            "bond",
            name="某可转债基金",
            benchmark="",
            holdings=[],
            quotes={"sh000832": _q("sh000832", -0.5)},
            position_stock=None,
            position_bond=95.0,
            position_cash=5.0,
            nav_prev=1.1,
            nav_date="2026-08-28",
            code="000000",
            source="tushare",
        )
        self.assertAlmostEqual(out["est_change_pct"], -0.475, places=3)

    def test_gold_uses_metal_change(self):
        out = apply_strategy(
            "gold",
            name="华安黄金ETF联接A",
            benchmark="AU99.99",
            holdings=[],
            quotes={},
            position_stock=None,
            position_bond=None,
            position_cash=7.0,
            nav_prev=2.0,
            nav_date="2026-08-28",
            code="000216",
            source="ifund",
            gold_chg=1.2,
        )
        self.assertAlmostEqual(out["est_change_pct"], 1.2 * 0.95, places=3)

    def test_qdii_overseas_plus_fx(self):
        quotes = {"usNDX": _q("usNDX", -0.7), "hkHSI": _q("hkHSI", 0.1)}
        out = apply_strategy(
            "qdii",
            name="广发纳斯达克100ETF联接(QDII)A",
            benchmark="纳斯达克100",
            holdings=[],
            quotes=quotes,
            position_stock=90.0,
            position_bond=None,
            position_cash=8.0,
            nav_prev=3.0,
            nav_date="2026-08-28",
            code="000834",
            source="ifund",
            fx_chg=0.1,
        )
        self.assertIsNotNone(out["est_change_pct"])
        self.assertIn("最近可得行情", out["disclaimer"])
        # w_eq=0.90, w_fx=min(0.25, 0.10)=0.10
        self.assertAlmostEqual(out["est_change_pct"], 0.90 * -0.7 + 0.10 * 0.1, places=4)

    def test_fof_weighted_children(self):
        out = apply_strategy(
            "fof",
            name="南方全天候策略(FOF)A",
            benchmark="",
            holdings=[],
            quotes={},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.5,
            nav_date="2026-08-28",
            code="005215",
            source="ifund",
            child_returns=[(40.0, 1.0), (60.0, -0.5)],
        )
        self.assertAlmostEqual(out["est_change_pct"], 0.1, places=4)

    def test_enhanced_index_plus_theta(self):
        holdings = [
            {"asset_code": "600519", "hold_ratio": 10.0, "holding_type": "stock"}
        ]
        quotes = {
            "sh000905": _q("sh000905", 1.0),
            "sh600519": _q("sh600519", 3.0),
        }
        out = apply_strategy(
            "enhanced",
            name="浙商中证500增强A",
            benchmark="中证500",
            holdings=holdings,
            quotes=quotes,
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="002076",
            source="tushare",
        )
        # r_index=1.0 + 0.70*(3-1) = 2.4
        self.assertAlmostEqual(out["est_change_pct"], 2.4, places=3)

    def test_etf_linkage_uses_etf_change(self):
        out = apply_strategy(
            "etf_linkage",
            name="易方达上证科创50联接C",
            benchmark="上证科创板50成份指数收益率×95%",
            holdings=[],
            quotes={},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="011609",
            source="ifund",
            etf_chg=1.2,
        )
        self.assertEqual(out["strategy"], "etf_linkage")
        self.assertAlmostEqual(out["est_change_pct"], 1.2 * 0.95, places=4)
        self.assertAlmostEqual(out["est_nav"], 1.0 * (1.0 + 1.2 * 0.95 / 100.0), places=4)
        self.assertAlmostEqual(out["confidence"], 0.9, places=4)
        self.assertIn("跟踪 ETF 实时价估算", out["disclaimer"])
        self.assertIsNone(out["error"])


class ReturnBoundaryTests(unittest.TestCase):
    def test_insufficient_history_is_none(self):
        rows = [
            {"nav_date": "20260820", "accum_nav": 1.00},
            {"nav_date": "20260828", "accum_nav": 1.02},
        ]
        out = compute_period_returns(rows, as_of=date(2026, 8, 28))
        self.assertIsNone(out["ret_3m"])
        self.assertIsNone(out["ret_6m"])
        self.assertIsNone(out["ret_12m"])

    def test_full_windows(self):
        rows = [
            {"nav_date": "20250801", "accum_nav": 1.00},
            {"nav_date": "20260201", "accum_nav": 1.10},
            {"nav_date": "20260501", "accum_nav": 1.15},
            {"nav_date": "20260828", "accum_nav": 1.20},
        ]
        out = compute_period_returns(rows, as_of=date(2026, 8, 28))
        self.assertAlmostEqual(out["ret_3m"], (1.20 / 1.15 - 1) * 100, places=3)
        self.assertAlmostEqual(out["ret_6m"], (1.20 / 1.10 - 1) * 100, places=3)
        self.assertAlmostEqual(out["ret_12m"], (1.20 / 1.00 - 1) * 100, places=3)

    def test_empty_rows(self):
        out = compute_period_returns([])
        self.assertEqual(out, {"ret_3m": None, "ret_6m": None, "ret_12m": None})

    def test_calendar_month_back_000001(self):
        # 000001 案例：8/28 3.891 vs 5/28 3.929 → -0.97%（按日历月回退，不得用 90 自然日取到 5/29）
        rows = [
            {"nav_date": "2026-05-28", "accum_nav": 3.929},
            {"nav_date": "2026-05-29", "accum_nav": 3.881},
            {"nav_date": "2026-08-28", "accum_nav": 3.891},
        ]
        out = compute_period_returns(rows, as_of=date(2026, 8, 28))
        self.assertAlmostEqual(out["ret_3m"], (3.891 / 3.929 - 1) * 100, places=3)

    def test_month_back_cross_year(self):
        # 跨年回退：2026-02-15 - 3 月 → 2025-11-15
        rows = [
            {"nav_date": "2025-11-15", "accum_nav": 1.00},
            {"nav_date": "2026-02-15", "accum_nav": 1.05},
        ]
        out = compute_period_returns(rows, as_of=date(2026, 2, 15))
        self.assertAlmostEqual(out["ret_3m"], (1.05 / 1.00 - 1) * 100, places=3)


class FakeClient(FundDataClient):
    def __init__(
        self,
        *,
        detail=None,
        holdings=None,
        nav=None,
        quotes=None,
        fail=False,
        portfolio=None,
        index_daily=None,
        sw_daily=None,
        ifund_nav=None,
        divs=None,
        sge_gold=None,
        autd_gold=None,
        etf_linkage=None,
        etf_change=None,
        latest_trade_date=None,
    ):
        super().__init__()
        self._detail = detail
        self._holdings = holdings
        self._nav = nav
        self._quotes = quotes or {}
        self._portfolio = portfolio
        self._index_daily = index_daily
        self._sw_daily = sw_daily
        self._ifund_nav = ifund_nav
        self._divs = divs or []
        self._sge_gold = sge_gold
        self._autd_gold = autd_gold
        self._etf_linkage = etf_linkage
        self._etf_change = etf_change
        self._latest_trade_date = latest_trade_date
        self.fail = fail

    async def ifund_detail(self, code):
        if self.fail:
            return None
        return self._detail

    async def ifund_holdings(self, code):
        if self.fail:
            return None
        return self._holdings

    async def ifund_nav(self, code, limit=400):
        if self.fail:
            return None
        return self._ifund_nav

    async def tushare_nav(self, ts_code, limit=400):
        if self.fail:
            return None
        return self._nav

    async def fund_dividends(self, ts_code, limit=100):
        return self._divs

    async def sge_gold_change(self):
        return self._sge_gold

    async def autd_gold_change(self):
        return self._autd_gold

    async def tushare_portfolio(self, ts_code):
        return self._portfolio

    async def tushare_index_daily(self, ts_code, **kwargs):
        return self._index_daily

    async def tushare_sw_daily(self, **kwargs):
        return self._sw_daily

    async def realtime_quotes(self, symbols):
        if self.fail:
            raise RuntimeError("quotes 500")
        return {k: v for k, v in self._quotes.items() if k in set(symbols)}

    async def precious_metal_change(self):
        return None

    async def etf_linkage(self, code):
        return self._etf_linkage

    async def etf_realtime_change(self, etf_code):
        return self._etf_change

    async def latest_trade_date(self):
        return self._latest_trade_date


class DegradeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        init_db()

    async def test_upstream_down_returns_null_est(self):
        client = FakeClient(fail=True)
        out = await estimate("000001", client=client)
        self.assertIsNone(out["est_nav"])
        self.assertIsNone(out["est_change_pct"])
        self.assertIn(out["strategy"], ("none", "equity", "passive"))
        self.assertEqual(out["disclaimer"], empty_estimate("000001")["disclaimer"])

    async def test_tushare_nav_used_for_returns(self):
        nav = {
            "items": [
                {"nav_date": "20250801", "unit_nav": 1.00, "accum_nav": 3.00},
                {"nav_date": "20260501", "unit_nav": 1.10, "accum_nav": 3.30},
                {"nav_date": "20260827", "unit_nav": 1.20, "accum_nav": 3.60},
                {"nav_date": "20260828", "unit_nav": 1.21, "accum_nav": 3.63},
            ]
        }
        client = FakeClient(nav=nav)
        bundle = await load_nav_history("000001", client=client)
        self.assertAlmostEqual(bundle["nav"], 1.21)
        self.assertAlmostEqual(bundle["change"], 0.01)
        self.assertIsNotNone(bundle["ret_3m"])

    async def test_ifund_newer_not_overwritten_by_stale_tushare(self):
        # 回归：无分红基金（unit==accum）是正常现象，不得触发 Tushare 重算覆盖 iFund 更新的净值。
        # iFund 已更新到 08-31，Tushare 滞后停在 08-28 → 结果必须取 iFund 08-31。
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 5.1088, "unit_nav": 5.1088, "accum_nav": 5.1088},
                {"date": "2026-08-28", "nav": 5.1188, "unit_nav": 5.1188, "accum_nav": 5.1188},
                {"date": "2026-08-31", "nav": 5.0751, "unit_nav": 5.0751, "accum_nav": 5.0751},
            ]
        }
        stale = {
            "items": [
                {"nav_date": "20260827", "unit_nav": 5.1088, "accum_nav": 5.1088},
                {"nav_date": "20260828", "unit_nav": 5.1188, "accum_nav": 5.1188},
            ]
        }
        client = FakeClient(ifund_nav=ifund_nav, nav=stale, divs=[])
        bundle = await load_nav_history("000628", client=client)
        self.assertEqual(bundle["nav_date"], "2026-08-31")
        self.assertAlmostEqual(bundle["nav"], 5.0751, places=4)
        self.assertAlmostEqual(bundle["unit_nav"], 5.0751, places=4)

    async def test_nav_source_selection_prefers_latest_date_then_priority(self):
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "unit_nav": 1.0, "nav": 1.0},
                {"date": "2026-08-28", "unit_nav": 1.1, "nav": 1.1},
            ]
        }
        tushare_nav = {
            "items": [
                {"nav_date": "20260828", "unit_nav": 1.1, "accum_nav": 1.1},
                {"nav_date": "20260831", "unit_nav": 1.2, "accum_nav": 1.2},
            ]
        }
        bundle = await load_nav_history(
            "000001",
            client=FakeClient(ifund_nav=ifund_nav, nav=tushare_nav),
        )
        self.assertEqual(bundle["source"], "tushare")
        self.assertEqual(bundle["nav_date"], "2026-08-31")
        self.assertEqual(
            bundle["source_selection"]["selection_order"],
            ["latest_date", "source_priority", "quality"],
        )

    async def test_change_pct_uses_unit_when_ifund_lacks_unit(self):
        # 平台日涨幅规则 = 单位净值口径：(今-昨)/昨。iFund 无 unit → 用 Tushare limit=8 的 unit 序列
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 3.1536},
                {"date": "2026-08-28", "nav": 3.1602},
            ]
        }
        tsh = {
            "items": [
                {"nav_date": "20260827", "unit_nav": 3.1536, "accum_nav": 3.1536},
                {"nav_date": "20260828", "unit_nav": 3.1602, "accum_nav": 3.1602},
            ]
        }
        client = FakeClient(ifund_nav=ifund_nav, nav=tsh, divs=[])
        bundle = await load_nav_history("002963", client=client)
        # nav 应为单位净值（非复权）
        self.assertAlmostEqual(bundle["nav"], 3.1602, places=4)
        self.assertAlmostEqual(bundle["unit_nav"], 3.1602, places=4)
        # 日涨幅 = (3.1602/3.1536 - 1) = +0.2093%
        self.assertAlmostEqual(bundle["change_pct"], (3.1602 / 3.1536 - 1) * 100, places=4)

    async def test_gold_uses_au9999_first(self):
        # 国内黄金 ETF/联接：估算以 AU9999（上金所现货，15:00 收盘）涨幅为准，伦敦金仅兜底
        detail = {
            "name": "易方达黄金ETF联接C",
            "benchmark": "上海黄金交易所Au99.99现货实盘合约收益率×95%",
            "fund_type": "non_stock",
            "position_cash": 7.0,
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 3.1536},
                {"date": "2026-08-28", "nav": 3.1602},
            ]
        }
        client = FakeClient(detail=detail, ifund_nav=ifund_nav, sge_gold=1.5)
        out = await estimate("002963", client=client)
        self.assertEqual(out["strategy"], "gold")
        # AU9999 +1.5% × 0.95 仓位 = +1.425%（precious_metal_change 返回 None，走 AU9999 不回落伦敦金）
        self.assertAlmostEqual(out["est_change_pct"], 1.5 * 0.95, places=3)

    async def test_gold_shanghai_jin_uses_autd(self):
        # 上海金 ETF/联接 → 黄金 T+D（gds_AUTD）优先，不回落 AU9999
        detail = {
            "name": "广发上海金ETF联接A",
            "benchmark": "上海黄金交易所Au99.99现货实盘合约收益率×95%",
            "fund_type": "non_stock",
            "position_cash": 7.0,
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 3.44},
                {"date": "2026-08-28", "nav": 3.44},
            ]
        }
        client = FakeClient(detail=detail, ifund_nav=ifund_nav, sge_gold=1.5, autd_gold=-2.5)
        out = await estimate("008986", client=client)
        self.assertEqual(out["strategy"], "gold")
        # T+D -2.5% × 0.95 = -2.375%（上海金应优先 autd，即使 sge 有值）
        self.assertAlmostEqual(out["est_change_pct"], -2.5 * 0.95, places=3)

    async def test_gold_non_shanghai_jin_uses_au9999(self):
        # 非上海金黄金 ETF/联接 → 上金所现货 AU9999 优先（sge 有值时不用 autd）
        detail = {
            "name": "华安黄金ETF联接A",
            "benchmark": "AU99.99收益率×95%",
            "fund_type": "non_stock",
            "position_cash": 7.0,
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 3.44},
                {"date": "2026-08-28", "nav": 3.44},
            ]
        }
        client = FakeClient(detail=detail, ifund_nav=ifund_nav, sge_gold=1.5, autd_gold=-2.5)
        out = await estimate("000216", client=client)
        self.assertEqual(out["strategy"], "gold")
        # AU9999 +1.5% × 0.95 = +1.425%（非上海金应优先 sge）
        self.assertAlmostEqual(out["est_change_pct"], 1.5 * 0.95, places=3)

    async def test_etf_linkage_hit_uses_etf_price(self):
        detail = {
            "name": "易方达上证科创50联接C",
            "benchmark": "上证科创板50成份指数收益率×95%",
            "fund_type": "指数型",
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 1.00, "unit_nav": 1.00},
                {"date": "2026-08-28", "nav": 1.01, "unit_nav": 1.01},
            ]
        }
        client = FakeClient(
            detail=detail, ifund_nav=ifund_nav, etf_linkage="588080", etf_change=-1.67
        )
        out = await estimate("011609", client=client)
        self.assertEqual(out["strategy"], "etf_linkage")
        self.assertAlmostEqual(out["est_change_pct"], -1.67 * 0.95, places=4)
        self.assertAlmostEqual(out["confidence"], 0.9, places=4)
        self.assertIn("跟踪 ETF 实时价估算", out["disclaimer"])

    async def test_etf_linkage_missing_keeps_original(self):
        detail = {
            "name": "易方达上证科创50联接C",
            "benchmark": "上证科创板50成份指数收益率×95%",
            "fund_type": "指数型",
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 1.00, "unit_nav": 1.00},
                {"date": "2026-08-28", "nav": 1.01, "unit_nav": 1.01},
            ]
        }
        quotes = {"sh000300": _q("sh000300", 1.0)}
        client = FakeClient(
            detail=detail, ifund_nav=ifund_nav, quotes=quotes, etf_linkage=None
        )
        out = await estimate("011609", client=client)
        self.assertNotEqual(out["strategy"], "etf_linkage")
        self.assertNotIn("跟踪 ETF 实时价估算", out["disclaimer"])

    async def test_etf_quote_unavailable_falls_back(self):
        detail = {
            "name": "易方达上证科创50联接C",
            "benchmark": "上证科创板50成份指数收益率×95%",
            "fund_type": "指数型",
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 1.00, "unit_nav": 1.00},
                {"date": "2026-08-28", "nav": 1.01, "unit_nav": 1.01},
            ]
        }
        quotes = {"sh000300": _q("sh000300", 1.0)}
        client = FakeClient(
            detail=detail,
            ifund_nav=ifund_nav,
            quotes=quotes,
            etf_linkage="588080",
            etf_change=None,
        )
        out = await estimate("011609", client=client)
        self.assertNotEqual(out["strategy"], "etf_linkage")
        self.assertNotIn("跟踪 ETF 实时价估算", out["disclaimer"])

    async def test_etf_linkage_overrides_qdii(self):
        detail = {
            "name": "广发纳斯达克100ETF联接(QDII)A",
            "benchmark": "纳斯达克100",
            "fund_type": "QDII",
        }
        ifund_nav = {
            "items": [
                {"date": "2026-08-27", "nav": 3.00, "unit_nav": 3.00},
                {"date": "2026-08-28", "nav": 3.01, "unit_nav": 3.01},
            ]
        }
        client = FakeClient(
            detail=detail, ifund_nav=ifund_nav, etf_linkage="159941", etf_change=0.80
        )
        out = await estimate("000834", client=client)
        self.assertEqual(out["strategy"], "etf_linkage")
        self.assertAlmostEqual(out["est_change_pct"], 0.80 * 0.95, places=4)


class EtfSymbolAndQuoteTests(unittest.IsolatedAsyncioTestCase):
    def test_to_etf_qq_symbol_prefix(self):
        self.assertEqual(to_etf_qq_symbol("588080"), "sh588080")
        self.assertEqual(to_etf_qq_symbol("sh588080"), "sh588080")
        self.assertEqual(to_etf_qq_symbol("159915"), "sz159915")
        self.assertEqual(to_etf_qq_symbol("sz159915"), "sz159915")
        self.assertIsNone(to_etf_qq_symbol("000001"))
        self.assertIsNone(to_etf_qq_symbol(""))

    async def test_etf_realtime_change_accepts_latest_trade_date(self):
        """非交易日：行情日期 == 最近交易日 → 接受。"""
        client = FundDataClient()

        async def _quotes(symbols):
            return {
                "sh588080": {
                    "symbol": "sh588080",
                    "last": 1.703,
                    "change_percent": -1.67,
                    "time": "2026-08-28T16:15:00+08:00",
                }
            }

        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value="2026-08-28")), \
             patch.object(client, "realtime_quotes", side_effect=_quotes):
            chg = await client.etf_realtime_change("588080")
        self.assertAlmostEqual(chg, -1.67, places=4)

    async def test_etf_realtime_change_rejects_mismatch_date(self):
        """行情日期 ≠ 最近交易日 → None。"""
        client = FundDataClient()

        async def _quotes(symbols):
            return {
                "sh588080": {
                    "symbol": "sh588080",
                    "last": 1.703,
                    "change_percent": -1.67,
                    "time": "2026-08-29T16:15:00+08:00",
                }
            }

        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value="2026-08-28")), \
             patch.object(client, "realtime_quotes", side_effect=_quotes):
            self.assertIsNone(await client.etf_realtime_change("588080"))

    async def test_etf_realtime_change_fallback_today_when_calendar_missing(self):
        """latest_trade_date 失败时退回「==今天」旧逻辑：周日 + 周五行情 → None。"""
        client = FundDataClient()

        async def _quotes(symbols):
            return {
                "sh588080": {
                    "symbol": "sh588080",
                    "last": 1.703,
                    "change_percent": -1.67,
                    "time": "2026-08-28T16:15:00+08:00",
                }
            }

        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value=None)), \
             patch.object(client, "realtime_quotes", side_effect=_quotes):
            self.assertIsNone(await client.etf_realtime_change("588080"))

    async def test_etf_realtime_change_accepts_same_day(self):
        client = FundDataClient()

        async def _quotes(symbols):
            return {
                "sh588080": {
                    "symbol": "sh588080",
                    "last": 1.703,
                    "change_percent": -1.67,
                    "time": "2026-08-31T15:00:00+08:00",
                }
            }

        with patch("app.fund_estimate._today", return_value=date(2026, 8, 31)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value=None)), \
             patch.object(client, "realtime_quotes", side_effect=_quotes):
            chg = await client.etf_realtime_change("588080")
        self.assertAlmostEqual(chg, -1.67, places=4)


class CacheTests(unittest.TestCase):
    def setUp(self):
        init_db()

    def test_stale_when_missing_or_old(self):
        self.assertTrue(is_est_stale(None))
        old = (datetime.now(timezone.utc) - timedelta(seconds=400)).isoformat()
        self.assertTrue(is_est_stale(old, stale_seconds=180))
        fresh = now_iso()
        self.assertFalse(is_est_stale(fresh, stale_seconds=180))

    def test_estimate_stale_ttl_follows_a_share_sessions(self):
        cn_tz = timezone(timedelta(hours=8))
        self.assertEqual(est_stale_seconds(datetime(2026, 8, 31, 9, 30, tzinfo=cn_tz)), 90)
        self.assertEqual(est_stale_seconds(datetime(2026, 8, 31, 11, 30, tzinfo=cn_tz)), 90)
        self.assertEqual(est_stale_seconds(datetime(2026, 8, 31, 12, 0, tzinfo=cn_tz)), 3600)
        self.assertEqual(est_stale_seconds(datetime(2026, 8, 31, 15, 0, tzinfo=cn_tz)), 90)
        self.assertEqual(est_stale_seconds(datetime(2026, 8, 29, 10, 0, tzinfo=cn_tz)), 3600)
        self.assertEqual(est_stale_seconds(datetime(2026, 10, 1, 10, 0, tzinfo=cn_tz)), 3600)

    def test_upsert_and_read_estimate_cache(self):
        est = {
            "code": "000001",
            "strategy": "equity",
            "nav_prev": 1.3,
            "est_nav": 1.31,
            "est_change_pct": 0.77,
            "est_time": "2026-08-29T14:00:00+08:00",
            "breakdown": {"top10": 0.4},
            "alpha": 0.8,
            "confidence": 0.65,
        }
        upsert_estimate_cache(est)
        row = read_estimate_cache("000001")
        self.assertIsNotNone(row)
        self.assertEqual(row["strategy"], "equity")
        self.assertAlmostEqual(row["est_change_pct"], 0.77)
        self.assertEqual(row["breakdown"]["top10"], 0.4)
        restored = fund_nav._cache_to_estimate(row)
        self.assertEqual(
            restored["policy_version"], get_fund_strategy_policy()["policy_version"]
        )
        self.assertIn("strategy_parameters", restored["policy_snapshot"])
        self.assertEqual(restored["backtest_status"], "not_run")

    def test_three_tables_exist(self):
        with get_conn() as conn:
            names = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        self.assertIn("fund_nav_cache", names)
        self.assertIn("fund_estimate_cache", names)
        self.assertIn("fund_estimate_error", names)
        self.assertIn("gold_close_cache", names)


class RealtimeQuoteCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_realtime_quotes_cache()

    async def test_index_reads_do_not_call_fin_data_when_open_table_misses(self):
        client = FundDataClient(fin_base="http://fin.invalid")

        def reject(*_args, **_kwargs):
            raise AssertionError("fin-data")

        with (
            patch("app.open_cutover.try_read", return_value=None),
            patch("app.fund_estimate._client", side_effect=reject),
        ):
            daily = await client.tushare_index_daily("000001.SH")
            sector = await client.tushare_sw_daily(ts_code="801010.SI")
        self.assertIsNone(daily)
        self.assertIsNone(sector)

    async def test_unmatched_basket_does_not_call_fin_data_realtime(self):
        client = FundDataClient(fin_base="http://fin.test")
        soft = AsyncMock(side_effect=AssertionError("fin-data"))
        with patch("app.fund_estimate._soft_get", new=soft):
            got = await client.realtime_quotes(["sh880001", "sh900901", "sz131810", "a"])
        self.assertEqual(got, {})
        soft.assert_not_awaited()

    async def test_realtime_quotes_cache_uses_sorted_deduplicated_key(self):
        calls = []

        def fake_load(symbols):
            calls.append(list(symbols))
            return [], {"sh600519": {"symbol": "sh600519", "last": "10"}}

        client = FundDataClient(fin_base="http://fin.test")
        with (
            patch("app.quotes.load_watchlist_open_quotes", new=fake_load),
            patch("app.fund_estimate._soft_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
        ):
            first = await client.realtime_quotes(["sh600519", "sh600519"])
            second = await client.realtime_quotes(["sh600519"])

        self.assertEqual(calls, [["sh600519"]])
        self.assertEqual(first["sh600519"]["last"], "10")
        self.assertEqual(second["sh600519"]["last"], "10")
        first["sh600519"]["last"] = "99"
        self.assertEqual(second["sh600519"]["last"], "10")

    async def test_realtime_quotes_open_failure_keeps_last_good_cache(self):
        from app import fund_estimate as fe

        calls = []

        def fake_load(symbols):
            calls.append(list(symbols))
            if len(calls) > 1:
                raise RuntimeError("open down")
            return [], {"sh600519": {"symbol": "sh600519", "last": "10"}}

        client = FundDataClient(fin_base="http://fin.test")
        with (
            patch("app.quotes.load_watchlist_open_quotes", new=fake_load),
            patch("app.fund_estimate._soft_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
            self.assertLogs("app.fund_estimate", level="WARNING") as logs,
        ):
            first = await client.realtime_quotes(["sh600519"])
            stamp, stored = fe._REALTIME_QUOTES_CACHE[("sh600519",)]
            fe._REALTIME_QUOTES_CACHE[("sh600519",)] = (
                stamp - fe.REALTIME_QUOTES_TTL_SECONDS - 1,
                stored,
            )
            second = await client.realtime_quotes(["sh600519"])

        self.assertEqual(first["sh600519"]["last"], "10")
        self.assertEqual(second["sh600519"]["last"], "10")
        self.assertEqual(len(calls), 2)
        self.assertTrue(any("degraded to last good cache" in line for line in logs.output))

    async def test_realtime_quotes_successful_empty_clears_stale_cache(self):
        from app import fund_estimate as fe

        calls = []

        def fake_load(symbols):
            calls.append(list(symbols))
            if len(calls) == 2:
                return [], {}
            return [], {"sh600519": {"symbol": "sh600519", "last": "4" if len(calls) > 1 else "10"}}

        client = FundDataClient(fin_base="http://fin.test")
        with (
            patch("app.quotes.load_watchlist_open_quotes", new=fake_load),
            patch("app.fund_estimate._soft_get", new=AsyncMock(side_effect=AssertionError("fin-data"))),
        ):
            await client.realtime_quotes(["sh600519"])
            stamp, stored = fe._REALTIME_QUOTES_CACHE[("sh600519",)]
            fe._REALTIME_QUOTES_CACHE[("sh600519",)] = (
                stamp - fe.REALTIME_QUOTES_TTL_SECONDS - 1,
                stored,
            )
            empty = await client.realtime_quotes(["sh600519"])
            self.assertEqual(empty, {})
            self.assertNotIn(("sh600519",), fe._REALTIME_QUOTES_CACHE)
            again = await client.realtime_quotes(["sh600519"])
        self.assertEqual(again["sh600519"]["last"], "4")
        self.assertEqual(len(calls), 3)


class ApiStaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "fund_owner", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "fund_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_list_funds_stale_triggers_async_refresh(self):
        groups = self.client.get("/api/watchlist/groups", headers=self.headers)
        self.assertEqual(groups.status_code, 200, groups.text)
        gid = groups.json()["groups"][0]["id"]
        added = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "000001",
                "name": "华夏成长混合",
                "type": "fund",
                "market": "CN",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertIn(added.status_code, (201, 409), added.text)
        stale_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fund_nav_cache "
                "(code, name, nav, nav_date, unit_nav, accum_nav, change, "
                "change_pct, ret_3m, ret_6m, ret_12m, updated_at) "
                "VALUES ('000001', '华夏成长混合', 1.3, '2026-08-28', 1.3, 3.8, "
                "0.01, 0.77, 1.0, 2.0, 3.0, ?)",
                (stale_at,),
            )
        ifund_payload = {
            "name": "华夏成长混合",
            "items": [
                {"date": "2026-08-30", "unit_nav": 1.40, "accum_nav": 4.0},
                {"date": "2026-08-31", "unit_nav": 1.42, "accum_nav": 4.1},
            ],
        }
        detail_payload = {
            "fund_code": "000001",
            "trade_date": "2026-08-31",
            "return_3m": 5.5,
            "return_6m": 6.6,
            "return_1y": 7.7,
        }
        fund_nav.clear_nav_live_cache()
        with patch(
            "app.fund_nav.refresh_fund_rows", new_callable=AsyncMock
        ) as mock_refresh, patch(
            "app.fund_nav.FundDataClient"
        ) as fake_client_cls:
            fake_client_cls.return_value.ifund_nav = AsyncMock(
                return_value=ifund_payload
            )
            fake_client_cls.return_value.ifund_detail = AsyncMock(
                return_value=detail_payload
            )
            res = self.client.get(
                f"/api/watchlist/funds?group_id={gid}", headers=self.headers
            )
            self.assertEqual(res.status_code, 200, res.text)
            data = res.json()
            self.assertTrue(data["stale"])
            found = next(x for x in data["items"] if x["code"] == "000001")
            self.assertAlmostEqual(found["nav"], 1.42)
            self.assertEqual(found["nav_date"], "2026-08-31")
            self.assertAlmostEqual(found["change"], 0.02)
            self.assertAlmostEqual(
                found["change_pct"], (1.42 / 1.40 - 1) * 100, places=4
            )
            # 区间收益直读 iFund fund_details（蛋卷口径），不走 fund_nav_cache 的 1.0
            self.assertAlmostEqual(found["ret_3m"], 5.5)
            self.assertAlmostEqual(found["ret_6m"], 6.6)
            self.assertAlmostEqual(found["ret_12m"], 7.7)
            self.assertTrue(mock_refresh.called)
            self.assertTrue(fake_client_cls.return_value.ifund_nav.called)
            self.assertTrue(fake_client_cls.return_value.ifund_detail.called)

    def test_list_funds_ret_none_when_fund_nav_return_missing(self):
        groups = self.client.get("/api/watchlist/groups", headers=self.headers)
        self.assertEqual(groups.status_code, 200, groups.text)
        gid = groups.json()["groups"][0]["id"]
        added = self.client.post(
            "/api/watchlist",
            json={
                "symbol": "110022",
                "name": "易方达消费行业",
                "type": "fund",
                "market": "CN",
                "exchange": "OF",
                "group_id": gid,
            },
            headers=self.headers,
        )
        self.assertIn(added.status_code, (201, 409), added.text)
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO fund_nav_cache "
                "(code, name, nav, nav_date, unit_nav, accum_nav, change, "
                "change_pct, ret_3m, ret_6m, ret_12m, updated_at) "
                "VALUES ('110022', '易方达消费行业', 3.8, '2026-08-28', 3.8, 3.8, "
                "0.01, 0.26, 9.9, 8.8, 7.7, ?)",
                (datetime.now(timezone.utc).isoformat(),),
            )
        fund_nav.clear_nav_live_cache()
        with patch(
            "app.fund_nav.refresh_fund_rows", new_callable=AsyncMock
        ), patch("app.fund_nav.FundDataClient") as fake_client_cls:
            fake_client_cls.return_value.ifund_nav = AsyncMock(return_value=None)
            # iFund detail 无区间收益字段（蛋卷数据不全）→ ret_* 应为 None
            fake_client_cls.return_value.ifund_detail = AsyncMock(
                return_value={"fund_code": "110022", "trade_date": "2026-08-31"}
            )
            res = self.client.get(
                f"/api/watchlist/funds?group_id={gid}", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        found = next(x for x in res.json()["items"] if x["code"] == "110022")
        # iFund 不可用时回落 fund_nav_cache 当日快照
        self.assertAlmostEqual(found["nav"], 3.8)
        # 区间收益没有蛋卷字段则必须是 None，不能读 cache 里的 9.9
        self.assertIsNone(found["ret_3m"])
        self.assertIsNone(found["ret_6m"])
        self.assertIsNone(found["ret_12m"])


class WatchlistFundsOtcFilterTests(unittest.TestCase):
    """自选基金 tab 只返回场外基金；场内 ETF（exchange=SH/SZ 等）不混入。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "fund_otc_filter", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "fund_otc_filter", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_list_watchlist_funds_excludes_on_exchange_etf(self):
        groups = self.client.get("/api/watchlist/groups", headers=self.headers)
        self.assertEqual(groups.status_code, 200, groups.text)
        gid = groups.json()["groups"][0]["id"]
        with get_conn() as conn:
            uid = conn.execute(
                "SELECT id FROM user WHERE username = ?",
                ("fund_otc_filter",),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) VALUES "
                "(?, 'fund', '588200', '嘉实上证科创板芯片ETF', 'CN', 'SH', ?)",
                (uid, gid),
            )
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) VALUES "
                "(?, 'fund', '005827.OF', '易方达蓝筹精选', 'CN', NULL, ?)",
                (uid, gid),
            )
            conn.execute(
                "INSERT INTO watchlist_item "
                "(user_id, type, symbol, name, market, exchange, group_id) VALUES "
                "(?, 'fund', '000001', '华夏成长混合', 'CN', 'OF', ?)",
                (uid, gid),
            )
        with patch("app.fund_nav.refresh_fund_rows", new_callable=AsyncMock), patch(
            "app.fund_nav.fetch_live_nav_snapshots",
            new=AsyncMock(return_value={}),
        ):
            res = self.client.get(
                f"/api/watchlist/funds?group_id={gid}", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        codes = [x["code"] for x in res.json()["items"]]
        self.assertNotIn("588200", codes)
        self.assertIn("005827", codes)
        self.assertIn("000001", codes)


class AlphaRefactorTests(unittest.TestCase):
    def test_stale_holdings_do_not_shrink_return(self):
        as_of = date(2026, 8, 28)
        holdings = [
            {
                "asset_code": "600519",
                "hold_ratio": 10.0,
                "holding_type": "stock",
                "sw_l1": "食品饮料",
                "ann_date": "20260201",
            }
        ]
        quotes = {
            "sh600519": _q("sh600519", -2.0),
            "sz399997": _q("sz399997", -2.0),
            "sh000300": _q("sh000300", -2.0),
        }
        kwargs = dict(
            name="华夏成长混合",
            benchmark="中证800成长",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.2,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=as_of,
        )
        out = apply_strategy("equity", **kwargs)
        tau = holdings_age_days(holdings, today=as_of)
        self.assertGreater(tau, 180)
        self.assertAlmostEqual(out["alpha"], 1.0)
        # 旧公式会把整项再乘 max(0.4, 1-tau/120)=0.4；新公式收益不整体折减
        self.assertLess(out["est_change_pct"], -1.0)
        self.assertGreater(out["est_change_pct"], -2.1)
        self.assertLess(out["confidence"], 0.5)

    def test_confidence_drops_with_age_not_return(self):
        quotes = {
            "sh600519": _q("sh600519", 1.0),
            "sz399997": _q("sz399997", 1.0),
            "sh000300": _q("sh000300", 1.0),
        }
        fresh = [{
            "asset_code": "600519",
            "hold_ratio": 80.0,
            "holding_type": "stock",
            "sw_l1": "食品饮料",
            "ann_date": "20260820",
        }]
        stale = [{
            "asset_code": "600519",
            "hold_ratio": 80.0,
            "holding_type": "stock",
            "sw_l1": "食品饮料",
            "ann_date": "20260101",
        }]
        common = dict(
            name="华夏成长混合",
            benchmark="",
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
        )
        a = apply_strategy("equity", holdings=fresh, **common)
        b = apply_strategy("equity", holdings=stale, **common)
        self.assertAlmostEqual(a["est_change_pct"], b["est_change_pct"], places=3)
        self.assertGreater(a["confidence"], b["confidence"])

    def test_ann_date_preferred_over_quarter_end(self):
        as_of = date(2026, 8, 28)
        holdings = [{
            "asset_code": "600519",
            "quarter": "2026Q2",
            "ann_date": "20260718",
            "end_date": "20260630",
        }]
        self.assertEqual(holdings_age_days(holdings, today=as_of), 41)

    def test_age_uses_newest_date_across_fields(self):
        as_of = date(2026, 8, 28)
        holdings = [
            {"asset_code": "600519", "ann_date": "20260331", "end_date": "20251231"},
            {"asset_code": "000858", "quarter": "2026Q2"},
        ]
        self.assertEqual(holdings_age_days(holdings, today=as_of), 59)

    def test_unknown_holdings_date_is_none(self):
        self.assertIsNone(holdings_age_days([{"asset_code": "600519"}], today=date(2026, 8, 28)))

    def test_maybe_write_skips_intraday_same_day(self):
        init_db()
        est = {
            "est_change_pct": 1.2,
            "est_time": "2026-08-28T10:30:00+08:00",
        }
        self.assertFalse(
            maybe_write_estimate_error("998877", est, 1.1, "2026-08-28")
        )
        est_close = {
            "est_change_pct": 1.2,
            "est_time": "2026-08-28T15:10:00+08:00",
        }
        self.assertTrue(
            maybe_write_estimate_error("998877", est_close, 1.1, "2026-08-28")
        )


class MergeHoldingsTests(unittest.TestCase):
    def test_ifund_overrides_tushare_ratio_and_industry(self):
        ifund = [{
            "asset_code": "600519",
            "hold_ratio": 8.0,
            "sw_l1": "食品饮料",
            "holding_type": "stock",
        }]
        tushare = [
            {"symbol": "600519.SH", "stk_mkv_ratio": 5.0, "industry": "食品饮料"},
            {"symbol": "000858.SZ", "stk_mkv_ratio": 4.0, "industry_name": "食品饮料"},
        ]
        merged = merge_full_holdings(ifund, tushare, position_stock=80.0)
        by_code = {h["asset_code"]: h for h in merged}
        self.assertAlmostEqual(by_code["600519"]["hold_ratio"], 8.0)
        self.assertEqual(by_code["600519"]["sw_l1"], "食品饮料")
        self.assertIn("000858", by_code)
        self.assertEqual(by_code["000858"]["sw_l1"], "食品饮料")

    def test_merge_keeps_latest_period_only(self):
        tushare = [
            {"symbol": "600519.SH", "stk_mkv_ratio": 80.0, "end_date": "20251231", "ann_date": "20260120"},
            {"symbol": "000858.SZ", "stk_mkv_ratio": 20.0, "end_date": "20251231", "ann_date": "20260120"},
            {"symbol": "600519.SH", "stk_mkv_ratio": 60.0, "end_date": "20260630", "ann_date": "20260721"},
            {"symbol": "000858.SZ", "stk_mkv_ratio": 40.0, "end_date": "20260630", "ann_date": "20260721"},
        ]
        merged = merge_full_holdings([], tushare, position_stock=80.0)
        by_code = {h["asset_code"]: h for h in merged}
        self.assertEqual(len(merged), 2)
        self.assertAlmostEqual(by_code["600519"]["hold_ratio"], 60.0 * 0.8)
        self.assertAlmostEqual(sum(h["hold_ratio"] for h in merged), 80.0)

    def test_merge_prefers_full_book_over_top10_quarter(self):
        tushare = [
            {"symbol": f"{600000 + i}.SH", "stk_mkv_ratio": 4.0, "end_date": "20251231"}
            for i in range(25)
        ] + [
            {"symbol": "600519.SH", "stk_mkv_ratio": 8.0, "end_date": "20260630"},
            {"symbol": "000858.SZ", "stk_mkv_ratio": 5.0, "end_date": "20260630"},
        ]
        merged = merge_full_holdings([], tushare, position_stock=80.0)
        self.assertEqual(len(merged), 25)
        self.assertAlmostEqual(sum(h["hold_ratio"] for h in merged), 80.0)

    def test_rest_uses_industry_not_single_proxy(self):
        holdings = [
            {"asset_code": "600519", "hold_ratio": 8.0, "holding_type": "stock", "sw_l1": "食品饮料"},
            {"asset_code": "000858", "hold_ratio": 20.0, "holding_type": "stock", "sw_l1": "食品饮料"},
            {"asset_code": "300750", "hold_ratio": 20.0, "holding_type": "stock", "sw_l1": "电力设备"},
        ]
        quotes = {
            "sh600519": _q("sh600519", -1.0),
            "sz399997": _q("sz399997", -3.0),
            "sz399808": _q("sz399808", -3.0),
            "sh000300": _q("sh000300", -3.0),
        }
        out = apply_strategy(
            "equity",
            name="华夏成长混合",
            benchmark="沪深300",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
        )
        # 000858/300750 无个股行情，rest 走行业加权 -3%，应明显比单一沪深300(0) 更负
        self.assertLess(out["breakdown"]["industry"], -1.0)
        self.assertLess(out["est_change_pct"], -1.0)


class KappaBiasTests(unittest.TestCase):
    def setUp(self):
        init_db()

    def test_kappa_zero_when_coverage_high(self):
        holdings = [{
            "asset_code": "600519",
            "hold_ratio": 50.0,
            "holding_type": "stock",
            "sw_l1": "食品饮料",
            "ann_date": "20260801",
        }]
        quotes = {
            "sh600519": _q("sh600519", -2.0),
            "sz399997": _q("sz399997", -2.0),
            "sh000300": _q("sh000300", 1.0),
        }
        out = apply_strategy(
            "equity",
            name="华夏成长混合",
            benchmark="沪深300",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
        )
        self.assertAlmostEqual(out["breakdown"]["market_adj"], 0.0, places=4)

    def test_beta_scales_market_adj(self):
        holdings = [{
            "asset_code": "600519",
            "hold_ratio": 10.0,
            "holding_type": "stock",
            "ann_date": "20260801",
        }]
        quotes = {
            "sh600519": _q("sh600519", 0.0),
            "sh000300": _q("sh000300", 2.0),
            "sh000905": _q("sh000905", 0.0),
        }
        common = dict(
            name="测试混合",
            benchmark="中证500",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
        )
        no_beta = apply_strategy("equity", fund_beta=None, **common)
        with_beta = apply_strategy("equity", fund_beta=0.5, **common)
        self.assertNotAlmostEqual(
            no_beta["breakdown"]["market_adj"],
            with_beta["breakdown"]["market_adj"],
        )
        self.assertAlmostEqual(
            with_beta["breakdown"]["market_adj"],
            no_beta["breakdown"]["market_adj"] * 0.5
            if abs(no_beta["breakdown"]["market_adj"]) > 1e-9
            else with_beta["breakdown"]["market_adj"],
            places=4,
        )

    def test_bias_aggregation_and_apply(self):
        for i in range(20):
            day = date(2026, 7, 1) + timedelta(days=i)
            insert_estimate_error("000001", day.isoformat(), 0.2, -0.3)
        stats = load_estimate_error_stats("000001")
        self.assertEqual(stats["bias_n"], 20)
        self.assertAlmostEqual(stats["bias"], 0.5, places=4)
        self.assertAlmostEqual(stats["mae"], 0.5, places=4)
        self.assertAlmostEqual(stats["hit_rate"], 0.0, places=4)
        holdings = [{
            "asset_code": "600519",
            "hold_ratio": 50.0,
            "holding_type": "stock",
            "sw_l1": "食品饮料",
            "ann_date": "20260801",
        }]
        quotes = {
            "sh600519": _q("sh600519", 0.0),
            "sz399997": _q("sz399997", 0.0),
            "sh000300": _q("sh000300", 0.0),
        }
        raw = apply_strategy(
            "equity",
            name="华夏成长混合",
            benchmark="",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
        )
        adj = apply_strategy(
            "equity",
            name="华夏成长混合",
            benchmark="",
            holdings=holdings,
            quotes=quotes,
            position_stock=80.0,
            position_bond=10.0,
            position_cash=10.0,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000001",
            source="ifund",
            as_of=date(2026, 8, 28),
            error_stats=stats,
        )
        self.assertAlmostEqual(adj["bias"], 0.5, places=4)
        self.assertEqual(adj["bias_n"], 20)
        self.assertAlmostEqual(adj["est_change_pct"], raw["est_change_pct"] - 0.5, places=4)
        self.assertLess(adj["confidence"], raw["confidence"])

    def test_error_writer_idempotent(self):
        ok1 = insert_estimate_error("000001", "2026-08-28", -0.32, -1.64)
        ok2 = insert_estimate_error("000001", "2026-08-28", -0.10, -1.64)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT est_pct, actual_pct, err FROM fund_estimate_error "
                "WHERE code='000001' AND date='2026-08-28'"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["est_pct"], -0.32)
        self.assertAlmostEqual(rows[0]["err"], -0.32 - (-1.64))

    def test_regress_beta_from_aligned_series(self):
        nav = []
        idx = []
        nav_v = 1.0
        start = date(2026, 1, 1)
        for i in range(30):
            d = start + timedelta(days=i)
            mkt = 0.5 if i % 2 == 0 else -0.2
            nav_v *= 1.0 + mkt / 100.0
            nav.append({"nav_date": d.isoformat(), "unit_nav": nav_v})
            idx.append({
                "trade_date": d.strftime("%Y%m%d"),
                "pct_chg": mkt,
            })
        beta = regress_fund_beta(nav, idx, min_n=20)
        self.assertIsNotNone(beta)
        self.assertGreater(beta, 0.8)
        self.assertLess(beta, 1.2)


if __name__ == "__main__":
    unittest.main()


class TestAutdNightAnchor(unittest.TestCase):
    """T+D 15:30 收盘锚定：夜盘快照拒绝、收盘缓存复用。"""

    def setUp(self):
        init_db()
        from app.fund_estimate import _TD_CLOSE_CACHE
        _TD_CLOSE_CACHE.clear()
        with get_conn() as conn:
            conn.execute("DELETE FROM gold_close_cache")

    def test_parse_hms(self):
        from app.fund_estimate import _parse_hms
        from datetime import time as dt_time
        self.assertEqual(_parse_hms("02:30:00"), dt_time(2, 30, 0))
        self.assertEqual(_parse_hms("15:30"), dt_time(15, 30))
        self.assertIsNone(_parse_hms(""))
        self.assertIsNone(_parse_hms("xx:yy"))

    async def _autd(self, items, date_str, now_hms=(16, 0)):
        from app.fund_estimate import FundDataClient
        from datetime import date as dt_date
        from datetime import time as dt_time
        from unittest.mock import AsyncMock, patch
        client = FundDataClient()
        # 固定为工作日（2026-08-31 周一），避免非交易日校验干扰锚定测试
        rows = []
        for item in items:
            row = dict(item)
            row["ts_code"] = "AUTD"
            rows.append(row)
        precious = Mock(return_value=(rows, {}))
        with patch("app.fund_estimate._today", return_value=dt_date(2026, 8, 31)), \
             patch("app.fund_estimate._now_time", return_value=dt_time(*now_hms)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value=None)), \
             patch("app.quotes.load_precious_quotes", new=precious):
            got = await client.autd_gold_change()
        precious.assert_called_with(["AUTD"])
        self.assertNotIn("AU9999", str(precious.call_args))
        return got

    def test_night_snapshot_rejected_without_cache(self):
        """夜盘快照（update_time 02:30）+ 无收盘缓存 → None"""
        import asyncio
        from app.fund_estimate import _TD_CLOSE_CACHE
        _TD_CLOSE_CACHE.clear()
        today = "2026-08-31"
        items = [{
            "product_key": "gds_AUTD", "date": today, "update_time": "02:30:00",
            "current_price": 964.55, "last_close": 995.1, "change_percent": None,
        }]
        got = asyncio.run(self._autd(items, today))
        self.assertIsNone(got)
        self.assertEqual(_TD_CLOSE_CACHE, {})

    def test_day_snapshot_accepted_and_cached(self):
        """日盘快照（update_time 15:30，调用时刻 ≥15:30）→ 接受并缓存"""
        import asyncio
        from app.fund_estimate import _TD_CLOSE_CACHE
        _TD_CLOSE_CACHE.clear()
        today = "2026-08-31"
        items = [{
            "product_key": "gds_AUTD", "date": today, "update_time": "15:30:00",
            "current_price": 995.0, "last_close": 995.1, "change_percent": None,
        }]
        got = asyncio.run(self._autd(items, today))
        self.assertIsNotNone(got)  # (995.0/995.1-1)*100 ≈ -0.0101
        self.assertIn(today, _TD_CLOSE_CACHE)
        self.assertAlmostEqual(_TD_CLOSE_CACHE[today], -0.0101, places=2)

    def test_night_snapshot_uses_cache(self):
        """夜盘快照 + 已有收盘缓存 → 用缓存值"""
        import asyncio
        from app.fund_estimate import _TD_CLOSE_CACHE
        _TD_CLOSE_CACHE.clear()
        today = "2026-08-31"
        _TD_CLOSE_CACHE[today] = -0.0101
        items = [{
            "product_key": "gds_AUTD", "date": today, "update_time": "22:15:00",
            "current_price": 1002.0, "last_close": 995.1, "change_percent": 0.69,
        }]
        got = asyncio.run(self._autd(items, today))
        self.assertEqual(got, -0.0101)  # 不用夜盘 0.69


class LatestTradeDateGoldTests(unittest.IsolatedAsyncioTestCase):
    """黄金：最近交易日口径 + gold_close_cache 读写。"""

    def setUp(self):
        init_db()

    async def test_sge_accepts_latest_trade_date(self):
        client = FundDataClient()
        raw = [{"ts_code": "AU9999", "date": "2026-08-28", "change_percent": "0.42", "stale": False}]
        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value="2026-08-28")), \
             patch("app.quotes.load_precious_quotes", return_value=(raw, {})):
            got = await client.sge_gold_change()
        self.assertAlmostEqual(got, 0.42, places=4)
        self.assertAlmostEqual(read_gold_close_cache("AU9999", "2026-08-28"), 0.42, places=4)

    async def test_sge_mismatch_reads_cache(self):
        upsert_gold_close_cache("AU9999", "2026-08-28", 0.55)
        client = FundDataClient()
        raw = [{"ts_code": "AU9999", "date": "2026-08-29", "change_percent": "9.99", "stale": False}]
        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value="2026-08-28")), \
             patch("app.quotes.load_precious_quotes", return_value=(raw, {})):
            got = await client.sge_gold_change()
        self.assertAlmostEqual(got, 0.55, places=4)

    async def test_sge_fallback_today_when_calendar_missing(self):
        client = FundDataClient()
        raw = [{"ts_code": "AU9999", "date": "2026-08-28", "change_percent": "0.42", "stale": False}]
        with patch("app.fund_estimate._today", return_value=date(2026, 8, 30)), \
             patch.object(client, "latest_trade_date", AsyncMock(return_value=None)), \
             patch("app.quotes.load_precious_quotes", return_value=(raw, {})):
            self.assertIsNone(await client.sge_gold_change())

    def test_gold_close_cache_upsert_keeps_history(self):
        upsert_gold_close_cache("AU9999", "2026-08-27", 0.10)
        upsert_gold_close_cache("AU9999", "2026-08-28", 0.20)
        upsert_gold_close_cache("AU9999", "2026-08-28", 0.21)
        self.assertAlmostEqual(read_gold_close_cache("AU9999", "2026-08-27"), 0.10, places=4)
        self.assertAlmostEqual(read_gold_close_cache("AU9999", "2026-08-28"), 0.21, places=4)
        self.assertIsNone(read_gold_close_cache("AU9999", "2026-08-29"))


class FundStrategyPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = get_fund_strategy_policy(force=True)

    def test_partial_policy_falls_back_with_warning_and_validates(self):
        override = {
            "schema_version": 1,
            "policy_version": "test-partial.v1",
            "fund_strategy_policy": {
                "strategies": {"passive": {"stock_weight": {"feeder": 0.5}}}
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(override), encoding="utf-8")
            with self.assertLogs("app.fund_strategy_policy", level="WARNING"):
                loaded = load_fund_strategy_policy(path)
        self.assertEqual(loaded["policy_version"], "test-partial.v1")
        self.assertEqual(
            loaded["fund_strategy_policy"]["strategies"]["passive"]["stock_weight"][
                "feeder"
            ],
            0.5,
        )
        self.assertEqual(
            loaded["fund_strategy_policy"]["strategies"]["enhanced"]["theta"],
            0.7,
        )

    def test_policy_rejects_unknown_fields(self):
        override = {"schema_version": 1, "policy_version": "invalid.v1", "typo": 1}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(override), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown fund strategy policy"):
                load_fund_strategy_policy(path)

    def test_strategy_override_changes_estimate_and_snapshots_version(self):
        default = apply_strategy(
            "passive",
            name="华夏沪深300ETF联接A",
            benchmark="沪深300",
            holdings=[],
            quotes={"sh000300": _q("sh000300", 1.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000051",
            source="ifund",
            as_of=date(2026, 8, 28),
            policy=self.policy,
        )
        override = copy.deepcopy(self.policy)
        override["policy_version"] = "strategy-override.v1"
        override["fund_strategy_policy"]["strategies"]["passive"]["stock_weight"][
            "feeder"
        ] = 0.5
        changed = apply_strategy(
            "passive",
            name="华夏沪深300ETF联接A",
            benchmark="沪深300",
            holdings=[],
            quotes={"sh000300": _q("sh000300", 1.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000051",
            source="ifund",
            as_of=date(2026, 8, 28),
            policy=override,
        )
        self.assertAlmostEqual(default["est_change_pct"], 0.92)
        self.assertAlmostEqual(changed["est_change_pct"], 0.5)
        self.assertEqual(changed["policy_version"], "strategy-override.v1")
        self.assertEqual(changed["policy_snapshot"]["strategy"], "passive")
        self.assertEqual(changed["backtest_status"], "not_run")

    def test_classification_threshold_and_priority_are_configurable(self):
        self.assertEqual(
            classify_strategy(name="未分类产品", position_stock=50.0, policy=self.policy),
            "equity",
        )
        override = copy.deepcopy(self.policy)
        override["classification_rules"]["thresholds"][
            "equity_stock_min_pct"
        ] = 70.0
        self.assertEqual(
            classify_strategy(name="未分类产品", position_stock=50.0, policy=override),
            "none",
        )
        priority = override["classification_rules"]["priority"]
        priority.remove("passive_index")
        priority.insert(0, "passive_index")
        self.assertEqual(classify_strategy(name="黄金指数", policy=override), "passive")

    def test_parse_index_symbol_maps_csi_oil_gas_industry_to_etf_proxy(self):
        self.assertEqual(
            parse_index_symbol("中证油气产业指数收益率*95%+银行活期存款利率(税后)*5%"),
            "sh561360",
        )

    def test_parse_index_symbol_maps_csi_hsg_gold_industry_to_etf_proxy(self):
        self.assertEqual(
            parse_index_symbol(
                "中证沪深港黄金产业股票指数收益率×95%+银行活期存款利率(税后)×5%"
            ),
            "sz159562",
        )

    def test_benchmark_override_changes_estimate_and_unmatched_is_gap(self):
        missing = apply_strategy(
            "passive",
            name="未知被动产品",
            benchmark="自定义基准",
            holdings=[],
            quotes={"sh000300": _q("sh000300", 9.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000051",
            source="ifund",
            policy=self.policy,
        )
        self.assertIsNone(missing["est_change_pct"])
        self.assertEqual(missing["error"], "跟踪指数行情不可用")
        override = copy.deepcopy(self.policy)
        override["benchmark_proxy_registry"]["aliases"] = [
            {"keywords": ["自定义基准"], "symbol": "custom001"}
        ]
        changed = apply_strategy(
            "passive",
            name="未知被动产品",
            benchmark="自定义基准",
            holdings=[],
            quotes={"custom001": _q("custom001", 2.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000051",
            source="ifund",
            policy=override,
        )
        self.assertAlmostEqual(changed["est_change_pct"], 1.99)

    def test_statistical_override_changes_bias_correction(self):
        kwargs = {
            "name": "主动股票",
            "benchmark": "",
            "holdings": [
                {
                    "asset_code": "600519",
                    "hold_ratio": 80.0,
                    "holding_type": "stock",
                }
            ],
            "quotes": {"sh600519": _q("sh600519", 1.0)},
            "position_stock": 80.0,
            "position_bond": 10.0,
            "position_cash": 10.0,
            "nav_prev": 1.0,
            "nav_date": "2026-08-28",
            "code": "000001",
            "source": "ifund",
            "error_stats": {"bias": 0.5, "bias_n": 1, "mae": 0.5, "hit_rate": 1.0},
            "as_of": date(2026, 8, 28),
        }
        default = apply_strategy("equity", policy=self.policy, **kwargs)
        override = copy.deepcopy(self.policy)
        override["statistical_policy"]["bias_apply_min_samples"] = 1
        changed = apply_strategy("equity", policy=override, **kwargs)
        self.assertAlmostEqual(changed["est_change_pct"], default["est_change_pct"] - 0.5)

    def test_calendar_and_underlying_asset_overrides_are_effective(self):
        local_tz = timezone(timedelta(hours=8))
        now = datetime(2026, 8, 28, 10, 0, tzinfo=local_tz)
        self.assertEqual(est_stale_seconds(now, policy=self.policy), 90)
        calendar_override = copy.deepcopy(self.policy)
        calendar_override["trading_calendar"]["estimate_cache_ttl_seconds"][
            "in_session"
        ] = 17
        self.assertEqual(est_stale_seconds(now, policy=calendar_override), 17)

        default = apply_strategy(
            "bond",
            name="普通债券",
            benchmark="",
            holdings=[],
            quotes={"sh000012": _q("sh000012", 1.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000000",
            source="ifund",
            as_of=date(2026, 8, 28),
            policy=self.policy,
        )
        asset_override = copy.deepcopy(self.policy)
        asset_override["underlying_assets"]["bond_index"] = "custom-bond"
        changed = apply_strategy(
            "bond",
            name="普通债券",
            benchmark="",
            holdings=[],
            quotes={"custom-bond": _q("custom-bond", 2.0)},
            position_stock=None,
            position_bond=None,
            position_cash=None,
            nav_prev=1.0,
            nav_date="2026-08-28",
            code="000000",
            source="ifund",
            as_of=date(2026, 8, 28),
            policy=asset_override,
        )
        self.assertAlmostEqual(default["est_change_pct"], 0.95)
        self.assertAlmostEqual(changed["est_change_pct"], 1.9)
        self.assertEqual(changed["data_as_of"], "2026-08-28")
        self.assertEqual(changed["calendar_status"], "degraded_static_calendar")
