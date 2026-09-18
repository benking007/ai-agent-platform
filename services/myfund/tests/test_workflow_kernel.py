"""工作流内核 ``app.workflow.kernel``（Phase 1-C 第二刀）的单元测试。

端到端行为（材料注入文案、DB/manifest/通知）由 ``app/tests/test_workflow_runner.py`` 与
``tests/test_workflow_dual_trigger.py`` 钉死；这里只测内核自身：每阶段产出的
``NodeResult`` 形状、未激活/未返回/未跑到三种补记、材料装配顺序、trace 失败不阻断。
"""

from __future__ import annotations

import asyncio
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.workflow import kernel as kernel_mod
from app.workflow.kernel import (
    HANDLER_NO_OUTCOME,
    STAGE_HARNESS,
    STAGE_MATERIAL,
    STAGE_NOTIFY,
    STAGE_SENTINEL,
    STAGE_UNREACHED,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    NodeResult,
    RunContext,
    WorkflowKernel,
    material_stage_name,
)
from app.workflow.nodes import MaterialOutcome, material_types
from app.workflow.nodes import data_api as data_api_node
from app.workflow.nodes import data_factor as data_factor_node
from app.workflow.nodes import notify as notify_node
from app.workflow.plan import compile_workflow
from app.workflow_sentinels import NoHit


def definition(*, sentinel=False, notify=True):
    nodes = [
        {"id": "f", "type": "data_factor", "data": {"factorKey": "rsi"}},
        {"id": "a", "type": "data_api", "data": {"endpoint": "/api/v1/quote"}},
        {"id": "p", "type": "prompt", "data": {"text": "分析 600519.SH"}},
        {"id": "o", "type": "output", "data": {"format": "markdown"}},
    ]
    edges = [("f", "p"), ("a", "p"), ("p", "o")]
    if notify:
        nodes.append({"id": "n", "type": "notify", "data": {"channel": "feishu"}})
        edges.append(("o", "n"))
    if sentinel:
        nodes.insert(
            0,
            {
                "id": "s",
                "type": "data_script",
                "data": {"scriptKey": "market_quote", "params": {}},
            },
        )
        edges.insert(0, ("s", "p"))
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": nodes,
                "edges": [
                    {"id": f"e{i}", "source": src, "target": dst}
                    for i, (src, dst) in enumerate(edges)
                ],
            }
        }
    }


class FakeTrace:
    def __init__(self, *, fail=False):
        self.events = []
        self.fail = fail

    def record_event(self, event):
        if self.fail:
            raise RuntimeError("trace sink down")
        self.events.append(dict(event))

    def record_tool_call(self, **kwargs):
        self.events.append({"kind": "tool_call", **kwargs})


def make_kernel(defn=None, *, trace=None, deadline=None):
    plan = compile_workflow(defn or definition())
    ctx = RunContext(
        user_id=1,
        task_id=7,
        run_id=42,
        run_root=Path("/tmp/kernel-test"),
        trace=trace if trace is not None else FakeTrace(),
        settings=SimpleNamespace(workflow_wrapup_window_sec=30),
        cancel_event=threading.Event(),
        deadline=deadline if deadline is not None else time.monotonic() + 60,
        task_name="内核测试",
    )
    return WorkflowKernel(plan, ctx)


def run_inline(callback, **_kwargs):
    """替代 automation_runner._run_sync_with_timeout：同线程直接执行。"""
    return callback()


