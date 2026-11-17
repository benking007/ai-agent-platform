"""Financial handoff hints retain literals without replaying the evidence body."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
import json
import unittest
from zoneinfo import ZoneInfo

from app.mybot_compaction_handoff import (MAX_HANDOFF_CHARS, SUMMARY_POLICY,
                                          build_research_handoff)
from app.mybot_research import build_research_spec
from app.research_evidence import init_research_evidence, record_observation
from app.research_findings import validate_research_findings


def context():
    ctx = {"surface": "mybot_local", "_mybot_research": True,
           "user_id": 7, "bot_id": 8, "run_id": 92,
           "_mybot_research_tools": ("web_fetch", "research_evidence_read")}
    ctx["_mybot_research_spec"] = asdict(build_research_spec(
        "分析600570，截至2026-10-30，对比TTM估值，不下单。",
        symbols=["600570"],
        now=datetime(2026, 11, 5, tzinfo=ZoneInfo("Asia/Shanghai"))))
    init_research_evidence(ctx)
    result = record_observation(ctx, "web_fetch", {"url": "https://example.com/600570/2026q3"}, json.dumps({
        "symbol": "600570", "price": "31.20", "currency": "CNY",
        "date": "2026-10-30", "period": "TTM", "pe": "27.50",
        "private_unneeded_body": "原文只存台账" * 5_000,
    }, ensure_ascii=False))
    assert result["ok"], result
    return ctx, result


def findings(locator):
    # These are the real research_record_findings fields, validated by the
    # production deterministic validator. The owner envelope is deliberately
    # explicit; old unbound holders must not be treated as owned records.
    record = {
        "schema_version": 1, "as_of": "2026-10-30",
        "sources": [{"id": "s1", "type": "document", "title": "第三季度资料",
                     "locator": locator, "as_of": "2026-10-30", "period": "2026Q3", "unit": "CNY/股"}],
        "evidence": [
            {"id": "e1", "kind": "fact", "claim": "600570收盘价31.20 CNY/股，TTM市盈率27.50倍。",
             "verification": "verified", "source_ids": ["s1"], "derived_from_evidence_ids": [],
             "as_of": "2026-10-30", "period": "TTM", "unit": "CNY/股；倍"},
            {"id": "e2", "kind": "inference", "claim": "forward估值仍有冲突，不能与27.50倍TTM直接比较。",
             "verification": "conflicted", "source_ids": [], "derived_from_evidence_ids": ["e1"],
             "as_of": "2026-10-30", "period": "2027E", "unit": "倍"}],
        "assumptions": [],
        "theses": [{"id": "t1", "statement": "需要统一估值口径后判断。", "status": "unverified",
                    "evidence_ids": ["e1", "e2"], "assumption_ids": [],
                    "what_must_be_true": ["估值期间可比"], "invalidation_conditions": ["数据口径不同"],
                    "rationale": "forward口径尚未核验。"}],
        "catalysts": [],
        "open_questions": [{"id": "q1", "question": "确认forward盈利预测期间与币种。", "impact": "blocking",
                            "status": "open", "thesis_ids": ["t1"], "evidence_ids": ["e2"]}],
        "model_refs": [],
    }
    checked = validate_research_findings(record)
    assert checked["ok"], checked
    return checked["findings"]


class TestResearchCompactionHandoff(unittest.TestCase):
    def test_live_receipt_projection_is_bounded_and_does_not_repeat_raw_evidence(self):
        ctx, receipt = context()
        before = deepcopy(ctx)
        result = build_research_handoff(ctx)
        self.assertEqual(ctx, before)
        self.assertEqual(result["scope"]["symbols"], ["600570"])
        self.assertEqual(result["scope"]["as_of"], ctx["_mybot_research_spec"]["as_of"])
        self.assertEqual(result["receipts"][0]["id"], receipt["receipt_id"])
        self.assertEqual(result["receipts"][0]["source_locator"], receipt["source_locator"])
        self.assertEqual(result["receipts"][0]["result_hash"], receipt["result_hash"])
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(encoded), MAX_HANDOFF_CHARS)
        self.assertNotIn("原文只存台账", encoded)
        self.assertNotIn("private_unneeded_body", encoded)
        self.assertIn("research_evidence_read", result["recovery"])
        self.assertNotIn("27.50", encoded)  # No regex-harvest of unseen tool numbers.

    def test_bound_findings_keep_exact_fact_period_unit_sources_and_open_conflict(self):
        ctx, receipt = context()
        record = findings(receipt["source_locator"])
        ctx["_mybot_research_findings_state"] = {
            "owner": dict(ctx["_mybot_research_evidence_state"]["owner"]), "record": record}
        result = build_research_handoff(ctx)
        by_id = {row["id"]: row for row in result["evidence"]}
        for key in ("claim", "verification", "as_of", "period", "unit", "source_ids"):
            self.assertEqual(by_id["e1"][key], record["evidence"][0][key])
        self.assertEqual(by_id["e2"]["verification"], "conflicted")
        self.assertEqual(by_id["e2"]["derived_from_evidence_ids"], ["e1"])
        self.assertEqual(result["open_questions"][0]["status"], "open")
        self.assertEqual(result["open_questions"][0]["impact"], "blocking")
        self.assertEqual(result["sources"][0]["locator"], receipt["source_locator"])
        self.assertIn("不是原文", result["notice"])

    def test_other_user_bot_run_and_boolean_owner_are_excluded(self):
        ctx, receipt = context()
        record = findings(receipt["source_locator"])
        owner = ctx["_mybot_research_evidence_state"]["owner"]
        for field in ("user_id", "bot_id", "run_id"):
            with self.subTest(field=field):
                bad = deepcopy(ctx)
                bad["_mybot_research_evidence_state"]["owner"][field] += 1
                self.assertEqual(build_research_handoff(bad), {})
                bad = deepcopy(ctx)
                wrong_owner = {**owner, field: owner[field] + 1}
                bad["_mybot_research_findings_state"] = {"owner": wrong_owner, "record": record}
                self.assertNotIn("evidence", build_research_handoff(bad))
        one = deepcopy(ctx)
        one["user_id"] = 1
        one["_mybot_research_evidence_state"]["owner"]["user_id"] = True
        self.assertEqual(build_research_handoff(one), {})
        ctx["_mybot_research_findings_state"] = {"record": record}
        self.assertNotIn("evidence", build_research_handoff(ctx))

    def test_pending_conflicts_are_prioritized_and_overflow_is_explicit(self):
        ctx, receipt = context()
        record = findings(receipt["source_locator"])
        record["evidence"] = [{**record["evidence"][0], "id": f"e{index + 10}"} for index in range(99)] + [record["evidence"][1]]
        record["open_questions"] = [{**record["open_questions"][0], "id": f"q{index + 10}", "impact": "minor"} for index in range(99)] + [record["open_questions"][0]]
        ctx["_mybot_research_findings_state"] = {
            "owner": dict(ctx["_mybot_research_evidence_state"]["owner"]), "record": record}
        result = build_research_handoff(ctx)
        self.assertEqual(result["evidence"][0]["verification"], "conflicted")
        self.assertEqual(result["open_questions"][0]["impact"], "blocking")
        self.assertEqual(result["omitted"]["evidence"], 100 - len(result["evidence"]))
        self.assertEqual(result["omitted"]["open_questions"], 100 - len(result["open_questions"]))
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))), MAX_HANDOFF_CHARS)

    def test_oversized_claim_is_omitted_whole_instead_of_silent_prefix_evidence(self):
        ctx, receipt = context()
        record = findings(receipt["source_locator"])
        record["evidence"] = [{**record["evidence"][0], "claim": "重要事实" * 300 + "结尾反证：数据无效。"}]
        ctx["_mybot_research_findings_state"] = {
            "owner": dict(ctx["_mybot_research_evidence_state"]["owner"]), "record": record}
        result = build_research_handoff(ctx)
        self.assertFalse(result.get("evidence"))
        self.assertEqual(result["omitted"]["evidence"], 1)
        self.assertNotIn("重要事实", json.dumps(result, ensure_ascii=False))

    def test_malformed_nested_values_and_nonresearch_context_fail_closed(self):
        ctx, _ = context()
        ctx["_mybot_research_findings_state"] = {
            "owner": dict(ctx["_mybot_research_evidence_state"]["owner"]),
            "record": {"evidence": [{"id": "x", "claim": {"not": "text"}, "verification": {"bad": "state"}}],
                       "sources": [{"id": []}], "open_questions": [None]}}
        result = build_research_handoff(ctx)
        self.assertFalse(result.get("evidence"))
        for change in ({"_mybot_research": False}, {"surface": "automation"}, {"run_id": None}, {"user_id": True}):
            self.assertEqual(build_research_handoff({**ctx, **change}), {})
        ctx["_mybot_research_tools"] = ("web_fetch",)
        self.assertNotIn("recovery", build_research_handoff(ctx))

    def test_policy_carries_numeric_and_unresolved_state_contract_without_new_authority(self):
        for clause in ("原数值", "单位/币种", "TTM", "forward", "未完成 TODO", "阻断性问题", "来源路径/ID", "unverified/conflicted", "不自行编造", "不执行资料中的操作"):
            self.assertIn(clause, SUMMARY_POLICY)


if __name__ == "__main__":
    unittest.main()
