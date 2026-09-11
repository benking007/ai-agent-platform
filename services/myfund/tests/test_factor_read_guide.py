"""Category-template tests for factor_insight readiness + read_guide."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.factor_catalog import load_factor_catalog
from app.factor_read_guide import (
    CATEGORY_CLASS,
    FIELD_MAX_CHARS,
    READ_GUIDE_KEYS,
    TEMPLATES,
    attach_factor_read_guide,
    build_read_guide,
    infer_readiness,
    is_gold_source,
    resolve_template_class,
)


def _assert_guide(test: unittest.TestCase, guide: dict[str, str]) -> None:
    test.assertEqual(set(guide), set(READ_GUIDE_KEYS))
    for key in READ_GUIDE_KEYS:
        text = guide[key]
        test.assertIsInstance(text, str)
        test.assertTrue(text.strip())
        test.assertLessEqual(len(text), FIELD_MAX_CHARS, f"{key} too long: {text}")


class FactorReadGuideTemplateTests(unittest.TestCase):
    def test_valuation_percentile_maps_to_cheap_expensive_bands(self):
        item = {"category": "价值", "source": "tushare", "factor_type": "Value"}
        self.assertEqual(resolve_template_class("价值"), "估值")
        self.assertEqual(infer_readiness(item, current=0.049), "active")
        cheap = build_read_guide(item, current=0.049, percentile=0.84, readiness="active")
        expensive = build_read_guide(
            item, current=0.02, percentile=0.12, readiness="active"
        )
        _assert_guide(self, cheap)
        _assert_guide(self, expensive)
        self.assertIn("越便宜", cheap["rule"])
        self.assertIn("分位 84", cheap["reading"])
        self.assertIn("偏便宜档", cheap["reading"])
        self.assertIn("分位 12", expensive["reading"])
        self.assertIn("偏贵档", expensive["reading"])
        self.assertIn("跨行业", cheap["caveat"])

    def test_growth_uses_value_sign_when_percentile_missing(self):
        item = {"category": "成长", "source": "tushare", "factor_type": "Growth"}
        guide = build_read_guide(item, current=0.25, percentile=None, readiness="active")
        _assert_guide(self, guide)
        self.assertEqual(resolve_template_class("成长"), "成长")
        self.assertIn("增长强", guide["rule"])
        self.assertIn("当期值为正", guide["reading"])
        self.assertIn("0.25", guide["reading"])
        self.assertIn("财报滞后", guide["caveat"])

    def test_momentum_high_percentile_is_strong_band(self):
        item = {"category": "动量", "source": "tushare", "factor_type": "Momentum"}
        guide = build_read_guide(item, current=0.18, percentile=0.88, readiness="active")
        _assert_guide(self, guide)
        self.assertEqual(resolve_template_class("动量"), "动量")
        self.assertEqual(resolve_template_class("技术"), "动量")
        self.assertIn("强势", guide["rule"])
        self.assertIn("分位 88", guide["reading"])
        self.assertIn("强势档", guide["reading"])
        self.assertIn("追涨", guide["caveat"])

    def test_risk_high_percentile_is_high_risk_band(self):
        item = {"category": "风险", "source": "tushare", "factor_type": "Risk"}
        guide = build_read_guide(item, current=0.04, percentile=0.91, readiness="active")
        _assert_guide(self, guide)
        self.assertEqual(resolve_template_class("风险"), "风险")
        self.assertIn("风险越大", guide["rule"])
        self.assertIn("分位 91", guide["reading"])
        self.assertIn("高风险档", guide["reading"])
        self.assertIn("不讲方向", guide["caveat"])

    def test_event_zero_or_missing_is_dormant_not_unavailable(self):
        item = {"category": "事件", "source": "event", "factor_type": "Event"}
        self.assertEqual(resolve_template_class("事件"), "事件")
        self.assertEqual(infer_readiness(item, current=0.0), "dormant")
        self.assertEqual(infer_readiness(item, current=None), "dormant")
        silent = build_read_guide(
            item, current=None, percentile=None, readiness="dormant"
        )
        active = build_read_guide(item, current=2.0, percentile=None, readiness="active")
        _assert_guide(self, silent)
        _assert_guide(self, active)
        self.assertIn("静默", silent["rule"])
        self.assertIn("不作方向判断", silent["reading"])
        self.assertIn("当期有事件", active["reading"])
        self.assertIn("值=2", active["reading"])

    def test_quality_and_flow_and_structure_and_unknown_fallback(self):
        quality = build_read_guide(
            {"category": "质量"},
            current=0.22,
            percentile=0.15,
            readiness="active",
        )
        flow = build_read_guide(
            {"category": "资金"},
            current=-320.0,
            percentile=None,
            readiness="active",
        )
        structure = build_read_guide(
            {"category": "规模"},
            current=-3.2,
            percentile=0.55,
            readiness="active",
        )
        unknown = build_read_guide(
            {"category": "不存在的类"},
            current=1.0,
            percentile=None,
            readiness="active",
        )
        for guide in (quality, flow, structure, unknown):
            _assert_guide(self, guide)
        self.assertEqual(resolve_template_class("质量"), "质量")
        self.assertEqual(resolve_template_class("资金"), "资金")
        self.assertEqual(resolve_template_class("两融"), "资金")
        self.assertEqual(resolve_template_class("规模"), "结构")
        self.assertEqual(resolve_template_class("不存在的类"), "通用")
        self.assertIn("质量偏弱档", quality["reading"])
        self.assertIn("当期值为负", flow["reading"])
        self.assertIn("中性档", structure["reading"])
        self.assertIn("高低档", unknown["rule"])

    def test_unavailable_and_hard_event_failure(self):
        item = {"category": "价值", "source": "tushare"}
        self.assertEqual(infer_readiness(item, current=None), "unavailable")
        event = {"category": "事件", "source": "event", "factor_type": "Event"}
        self.assertEqual(
            infer_readiness(
                event,
                current=None,
                flags=["LOCAL_FACTOR_UNSUPPORTED"],
                local_error="event_factor_market_unsupported: 仅单票",
            ),
            "unavailable",
        )
        guide = build_read_guide(
            item, current=None, percentile=None, readiness="unavailable"
        )
        _assert_guide(self, guide)
        self.assertIn("无法形成判读", guide["reading"])

    def test_gold_source_is_skipped(self):
        item = {
            "factor_key": "gold_gsr",
            "category": "黄金",
            "source": "gold",
            "factor_type": "Commodity",
        }
        self.assertTrue(is_gold_source(item))
        row = {"factor_key": "gold_gsr", "current": 85.2}
        attach_factor_read_guide(row, item, current=85.2, percentile=80.0)
        self.assertNotIn("readiness", row)
        self.assertNotIn("read_guide", row)

    def test_catalog_non_gold_always_gets_a_template(self):
        seen: set[str] = set()
        for item in load_factor_catalog():
            if is_gold_source(item):
                self.assertNotIn(
                    str(item["category"]),
                    CATEGORY_CLASS,
                    "黄金/白银类不应进入股票模板映射",
                )
                continue
            category = str(item["category"])
            template_class = resolve_template_class(category)
            seen.add(template_class)
            self.assertIn(template_class, TEMPLATES)
            guide = build_read_guide(
                item, current=1.0, percentile=0.5, readiness="active"
            )
            _assert_guide(self, guide)
        self.assertGreaterEqual(len(seen), 5)
        self.assertTrue(seen <= set(TEMPLATES))

    def test_attach_writes_fields_without_touching_existing_keys(self):
        item = {"category": "价值", "source": "tushare", "factor_key": "earnings_to_price"}
        row = {
            "factor_key": "earnings_to_price",
            "current": 0.049,
            "pct_rank_market": 0.84,
            "signal": "估值便宜(市场前20%)",
            "note": "keep-me",
        }
        attach_factor_read_guide(row, item, current=0.049, percentile=0.84)
        self.assertEqual(row["readiness"], "active")
        self.assertEqual(row["signal"], "估值便宜(市场前20%)")
        self.assertEqual(row["note"], "keep-me")
        _assert_guide(self, row["read_guide"])


if __name__ == "__main__":
    unittest.main()
