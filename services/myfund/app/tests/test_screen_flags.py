"""Default-off shared screening flag tests."""

from __future__ import annotations

import unittest

from app.screen_flags import (
    SCREEN_BARRIER_ENABLED_ENV,
    SCREEN_CHAT_BINDING_ENABLED_ENV,
    SCREEN_KIND_ALLOWLIST_ENV,
    SCREEN_TASK_ALLOWLIST_ENV,
    screen_barrier_enabled,
    screen_chat_binding_enabled,
    screen_chat_binding_snapshot,
)


class ScreenFlagTests(unittest.TestCase):
    def test_both_flags_default_to_false(self):
        self.assertFalse(screen_barrier_enabled(environ={}))
        self.assertFalse(screen_chat_binding_enabled(environ={}))

    def test_master_flags_alone_stay_disabled_for_default_safety(self):
        environ = {
            SCREEN_BARRIER_ENABLED_ENV: "1",
            SCREEN_CHAT_BINDING_ENABLED_ENV: "1",
        }
        self.assertFalse(
            screen_barrier_enabled(
                task_type="breakout_20d",
                execution_kind="screen_only",
                environ=environ,
            )
        )
        self.assertFalse(
            screen_chat_binding_enabled(
                template_id="breakout_20d",
                execution_kind="screen_only",
                environ=environ,
            )
        )

    def test_true_values_follow_existing_myfund_env_convention(self):
        for value in ("1", "true", "YES", " on "):
            with self.subTest(value=value):
                environ = {
                    SCREEN_BARRIER_ENABLED_ENV: value,
                    SCREEN_CHAT_BINDING_ENABLED_ENV: value,
                    SCREEN_TASK_ALLOWLIST_ENV: "breakout_20d",
                }
                self.assertTrue(
                    screen_barrier_enabled(task_type="breakout_20d", environ=environ)
                )
                self.assertTrue(
                    screen_chat_binding_enabled(
                        template_id="breakout_20d", environ=environ
                    )
                )

    def test_disabled_and_unknown_values_are_false(self):
        environ = {
            SCREEN_BARRIER_ENABLED_ENV: "0",
            SCREEN_CHAT_BINDING_ENABLED_ENV: "unexpected",
            SCREEN_TASK_ALLOWLIST_ENV: "breakout_20d",
            SCREEN_KIND_ALLOWLIST_ENV: "screen_only",
        }
        self.assertFalse(
            screen_barrier_enabled(
                task_type="breakout_20d",
                execution_kind="screen_only",
                environ=environ,
            )
        )
        self.assertFalse(
            screen_chat_binding_enabled(
                template_id="breakout_20d",
                execution_kind="screen_only",
                environ=environ,
            )
        )

    def test_task_allowlist_matches_task_type_or_template_id(self):
        environ = {
            SCREEN_BARRIER_ENABLED_ENV: "1",
            SCREEN_TASK_ALLOWLIST_ENV: " breakout_20d, multi_ma_bullish ",
        }
        self.assertTrue(
            screen_barrier_enabled(task_type="breakout_20d", environ=environ)
        )
        self.assertTrue(
            screen_barrier_enabled(template_id="multi_ma_bullish", environ=environ)
        )
        self.assertFalse(
            screen_barrier_enabled(
                task_type="other", template_id="other_template", environ=environ
            )
        )

    def test_kind_allowlist_filters_screen_then_analyze(self):
        environ = {
            SCREEN_CHAT_BINDING_ENABLED_ENV: "1",
            SCREEN_KIND_ALLOWLIST_ENV: "screen_only",
        }
        self.assertTrue(
            screen_chat_binding_enabled(execution_kind="screen_only", environ=environ)
        )
        self.assertFalse(
            screen_chat_binding_enabled(
                execution_kind="screen_then_analyze", environ=environ
            )
        )

    def test_snapshot_freezes_both_allowlists(self):
        snapshot = screen_chat_binding_snapshot(
            environ={
                SCREEN_CHAT_BINDING_ENABLED_ENV: "1",
                SCREEN_TASK_ALLOWLIST_ENV: "breakout_20d",
                SCREEN_KIND_ALLOWLIST_ENV: "screen_only",
            }
        )
        self.assertEqual(snapshot.task_allowlist, frozenset({"breakout_20d"}))
        self.assertEqual(snapshot.kind_allowlist, frozenset({"screen_only"}))
        self.assertTrue(
            snapshot.allows(template_id="breakout_20d", execution_kind="screen_only")
        )


if __name__ == "__main__":
    unittest.main()
