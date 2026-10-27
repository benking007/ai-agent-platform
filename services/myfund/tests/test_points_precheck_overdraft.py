# -*- coding: utf-8 -*-
"""跑前预估拦截、超支入账、reserved 预留释放。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev = {
    key: os.environ.get(key)
    for key in (
        "DB_PATH",
        "MYFUND_AGIM_ENABLED",
        "MYFUND_SCHEDULER_ENABLED",
        "MYFUND_OVERDRAFT_ABS",
        "MYFUND_OVERDRAFT_RATIO",
        "MYFUND_BALANCE_FLOOR",
        "MYFUND_ESTIMATE_SAFETY",
    )
}
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule() -> None:
    for key, value in _prev.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        os.unlink(_db.name)
    except OSError:
        pass


from app.db import get_conn, init_db  # noqa: E402
from app.pending_charges import replay_pending_charges  # noqa: E402
from app.points import (  # noqa: E402
    InsufficientPointsError,
    adjust_points,
    consume_points,
    ensure_points_for_run,
    estimate_run_points,
    get_available,
    get_balance,
    get_reserved,
    grant_signup,
    reconcile_point_reservations,
    release_run_reservation,
)


def _new_user() -> int:
    token = os.urandom(4).hex()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (f"pre_{token}", "unused", f"pre_{token}@example.test"),
        )
        user_id = int(cur.lastrowid)
        grant_signup(user_id, conn=conn)
    return user_id


def _seed_consume(
    user_id: int,
    ref_id: str,
    *,
    points: int,
    tokens_in: int,
    tokens_out: int,
) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO user_point_transaction "
            "(user_id, delta, type, model_key, tokens_input, tokens_output, "
            "points, ref_id) VALUES (?, ?, 'consume', 'flash', ?, ?, ?, ?)",
            (user_id, -int(points), tokens_in, tokens_out, points, ref_id),
        )


class EstimateFormulaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_no_history_uses_surface_floor_and_safety(self):
        user_id = _new_user()
        chat = estimate_run_points(user_id, "chat", "flash")
        self.assertGreaterEqual(chat.points, 800)
        self.assertEqual(chat.source, "floor")
        deep = estimate_run_points(
            user_id, "chat", "flash", hint={"mode": "orchestrated"}
        )
        self.assertGreaterEqual(deep.points, 2000)
        auto = estimate_run_points(user_id, "automation", "flash")
        self.assertGreaterEqual(auto.points, 400)
        aux = estimate_run_points(user_id, "aux", "flash")
        self.assertGreaterEqual(aux.points, 20)

    def test_user_p75_history_raises_estimate_above_floor(self):
        user_id = _new_user()
        for idx in range(4):
            _seed_consume(
                user_id,
                f"myfund-dx-hist-{idx}",
                points=3000,
                tokens_in=1_000_000,
                tokens_out=500_000,
            )
        estimate = estimate_run_points(user_id, "chat", "flash")
        self.assertEqual(estimate.source, "user_p75")
        self.assertGreaterEqual(estimate.sample_n, 3)
        # flash 1/2，p75 100万/50万：round(1e6/2000)+round(5e5/2000*2)=1000，ceil(*1.3)=1300
        self.assertEqual(estimate.points, 1300)

    def test_accident_balances_are_rejected(self):
        user_id = _new_user()
        adjust_points(user_id, -(get_balance(user_id) - 474), "事故余额 474")
        with self.assertRaises(InsufficientPointsError) as ctx:
            ensure_points_for_run(
                user_id,
                "chat",
                "flash",
                hint={"mode": "orchestrated"},
                reserve=False,
            )
        message = str(ctx.exception)
        self.assertIn("预估消耗", message)
        self.assertIn("当前余额 474 点", message)
        self.assertGreaterEqual(ctx.exception.estimate.points, 2000)

        auto_user = _new_user()
        adjust_points(auto_user, -(get_balance(auto_user) - 24), "事故余额 24")
        with self.assertRaises(InsufficientPointsError) as ctx:
            ensure_points_for_run(auto_user, "automation", "flash", reserve=False)
        self.assertIn("当前余额 24 点", str(ctx.exception))
        self.assertGreaterEqual(ctx.exception.estimate.points, 400)


class OverdraftConsumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_overdraft_within_slack_writes_consume_and_negative_balance(self):
        user_id = _new_user()
        adjust_points(user_id, -(get_balance(user_id) - 900), "预估通过后的尾巴")
        # 出价 2 / 2000 token：1_100_000 → 1100 点。余额 900 透支 200，仍在 slack 与地板内。
        after = consume_points(
            user_id,
            "flash",
            0,
            1_100_000,
            "overdraft-ok",
            allow_overdraft=True,
            estimate=800,
        )
        self.assertEqual(after, -200)
        self.assertEqual(get_balance(user_id), -200)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT points, note FROM user_point_transaction "
                "WHERE user_id = ? AND ref_id = ?",
                (user_id, "overdraft-ok"),
            ).fetchone()
        self.assertEqual(row["points"], 1100)
        self.assertEqual(row["note"], "overdraft")

    def test_overdraft_beyond_floor_partial_consume_and_pending(self):
        user_id = _new_user()
        adjust_points(user_id, -get_balance(user_id), "清空")
        after = consume_points(
            user_id,
            "flash",
            0,
            1_000_000,
            "overdraft-floor",
            allow_overdraft=True,
            estimate=800,
        )
        self.assertEqual(after, -500)
        with get_conn() as conn:
            pending = conn.execute(
                "SELECT payload FROM pending_point_charge WHERE ref_id = ?",
                ("overdraft-floor:remainder",),
            ).fetchone()
        self.assertIsNotNone(pending)
        payload = json.loads(pending["payload"])
        self.assertGreater(int(payload["remaining_points"]), 0)
        adjust_points(user_id, 2000, "还债后重放")
        replayed = replay_pending_charges(user_id)
        self.assertGreaterEqual(replayed, 1)
        self.assertGreaterEqual(get_balance(user_id), 0)

    def test_default_consume_still_raises_without_writing(self):
        user_id = _new_user()
        adjust_points(user_id, -get_balance(user_id), "清空")
        with self.assertRaises(InsufficientPointsError):
            consume_points(user_id, "flash", 0, 5000, "aux-no-overdraft")
        with get_conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM user_point_transaction "
                "WHERE user_id = ? AND ref_id = ?",
                (user_id, "aux-no-overdraft"),
            ).fetchone()["n"]
        self.assertEqual(count, 0)

    def test_admin_can_credit_negative_balance_but_not_deduct_more(self):
        user_id = _new_user()
        adjust_points(user_id, -(get_balance(user_id) - 10), "留 10")
        consume_points(
            user_id,
            "flash",
            0,
            200_000,
            "debt-setup",
            allow_overdraft=True,
            estimate=100,
        )
        self.assertLess(get_balance(user_id), 0)
        from app.points import InsufficientPointBalanceError

        with self.assertRaises(InsufficientPointBalanceError):
            adjust_points(user_id, -1, "禁止更深欠费")
        before = get_balance(user_id)
        after = adjust_points(user_id, 50, "还债")
        self.assertEqual(after, before + 50)


class ReservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_second_run_sees_reserved_and_release_restores_available(self):
        user_id = _new_user()
        adjust_points(user_id, -(get_balance(user_id) - 30), "只够一路 aux")
        first = ensure_points_for_run(
            user_id,
            "aux",
            "flash",
            reserve=True,
            ref_id="reserve-a",
        )
        self.assertGreaterEqual(first.points, 20)
        self.assertGreater(get_reserved(user_id), 0)
        self.assertLess(get_available(user_id), 30)
        with self.assertRaises(InsufficientPointsError):
            ensure_points_for_run(
                user_id,
                "aux",
                "flash",
                reserve=True,
                ref_id="reserve-b",
            )
        released = release_run_reservation("reserve-a")
        self.assertGreater(released, 0)
        self.assertEqual(get_reserved(user_id), 0)
        self.assertEqual(get_available(user_id), get_balance(user_id))

    def test_startup_reconcile_zeros_reserved(self):
        user_id = _new_user()
        ensure_points_for_run(
            user_id, "aux", "flash", reserve=True, ref_id="leaked-reserve"
        )
        self.assertGreater(get_reserved(user_id), 0)
        cleared = reconcile_point_reservations()
        self.assertGreaterEqual(cleared, 1)
        self.assertEqual(get_reserved(user_id), 0)
        self.assertEqual(release_run_reservation("leaked-reserve"), 0)


class ChargeHelperFlagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_raise_on_insufficient_false_does_not_raise(self):
        from app.automation_runner import charge_llm_result

        user_id = _new_user()
        adjust_points(user_id, -get_balance(user_id), "清空")
        charge_llm_result(
            user_id,
            {
                "ok": True,
                "answer": "aux 草稿",
                "model": "flash",
                "usage": {"input_tokens": 1000, "output_tokens": 1000},
            },
            "prompt",
            "chat-no-raise",
            raise_on_insufficient=False,
        )


if __name__ == "__main__":
    unittest.main()
