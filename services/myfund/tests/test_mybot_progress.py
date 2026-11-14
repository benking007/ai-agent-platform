# -*- coding: utf-8 -*-
"""Jev UX：派发/交付短进度气泡。LLM 润色失败用模板，不挡 ExpertCall。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import asyncio
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.db import get_conn, init_db, table_columns
from app.expert import ExpertCallError
from app.mybot import _run_dict
from app.mybot_dispatch import DispatchBrief
from app.mybot_progress import (
    KIND_READOUT,
    PHASE_COMPLETE,
    PHASE_DISPATCH,
    ProgressNote,
    compose_progress_note,
    emit_progress_ack,
    fallback_progress_note,
    fallback_readout_note,
    persist_progress_note,
    progress_ack_enabled,
    progress_notes_for_api,
    readout_material,
    readout_timeout_sec,
)
from app.schema_mysql import MYSQL_SCHEMA
from app.schema_sqlite import SCHEMA


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_bot(*, peer_name: str | None = None) -> tuple[int, int]:
    username = _unique("prog_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        peer_id = None
        if peer_name:
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
                "VALUES (?, ?, ?, 1, 1)",
                (user_id, peer_name, "peer"),
            )
            peer_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted, "
            "delivery_peer_bot_id) VALUES (?, ?, ?, 1, 1, ?)",
            (user_id, "进度测", "稳一点说", peer_id),
        )
        bot_id = int(cur.lastrowid)
    return bot_id, user_id


def _seed_run(
    text: str, *, bot_id: int | None = None, user_id: int | None = None
) -> tuple[int, int, int]:
    if bot_id is None or user_id is None:
        bot_id, user_id = _seed_bot()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
            "VALUES (?, ?, 'running', ?)",
            (user_id, bot_id, text),
        )
        run_id = int(cur.lastrowid)
    return run_id, bot_id, user_id


def _progress_json(run_id: int) -> dict:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT progress_json FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()
    if row is None:
        return {}
    raw = row["progress_json"]
    if not raw:
        return {}
    return json.loads(raw)


async def execute_mybot_run(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch directly; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


class _ExpertResult:
    envelope = {
        "status": "succeeded",
        "answer": {"text": "专家接管"},
        "error": {},
    }


class FlagAndFallbackTests(unittest.TestCase):
    def test_default_on_and_off_values(self):
        with patch.dict("os.environ", {"MYBOT_PROGRESS_ACK": ""}):
            self.assertTrue(progress_ack_enabled())
        with patch.dict("os.environ", {"MYBOT_PROGRESS_ACK": "0"}):
            self.assertFalse(progress_ack_enabled())
        with patch.dict("os.environ", {"MYBOT_PROGRESS_ACK": "off"}):
            self.assertFalse(progress_ack_enabled())

    def test_fallback_names_agent_and_is_short(self):
        dispatch = fallback_progress_note(phase=PHASE_DISPATCH, agent_name="麦复AI专家")
        complete = fallback_progress_note(phase=PHASE_COMPLETE, agent_name="研究助手")
        self.assertTrue(dispatch.fallback)
        self.assertIn("麦复AI专家", dispatch.text)
        self.assertIn("对话", dispatch.text)
        self.assertTrue(complete.fallback)
        self.assertIn("研究助手", complete.text)
        self.assertIn("下面", complete.text)
        self.assertLess(len(dispatch.text), 80)

    def test_api_notes_keep_phase_order(self):
        notes = progress_notes_for_api(
            {
                "complete": {"text": "做完了", "fallback": 1, "agent": "A"},
                "dispatch": {"text": "已发出", "fallback": 0, "agent": "A"},
            }
        )
        self.assertEqual([item["phase"] for item in notes], ["dispatch", "complete"])
        self.assertFalse(notes[0]["fallback"])
        self.assertTrue(notes[1]["fallback"])


class SchemaTests(unittest.TestCase):
    def test_progress_json_in_create_table(self):
        self.assertIn("progress_json", SCHEMA)
        self.assertIn("progress_json", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_run", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_run", MYSQL_SCHEMA)


class ComposeNoteTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_llm_success_uses_polished_text(self):
        llm = AsyncMock(return_value=AgentResult(answer="已经交给麦复AI专家了，好了会回到这。"))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_DISPATCH,
                user_text="帮我写一份茅台深度研报",
                persona="稳一点说",
                bot_name="进度测",
                bot_id=1,
                user_id=1,
                agent_name="麦复AI专家",
            )
        self.assertFalse(note.fallback)
        self.assertEqual(note.text, "已经交给麦复AI专家了，好了会回到这。")
        self.assertEqual(llm.await_args.kwargs["tools_allowlist"], [])
        self.assertEqual(llm.await_args.kwargs["max_iter"], 1)
        self.assertEqual(
            llm.await_args.kwargs["context"]["surface"], "mybot_progress_ack"
        )
        self.assertTrue(llm.await_args.kwargs["context"]["_accept_short_final"])
        self.assertIn("茅台", llm.await_args.args[1])
        self.assertIn("稳一点说", llm.await_args.kwargs["system_extra"])

    async def test_llm_failure_falls_back_to_template(self):
        llm = AsyncMock(side_effect=RuntimeError("llm down"))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我写一份茅台深度研报",
                agent_name="麦复AI专家",
            )
        self.assertTrue(note.fallback)
        self.assertIn("麦复AI专家", note.text)
        self.assertIn("完成", note.text)

    async def test_llm_timeout_falls_back_to_template(self):
        async def _slow(*_args, **_kwargs):
            await asyncio.sleep(1)
            return AgentResult(answer="不该用到")

        with (
            patch.dict("os.environ", {"MYBOT_PROGRESS_ACK_TIMEOUT_SEC": "0.05"}),
            patch("app.mybot_progress.run_agent", new=_slow),
        ):
            note = await compose_progress_note(
                phase=PHASE_DISPATCH,
                user_text="帮我写一份茅台深度研报",
                agent_name="麦复AI专家",
            )
        self.assertTrue(note.fallback)
        self.assertIn("已发给麦复AI专家", note.text)

    async def test_echo_or_report_falls_back(self):
        text = "帮我写一份茅台深度研报"
        llm = AsyncMock(return_value=AgentResult(answer=text))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(phase=PHASE_DISPATCH, user_text=text)
        self.assertTrue(note.fallback)
        self.assertNotEqual(note.text, text)

    async def test_agent_answer_becomes_readout_not_a_second_done_line(self):
        source = (
            "茅台估值中性。未来三年自由现金流折现约 1.6 万亿，"
            "分红率维持 50% 以上。风险是需求不及预期。"
        )
        drafted = "我的看法是估值中性偏贵，你可以接着问分红能不能撑住这个价。"
        llm = AsyncMock(return_value=AgentResult(answer=drafted))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                persona="稳一点说",
                bot_name="进度测",
                bot_id=1,
                user_id=1,
                agent_name="麦复AI专家",
                agent_answer=source,
            )
        canned = (
            "我看过麦复AI专家交来的材料了，没有把原文再贴一遍。"
            "你要接着问判断、风险或下一步，直接说。"
        )
        self.assertEqual(note.kind, KIND_READOUT)
        self.assertEqual(note.phase, PHASE_COMPLETE)
        self.assertFalse(note.fallback)
        self.assertEqual(note.text, drafted)
        self.assertNotEqual(note.text, canned)
        self.assertNotIn("没有把原文再贴一遍", note.text)
        self.assertNotIn("已经完成", note.text)
        self.assertNotIn(source[:24], note.text)
        self.assertEqual(llm.await_args.kwargs["role"], "summarize")
        self.assertEqual(llm.await_args.kwargs["tools_allowlist"], [])
        self.assertEqual(llm.await_args.kwargs["max_iter"], 1)
        self.assertLessEqual(llm.await_args.kwargs["max_tokens"], 1200)
        self.assertEqual(
            llm.await_args.kwargs["context"]["surface"], "mybot_agent_readout"
        )
        self.assertTrue(llm.await_args.kwargs["context"]["_skip_todo_plan"])
        self.assertIn("稳一点说", llm.await_args.kwargs["system_extra"])
        self.assertIn("你的结论", llm.await_args.kwargs["system_extra"])
        self.assertIn("主要风险", llm.await_args.kwargs["system_extra"])
        self.assertIn(source[:24], llm.await_args.args[1])
        self.assertGreater(readout_timeout_sec(), 8.0)

    async def test_readout_echo_or_done_line_falls_back(self):
        source = "茅台估值中性。未来三年自由现金流折现约 1.6 万亿，分红率维持 50% 以上。"
        llm = AsyncMock(return_value=AgentResult(answer="已经完成，结果在下面。"))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer=source,
            )
        self.assertEqual(note.kind, KIND_READOUT)
        self.assertTrue(note.fallback)
        self.assertEqual(note.agent_name, "麦复AI专家")
        self.assertEqual(note.text, "可以查看上方结果，或继续提问。")
        self.assertNotIn("已经完成", note.text)
        self.assertNotIn(source[:12], note.text)
        echoed = fallback_readout_note(agent_name="麦复AI专家")
        self.assertEqual(note.text, echoed.text)
        self.assertNotIn("没有把原文再贴一遍", note.text)

    async def test_title_mention_stays_llm_text_not_the_canned_line(self):
        source = (
            "茅台估值中性。未来三年自由现金流折现约 1.6 万亿，分红率维持 50% 以上。"
            "风险是需求不及预期。"
        )
        opening = source[:80]
        drafted = (
            f"我先接这一句：{opening}"
            "整体我站中性偏贵。分红率 50% 是材料里写明的，风险是需求。"
            "你下一步可以问现金流能不能撑住这个价。"
        )
        canned = (
            "我看过麦复AI专家交来的材料了，没有把原文再贴一遍。"
            "你要接着问判断、风险或下一步，直接说。"
        )
        llm = AsyncMock(return_value=AgentResult(answer=drafted))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer=source,
            )
        self.assertFalse(note.fallback)
        self.assertEqual(note.text, drafted)
        self.assertNotEqual(note.text, canned)
        self.assertIn("1.6 万亿", note.text)
        self.assertIn("分红率 50%", note.text)

    async def test_canned_model_output_is_not_shipped(self):
        source = "茅台估值中性。未来三年自由现金流折现约 1.6 万亿，分红率维持 50% 以上。"
        canned = (
            "我看过麦复AI专家交来的材料了，没有把原文再贴一遍。"
            "你要接着问判断、风险或下一步，直接说。"
        )
        llm = AsyncMock(return_value=AgentResult(answer=canned))
        with patch("app.mybot_progress.run_agent", new=llm):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer=source,
            )
        self.assertTrue(note.fallback)
        self.assertEqual(note.kind, KIND_READOUT)
        self.assertNotEqual(note.text, canned)
        self.assertEqual(note.text, "可以查看上方结果，或继续提问。")
        self.assertNotIn("没有把原文再贴一遍", note.text)

    def test_readout_material_keeps_a_conclusion_past_the_old_prefix(self):
        preamble = "前言铺垫，这里没有结论。" * 400
        conclusion = "估值中性，未来三年自由现金流折现约 1.6 万亿。主要风险是需求不及预期。"
        source = f"# 茅台深度\n\n{preamble}\n\n## 结论\n\n{conclusion}\n"
        self.assertGreater(len(source), 3500)
        self.assertNotIn("1.6 万亿", source[:3500])
        material = readout_material(source)
        self.assertIn("标题：茅台深度", material)
        self.assertIn("1.6 万亿", material)
        self.assertIn("需求不及预期", material)
        self.assertLess(material.count("前言铺垫"), 30)

    async def test_readout_prompt_includes_the_late_conclusion(self):
        preamble = "前言铺垫，这里没有结论。" * 400
        conclusion = "估值中性，未来三年自由现金流折现约 1.6 万亿。主要风险是需求不及预期。"
        source = f"# 茅台深度\n\n{preamble}\n\n## 风险\n\n需求不及预期会压估值。\n\n## 结论\n\n{conclusion}\n"
        llm = AsyncMock(return_value=AgentResult(answer="先不看"))
        with patch("app.mybot_progress.run_agent", new=llm):
            await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer=source,
            )
        prompt = llm.await_args.args[1]
        self.assertIn("1.6 万亿", prompt)
        self.assertIn("标题：茅台深度", prompt)
        self.assertIn("【结论】", prompt)

    async def test_readout_wait_uses_budget_above_eight_seconds(self):
        seen = {}
        real_wait = asyncio.wait_for

        async def _spy(awaitable, timeout=None):
            seen["timeout"] = timeout
            return await real_wait(awaitable, timeout=timeout)

        drafted = "我的看法是估值中性，分红率 50% 还能撑，风险是需求，下一步可以问现金流。"
        llm = AsyncMock(return_value=AgentResult(answer=drafted))
        with (
            patch("app.mybot_progress.asyncio.wait_for", new=_spy),
            patch("app.mybot_progress.run_agent", new=llm),
        ):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer="茅台估值中性。分红率维持 50% 以上。风险是需求不及预期。",
            )
        self.assertGreater(seen["timeout"], 8)
        self.assertGreaterEqual(seen["timeout"], 20)
        self.assertEqual(note.text, drafted)
        self.assertFalse(note.fallback)

    async def test_readout_over_budget_uses_emergency_line_not_canned(self):
        canned = (
            "我看过麦复AI专家交来的材料了，没有把原文再贴一遍。"
            "你要接着问判断、风险或下一步，直接说。"
        )

        async def _slow(*_args, **_kwargs):
            await asyncio.sleep(0.2)
            return AgentResult(answer="不该用到的解读")

        with (
            patch("app.mybot_progress.READOUT_TIMEOUT_SEC", 0.05),
            patch("app.mybot_progress.run_agent", new=_slow),
        ):
            note = await compose_progress_note(
                phase=PHASE_COMPLETE,
                user_text="帮我看茅台",
                agent_name="麦复AI专家",
                agent_answer="茅台估值中性。分红率维持 50% 以上。风险是需求不及预期。",
            )
        self.assertTrue(note.fallback)
        self.assertEqual(note.kind, KIND_READOUT)
        self.assertNotEqual(note.text, canned)
        self.assertEqual(note.text, "可以查看上方结果，或继续提问。")
        self.assertNotIn("没有把原文再贴一遍", note.text)


class PersistAndEmitTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_persist_merges_phases(self):
        run_id, _bot_id, _user_id = _seed_run("帮我写一份茅台深度研报")
        self.assertTrue(
            persist_progress_note(
                run_id,
                PHASE_DISPATCH,
                fallback_progress_note(phase=PHASE_DISPATCH, agent_name="麦复AI专家"),
            )
        )
        self.assertTrue(
            persist_progress_note(
                run_id,
                PHASE_COMPLETE,
                fallback_progress_note(phase=PHASE_COMPLETE, agent_name="麦复AI专家"),
            )
        )
        payload = _progress_json(run_id)
        self.assertIn("dispatch", payload)
        self.assertIn("complete", payload)
        notes = progress_notes_for_api(payload)
        self.assertEqual([item["phase"] for item in notes], ["dispatch", "complete"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM mybot_run WHERE id = ?", (run_id,)
            ).fetchone()
        view = _run_dict(row)
        self.assertEqual([item["phase"] for item in view["progress_notes"]], ["dispatch", "complete"])
        self.assertEqual(view["progress_notes"][0]["text"], payload["dispatch"]["text"])

    def test_resolve_peer_bot_display_name(self):
        from app.mybot_progress import resolve_progress_agent_name

        bot_id, user_id = _seed_bot(peer_name="研究助手")
        self.assertEqual(
            resolve_progress_agent_name(user_id=user_id, bot_id=bot_id),
            "研究助手",
        )

    def test_sqlite_column_exists_after_init(self):
        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
        self.assertIn("progress_json", cols)

    async def test_emit_off_skips_write(self):
        run_id, bot_id, user_id = _seed_run("帮我写一份茅台深度研报")
        compose = AsyncMock(side_effect=AssertionError("flag off must not polish"))
        with (
            patch.dict("os.environ", {"MYBOT_PROGRESS_ACK": "0"}),
            patch("app.mybot_progress.compose_progress_note", new=compose),
        ):
            note = await emit_progress_ack(
                run_id=run_id,
                phase=PHASE_DISPATCH,
                user_text="帮我写一份茅台深度研报",
                bot_id=bot_id,
                user_id=user_id,
            )
        self.assertIsNone(note)
        compose.assert_not_called()
        self.assertEqual(_progress_json(run_id), {})


class ExecuteProgressTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_expert_path_emits_dispatch_then_complete(self):
        user_text = "帮我写一份茅台深度研报"
        drafted = (
            "## 需求背景\n无更多上下文\n\n"
            "## 目标\n写研报。\n\n"
            f"## 需求内容\n> {user_text}\n\n"
            "## 实现指引\n禁止编造。\n\n"
            "## 交付要求\n中文。"
        )
        compose_brief = AsyncMock(
            return_value=DispatchBrief(
                text=drafted,
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )
        seen_dispatch_before_expert = {"ok": False}

        async def _expert(*_args, **_kwargs):
            run_id = int(str(_kwargs.get("idempotency_key") or "").rsplit(":", 1)[-1])
            payload = _progress_json(run_id)
            seen_dispatch_before_expert["ok"] = "dispatch" in payload
            self.assertTrue(str(payload["dispatch"]["text"]).strip())
            return _ExpertResult()

        polish = AsyncMock(
            side_effect=[
                ProgressNote(
                    text="分析已经交给麦复AI专家，好了会回到这。",
                    fallback=False,
                    phase=PHASE_DISPATCH,
                    agent_name="麦复AI专家",
                ),
                ProgressNote(
                    text="麦复AI专家写完了，结果在下面。",
                    fallback=False,
                    phase=PHASE_COMPLETE,
                    agent_name="麦复AI专家",
                ),
            ]
        )
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose_brief),
            patch("app.mybot_progress.compose_progress_note", new=polish),
            patch("app.mybot.create_expert_call", new=AsyncMock(side_effect=_expert)),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        self.assertTrue(seen_dispatch_before_expert["ok"])
        self.assertEqual(polish.await_count, 2)
        self.assertEqual(polish.await_args_list[0].kwargs["phase"], PHASE_DISPATCH)
        self.assertFalse(str(polish.await_args_list[0].kwargs.get("agent_answer") or "").strip())
        self.assertEqual(polish.await_args_list[1].kwargs["phase"], PHASE_COMPLETE)
        self.assertEqual(polish.await_args_list[1].kwargs["agent_answer"], "专家接管")
        payload = _progress_json(run_id)
        self.assertEqual(
            payload["dispatch"]["text"], "分析已经交给麦复AI专家，好了会回到这。"
        )
        self.assertEqual(payload["complete"]["text"], "麦复AI专家写完了，结果在下面。")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "专家接管")

    async def test_polish_failure_still_creates_expert_call(self):
        user_text = "帮我写一份茅台深度研报"
        compose_brief = AsyncMock(
            return_value=DispatchBrief(
                text="## 需求背景\n无更多上下文\n\n## 目标\n写。\n\n"
                f"## 需求内容\n> {user_text}\n\n## 实现指引\n禁编。\n\n"
                "## 交付要求\n中文。",
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )
        expert = AsyncMock(return_value=_ExpertResult())
        polish = AsyncMock(side_effect=RuntimeError("polish crashed"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose_brief),
            patch("app.mybot_progress.compose_progress_note", new=polish),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        self.assertEqual(expert.await_args.kwargs["input_text"], compose_brief.return_value.text)
        payload = _progress_json(run_id)
        self.assertTrue(payload["dispatch"]["fallback"])
        self.assertTrue(payload["complete"]["fallback"])
        self.assertIn("麦复AI专家", payload["dispatch"]["text"])
        self.assertEqual(payload["complete"]["agent"], "麦复AI专家")
        self.assertEqual(payload["complete"]["text"], "可以查看上方结果，或继续提问。")
        self.assertEqual(payload["complete"].get("kind"), "readout")
        self.assertNotIn("已经完成", payload["complete"]["text"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "专家接管")

    async def test_local_path_does_not_emit_progress(self):
        emit = AsyncMock(side_effect=AssertionError("local must not progress ack"))
        local = AsyncMock(return_value="行情 1680")
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.emit_progress_ack", new=emit),
            patch("app.mybot.execute_local_turn", new=local),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run("600519 现在多少钱")
            await execute_mybot_run(run_id)
        local.assert_awaited_once()
        emit.assert_not_called()
        expert.assert_not_called()
        self.assertEqual(_progress_json(run_id), {})

    async def test_flag_off_still_dispatches_without_notes(self):
        user_text = "帮我写一份茅台深度研报"
        compose_brief = AsyncMock(
            return_value=DispatchBrief(
                text="## 需求背景\n无\n\n## 目标\n写。\n\n"
                f"## 需求内容\n> {user_text}\n\n## 实现指引\n禁。\n\n"
                "## 交付要求\n中文。",
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )
        expert = AsyncMock(return_value=_ExpertResult())
        polish = AsyncMock(side_effect=AssertionError("flag off must not polish"))
        with (
            patch.dict(
                "os.environ",
                {"MYBOT_DECISION_ROUTING": "off", "MYBOT_PROGRESS_ACK": "0"},
            ),
            patch("app.mybot.compose_dispatch_brief", new=compose_brief),
            patch("app.mybot_progress.compose_progress_note", new=polish),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        polish.assert_not_called()
        self.assertEqual(_progress_json(run_id), {})

    async def test_failed_expert_keeps_dispatch_skips_complete(self):
        user_text = "帮我写一份茅台深度研报"
        compose_brief = AsyncMock(
            return_value=DispatchBrief(
                text="## 需求背景\n无\n\n## 目标\n写。\n\n"
                f"## 需求内容\n> {user_text}\n\n## 实现指引\n禁。\n\n"
                "## 交付要求\n中文。",
                fallback=False,
                user_text=user_text,
                exec_text=user_text,
            )
        )
        expert = AsyncMock(side_effect=ExpertCallError("expert_internal", "boom"))
        polish = AsyncMock(
            return_value=ProgressNote(
                text="已经发给麦复AI专家了。",
                fallback=False,
                phase=PHASE_DISPATCH,
                agent_name="麦复AI专家",
            )
        )
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=compose_brief),
            patch("app.mybot_progress.compose_progress_note", new=polish),
            patch("app.mybot.create_expert_call", new=expert),
        ):
            run_id, _bot_id, _user_id = _seed_run(user_text)
            await execute_mybot_run(run_id)
        expert.assert_awaited_once()
        self.assertEqual(polish.await_count, 1)
        payload = _progress_json(run_id)
        self.assertIn("dispatch", payload)
        self.assertNotIn("complete", payload)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM mybot_run WHERE id = ?", (run_id,)
            ).fetchone()
        self.assertEqual(row["status"], "failed")


if __name__ == "__main__":
    unittest.main()
