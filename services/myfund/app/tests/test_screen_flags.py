"""Default-off shared screening flag tests."""

from __future__ import annotations

import unittest

from app.screen_flags import (
    SCREEN_BARRIER_ENABLED_ENV,
    SCREEN_CHAT_BINDING_ENABLED_ENV,
    screen_barrier_enabled,
    screen_chat_binding_enabled,
)


class ScreenFlagTests(unittest.TestCase):
    def test_both_flags_default_to_false(self):
        self.assertFalse(screen_barrier_enabled(environ={}))
        self.assertFalse(screen_chat_binding_enabled(environ={}))

    def test_true_values_follow_existing_myfund_env_convention(self):
        for value in ("1", "true", "YES", " on "):
            with self.subTest(value=value):
                environ = {
                    SCREEN_BARRIER_ENABLED_ENV: value,
                    SCREEN_CHAT_BINDING_ENABLED_ENV: value,
                }
                self.assertTrue(screen_barrier_enabled(environ=environ))
                self.assertTrue(screen_chat_binding_enabled(environ=environ))

    def test_disabled_and_unknown_values_are_false(self):
        environ = {
            SCREEN_BARRIER_ENABLED_ENV: "0",
            SCREEN_CHAT_BINDING_ENABLED_ENV: "unexpected",
        }
        self.assertFalse(screen_barrier_enabled(environ=environ))
        self.assertFalse(screen_chat_binding_enabled(environ=environ))


if __name__ == "__main__":
    unittest.main()
