"""DeepSeek harness core: one plan/tool/check/revise/artifact loop."""
import unittest

from app.micro_research_harness_core import (
    CHECK_TOOLS, HarnessTurn, PROFILE, TURN_WITHOUT_TOOLS, apply_check, apply_seal_failure,
    filter_model_tools, legacy_plan_refusal, native_plan_error, seal_contracts, silent_model_step,
    stable_tool_error,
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
        native = native_plan_error("invstbot_write_file", requirements_ready=False, coding=True)
        self.assertEqual(native, "submit_structured_requirements_before_coding")
        self.assertEqual(native, legacy_plan_refusal("invstbot_write_file", requirements_planned=False, continuing=False,
                                                     inspected=True, plan_accepted=True)["error"])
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

    def test_check_streak_clears_only_when_ok_is_true(self):
        ledger = ObligationLedger()
        failing = {"ok": False, "errors": ["missing"]}
        apply_check(ledger, "invstbot_test", failing, "abc")
        apply_check(ledger, "invstbot_test", {"errors": ["missing"]}, "def")
        self.assertEqual(ledger._guards["policy"]._repeats, 2)
        apply_check(ledger, "invstbot_test", {"ok": True, "errors": []}, "ghi")
        self.assertEqual(ledger._guards["policy"]._repeats, 0)

    def test_tool_failures_slot_by_stable_code_not_the_display_sentence(self):
        displayed = {"ok": False, "error": "操作未通过微投研安全检查", "policy_reason": "path_not_in_run_artifact_allowlist"}
        self.assertEqual(stable_tool_error(displayed), "path_not_in_run_artifact_allowlist")
        ledger = ObligationLedger()
        turn = HarnessTurn(ledger)
        turn.open()
        for _ in range(4):
            turn.record("invstbot_edit_file", displayed, fingerprint=None, max_repairs=8)
        turn.record("invstbot_edit_file", {**displayed, "policy_reason": "localized_edit_required"},
                    fingerprint=None, max_repairs=8)
        self.assertEqual(ledger._guards["tool"]._repeats, 1)
        for _ in range(3):
            turn.record("invstbot_edit_file", {**displayed, "policy_reason": "localized_edit_required"},
                        fingerprint=None, max_repairs=8)
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            turn.record("invstbot_edit_file", {**displayed, "policy_reason": "localized_edit_required"},
                        fingerprint=None, max_repairs=8)

    def test_silence_continues_and_a_spent_seal_folds_on_both_transports(self):
        self.assertTrue(silent_model_step("model_stopped"))
        self.assertFalse(silent_model_step("budget_exhausted"))
        self.assertEqual(HarnessTurn(ObligationLedger()).close_without_tools(), TURN_WITHOUT_TOOLS)
        test = {"ok": False, "errors": ["still broken"]}
        visual = {"ok": False, "errors": ["still broken"]}
        business = {"ok": False, "errors": [], "unverified": [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]}
        for _transport in ("legacy", "native"):
            ledger = ObligationLedger()
            ledger.policy_repairs = 6
            policy, acceptance, slots = seal_contracts("page", test, visual, business, missing_page_errors=True)
            with self.assertRaisesRegex(RuntimeError, "self_test_failed"):
                apply_seal_failure(ledger, policy, acceptance, slots, skip_slots=(), max_repairs=5, fold_no_progress=True)
        ledger = ObligationLedger()
        policy, acceptance, slots = seal_contracts("page", {"ok": True}, {"ok": True}, business)
        ledger.observe(acceptance)
        apply_seal_failure(ledger, policy, acceptance, slots, skip_slots=("acceptance",), max_repairs=5, fold_no_progress=True)
        self.assertEqual(ledger._guards["acceptance"]._repeats, 1)
        ledger.begin_turn()
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            apply_seal_failure(ledger, policy, acceptance, slots, skip_slots=(), max_repairs=5, fold_no_progress=True)


if __name__ == "__main__":
    unittest.main()
