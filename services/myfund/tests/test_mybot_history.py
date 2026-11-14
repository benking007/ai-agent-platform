# -*- coding: utf-8 -*-
"""HistoryPack H0 近窗 + H1 滚动摘要 + H2 结构化焦点。"""
from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot import execute_mybot_run
from app.mybot_history import (
    FocusSymbol,
    HistoryPack,
    assemble_history_pack,
    clip_window_text,
    extract_focus_symbols,
    history_focus_enabled,
    history_pack_enabled,
    history_summary_enabled,
    load_session_focus,
    load_session_summary,
    persist_history_focus,
    refresh_history_summary,
    save_session_focus,
    save_session_summary,
    schedule_history_summary_refresh,
    _compose_rolling_summary,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA
from app.mybot_local import execute_local_turn
from app.mybot_route import local_decision
from app.tests import patch_mybot_local_billing


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _evidence(kwargs: dict) -> str:
    return "\n".join(str(item.get("content") or "") for item in kwargs.get("history") or [])


def _seed_bot() -> tuple[int, int]:
    username = _unique("hist_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
            "VALUES (?, ?, ?, 1, 1)",
            (user_id, "理财师", "稳健"),
        )
        bot_id = int(cur.lastrowid)
    return bot_id, user_id


def _seed_run(
    text: str,
    *,
    bot_id: int | None = None,
    user_id: int | None = None,
    status: str = "running",
    answer: str = "",
) -> tuple[int, int, int]:
    if bot_id is None or user_id is None:
        bot_id, user_id = _seed_bot()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, bot_id, status, text, answer),
        )
        run_id = int(cur.lastrowid)
    return run_id, bot_id, user_id


def _finish_run(run_id: int, answer: str, *, status: str = "succeeded") -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE mybot_run SET status = ?, answer = ?, "
            "finished_at = CURRENT_TIMESTAMP WHERE id = ?",
            (status, answer, int(run_id)),
        )


def _window_text(pack: HistoryPack) -> str:
    return "\n".join(item["content"] for item in pack.messages)


class HistoryPackFlagTests(unittest.TestCase):
    def test_default_on(self):
        with patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MYBOT_HISTORY_PACK", None)
            os.environ.pop("MYBOT_HISTORY_SUMMARY", None)
            os.environ.pop("MYBOT_HISTORY_FOCUS", None)
            self.assertTrue(history_pack_enabled())
            self.assertTrue(history_summary_enabled())
            self.assertTrue(history_focus_enabled())

    def test_opt_out(self):
        with patch.dict("os.environ", {"MYBOT_HISTORY_PACK": "0"}):
            self.assertFalse(history_pack_enabled())
            self.assertFalse(history_summary_enabled())
            self.assertFalse(history_focus_enabled())

    def test_summary_opt_out_keeps_pack(self):
        with patch.dict(
            "os.environ",
            {"MYBOT_HISTORY_PACK": "1", "MYBOT_HISTORY_SUMMARY": "0"},
        ):
            self.assertTrue(history_pack_enabled())
            self.assertFalse(history_summary_enabled())
            self.assertTrue(history_focus_enabled())

    def test_focus_opt_out_keeps_pack(self):
        with patch.dict(
            "os.environ",
            {"MYBOT_HISTORY_PACK": "1", "MYBOT_HISTORY_FOCUS": "0"},
        ):
            self.assertTrue(history_pack_enabled())
            self.assertTrue(history_summary_enabled())
            self.assertFalse(history_focus_enabled())


class HistorySummarySchemaTests(unittest.TestCase):
    def test_schema_registered(self):
        self.assertIn("mybot_history_summary", MYSQL_TABLES)
        self.assertIn("mybot_history_focus", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_history_summary", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_history_focus", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_history_summary", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_history_focus", SCHEMA)
        self.assertLess(
            MYSQL_TABLES.index("mybot_history_focus"),
            MYSQL_TABLES.index("mybot"),
        )
        self.assertLess(
            MYSQL_TABLES.index("mybot_history_summary"),
            MYSQL_TABLES.index("mybot"),
        )


class AssembleHistoryPackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_quote_then_buy_keeps_600570_and_name(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        current_id, _, _ = _seed_run(
            "现在适合买吗", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="现在适合买吗",
        )
        blob = _window_text(pack)
        self.assertIn("600570", blob)
        self.assertIn("恒生电子", blob)
        self.assertEqual(pack.focus_hint, "")
        self.assertEqual(pack.focus_symbols, ())
        self.assertEqual(pack.focus_items, ())
        self.assertFalse(pack.focus_cleared)
        self.assertFalse(pack.stored_focus_used)
        self.assertFalse(pack.summary_used)
        self.assertGreaterEqual(pack.history_turns, 2)
        audit = pack.as_audit()
        self.assertEqual(audit["summary_used"], False)
        self.assertEqual(audit["focus"], [])

    def test_failed_run_keeps_user_intent_but_not_failed_answer(self):
        bot_id, user_id = _seed_bot()
        failed_id, _, _ = _seed_run(
            "000001 价格多少钱", bot_id=bot_id, user_id=user_id
        )
        _finish_run(failed_id, "平安银行 12.3", status="failed")
        ok_id, _, _ = _seed_run("600570 价格多少钱", bot_id=bot_id, user_id=user_id)
        _finish_run(ok_id, "恒生电子现价 20.52")
        current_id, _, _ = _seed_run(
            "现在适合买吗", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="现在适合买吗",
        )
        blob = _window_text(pack)
        self.assertIn("000001", blob)
        self.assertIn("未完成", blob)
        self.assertNotIn("平安银行", blob)
        self.assertIn("600570", blob)
        self.assertIn("恒生电子", blob)
        self.assertEqual(pack.focus_hint, "")

    def test_schedule_wake_prompt_is_not_a_user_turn(self):
        bot_id, user_id = _seed_bot()
        prompt = "提醒用户喝水，一句话即可。"
        answer = "到点啦，起来喝口水吧。"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_run "
                "(user_id, bot_id, status, user_message, answer, origin) "
                "VALUES (?, ?, 'succeeded', ?, ?, 'schedule')",
                (user_id, bot_id, prompt, answer),
            )
        typed_id, _, _ = _seed_run(
            "今天天气如何", bot_id=bot_id, user_id=user_id
        )
        _finish_run(typed_id, "晴。")
        current_id, _, _ = _seed_run(
            "再看一眼", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="再看一眼",
        )
        blob = _window_text(pack)
        self.assertNotIn(prompt, blob)
        self.assertIn(answer, blob)
        self.assertIn("今天天气如何", blob)
        roles = [item["role"] for item in pack.messages]
        self.assertEqual(roles, ["assistant", "user", "assistant"])

    def test_over_budget_trims_older_turns(self):
        older = {"role": "user", "content": "OLD_TURN " + ("甲" * 80)}
        older_ans = {"role": "assistant", "content": "OLD_ANS " + ("乙" * 80)}
        newer = {"role": "user", "content": "600570 价格多少钱"}
        newer_ans = {"role": "assistant", "content": "恒生电子现价 20.52"}
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="现在适合买吗",
            token_budget=80,
            near_window=8,
            turns=[older, older_ans, newer, newer_ans],
        )
        blob = _window_text(pack)
        self.assertNotIn("OLD_TURN", blob)
        self.assertIn("600570", blob)
        self.assertLessEqual(pack.approx_tokens, 80)

    def test_forget_phrase_clears_focus_hint_only(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        current_id, _, _ = _seed_run(
            "忘掉刚才，换个话题", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="忘掉刚才，换个话题",
        )
        blob = _window_text(pack)
        self.assertIn("600570", blob)
        self.assertIn("恒生电子", blob)
        self.assertEqual(pack.focus_hint, "")
        self.assertTrue(pack.focus_cleared)
        self.assertEqual(pack.as_audit()["focus"], [])

    def test_hello_without_window_has_no_stock_focus(self):
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="你好",
            turns=(),
        )
        self.assertEqual(pack.messages, ())
        self.assertEqual(pack.focus_hint, "")
        self.assertEqual(pack.focus_symbols, ())

    def test_clip_skips_tool_json_and_shortens_expert_report(self):
        self.assertEqual(
            clip_window_text(
                json.dumps({"tool": "quote_a_realtime", "data": {"price": 20.5}}),
                role="assistant",
            ),
            "",
        )
        long_report = (
            "# 恒生电子深度研报\n\n"
            "结论先行：短期震荡。\n\n"
            + ("补充段落。\n" * 40)
        )
        clipped = clip_window_text(long_report, role="assistant")
        self.assertIn("恒生电子", clipped)
        self.assertLess(len(clipped), len(long_report))
        self.assertNotIn("补充段落。\n补充段落。\n补充段落。", clipped)

    def test_summary_injected_when_present(self):
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="现在适合买吗",
            turns=[
                {"role": "user", "content": "600570 价格多少钱"},
                {"role": "assistant", "content": "恒生电子现价 20.52"},
            ],
            summary_text="用户持续跟踪恒生电子估值与买点。",
            summary_watermark=42,
        )
        self.assertTrue(pack.summary_used)
        self.assertIn("恒生电子", pack.summary_text)
        self.assertEqual(pack.summary_watermark, 42)
        self.assertGreater(pack.summary_chars, 0)
        audit = pack.as_audit()
        self.assertTrue(audit["summary_used"])
        self.assertEqual(audit["summary_watermark"], 42)
        self.assertGreater(audit["summary_chars"], 0)

    def test_missing_summary_stays_h0_safe(self):
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="现在适合买吗",
            turns=[
                {"role": "user", "content": "600570 价格多少钱"},
                {"role": "assistant", "content": "恒生电子现价 20.52"},
            ],
        )
        self.assertFalse(pack.summary_used)
        self.assertEqual(pack.summary_text, "")
        self.assertEqual(pack.summary_watermark, 0)
        self.assertEqual(pack.focus_hint, "")
        self.assertIn("600570", _window_text(pack))
        self.assertGreaterEqual(pack.history_turns, 2)
        self.assertFalse(pack.as_audit()["summary_used"])

    def test_forget_clears_focus_but_keeps_summary(self):
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="忘掉刚才，换个话题",
            turns=[
                {"role": "user", "content": "600570 价格多少钱"},
                {"role": "assistant", "content": "恒生电子现价 20.52"},
            ],
            summary_text="此前在看恒生电子。",
            summary_watermark=9,
        )
        self.assertEqual(pack.focus_hint, "")
        self.assertTrue(pack.focus_cleared)
        self.assertTrue(pack.summary_used)
        self.assertEqual(pack.summary_text, "此前在看恒生电子。")
        self.assertEqual(pack.as_audit()["focus"], [])