class NodeResultShapeTests(unittest.TestCase):
    def test_as_dict_flattens_extra_and_reports_omitted_payload(self):
        result = NodeResult(
            node_id="a",
            type="data_api",
            stage=STAGE_MATERIAL,
            status=STATUS_OK,
            payload_omitted="payload 超过 4000 字符（5000），已省略",
            extra={"path": "/api/v1/quote", "inferred": {"ts_code": "600519.SH"}},
        )
        record = result.as_dict()
        self.assertEqual(record["path"], "/api/v1/quote")
        self.assertEqual(record["inferred"], {"ts_code": "600519.SH"})
        self.assertIn("payload_omitted", record)
        self.assertTrue(record["produced_at"].endswith("+00:00"))
        plain = NodeResult(
            node_id="p", type="prompt", stage=STAGE_HARNESS, status=STATUS_OK
        )
        self.assertNotIn("payload_omitted", plain.as_dict())

    def test_bounded_payload_limits_size_and_rejects_unserializable(self):
        payload, note = kernel_mod._bounded_payload({"ok": True})
        self.assertEqual((payload, note), ({"ok": True}, None))
        payload, note = kernel_mod._bounded_payload("x" * 5000, limit=100)
        self.assertIsNone(payload)
        self.assertIn("已省略", note)
        payload, note = kernel_mod._bounded_payload(object())
        self.assertIsNone(payload)
        self.assertEqual(note, "payload 不可序列化")
        self.assertEqual(kernel_mod._bounded_payload(None), (None, None))

    def test_record_survives_trace_failure(self):
        kernel = make_kernel(trace=FakeTrace(fail=True))
        with self.assertLogs("app.workflow.kernel", level="ERROR"):
            result = kernel.record(
                NodeResult(
                    node_id="p", type="prompt", stage=STAGE_HARNESS, status=STATUS_OK
                )
            )
        self.assertEqual(kernel.node_results, [result])
        self.assertEqual(kernel.node_results_json()[0]["node_id"], "p")

    def test_record_emits_workflow_node_trace_event(self):
        trace = FakeTrace()
        kernel = make_kernel(trace=trace)
        kernel.record(
            NodeResult(
                node_id="p", type="prompt", stage=STAGE_HARNESS, status=STATUS_OK
            )
        )
        self.assertEqual(trace.events[0]["kind"], "workflow_node")
        self.assertEqual(trace.events[0]["node_id"], "p")


class MaterialStageTests(unittest.TestCase):
    def test_inactive_type_records_skipped_without_calling_handler(self):
        kernel = make_kernel()
        with (
            patch.object(data_factor_node, "collect_outcomes") as collect,
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
        ):
            text = kernel.collect_material_type("data_factor", "目标", active=False)
        collect.assert_not_called()
        self.assertIsNone(text)
        self.assertIsNone(kernel.materials["data_factor"])
        (result,) = kernel.node_results
        self.assertEqual((result.node_id, result.stage), ("f", STAGE_MATERIAL))
        self.assertEqual(result.status, STATUS_SKIPPED)
        self.assertEqual(result.reason, "未激活（触发源不匹配）")

    def test_outcomes_map_to_nodes_with_payload_and_projection(self):
        kernel = make_kernel()
        outcome = MaterialOutcome(
            spec={"factorKey": "rsi"},
            line="RSI：55",
            ok=True,
            payload={"insights": [{"value": 55}]},
            duration_ms=12.5,
            as_of="2026-09-18",
        )
        with (
            patch.object(
                data_factor_node, "collect_outcomes", return_value=[outcome]
            ) as collect,
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
        ):
            text = kernel.collect_material_type("data_factor", "分析 600519.SH")
        self.assertEqual(
            collect.call_args.args[0], [{"factorKey": "rsi", "label": "rsi"}]
        )
        self.assertEqual(text, "RSI：55")
        self.assertEqual(kernel.materials["data_factor"], "RSI：55")
        (result,) = kernel.node_results
        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.rendered, "RSI：55")
        self.assertEqual(result.payload, {"insights": [{"value": 55}]})
        self.assertEqual(result.duration_ms, 12.5)
        self.assertEqual(result.as_of, "2026-09-18")

    def test_merged_outcome_points_at_carrier_node_id(self):
        defn = definition()
        graph = defn["params"]["workflow"]
        graph["nodes"].insert(
            1, {"id": "f2", "type": "data_factor", "data": {"factorKey": "roe"}}
        )
        graph["edges"].append({"id": "ef2", "source": "f2", "target": "p"})
        kernel = make_kernel(defn)
        outcomes = [
            MaterialOutcome(spec={}, line="全市场筛选：命中 3 只", ok=True),
            MaterialOutcome(
                spec={},
                line=None,
                ok=True,
                reason="并入同一次全市场筛选",
                merged_into=0,
            ),
        ]
        with (
            patch.object(data_factor_node, "collect_outcomes", return_value=outcomes),
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
        ):
            text = kernel.collect_material_type("data_factor", "目标")
        self.assertEqual(text, "全市场筛选：命中 3 只")
        first, second = kernel.node_results
        self.assertEqual(first.node_id, "f")
        self.assertEqual(second.node_id, "f2")
        self.assertEqual(second.as_dict()["merged_into"], "f")
        self.assertIsNone(second.rendered)

    def test_short_outcome_list_marks_remaining_nodes_failed(self):
        kernel = make_kernel()
        with (
            patch.object(data_api_node, "collect_outcomes", return_value=[]),
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
            self.assertLogs("app.workflow.kernel", level="WARNING") as logs,
        ):
            text = kernel.collect_material_type("data_api", "目标")
        self.assertIsNone(text)
        (result,) = kernel.node_results
        self.assertEqual((result.node_id, result.status), ("a", STATUS_FAILED))
        self.assertEqual(result.reason, HANDLER_NO_OUTCOME)
        self.assertIn("returned 0 outcomes for 1 nodes", " ".join(logs.output))

    def test_collect_materials_walks_types_in_contract_order(self):
        kernel = make_kernel()
        seen = []

        def fake_run(callback, *, context, timeout_sec, role_key):
            seen.append(role_key)
            self.assertIs(context["_cancel_event"], kernel.ctx.cancel_event)
            self.assertGreater(timeout_sec, 0)
            return callback()

        with (
            patch.object(
                data_factor_node,
                "collect_outcomes",
                return_value=[MaterialOutcome(spec={}, line="因子行", ok=True)],
            ),
            patch.object(
                data_api_node,
                "collect_outcomes",
                return_value=[
                    MaterialOutcome(spec={}, line="接口行", ok=False, reason="超时")
                ],
            ),
            patch("app.automation_runner._run_sync_with_timeout", fake_run),
        ):
            materials = kernel.collect_materials("目标")
        self.assertEqual(seen, ["workflow-factor", "workflow-data-api"])
        self.assertEqual(material_types(), ("data_factor", "data_api"))
        self.assertEqual(materials["data_factor"], "因子行")
        # 单节点全失败 → 该类型材料带统一表头。
        self.assertEqual(materials["data_api"], data_api_node.ALL_FAILED + "\n接口行")
        statuses = {r.node_id: r.status for r in kernel.node_results}
        self.assertEqual(statuses, {"f": STATUS_OK, "a": STATUS_FAILED})

    def test_harness_materials_append_sentinel_text_to_last_type(self):
        kernel = make_kernel()
        kernel.materials = {"data_factor": "因子行", "data_api": None}
        kernel.sentinel["materials"] = 's：{"count": 1}'
        items = kernel.harness_materials()
        self.assertEqual(
            [prefix for prefix, _, _ in items],
            [data_factor_node.MATERIAL_PREFIX, data_api_node.MATERIAL_PREFIX],
        )
        self.assertEqual(items[0][1], "因子行")
        self.assertEqual(items[0][2], data_factor_node.SYSTEM_EXTRA)
        self.assertEqual(items[1][1], '脚本优先采纳材料：\ns：{"count": 1}')
        kernel.materials["data_api"] = "接口行"
        self.assertEqual(
            kernel.harness_materials()[1][1],
            '接口行\n脚本优先采纳材料：\ns：{"count": 1}',
        )

    def test_role_key_and_stage_name_fall_back_for_new_material_types(self):
        self.assertEqual(material_stage_name("data_factor"), "factor")
        self.assertEqual(material_stage_name("data_api"), "data_api")
        self.assertEqual(material_stage_name("data_news"), "data_news")
        self.assertEqual(
            kernel_mod.MATERIAL_ROLE_KEYS.get("data_news", "workflow-data_news"),
            "workflow-data_news",
        )


