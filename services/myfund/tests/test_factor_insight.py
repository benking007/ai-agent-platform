"""Programmatic factor interpretation and local fallback tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_tools
from app.factor_catalog import (
    detect_factor_intent,
    extract_factor_mentions,
    inject_factor_tool_hint,
    is_explicit_factor_lookup,
)
from fastapi import HTTPException

from app.factor_insight import (
    _payload_error_fields,
    build_factor_insight,
    explicit_local_factor_error,
    format_data_date_display,
    interpret_signal,
    is_precious_dated_request_miss,
    precious_metal_factors_path,
    resolve_factor_value_dates,
    window_factor_unavailable_error,
)


class FactorInsightTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_fin_data_shape_keeps_target_values_and_percentiles(self):
        samples = {
            "pegh5": {
                "count": 3042,
                "factor_value": 0.200197238658777,
                "pct_rank": 0.199934,
            },
            "earnings_to_price": {
                "count": 5515,
                "factor_value": 0.04898,
                "pct_rank": 0.843852,
            },
        }

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            sample = samples[params["factor_name"]]
            row = {
                "factor_name": params["factor_name"],
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": sample["factor_value"],
            }
            if params.get("with_pct"):
                row["pct_rank"] = sample["pct_rank"]
            return {
                "source": "TS",
                "cached": False,
                "as_of": "20260904",
                "count": sample["count"] if params.get("with_pct") else 1,
                "items": [row],
            }

        result = await build_factor_insight(
            "600519.SH",
            ["pegh5", "earnings_to_price"],
            fetcher=fetch,
            trade_date="20260904",
        )

        peg, ep = result["insights"]
        self.assertEqual(peg["current"], 0.200197)
        self.assertEqual(peg["pct_rank_market"], 0.199934)
        self.assertEqual(peg["market_sample_size"], 3042)
        self.assertEqual(ep["current"], 0.04898)
        self.assertEqual(ep["pct_rank_market"], 0.843852)
        self.assertEqual(ep["market_sample_size"], 5515)
        self.assertEqual(result["gaps"], [])
        self.assertEqual(peg["readiness"], "active")
        self.assertEqual(ep["readiness"], "active")
        self.assertEqual(set(peg["read_guide"]), {"rule", "reading", "caveat"})
        self.assertIn("分位", ep["read_guide"]["reading"])

    async def test_market_table_is_reduced_to_target_and_rules_are_applied(self):
        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            factor = params["factor_name"]
            if params.get("with_pct"):
                rows = [
                    {
                        "factor_name": factor,
                        "ts_code": f"{index:06d}.SZ",
                        "trade_date": "20260904",
                        "factor_value": 0.01,
                        "pct_rank": 0.1,
                        "secret_raw_column": "MUST_NOT_LEAK",
                    }
                    for index in range(500)
                ]
                target_value = 0.08 if factor == "earnings_to_price" else 75.0
                target_pct = 0.83 if factor == "earnings_to_price" else 0.9
                rows.append(
                    {
                        "factor_name": factor,
                        "ts_code": "600519.SH",
                        "trade_date": "20260904",
                        "factor_value": target_value,
                        "pct_rank": target_pct,
                        "secret_raw_column": "MUST_NOT_LEAK",
                    }
                )
                return {"count": len(rows), "as_of": "20260904", "items": rows}
            base = 0.04 if factor == "earnings_to_price" else 55.0
            return {
                "items": [
                    {
                        "factor_name": factor,
                        "ts_code": "600519.SH",
                        "trade_date": f"202608{20 + index:02d}",
                        "factor_value": base
                        + index * (0.004 if factor == "earnings_to_price" else 2),
                        "another_raw_field": "MUST_NOT_LEAK",
                    }
                    for index in range(12)
                ]
            }

        result = await build_factor_insight(
            "600519.SH",
            ["#EP因子", "#RSI"],
            fetcher=fetch,
            trade_date="20260904",
        )
        self.assertEqual(result["schema"], "factor_insight/v1")
        self.assertEqual(result["factor_count"], 2)
        self.assertIn("未向 Agent 返回原始长表", result["data_policy"])
        self.assertNotIn("MUST_NOT_LEAK", json.dumps(result, ensure_ascii=False))
        ep, rsi = result["insights"]
        self.assertEqual(ep["signal"], "估值便宜(市场前20%)")
        self.assertEqual(rsi["signal"], "超买")
        self.assertEqual(ep["trend"], "上行")
        self.assertEqual(len(ep["series"]), 10)
        self.assertEqual(ep["market_sample_size"], 501)
        self.assertEqual(ep["basis"], "值=0.08；市场分位=83%")
        self.assertIsNone(ep["pct_rank_industry"])
        self.assertIn("价值", result["group_summary"])
        self.assertIn("趋势", result["group_summary"])

    async def test_missing_requested_date_retries_latest_history_snapshot(self):
        calls = []

        async def fetch(_path, params):
            calls.append(dict(params))
            if params.get("ts_code"):
                return {
                    "items": [
                        {
                            "factor_name": "return_252d",
                            "ts_code": "600519.SH",
                            "trade_date": "20260904",
                            "factor_value": 0.12,
                        }
                    ]
                }
            if params["trade_date"] == "20260907":
                return {"count": 0, "items": []}
            return {
                "count": 3000,
                "as_of": "20260904",
                "items": [
                    {
                        "factor_name": "return_252d",
                        "ts_code": "600519.SH",
                        "trade_date": "20260904",
                        "factor_value": 0.12,
                        "pct_rank": 0.7,
                    }
                ],
            }

        result = await build_factor_insight(
            "600519", ["return_252d"], fetcher=fetch, trade_date="20260907"
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "tushare")
        self.assertEqual(insight["as_of"], "2026-09-04")
        self.assertEqual(insight["data_date"], "20260904")
        self.assertEqual(insight["requested_date"], "20260907")
        self.assertIn("数据日期：20260904", insight["date_note"])
        self.assertIn("已从请求日 20260907 回退", insight["date_note"])
        self.assertIn("数据日期：20260904", result["material_text"])
        self.assertIn("已从请求日 20260907 回退", result["material_text"])
        self.assertTrue(any(call.get("trade_date") == "20260904" for call in calls))

    async def test_local_peg_fallback_is_marked_and_method_difference_is_explicit(self):
        async def fetch(path, params):
            if path == "/api/v1/tushare/factor/value":
                raise RuntimeError("tushare_rate_limit")
            if path.endswith("/daily-basic"):
                return {
                    "items": [
                        {"trade_date": "20260904", "pe": 25.0, "turnover_rate": 1.2}
                    ]
                }
            if path.endswith("/fina/indicator"):
                return {"items": [{"end_date": "20260630", "netprofit_yoy": 20.0}]}
            raise AssertionError((path, params))

        result = await build_factor_insight(
            "600519.SH", ["peg_252d"], fetcher=fetch, trade_date="20260904"
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "local")
        self.assertTrue(insight["degraded"])
        self.assertEqual(insight["current"], 1.25)
        self.assertTrue(insight["fallback"]["same_metric_not_same_method"])
        self.assertIn("不同", insight["note"])
        self.assertIn("source=local", result["material_text"])

    async def test_rsi_gap_does_not_substitute_another_period(self):
        async def fetch(path, _params):
            if path == "/api/v1/tushare/factor/value":
                raise RuntimeError("upstream unavailable")
            if path.endswith("/quote/factor"):
                return {
                    "items": [{"trade_date": "20260904", "rsi_6": 80, "rsi_24": 50}]
                }
            raise AssertionError(path)

        result = await build_factor_insight(
            "600519.SH", ["rsi"], fetcher=fetch, trade_date="20260904"
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "unavailable")
        self.assertIn("LOCAL_NOT_CONNECTED", insight["flags"])
        self.assertIn("需 Tushare", result["gaps"][0]["reason"])
        self.assertEqual(insight["readiness"], "unavailable")
        self.assertIn("无法形成判读", insight["read_guide"]["reading"])

    async def test_local_kline_fallback_computes_factors_once_without_filling(self):
        factor_pro_calls = 0
        first_date = date(2026, 1, 1)

        async def fetch(path, _params):
            nonlocal factor_pro_calls
            if path == "/api/v1/tushare/factor/value":
                raise RuntimeError("factor service unavailable")
            if path.endswith("/quote/factor-pro"):
                factor_pro_calls += 1
                return {
                    "items": [
                        {
                            "trade_date": (first_date + timedelta(days=index)).strftime(
                                "%Y%m%d"
                            ),
                            "close_qfq": 100 + index + (index % 3) * 0.2,
                        }
                        for index in range(80)
                    ]
                }
            raise AssertionError(path)

        result = await build_factor_insight(
            "600519.SH",
            ["return_63d", "return_std_21d", "sharpe_60d"],
            fetcher=fetch,
            trade_date="20260904",
        )
        self.assertEqual(factor_pro_calls, 1)
        self.assertTrue(all(item["source"] == "local" for item in result["insights"]))
        self.assertTrue(all(item["current"] is not None for item in result["insights"]))
        self.assertTrue(all(len(item["series"]) <= 10 for item in result["insights"]))
        self.assertNotIn("DATA_GAP", result["insights"][0]["flags"])

    async def test_local_primary_factors_use_factor_value(self):
        first_date = date(2026, 8, 20)
        calls = []
        latest = {
            "moneyflow_net": 500.0,
            "margin_balance": 17_034_742_324.0,
            "chip_winner_rate": 43.12,
            "holder_number": 296_404.0,
            "analyst_consensus": 9_500_000.0,
            "pledge_ratio": 0.04,
        }
        as_of = {
            "moneyflow_net": "20260904",
            "margin_balance": "20260904",
            "chip_winner_rate": "20260904",
            "holder_number": "20260815",
            "analyst_consensus": "20260903",
            "pledge_ratio": "20260904",
        }
        market_unsupported = {
            "chip_winner_rate",
            "holder_number",
            "analyst_consensus",
        }

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            calls.append((path, dict(params)))
            factor = params["factor_name"]
            if params.get("ts_code"):
                start = first_date
                items = []
                for index in range(16):
                    trade_date = (start + timedelta(days=index)).strftime("%Y%m%d")
                    if factor == "moneyflow_net":
                        value = -1000 + index * 100
                    elif factor == "holder_number":
                        trade_date = "20260425" if index == 0 else "20260815"
                        value = 243_159 if index == 0 else 296_404
                    elif factor == "analyst_consensus":
                        trade_date = "20260901" if index < 8 else "20260903"
                        value = 8_000_000 if index < 8 else 9_500_000
                    else:
                        value = latest[factor]
                        trade_date = as_of[factor] if index == 15 else "20260903"
                    items.append(
                        {
                            "factor_name": factor,
                            "ts_code": "600519.SH",
                            "trade_date": trade_date,
                            "factor_value": value,
                            "raw_secret": "MUST_NOT_LEAK",
                        }
                    )
                return {"count": len(items), "items": items}
            if factor in market_unsupported:
                return {
                    "error": "local_factor_market_unsupported",
                    "code": "local_factor_market_unsupported",
                    "message": "cyq_perf 要求 ts_code，无法做全市场查询",
                }
            return {
                "count": 2,
                "as_of": as_of[factor],
                "items": [
                    {
                        "factor_name": factor,
                        "ts_code": "600519.SH",
                        "trade_date": as_of[factor],
                        "factor_value": latest[factor],
                    }
                ],
            }

        result = await build_factor_insight(
            "600519.SH",
            [
                "moneyflow_net",
                "margin_balance",
                "chip_winner_rate",
                "holder_number",
                "analyst_consensus",
                "pledge_ratio",
            ],
            fetcher=fetch,
            trade_date="20260904",
        )

        insights = {item["factor_key"]: item for item in result["insights"]}
        self.assertTrue(calls)
        self.assertTrue(
            all(path == "/api/v1/tushare/factor/value" for path, _params in calls)
        )
        self.assertTrue(all("with_pct" not in params for _path, params in calls))
        self.assertTrue(all(item["source"] == "tushare" for item in insights.values()))
        self.assertTrue(all(not item["degraded"] for item in insights.values()))
        self.assertTrue(all(len(item["series"]) <= 10 for item in insights.values()))
        self.assertTrue(
            all(item["pct_rank_market"] is None for item in insights.values())
        )
        self.assertTrue(
            all(
                "仅展示原始值" in (item.get("pct_rank_market_note") or "")
                for item in insights.values()
            )
        )
        self.assertEqual(insights["moneyflow_net"]["current"], 500.0)
        self.assertEqual(insights["margin_balance"]["current"], 17_034_742_324.0)
        self.assertEqual(insights["chip_winner_rate"]["current"], 43.12)
        self.assertEqual(insights["holder_number"]["current"], 296_404.0)
        self.assertEqual(insights["holder_number"]["as_of"], "2026-08-15")
        self.assertEqual(insights["analyst_consensus"]["current"], 9_500_000.0)
        self.assertEqual(insights["analyst_consensus"]["as_of"], "2026-09-03")
        self.assertEqual(insights["pledge_ratio"]["current"], 0.04)
        self.assertNotIn("MUST_NOT_LEAK", json.dumps(result, ensure_ascii=False))

    async def test_local_factor_market_unsupported_is_passed_through(self):
        async def fetch(path, _params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            return {
                "error": "local_factor_market_unsupported",
                "code": "local_factor_market_unsupported",
                "message": "cyq_perf 要求 ts_code，无法做全市场查询",
            }

        result = await build_factor_insight(
            "600519.SH",
            ["chip_winner_rate"],
            fetcher=fetch,
            trade_date="20260908",
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "unavailable")
        self.assertEqual(
            insight["local_error"], "cyq_perf 要求 ts_code，无法做全市场查询"
        )
        self.assertIn("LOCAL_FACTOR_UNSUPPORTED", insight["flags"])
        self.assertEqual(result["gaps"][0]["reason"], insight["local_error"])
        self.assertNotIn("该因子本地计算暂不可用", insight["local_error"])

    async def test_local_factor_pct_unsupported_is_passed_through(self):
        async def fetch(path, _params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            return {
                "error": "local_factor_pct_unsupported",
                "code": "local_factor_pct_unsupported",
                "message": "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值",
            }

        result = await build_factor_insight(
            "600519.SH",
            ["moneyflow_net"],
            fetcher=fetch,
            trade_date="20260908",
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "unavailable")
        self.assertEqual(
            insight["local_error"],
            "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值",
        )
        self.assertIn("LOCAL_FACTOR_UNSUPPORTED", insight["flags"])
        self.assertEqual(result["gaps"][0]["reason"], insight["local_error"])

    async def test_local_factor_empty_sample_is_explicit(self):
        async def fetch(path, _params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            return {"items": []}

        result = await build_factor_insight(
            "600519.SH",
            ["chip_winner_rate"],
            fetcher=fetch,
            trade_date="20260908",
        )
        insight = result["insights"][0]
        self.assertEqual(insight["source"], "unavailable")
        self.assertIn("DATA_GAP", insight["flags"])
        self.assertIn("缺值", insight["local_error"])

    async def test_unknown_factor_and_six_factor_limit_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "未知"):
            await build_factor_insight("600519", ["not-real"], fetcher=AsyncMock())
        with self.assertRaisesRegex(ValueError, "最多 6"):
            await build_factor_insight(
                "600519",
                ["earnings_to_price"] * 7,
                fetcher=AsyncMock(),
            )

    def test_signal_threshold_boundaries(self):
        self.assertEqual(interpret_signal("rsi", 71, 0.9, source="tushare")[0], "超买")
        self.assertEqual(interpret_signal("rsi", 29, 0.1, source="tushare")[0], "超卖")
        self.assertEqual(
            interpret_signal("return_252d", -0.01, 0.4, source="tushare")[0],
            "趋势偏弱",
        )
        self.assertEqual(
            interpret_signal("pegh5", 1.24, 0.83, source="tushare")[0],
            "成长性价比偏低",
        )

    def test_unconfigured_factor_does_not_pretend_neutral(self):
        signal, conclusion = interpret_signal("pro_rsi_6", 90, None, source="tushare")
        self.assertEqual(signal, "未配置解释")
        self.assertIn("仅提供数值，未配置解释规则", conclusion)
        self.assertIn("pro_rsi_6", conclusion)
        self.assertNotEqual(signal, "中性")
        self.assertNotIn("未触发该因子的极端阈值", conclusion)

    def test_payload_error_fields_unpacks_nested_detail(self):
        code, message = _payload_error_fields(
            {
                "detail": {
                    "error": "local_factor_pct_unsupported",
                    "message": "原始说明",
                }
            }
        )
        self.assertEqual(code, "local_factor_pct_unsupported")
        self.assertEqual(message, "原始说明")

    def test_event_factor_unsupported_is_non_retryable(self):
        mapped = explicit_local_factor_error(
            {
                "error": "event_factor_market_unsupported",
                "message": "flow_chip_conc 要求 ts_code，无法做全市场查询",
            }
        )
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped["code"], "event_factor_market_unsupported")
        self.assertIn("无法做全市场查询", mapped["message"])
        self.assertNotIn("稍后重试", mapped["message"])

    def test_window_factor_unavailable_is_extracted_from_payload_and_http(self):
        raw = {
            "error": "window_factor_unavailable",
            "message": "该交易日窗口因子未预热",
        }
        payload = window_factor_unavailable_error(raw)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["code"], "window_factor_unavailable")
        self.assertIn("未预热", payload["message"])
        self.assertIsNone(explicit_local_factor_error(raw))
        wrapped = window_factor_unavailable_error(
            HTTPException(
                status_code=503,
                detail={
                    "error_code": "window_factor_unavailable",
                    "message": "该交易日窗口因子未预热",
                    "upstream_status": 503,
                },
            )
        )
        self.assertIsNotNone(wrapped)
        self.assertEqual(wrapped["code"], "window_factor_unavailable")
        self.assertIsNone(
            window_factor_unavailable_error(
                HTTPException(status_code=503, detail="upstream fault")
            )
        )

    async def test_window_is_echoed_when_provided(self):
        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            return {
                "as_of": "20260904",
                "items": [
                    {
                        "factor_name": params["factor_name"],
                        "ts_code": "600519.SH",
                        "trade_date": "20260904",
                        "factor_value": 55,
                    }
                ],
            }

        result = await build_factor_insight(
            "600519.SH",
            ["rsi"],
            fetcher=fetch,
            trade_date="20260904",
            window=14,
        )
        self.assertEqual(result["window"], 14)
        self.assertEqual(result["insights"][0]["window"], 14)

    async def test_market_factor_allows_empty_ts_code(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            self.assertEqual(path, "/api/v1/tushare/factor/value")
            self.assertNotIn("with_pct", params)
            self.assertNotIn("ts_code", params)
            return {
                "as_of": "20260911",
                "items": [
                    {
                        "factor_name": "mkt_limit_up_cnt",
                        "ts_code": "",
                        "trade_date": "20260911",
                        "factor_value": 1,
                    }
                ],
            }

        result = await build_factor_insight(
            "",
            ["mkt_limit_up_cnt"],
            fetcher=fetch,
            trade_date="20260911",
        )
        self.assertEqual(calls[0][1]["factor_name"], "mkt_limit_up_cnt")
        self.assertEqual(result["ts_code"], "")
        self.assertEqual(result["insights"][0]["current"], 1.0)
        self.assertEqual(result["insights"][0]["source"], "market")
        self.assertNotIn("未能确定标的代码", result.get("material_text") or "")

    async def test_gold_factor_uses_composite_endpoint(self):
        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/composite/gold-factors")
            self.assertEqual(params.get("factor"), "gold_etf_entry")
            return {
                "success": True,
                "as_of": "2026-09-11",
                "items": [
                    {
                        "key": "gold_etf_entry",
                        "value": 0.42,
                        "percentile": 0.61,
                        "as_of": "2026-09-11",
                        "note": "进场",
                    }
                ],
            }

        result = await build_factor_insight(
            "",
            ["gold_etf_entry"],
            fetcher=fetch,
            trade_date="20260911",
            window="daily",
        )
        insight = result["insights"][0]
        self.assertEqual(result["ts_code"], "")
        self.assertEqual(result["window"], "daily")
        self.assertEqual(insight["current"], 0.42)
        self.assertEqual(insight["source"], "gold")
        self.assertEqual(insight["scope"], "market")
        self.assertFalse(insight["degraded"])

    async def test_gold_factor_dated_404_retries_latest_and_annotates(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            if params.get("date"):
                raise HTTPException(status_code=404, detail="无该日因子数据")
            self.assertEqual(path, "/api/v1/composite/gold-factors")
            return {
                "success": True,
                "as_of": "2026-09-11",
                "items": [
                    {
                        "key": "gold_etf_entry",
                        "value": 0.42,
                        "percentile": 0.61,
                        "as_of": "2026-09-11",
                        "note": "进场",
                    }
                ],
            }

        result = await build_factor_insight(
            "",
            ["gold_etf_entry"],
            fetcher=fetch,
            trade_date="20260914",
        )
        insight = result["insights"][0]
        self.assertEqual(
            [params.get("date") for _path, params in calls],
            ["20260914", None],
        )
        self.assertEqual(insight["current"], 0.42)
        self.assertEqual(insight["source"], "gold")
        self.assertFalse(insight["degraded"])
        self.assertEqual(insight["data_date"], "20260911")
        self.assertEqual(insight["requested_date"], "20260914")
        self.assertIn("数据截至 2026-09-11", insight["date_note"])
        self.assertIn("已从请求日 20260914 回退", insight["date_note"])
        self.assertIn("数据截至 2026-09-11", result["material_text"])

    async def test_silver_factor_empty_dated_payload_retries_latest(self):
        calls: list[dict] = []

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/composite/silver-factors")
            calls.append(dict(params))
            if params.get("date"):
                return {"success": True, "items": []}
            return {
                "success": True,
                "as_of": "2026-09-10",
                "items": [
                    {
                        "key": "silver_etf_flow",
                        "value": 1.25,
                        "as_of": "2026-09-10",
                    }
                ],
            }

        result = await build_factor_insight(
            "",
            ["silver_etf_flow"],
            fetcher=fetch,
            trade_date="20260914",
        )
        insight = result["insights"][0]
        self.assertEqual([params.get("date") for params in calls], ["20260914", None])
        self.assertEqual(insight["current"], 1.25)
        self.assertEqual(insight["source"], "silver")
        self.assertIn("数据截至 2026-09-10", result["material_text"])

    async def test_gold_factor_dated_and_latest_both_fail_degrades(self):
        calls: list[dict] = []

        async def fetch(path, params):
            self.assertEqual(path, "/api/v1/composite/gold-factors")
            calls.append(dict(params))
            raise HTTPException(status_code=404, detail="无该日因子数据")

        result = await build_factor_insight(
            "",
            ["gold_etf_entry"],
            fetcher=fetch,
            trade_date="20260914",
        )
        insight = result["insights"][0]
        self.assertEqual([params.get("date") for params in calls], ["20260914", None])
        self.assertEqual(insight["source"], "unavailable")
        self.assertTrue(result["gaps"])
        self.assertIn("DATA_GAP", insight["flags"])
        self.assertIn("404", str(insight.get("local_error") or ""))

    async def test_security_factor_404_does_not_retry_metal_latest(self):
        calls: list[tuple[str, dict]] = []

        async def fetch(path, params):
            calls.append((path, dict(params)))
            raise HTTPException(status_code=404, detail="无该日因子数据")

        result = await build_factor_insight(
            "600519.SH",
            ["rsi"],
            fetcher=fetch,
            trade_date="20260914",
        )
        metal = [
            path
            for path, _params in calls
            if path.endswith("/gold-factors") or path.endswith("/silver-factors")
        ]
        self.assertEqual(metal, [])
        snapshots = [
            params
            for path, params in calls
            if path.endswith("/factor/value") and params.get("with_pct")
        ]
        self.assertTrue(snapshots)
        for params in snapshots:
            self.assertEqual(params.get("trade_date"), "20260914")
        insight = result["insights"][0]
        self.assertNotEqual(insight["source"], "gold")
        self.assertNotIn("数据截至", result.get("material_text") or "")

    def test_precious_date_miss_helper_and_path(self):
        self.assertTrue(precious_metal_factors_path("/api/v1/composite/gold-factors"))
        self.assertTrue(precious_metal_factors_path("/api/v1/composite/silver-factors/"))
        self.assertFalse(precious_metal_factors_path("/api/v1/tushare/factor/value"))
        self.assertTrue(
            is_precious_dated_request_miss(
                error="404: 无该日因子数据", factor_key="gold_etf_entry"
            )
        )
        self.assertFalse(
            is_precious_dated_request_miss(error="timeout", factor_key="gold_etf_entry")
        )

    async def test_security_factor_still_requires_a_share_code(self):
        with self.assertRaisesRegex(ValueError, "A 股代码"):
            await build_factor_insight("", ["rsi"], fetcher=AsyncMock())


class FactorRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_colloquial_factor_intent_detection(self):
        self.assertEqual(
            detect_factor_intent("茅台现在市盈率多少"),
            [
                {
                    "display_name": "#EP因子",
                    "factor_key": "earnings_to_price",
                }
            ],
        )
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("看看换手和主力资金")],
            ["avg_turnover_21d", "moneyflow_net"],
        )
        self.assertEqual(detect_factor_intent("讲讲茅台最近的公告"), [])

    def test_english_intent_uses_word_boundaries_and_weak_hint(self):
        self.assertEqual(detect_factor_intent("OPEN 市场表现"), [])
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("PE 和 ROE 怎么样")],
            ["earnings_to_price", "roe_ttm"],
        )
        hint = inject_factor_tool_hint("看看换手和主力资金")
        self.assertIn("【因子建议】", hint)
        self.assertIn("avg_turnover_21d,moneyflow_net", hint)
        self.assertIn("因子不可用再降级常规取数并注明", hint)
        self.assertNotIn("只使用该专用工具", hint)

    def test_specific_intent_suppresses_an_overlapping_generic_keyword(self):
        self.assertEqual(
            [
                item["factor_key"]
                for item in detect_factor_intent("净资产收益率同比和现金流市值")
            ],
            ["yoy_roe", "ocf_to_market"],
        )

    def test_broad_screening_does_not_inject_single_target_factor_hint(self):
        message = (
            "筛选现金奶牛企业：最近3年OCF/净利润>0.8、净利润正增长、"
            "季度现金流同比为正，利润有真金白银支撑，输出列表"
        )
        hint = inject_factor_tool_hint(message)
        self.assertIn("【全市场筛选提示】", hint)
        self.assertIn("factor_screen", hint)
        self.assertNotIn("优先调用 factor_insight", hint)

    def test_single_target_factor_requests_still_receive_hints(self):
        rsrs_hint = inject_factor_tool_hint("#RSRS 现在什么信号")
        self.assertIn("【#因子路由提示】", rsrs_hint)
        self.assertIn("factor_insight", rsrs_hint)
        self.assertIn("#RSRS→rsrs", rsrs_hint)

        cashflow_hint = inject_factor_tool_hint("XX股 现金流增速")
        self.assertIn("【因子建议】", cashflow_hint)
        self.assertIn("#现金流增速→yoy_ocf", cashflow_hint)
        self.assertIn("factor_insight", cashflow_hint)

    def test_rsrs_implicit_intent_ignores_ambiguous_support_language(self):
        for message in ("支撑位在哪", "政策支撑", "上方阻力在哪"):
            with self.subTest(message=message):
                self.assertEqual(detect_factor_intent(message), [])
                self.assertEqual(inject_factor_tool_hint(message), message)
        self.assertEqual(
            [item["factor_key"] for item in detect_factor_intent("趋势强度怎么样")],
            ["rsrs"],
        )

    def test_cashflow_growth_intent_requires_growth_or_yoy_semantics(self):
        self.assertEqual(detect_factor_intent("XX股经营现金流是多少"), [])
        for message in ("XX股经营现金流增速", "XX股现金流同比"):
            with self.subTest(message=message):
                self.assertEqual(
                    [item["factor_key"] for item in detect_factor_intent(message)],
                    ["yoy_ocf"],
                )

    def test_hashtag_mentions_map_without_prefix_collision(self):
        mentions = extract_factor_mentions("分析茅台 #PEG5Y因子 #EP因子")
        self.assertEqual(
            [item["factor_key"] for item in mentions],
            ["pegh5", "earnings_to_price"],
        )
        aliases = extract_factor_mentions("比较 #PEG5Y 与 #PEG")
        self.assertEqual(
            [item["factor_key"] for item in aliases], ["pegh5", "peg_252d"]
        )
        hint = inject_factor_tool_hint("分析茅台 #PEG5Y因子 #EP因子")
        self.assertIn("factor_insight", hint)
        self.assertIn("禁止请求/回显全市场因子长表", hint)
        self.assertIn("只使用该专用工具", hint)

    def test_explicit_factor_lookup_excludes_broad_research(self):
        self.assertTrue(
            is_explicit_factor_lookup(
                "查 600519 的 #PEG5Y因子 #EP因子，给数值与分位结论"
            )
        )
        self.assertFalse(
            is_explicit_factor_lookup(
                "全面分析 600519 的基本面、公告和 #EP因子，写完整报告"
            )
        )

    def test_contract_dates_prefer_payload_fields_and_legacy_fallback(self):
        data_date, requested = resolve_factor_value_dates(
            {
                "data_date": "2026-09-08",
                "requested_date": "20260910",
                "as_of": "20260901",
            },
            requested_fallback="20260910",
        )
        self.assertEqual((data_date, requested), ("20260908", "20260910"))
        self.assertIn(
            "已从请求日 20260910 回退", format_data_date_display(data_date, requested)
        )

        legacy_date, legacy_requested = resolve_factor_value_dates(
            {"as_of": "20260908", "note": "请求日休市，已回退最近交易日 20260908"},
            requested_fallback="20260909",
            rows=[{"trade_date": "20260901"}],
        )
        self.assertEqual((legacy_date, legacy_requested), ("20260908", "20260909"))
        self.assertEqual(
            format_data_date_display("20260908", "20260908"),
            "数据日期：20260908",
        )

    async def test_contract_dates_surface_fallback_in_note_and_material(self):
        async def fetch(_path, params):
            if params.get("ts_code"):
                return {
                    "requested_date": "20260910",
                    "data_date": "20260908",
                    "items": [
                        {
                            "factor_name": "return_252d",
                            "ts_code": "600519.SH",
                            "trade_date": "20260908",
                            "factor_value": 0.12,
                        }
                    ],
                }
            return {
                "count": 1,
                "requested_date": "20260910",
                "data_date": "20260908",
                "items": [
                    {
                        "factor_name": "return_252d",
                        "ts_code": "600519.SH",
                        "trade_date": "20260908",
                        "factor_value": 0.12,
                        "pct_rank": 0.7,
                    }
                ],
            }

        result = await build_factor_insight(
            "600519.SH", ["return_252d"], fetcher=fetch, trade_date="20260910"
        )
        insight = result["insights"][0]
        self.assertEqual(insight["data_date"], "20260908")
        self.assertEqual(insight["requested_date"], "20260910")
        self.assertEqual(insight["as_of"], "2026-09-08")
        self.assertIn("数据日期：20260908", insight["date_note"])
        self.assertIn("已从请求日 20260910 回退", result["material_text"])

    async def test_legacy_factor_value_payload_without_contract_dates(self):
        async def fetch(_path, params):
            row = {
                "factor_name": "return_252d",
                "ts_code": "600519.SH",
                "trade_date": "20260908",
                "factor_value": 0.12,
            }
            if params.get("with_pct"):
                row["pct_rank"] = 0.7
                return {"count": 1, "as_of": "20260908", "items": [row]}
            return {"items": [row]}

        result = await build_factor_insight(
            "600519.SH", ["return_252d"], fetcher=fetch, trade_date="20260908"
        )
        insight = result["insights"][0]
        self.assertEqual(insight["data_date"], "20260908")
        self.assertEqual(insight["requested_date"], "20260908")
        self.assertEqual(insight["as_of"], "2026-09-08")
        self.assertEqual(insight["date_note"], "数据日期：20260908")
        self.assertIn("数据日期：20260908", result["material_text"])
        self.assertNotIn("回退", result["material_text"])

    async def test_agent_tool_is_read_only_and_returns_structured_material(self):
        self.assertIn("factor_insight", agent_tools.TOOL_REGISTRY)
        spec = agent_tools.TOOL_REGISTRY["factor_insight"]
        self.assertEqual(spec.access, "read")
        self.assertIn("默认最近已发布交易日", spec.description)
        self.assertIn("响应会告知实际数据日期", spec.description)
        self.assertEqual(
            spec.schema["parameters"]["properties"]["factors"]["maxItems"], 6
        )
        fake = {
            "schema": "factor_insight/v1",
            "material_text": "#EP因子 600519.SH",
            "insights": [],
        }
        with patch.object(
            agent_tools, "build_factor_insight", new=AsyncMock(return_value=fake)
        ) as mocked:
            output = await agent_tools.invoke_tool(
                "factor_insight",
                {"ts_code": "600519.SH", "factors": ["earnings_to_price"]},
            )
        mocked.assert_awaited_once()
        self.assertEqual(json.loads(output)["schema"], "factor_insight/v1")


if __name__ == "__main__":
    unittest.main()
