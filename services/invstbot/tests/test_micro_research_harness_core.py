"""DeepSeek harness core: one plan/tool/check/revise/artifact loop."""
import unittest

from app.micro_research_harness_core import (
    CHECK_TOOLS, HarnessTurn, PROFILE, TURN_WITHOUT_TOOLS, apply_seal_failure,
    filter_model_tools, legacy_plan_refusal, native_plan_error, seal_contracts,
)
from app.micro_research_recovery import ObligationLedger


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


class HarnessCoreTests(unittest.TestCase):
    def test_profile_drops_schedules_plugins_and_private_fetch(self):
        tools = filter_model_tools([
            _tool("invstbot_plan_requirements"), _tool("schedule_create"), _tool("plugin_install"),
            _tool("agent_teams"), _tool("ralph"), _tool("web_fetch"), _tool("private_web_fetch"),
            _tool("invstbot_web_read"), _tool("invstbot_test"),
        ])
        names = [item["function"]["name"] for item in tools]
        self.assertEqual(names, ["invstbot_plan_requirements", "invstbot_web_read", "invstbot_test"])
        self.assertEqual(PROFILE["name"], "invstbot-microapp")
        self.assertIn("schedule", PROFILE["denied"])
        self.assertIn("private_web_fetch", PROFILE["denied"])

    def test_plan_gate_uses_the_same_words_on_both_transports(self):
        self.assertEqual(legacy_plan_refusal("invstbot_write_file", requirements_planned=False, continuing=False,
                                             inspected=True, plan_accepted=True)["error"],
                         "submit_structured_requirements_before_coding")
        self.assertEqual(legacy_plan_refusal("invstbot_plan_edit", requirements_planned=True, continuing=True,
                                             inspected=False, plan_accepted=True)["error"],
                         "read_saved_files_and_wait_for_results_before_planning")
        self.assertEqual(legacy_plan_refusal("invstbot_edit_file", requirements_planned=True, continuing=True,
                                             inspected=True, plan_accepted=False)["error"],
                         "submit_edit_plan_and_wait_for_acceptance_before_editing")
        self.assertIsNone(legacy_plan_refusal("invstbot_write_file", requirements_planned=True, continuing=False,
                                              inspected=True, plan_accepted=True))
        self.assertEqual(native_plan_error("invstbot_write_file", requirements_ready=False, coding=True),
                         "submit_structured_requirements_and_wait_before_coding")
        self.assertIsNone(native_plan_error("invstbot_write_file", requirements_ready=True, coding=True))

    def test_silence_does_not_count_and_a_failed_check_does(self):
        ledger = ObligationLedger()
        turn = HarnessTurn(ledger)
        turn.open()
        self.assertEqual(turn.close_without_tools(), TURN_WITHOUT_TOOLS)
        self.assertEqual(ledger.policy_repairs, 0)
        self.assertEqual(ledger.acceptance_repairs, 0)
        turn.open()
        turn.record("invstbot_test", {"ok": False, "errors": ["missing"]}, fingerprint="abc", max_repairs=5)
        self.assertEqual(ledger.policy_repairs, 0)
        self.assertTrue(turn.needs_recovery or ledger._guards["policy"]._repeats == 1)
        self.assertIn("invstbot_test", CHECK_TOOLS)
        turn.record("invstbot_test", {"ok": False, "errors": ["missing"]}, fingerprint="def", max_repairs=5)
        self.assertEqual(ledger.policy_repairs, 1)

    def test_plan_gate_and_missing_package_are_not_a_repeated_obligation(self):
        ledger = ObligationLedger()
        turn = HarnessTurn(ledger)
        turn.open()
        for _ in range(6):
            turn.record("invstbot_write_file", {"ok": False, "error": "submit_structured_requirements_before_coding"},
                        fingerprint=None, max_repairs=5)
            turn.record("invstbot_test", {"ok": False, "errors": ["package_requires_index_html"], "stage": "contract"},
                        fingerprint=None, max_repairs=5)
        self.assertEqual(ledger._guards["tool"]._repeats, 0)
        self.assertEqual(ledger._guards["policy"]._repeats, 0)
        for _ in range(4):
            turn.record("invstbot_unknown_tool", {"ok": False, "error": "unknown_micro_tool"},
                        fingerprint=None, max_repairs=8)
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            turn.record("invstbot_unknown_tool", {"ok": False, "error": "unknown_micro_tool"},
                        fingerprint=None, max_repairs=8)

    def test_seal_fold_stays_on_the_legacy_transport_only(self):
        test = {"ok": False, "errors": ["still broken"]}
        visual = {"ok": False, "errors": ["still broken"]}
        business = {"ok": False, "errors": [], "unverified": [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]}
        legacy = ObligationLedger()
        legacy.policy_repairs = 6
        policy, acceptance, slots = seal_contracts("page", test, visual, business, missing_page_errors=True)
        with self.assertRaisesRegex(RuntimeError, "self_test_failed"):
            apply_seal_failure(legacy, policy, acceptance, slots, max_repairs=5, fold_no_progress=True)
        native = ObligationLedger()
        policy, acceptance, slots = seal_contracts("page", {"ok": True}, {"ok": True}, business)
        native.observe(acceptance)
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            apply_seal_failure(native, policy, acceptance, slots, max_repairs=5)


if __name__ == "__main__":
    unittest.main()