class SentinelStageTests(unittest.TestCase):
    def evaluate(self, results, *, hit=True, materials=None):
        return {
            "hit": hit,
            "results": results,
            "materials": materials,
            "scriptFields": {},
        }

    def test_results_are_projected_by_ok_and_skipped_flags(self):
        kernel = make_kernel(definition(sentinel=True))
        results = [
            {
                "nodeId": "s",
                "ok": True,
                "hit": None,
                "reason": "材料已取得",
                "durationMs": 3.5,
                "data": {"count": 1},
            },
        ]
        with patch(
            "app.workflow_sentinels.evaluate_sentinels",
            return_value=self.evaluate(results, materials='s：{"count": 1}'),
        ) as evaluate:
            sentinel = kernel.run_sentinels(
                eligible={"s"}, definition=definition(sentinel=True)
            )
        self.assertEqual(evaluate.call_args.kwargs["eligible"], {"s"})
        self.assertEqual(evaluate.call_args.kwargs["task_name"], "内核测试")
        self.assertEqual(sentinel["materials"], 's：{"count": 1}')
        (result,) = kernel.node_results
        self.assertEqual(
            (result.node_id, result.type, result.stage),
            ("s", "data_script", STAGE_SENTINEL),
        )
        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.payload, {"count": 1})
        self.assertEqual(result.duration_ms, 3.5)
        self.assertIsNone(result.as_dict()["hit"])
        kinds = [event["kind"] for event in kernel.ctx.trace.events]
        self.assertEqual(kinds, ["workflow_sentinel", "workflow_node"])

    def test_skipped_and_failed_statuses(self):
        kernel = make_kernel(definition(sentinel=True))
        for entry, expected in (
            (
                {
                    "nodeId": "s",
                    "ok": True,
                    "skipped": True,
                    "reason": "未激活（触发源不匹配）",
                    "durationMs": 0,
                },
                STATUS_SKIPPED,
            ),
            (
                {
                    "nodeId": "s",
                    "ok": False,
                    "hit": False,
                    "reason": "脚本材料失败：超时",
                    "durationMs": 1,
                },
                STATUS_FAILED,
            ),
        ):
            kernel.node_results.clear()
            with patch(
                "app.workflow_sentinels.evaluate_sentinels",
                return_value=self.evaluate([entry]),
            ):
                kernel.run_sentinels(eligible=None, definition={})
            self.assertEqual(kernel.node_results[0].status, expected)
            self.assertEqual(kernel.node_results[0].reason, entry["reason"])

    def test_no_hit_raises_after_recording(self):
        kernel = make_kernel(definition(sentinel=True))
        entry = {
            "nodeId": "s",
            "ok": True,
            "hit": False,
            "reason": "未命中",
            "durationMs": 1,
        }
        with (
            patch(
                "app.workflow_sentinels.evaluate_sentinels",
                return_value=self.evaluate([entry], hit=False),
            ),
            self.assertRaises(NoHit),
        ):
            kernel.run_sentinels(eligible=None, definition={})
        self.assertEqual(len(kernel.node_results), 1)
        self.assertFalse(kernel.node_results[0].as_dict()["hit"])

    def test_attach_watch_event_merges_detail_and_notification_text(self):
        kernel = make_kernel(definition(sentinel=True))
        kernel.sentinel = {
            "hit": True,
            "materials": "s：{}",
            "results": [
                {
                    "nodeId": "s",
                    "detail": {"count": 3},
                    "notificationText": "监控命中：3 只",
                }
            ],
        }
        kernel.attach_watch_event("s")
        self.assertEqual(
            kernel.sentinel["materials"], 's：{}\n{"count": 3}\n监控命中：3 只'
        )


