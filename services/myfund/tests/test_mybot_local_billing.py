# -*- coding: utf-8 -*-
"""MyBot L1 本地回合积分：闸门、扣点与定价 A。"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot_billing import MYBOT_LOCAL_SURFACE, billing_ref_id, charge_local_turn, gate_local_turn
from app.mybot_local import execute_local_turn
from app.mybot_route import classify_mybot_intent
from app.points import InsufficientPointsError, consume_points, get_balance
from app.tests import patch_mybot_local_billing, set_points_balance


class MybotLocalBillingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_pricing_a_consume_formula(self) -> None:
        user_id = 88001
        set_points_balance(user_id, 10_000)
        # round(1000/2000*0.31)+round(2000/2000*2.43)=0+2=2
        balance = consume_points(
            user_id,
            "mybot_flash",
            1000,
            2000,
            "pricing-a-sample",
        )
        self.assertEqual(balance, 9998)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT price_per_1k_input, price_per_1k_output FROM model WHERE `key` = 'flash'"
            ).fetchone()
        if row is not None:
            self.assertAlmostEqual(float(row["price_per_1k_input"]), 0.31)
            self.assertAlmostEqual(float(row["price_per_1k_output"]), 2.43)

    async def test_gate_blocks_zero_balance_before_run_agent(self) -> None:
        user_id = 88002
        set_points_balance(user_id, 0)
        decision = classify_mybot_intent("你好")
        light = AsyncMock(return_value=AgentResult(answer="hi", usage={"input_tokens": 10, "output_tokens": 5}))
        with patch("app.agent_runtime.run_agent", new=light):
            with self.assertRaises(InsufficientPointsError):
                await execute_local_turn(
                    decision,
                    user_id=user_id,
                    bot_id=1,
                    text="你好",
                    run_id=501,
                )
        light.assert_not_awaited()

    async def test_successful_turn_charges_idempotently(self) -> None:
        user_id = 88003
        set_points_balance(user_id, 10_000)
        decision = classify_mybot_intent("600519 现在多少钱")
        usage = {"input_tokens": 2000, "output_tokens": 2000, "cached_input_tokens": 0}
        light = AsyncMock(return_value=AgentResult(answer="现价 1400。", usage=usage))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=2,
                text="600519 现在多少钱",
                run_id=777,
            )
        ref = billing_ref_id(777)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT points, ref_id, model_key FROM user_point_transaction "
                "WHERE user_id = ? AND ref_id = ?",
                (user_id, ref),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["points"], 2)
        before = get_balance(user_id)
        charge_local_turn(
            user_id,
            "mybot_flash",
            AgentResult(answer="x", usage=usage),
            777,
            prompt="600519",
        )
        self.assertEqual(get_balance(user_id), before)

    def test_surface_and_ref_helpers(self) -> None:
        self.assertEqual(MYBOT_LOCAL_SURFACE, "mybot_local")
        self.assertEqual(billing_ref_id(42), "mybot-run:42")

    async def test_tests_can_skip_billing_with_helper(self) -> None:
        decision = classify_mybot_intent("你好")
        light = AsyncMock(return_value=AgentResult(answer="ok"))
        with patch_mybot_local_billing(), patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=1,
                bot_id=1,
                text="你好",
                run_id=999,
            )
        light.assert_awaited()


if __name__ == "__main__":
    unittest.main()
