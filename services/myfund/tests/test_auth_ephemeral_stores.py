# -*- coding: utf-8 -*-
"""公开认证入口的进程内临时状态必须过期且有界。"""
from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from app import auth


class AuthEphemeralStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        with auth._login_fail_lock:
            auth._login_failures.clear()

    def tearDown(self) -> None:
        with auth._login_fail_lock:
            auth._login_failures.clear()

    def test_login_failure_counter_expires_after_window(self) -> None:
        now = time.time()
        with auth._login_fail_lock:
            auth._login_failures["old@example.com"] = {
                "count": auth._LOGIN_FAIL_LIMIT - 1,
                "locked_until": 0.0,
                "updated_at": now - auth._LOGIN_FAILURE_WINDOW_SECONDS - 1,
            }

        auth._login_record_failure("old@example.com")

        self.assertEqual(auth._login_failures["old@example.com"]["count"], 1)

    def test_login_failure_store_has_hard_capacity(self) -> None:
        with patch.object(auth, "_AUTH_EPHEMERAL_STORE_MAX_ITEMS", 3):
            for index in range(10):
                auth._login_record_failure(f"unknown-{index}@example.com")

        self.assertLessEqual(len(auth._login_failures), 3)

    def test_pruner_removes_expired_before_evicting_live_entries(self) -> None:
        store = {"expired": 1.0, "live-a": 20.0, "live-b": 30.0}
        with patch.object(auth, "_AUTH_EPHEMERAL_STORE_MAX_ITEMS", 3):
            auth._prune_expiring_store_locked(
                store, lambda expire: expire, now=10.0
            )

        self.assertEqual(store, {"live-a": 20.0, "live-b": 30.0})


if __name__ == "__main__":
    unittest.main()