class HarnessStageTests(unittest.TestCase):
    def make_context(self, kernel):
        return {"_cancel_event": kernel.ctx.cancel_event}

    def test_success_records_prompt_and_output_with_shared_duration(self):
        kernel = make_kernel()
        kernel.materials = {"data_factor": "因子行", "data_api": None}
        rendered = (
            "# 结论\n正文",
            "成稿编辑未完成：慢",
            {"input_tokens": 3, "output_tokens": 2},
            ["fin_data_query"],
            [12.0, 8.0],
        )
        with (
            patch(
                "app.workflow.harness.build_agent_context",
                side_effect=lambda **kw: self.make_context(kernel),
            ),
            patch(
                "app.workflow.harness.render_workflow_report", return_value=rendered
            ) as render,
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
        ):
            outcome = kernel.render("目标", backend="flash")
        self.assertEqual(outcome.content, "# 结论\n正文")
        self.assertEqual(outcome.warning, "成稿编辑未完成：慢")
        self.assertEqual(outcome.usage, {"input_tokens": 3, "output_tokens": 2})
        self.assertEqual(outcome.tool_names, ["fin_data_query"])
        self.assertIsNone(outcome.analysis_content)
        materials = render.call_args.kwargs["materials"]
        self.assertEqual(materials[0][1], "因子行")
        self.assertEqual(materials[1][1], "")
        prompt, output = kernel.node_results
        self.assertEqual(
            (prompt.node_id, prompt.stage, prompt.status),
            ("p", STAGE_HARNESS, STATUS_OK),
        )
        self.assertEqual((output.node_id, output.status), ("o", STATUS_OK))
        self.assertEqual(prompt.duration_ms, output.duration_ms)
        self.assertEqual(prompt.reason, "成稿编辑未完成：慢")
        self.assertEqual(
            prompt.payload,
            {
                "usage": {"input_tokens": 3, "output_tokens": 2},
                "tool_calls": 1,
                "llm_rounds": 2,
            },
        )
        self.assertEqual(
            output.payload, {"format": "markdown", "chars": len("# 结论\n正文")}
        )

    def test_failure_records_failed_then_reraises(self):
        kernel = make_kernel()
        with (
            patch(
                "app.workflow.harness.build_agent_context",
                side_effect=lambda **kw: self.make_context(kernel),
            ),
            patch(
                "app.workflow.harness.render_workflow_report",
                side_effect=ValueError("工作流产物不是 HTML 文档"),
            ),
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
            self.assertRaises(ValueError),
        ):
            kernel.render("目标", backend="flash")
        statuses = {(r.node_id, r.status, r.reason) for r in kernel.node_results}
        self.assertEqual(
            statuses,
            {
                ("p", STATUS_FAILED, "工作流产物不是 HTML 文档"),
                ("o", STATUS_FAILED, "工作流产物不是 HTML 文档"),
            },
        )

    def test_cancel_after_render_is_recorded_as_failure(self):
        kernel = make_kernel()

        def render(*args, **kwargs):
            kernel.ctx.cancel_event.set()
            return ("正文", None, {}, [], [])

        with (
            patch(
                "app.workflow.harness.build_agent_context",
                side_effect=lambda **kw: self.make_context(kernel),
            ),
            patch("app.workflow.harness.render_workflow_report", side_effect=render),
            patch("app.automation_runner._run_sync_with_timeout", run_inline),
            self.assertRaises(asyncio.CancelledError),
        ):
            kernel.render("目标", backend="flash")
        self.assertTrue(all(r.status == STATUS_FAILED for r in kernel.node_results))
        self.assertEqual(kernel.node_results[0].reason, "工作流执行已取消")