class ExtractFocusTests(unittest.TestCase):
    def test_keeps_latest_a_share_code_and_name(self):
        focus = extract_focus_symbols(
            ("先看 600519 茅台", "再看 600570 恒生电子 20.52")
        )
        self.assertIn("600570", focus)
        self.assertIn("恒生电子", focus)
        self.assertLessEqual(len(focus), 3)

    def test_casual_chinese_does_not_become_focus(self):
        focus = extract_focus_symbols(
            ("600570 现在适合买吗，看看行情多少钱",)
        )
        self.assertIn("600570", focus)
        for noise in ("现在", "适合", "看看", "行情", "多少钱", "价格"):
            self.assertNotIn(noise, focus)

    def test_bare_names_are_not_mapped_to_codes(self):
        focus = extract_focus_symbols(("那茅台呢", "看看恒生电子和宁德时代"))
        self.assertNotIn("600519", focus)
        self.assertNotIn("600570", focus)
        self.assertNotIn("300750", focus)


class ExecuteLocalHistoryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_local_run_agent_keeps_prior_symbol_for_coreference(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        decision = local_decision("现在适合买吗")
        self.assertEqual(decision.destination, "local")
        light = AsyncMock(return_value=AgentResult(answer="仍看恒生电子，不替你下单。"))
        with patch("app.agent_runtime.run_agent", new=light):
            answer = await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
                bot_name="理财师",
            )
        self.assertIn("恒生电子", answer)
        kwargs = light.await_args.kwargs
        self.assertTrue(kwargs["history"])
        self.assertEqual(light.await_args.args[1], "现在适合买吗")
        extra = _evidence(kwargs)
        self.assertNotIn("价格多少钱", kwargs["system_extra"])
        self.assertIn("不是本轮", extra)
        self.assertIn("价格多少钱", extra)
        self.assertIn("20.52", extra)
        self.assertIn("600570", extra)
        self.assertIn("恒生电子", extra)
        self.assertNotIn("当前会话焦点", extra)
        self.assertNotIn("焦点：", extra)
        self.assertIsNone(kwargs["symbols"])
        self.assertEqual(kwargs["max_iter"], 150)
        self.assertEqual(kwargs["context"]["surface"], "mybot_local")

    async def test_forget_clears_focus_hint_on_run_agent(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        decision = local_decision("忘掉刚才")
        light = AsyncMock(return_value=AgentResult(answer="好，换个话题。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="忘掉刚才",
            )
        kwargs = light.await_args.kwargs
        self.assertTrue(kwargs["history"])
        self.assertIn("600570", _evidence(kwargs))
        self.assertIn("不是本轮", _evidence(kwargs))
        self.assertNotIn("当前会话焦点", kwargs["system_extra"])

    async def test_flag_off_skips_history_injection(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        decision = local_decision("现在适合买吗")
        light = AsyncMock(return_value=AgentResult(answer="想买哪一只？"))
        with (
            patch.dict("os.environ", {"MYBOT_HISTORY_PACK": "0"}),
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
            )
        kwargs = light.await_args.kwargs
        self.assertIn(kwargs.get("history"), (None, []))
        self.assertNotIn("当前会话焦点", kwargs["system_extra"])
        self.assertNotIn("较早会话摘要", kwargs["system_extra"])
        self.assertNotIn("不是本轮", kwargs["system_extra"])
        self.assertNotIn("价格多少钱", kwargs["system_extra"])

    async def test_local_run_agent_injects_summary_when_present(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        save_session_summary(
            user_id=user_id,
            bot_id=bot_id,
            summary_text="用户在跟踪恒生电子买点，不要沿用旧价。",
            covered_run_id=prior_id,
        )
        decision = local_decision("现在适合买吗")
        light = AsyncMock(return_value=AgentResult(answer="仍看恒生电子，先查现价。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
                bot_name="理财师",
            )
        kwargs = light.await_args.kwargs
        extra = _evidence(kwargs)
        self.assertIn("较早会话摘要", extra)
        self.assertIn("跟踪恒生电子买点", extra)
        self.assertIn("旧行情不得压过本轮工具新鲜数", extra)
        self.assertIn("600570", extra)
        self.assertIn("价格多少钱", extra)
        self.assertTrue(kwargs["history"])

    async def test_missing_summary_keeps_h0_focus_and_window(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        decision = local_decision("现在适合买吗")
        light = AsyncMock(return_value=AgentResult(answer="仍看恒生电子。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="现在适合买吗",
            )
        kwargs = light.await_args.kwargs
        self.assertNotIn("较早会话摘要", kwargs["system_extra"])
        self.assertNotIn("当前会话焦点", kwargs["system_extra"])
        self.assertNotIn("焦点：", kwargs["system_extra"])
        self.assertIn("价格多少钱", _evidence(kwargs))
        self.assertTrue(kwargs["history"])

    async def test_older_user_turn_is_not_the_answer_question(self):
        """回答阶段不能把近窗里的旧用户原话再排成 user 问题。

        生产 run125：计划仍是「解释市盈率」，思考却以 run119
        「这五条里，合同负债…」开头。invest 带工具时，旧助手轮会被改写成
        user，和本轮问题挤在同一角色里。近窗现在是明确标记的历史证据。
        """
        old_question = "这五条里，合同负债和中期分红，哪个先出问题"
        old_answer = "结论：合同负债更可能先出问题。茅台今天收 1349.98 元，涨 1.12%。"
        current = "请用大约120字解释市盈率，边想边写，不要查行情"
        prior_id, bot_id, user_id = _seed_run(old_question)
        _finish_run(prior_id, old_answer)
        later_id, _, _ = _seed_run(
            "市盈率一句话", bot_id=bot_id, user_id=user_id
        )
        _finish_run(later_id, "市盈率是股价除以每股收益。")
        decision = local_decision(current)
        self.assertEqual(decision.destination, "local")
        light = AsyncMock(return_value=AgentResult(answer="市盈率是股价相对每股收益的倍数。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text=current,
            )
        self.assertEqual(light.await_args.args[1], current)
        self.assertTrue(light.await_args.kwargs["history"])
        extra = _evidence(light.await_args.kwargs)
        self.assertNotIn(current, extra)
        self.assertIn("不是本轮", extra)
        self.assertIn(f"用户：{old_question}", extra)
        self.assertIn("1349.98", extra)
        self.assertLess(extra.index("不是本轮"), extra.index(old_question))


class ExecuteMybotRunHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch_mybot_local_billing())

    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_execute_run_injects_history(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        run_id, _, _ = _seed_run("现在适合买吗", bot_id=bot_id, user_id=user_id)
        light = AsyncMock(return_value=AgentResult(answer="仍锚定恒生电子。"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        kwargs = light.await_args.kwargs
        self.assertTrue(kwargs["history"])
        self.assertEqual(light.await_args.args[1], "现在适合买吗")
        extra = _evidence(kwargs)
        self.assertIn("600570", extra)
        self.assertIn("价格多少钱", extra)
        self.assertIn("恒生电子", extra)
        self.assertNotIn("当前会话焦点", extra)
        self.assertNotIn("焦点：", extra)

class HistorySummaryStoreTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_store_roundtrip_and_extractive_refresh(self):
        bot_id, user_id = _seed_bot()
        last_id = 0
        for index in range(1, 7):
            last_id, _, _ = _seed_run(
                f"OLDER_{index} 看 600570",
                bot_id=bot_id,
                user_id=user_id,
            )
            _finish_run(last_id, f"答 OLDER_{index} 恒生电子现价 20.{index}")
        stored = save_session_summary(
            user_id=user_id,
            bot_id=bot_id,
            summary_text="",
            covered_run_id=0,
        )
        self.assertEqual(stored.summary_text, "")
        loaded = load_session_summary(user_id=user_id, bot_id=bot_id)
        self.assertEqual(loaded.covered_run_id, 0)
        updated = await refresh_history_summary(
            user_id=user_id, bot_id=bot_id, after_run_id=last_id
        )
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertGreater(updated.covered_run_id, 0)
        self.assertTrue(updated.summary_text)
        self.assertNotIn("20.", updated.summary_text)
        self.assertIn("600570", updated.summary_text)
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=last_id + 1,
            current_text="现在适合买吗",
        )
        self.assertTrue(pack.summary_used)
        self.assertGreater(pack.summary_watermark, 0)

    def test_no_refresh_when_within_near_window(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        self.assertFalse(
            schedule_history_summary_refresh(
                user_id=user_id, bot_id=bot_id, after_run_id=prior_id
            )
        )


class HistorySummaryAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch_mybot_local_billing())

    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_async_refresh_does_not_block_light_chat(self):
        bot_id, user_id = _seed_bot()
        for index in range(1, 7):
            prior_id, _, _ = _seed_run(
                f"OLDER_{index} 看 600570",
                bot_id=bot_id,
                user_id=user_id,
            )
            _finish_run(prior_id, f"答 OLDER_{index} 恒生电子")
        run_id, _, _ = _seed_run("现在适合买吗", bot_id=bot_id, user_id=user_id)
        async def completed_answer(*_args, **kwargs):
            # The production runtime also accepts the respond task. A mocked
            # provider must perform that step to model a completed WorkTurn.
            controller = kwargs["context"].get("_mybot_work_turn")
            if controller is not None:
                binding = controller.start_task("respond")
                controller.finish_task(binding, {"status": "completed"},
                    context=kwargs["context"], answer="仍看恒生电子。")
            return AgentResult(answer="仍看恒生电子。")

        light = AsyncMock(side_effect=completed_answer)

        async def _slow_refresh(**_kwargs):
            await asyncio.sleep(5)
            return None

        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_HISTORY_PACK": "1",
                    "MYBOT_HISTORY_SUMMARY": "1",
                },
            ),
            patch("app.agent_runtime.run_agent", new=light),
            patch(
                "app.mybot_history.refresh_history_summary",
                new=AsyncMock(side_effect=_slow_refresh),
            ),
        ):
            t0 = time.monotonic()
            await execute_mybot_run(run_id)
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("恒生电子", row["answer"])

    async def test_execute_run_injects_stored_summary(self):
        prior_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(prior_id, "恒生电子现价 20.52")
        save_session_summary(
            user_id=user_id,
            bot_id=bot_id,
            summary_text="用户持续跟踪恒生电子。",
            covered_run_id=prior_id,
        )
        run_id, _, _ = _seed_run("现在适合买吗", bot_id=bot_id, user_id=user_id)
        light = AsyncMock(return_value=AgentResult(answer="仍锚定恒生电子。"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        extra = _evidence(light.await_args.kwargs)
        self.assertIn("较早会话摘要", extra)
        self.assertIn("持续跟踪恒生电子", extra)

    async def test_llm_polish_used_when_explicitly_enabled(self):
        with (
            patch.dict("os.environ", {"MYBOT_HISTORY_SUMMARY_LLM": "1"}),
            patch(
                "app.mybot_history._llm_summarize",
                new=AsyncMock(return_value="润色后的恒生电子摘要"),
            ),
        ):
            text = await _compose_rolling_summary(
                "",
                [{"role": "user", "content": "600570 价格多少钱"}],
            )
        self.assertEqual(text, "润色后的恒生电子摘要")


class HistoryFocusStoreTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_rule_focus_is_not_revived_after_near_window(self):
        quote_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(quote_id, "恒生电子现价 20.52")
        self.assertTrue(
            persist_history_focus(
                user_id=user_id,
                bot_id=bot_id,
                after_run_id=quote_id,
                user_text="600570 价格多少钱",
                answer="恒生电子现价 20.52",
            )
        )
        last_id = quote_id
        for index in range(9):
            last_id, _, _ = _seed_run(
                f"闲聊_{index} 天气如何",
                bot_id=bot_id,
                user_id=user_id,
            )
            _finish_run(last_id, f"嗯，闲聊_{index} 先不谈票")
            persist_history_focus(
                user_id=user_id,
                bot_id=bot_id,
                after_run_id=last_id,
                user_text=f"闲聊_{index} 天气如何",
                answer=f"嗯，闲聊_{index} 先不谈票",
            )
        current_id, _, _ = _seed_run(
            "现在适合买吗", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="现在适合买吗",
        )
        blob = _window_text(pack)
        self.assertNotIn("600570", blob)
        self.assertNotIn("恒生电子", blob)
        self.assertEqual(pack.focus_hint, "")
        self.assertEqual(pack.focus_symbols, ())
        self.assertEqual(pack.focus_items, ())
        self.assertNotEqual(pack.focus_source, "stored")
        self.assertFalse(pack.stored_focus_used)
        audit = pack.as_audit()
        self.assertEqual(audit["focus"], [])
        self.assertFalse(audit["stored_focus_used"])
        stored = load_session_focus(user_id=user_id, bot_id=bot_id)
        self.assertEqual(stored.items, ())

    def test_clear_phrase_wipes_stored_focus_not_window(self):
        quote_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(quote_id, "恒生电子现价 20.52")
        persist_history_focus(
            user_id=user_id,
            bot_id=bot_id,
            after_run_id=quote_id,
            user_text="600570 价格多少钱",
            answer="恒生电子现价 20.52",
        )
        current_id, _, _ = _seed_run(
            "忘掉刚才，换个话题", bot_id=bot_id, user_id=user_id
        )
        pack = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=current_id,
            current_text="忘掉刚才，换个话题",
            summary_text="此前在看恒生电子。",
            summary_watermark=quote_id,
        )
        self.assertIn("600570", _window_text(pack))
        self.assertEqual(pack.focus_hint, "")
        self.assertTrue(pack.focus_cleared)
        self.assertEqual(pack.focus_source, "cleared")
        self.assertTrue(pack.summary_used)
        persist_history_focus(
            user_id=user_id,
            bot_id=bot_id,
            after_run_id=current_id,
            user_text="忘掉刚才，换个话题",
            answer="好，换个话题。",
        )
        stored = load_session_focus(user_id=user_id, bot_id=bot_id)
        self.assertEqual(stored.items, ())
        later_id, _, _ = _seed_run("现在适合买吗", bot_id=bot_id, user_id=user_id)
        later = assemble_history_pack(
            user_id=user_id,
            bot_id=bot_id,
            before_run_id=later_id,
            current_text="现在适合买吗",
            turns=(
                {"role": "user", "content": "闲聊天气"},
                {"role": "assistant", "content": "今天不错"},
            ),
            stored_focus=stored.items,
        )
        self.assertEqual(later.focus_hint, "")
        self.assertFalse(later.stored_focus_used)

    def test_flag_off_is_heuristic_only_and_skips_writes(self):
        quote_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        _finish_run(quote_id, "恒生电子现价 20.52")
        save_session_focus(
            user_id=user_id,
            bot_id=bot_id,
            items=(FocusSymbol(code="000001", name="平安银行"),),
            last_run_id=quote_id,
        )
        with patch.dict("os.environ", {"MYBOT_HISTORY_FOCUS": "0"}):
            self.assertFalse(
                persist_history_focus(
                    user_id=user_id,
                    bot_id=bot_id,
                    after_run_id=quote_id + 99,
                    user_text="600519 茅台呢",
                    answer="贵州茅台现价 1600",
                )
            )
            current_id, _, _ = _seed_run(
                "现在适合买吗", bot_id=bot_id, user_id=user_id
            )
            pack = assemble_history_pack(
                user_id=user_id,
                bot_id=bot_id,
                before_run_id=current_id,
                current_text="现在适合买吗",
            )
        self.assertEqual(pack.focus_hint, "")
        self.assertNotIn("000001", pack.focus_hint)
        self.assertIn("600570", _window_text(pack))
        self.assertEqual(pack.focus_source, "none")
        self.assertFalse(pack.stored_focus_used)
        stored = load_session_focus(user_id=user_id, bot_id=bot_id)
        self.assertEqual(stored.items[0].code, "000001")
        self.assertEqual(stored.last_run_id, quote_id)

    def test_name_and_stored_focus_are_not_injected(self):
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="那茅台呢",
            turns=(
                {"role": "user", "content": "闲聊天气"},
                {"role": "assistant", "content": "今天不错"},
            ),
            stored_focus=(FocusSymbol(code="600519", name="贵州茅台"),),
        )
        self.assertEqual(pack.focus_items, ())
        self.assertEqual(pack.focus_hint, "")
        self.assertNotIn("600519", pack.focus_hint)
        self.assertFalse(pack.stored_focus_used)

    async def test_execute_run_persists_focus_row(self):
        run_id, bot_id, user_id = _seed_run("600570 价格多少钱")
        light = AsyncMock(return_value=AgentResult(answer="恒生电子现价 20.52"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
        ):
            await execute_mybot_run(run_id)
        stored = load_session_focus(user_id=user_id, bot_id=bot_id)
        self.assertEqual(stored.items, ())


class FactualHistoryInjectionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_hk_five_digit_is_kept_for_routing(self):
        from app.mybot_route import extract_symbols

        self.assertEqual(extract_symbols("09880"), (("09880",), "hk"))
        self.assertEqual(extract_symbols("看看 09880"), (("09880",), "hk"))
        decision = local_decision("09880")
        self.assertEqual(decision.symbols, ("09880",))
        self.assertEqual(decision.market, "hk")

    def test_markup_and_answer_urls_do_not_become_focus(self):
        dirty = (
            '<div class="card">适合看看茅台</div>'
            '<a href="https://example.com/q/544975/159934/600519">链接</a>'
            '```json\n{"tool":"quote_a_realtime","data":{"px":1}}\n```'
            "<!-- note --><symbol>09880</symbol>"
        )
        cleaned = clip_window_text(dirty, role="assistant")
        self.assertIn("09880", cleaned)
        self.assertIn("茅台", cleaned)
        self.assertNotIn("<div", cleaned)
        self.assertNotIn("<symbol", cleaned)
        self.assertNotIn("544975", cleaned)
        self.assertNotIn("159934", cleaned)
        self.assertNotIn("600519", cleaned)
        self.assertNotIn("quote_a_realtime", cleaned)
        pack = assemble_history_pack(
            user_id=1,
            bot_id=1,
            current_text="多少价格买合适",
            turns=[
                {"role": "user", "content": "09880 怎么样"},
                {"role": "assistant", "content": dirty},
            ],
            stored_focus=(FocusSymbol(code="600519", name="贵州茅台"),),
        )
        blob = _window_text(pack)
        self.assertIn("09880", blob)
        self.assertNotIn("600519", blob)
        self.assertNotIn("544975", blob)
        self.assertNotIn("焦点：", blob)
        self.assertEqual(pack.focus_hint, "")
        self.assertEqual(pack.focus_items, ())
        self.assertFalse(pack.stored_focus_used)

    async def test_followup_does_not_bind_dirty_stored_focus(self):
        prior_id, bot_id, user_id = _seed_run("09880 怎么样")
        _finish_run(
            prior_id,
            '<p>茅台</p> https://cdn.example/544975/600519 <b>现价</b>',
        )
        save_session_focus(
            user_id=user_id,
            bot_id=bot_id,
            items=(FocusSymbol(code="600519", name="贵州茅台"),),
            last_run_id=prior_id,
        )
        decision = local_decision("多少价格买合适")
        self.assertEqual(decision.symbols, ())
        light = AsyncMock(return_value=AgentResult(answer="先看你刚才说的代码。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="多少价格买合适",
            )
        extra = _evidence(light.await_args.kwargs)
        marker = "更早轮次只供指代"
        self.assertIn(marker, extra)
        history = extra.split(marker, 1)[1]
        self.assertIn("09880", history)
        self.assertNotIn("600519", history)
        self.assertNotIn("544975", history)
        self.assertNotIn("当前会话焦点", extra)
        self.assertNotIn("焦点：", extra)
        self.assertIsNone(light.await_args.kwargs["symbols"])

    async def test_current_hk_symbol_is_not_replaced_by_stored_focus(self):
        bot_id, user_id = _seed_bot()
        save_session_focus(
            user_id=user_id,
            bot_id=bot_id,
            items=(FocusSymbol(code="600519", name="贵州茅台"),),
            last_run_id=1,
        )
        decision = local_decision("09880")
        light = AsyncMock(return_value=AgentResult(answer="港股 09880。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=user_id,
                bot_id=bot_id,
                text="09880",
            )
        self.assertEqual(light.await_args.kwargs["symbols"], ["09880"])
        self.assertNotIn("当前会话焦点", light.await_args.kwargs["system_extra"])


if __name__ == "__main__":
    unittest.main()
