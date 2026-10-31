"""Trusted per-turn research questions are stable, explicit and non-waivable."""
from __future__ import annotations

import copy
import unittest

from app.mybot_turn_context import seed_research_questions
from app.mybot_turn_plan import PlanError
import test_mybot_turn_controller as controller_tests


class ResearchQuestionBindingTests(unittest.TestCase):
    setUp = controller_tests.TurnControllerTests.setUp

    def test_server_questions_seed_without_a_model_and_cannot_be_deleted(self):
        context = {"_mybot_work_turn": self.ctrl}
        seed_research_questions(context, ["盈利增长是否可持续", "回款是否支持利润"])
        snapshot = self.ctrl.snapshot()
        self.assertEqual(len(snapshot["must_answer"]), 3)
        self.assertIn("user_request", snapshot["must_answer"])
        self.assertEqual(set(snapshot["tasks"][0]["question_ids"]), set(snapshot["must_answer"]))
        self.assertEqual(set(context["_mybot_turn_questions"].values()), {"盈利增长是否可持续", "回款是否支持利润"})
        proposal = {key: copy.deepcopy(snapshot[key]) for key in ("schema_version", "goal", "must_answer", "input_ids")}
        proposal["must_answer"] = ["user_request"]
        proposal["tasks"] = [{key: val for key, val in snapshot["tasks"][0].items() if key in {"task_id", "title", "kind", "question_ids", "depends_on", "required", "acceptance"}}]
        with self.assertRaises(PlanError):
            self.ctrl.revise_plan(proposal, expected_plan_version=snapshot["plan_version"])

    def test_same_questions_restore_without_new_revision(self):
        context = {"_mybot_work_turn": self.ctrl}
        seed_research_questions(context, ["盈利", "现金流"])
        version = self.ctrl.snapshot()["plan_version"]
        ids = dict(context["_mybot_turn_questions"])
        seed_research_questions(context, ["现金流", "盈利"])
        self.assertEqual(self.ctrl.snapshot()["plan_version"], version)
        self.assertEqual(context["_mybot_turn_questions"], ids)

    def test_new_question_preserves_existing_mandatory_ids(self):
        context = {"_mybot_work_turn": self.ctrl}
        seed_research_questions(context, ["盈利"])
        before = set(self.ctrl.snapshot()["must_answer"])
        seed_research_questions(context, ["盈利", "估值口径"])
        self.assertTrue(before < set(self.ctrl.snapshot()["must_answer"]))

    def test_partial_delivery_stops_in_progress_without_claiming_completed(self):
        self.ctrl.start_task("respond")
        snapshot = self.ctrl.finalize(answer="只交付已取得的阶段性资料。")
        self.assertEqual(snapshot["phase"], "partial")
        self.assertEqual(snapshot["tasks"][0]["status"], "blocked")
        self.assertTrue(snapshot["tasks"][0]["blocker"])

    def test_financial_rules_preserve_accounting_and_causal_boundaries(self):
        from app.mybot_research import research_financial_quality_rules
        rules = research_financial_quality_rules()
        for key in ("税前/税后", "前期经常利润", "提高而非降低", "存量变化", "现金流调节表", "TTM", "同行PE口径未知", "最强的相反解释"):
            self.assertIn(key, rules)


if __name__ == "__main__":
    unittest.main()