class NotifyStageTests(unittest.TestCase):
    def test_outcomes_become_node_results_with_channel_source_and_share_url(self):
        kernel = make_kernel()
        spec = kernel.plan.specs("notify")[0]
        outcomes = [
            notify_node.NotifyOutcome(
                spec=spec,
                status="failed",
                reason="通知发送失败：smtp down",
                channel="feishu",
                source="output",
                share_url="https://myfund.work/share/artifact/x",
                notes=["产物分享链接生成失败：boom", "通知发送失败：smtp down"],
                duration_ms=4.0,
            )
        ]
        with patch.object(notify_node, "send_outcomes", return_value=outcomes) as send:
            warning = kernel.notify(
                task={"id": 7, "name": "内核测试"},
                content="正文",
                output_path="1/artifacts/a.md",
                analysis_content=None,
            )
        self.assertEqual(send.call_args.kwargs["user_id"], 1)
        self.assertEqual(send.call_args.kwargs["run_id"], 42)
        self.assertEqual(warning, "产物分享链接生成失败：boom\n通知发送失败：smtp down")
        (result,) = kernel.node_results
        record = result.as_dict()
        self.assertEqual(
            (record["node_id"], record["stage"], record["status"]),
            ("n", STAGE_NOTIFY, STATUS_FAILED),
        )
        self.assertEqual(record["channel"], "feishu")
        self.assertEqual(record["source"], "output")
        self.assertEqual(record["share_url"], "https://myfund.work/share/artifact/x")
        self.assertEqual(record["duration_ms"], 4.0)

    def test_no_notify_nodes_or_empty_content_is_a_noop(self):
        kernel = make_kernel(definition(notify=False))
        with patch.object(notify_node, "send_outcomes") as send:
            self.assertIsNone(
                kernel.notify(
                    task={}, content="正文", output_path=None, analysis_content=None
                )
            )
            kernel_with_notify = make_kernel()
            self.assertIsNone(
                kernel_with_notify.notify(
                    task={}, content="", output_path=None, analysis_content=None
                )
            )
        send.assert_not_called()


class FinalizeTests(unittest.TestCase):
    def test_finalize_fills_unreached_nodes_once(self):
        kernel = make_kernel(definition(sentinel=True))
        kernel.record(
            NodeResult(
                node_id="s", type="data_script", stage=STAGE_SENTINEL, status=STATUS_OK
            )
        )
        added = kernel.finalize_missing(stage="sentinel", status="no_hit")
        self.assertEqual([r.node_id for r in added], ["f", "a", "p", "o", "n"])
        for result in added:
            self.assertEqual(
                (result.stage, result.status), (STAGE_UNREACHED, STATUS_SKIPPED)
            )
            self.assertEqual(
                result.reason, "未执行：run 在 sentinel 阶段结束（no_hit）"
            )
        self.assertEqual(kernel.finalize_missing(stage="sentinel", status="no_hit"), [])
        self.assertEqual(len(kernel.node_results), 6)
        # 补记按拓扑序：每个节点恰好一条。
        self.assertEqual(
            [r.node_id for r in kernel.node_results],
            [plan.node_id for plan in kernel.plan.nodes],
        )

    def test_finalize_on_complete_run_adds_nothing(self):
        kernel = make_kernel(definition(notify=False))
        for plan in kernel.plan.nodes:
            kernel.record(
                NodeResult(
                    node_id=plan.node_id, type=plan.type, stage="x", status=STATUS_OK
                )
            )
        self.assertEqual(
            kernel.finalize_missing(stage="persist", status="completed"), []
        )


if __name__ == "__main__":
    unittest.main()
