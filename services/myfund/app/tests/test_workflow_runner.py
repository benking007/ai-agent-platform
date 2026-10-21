"""Workflow graph, API persistence and direct-runtime integration (no real LLM)."""

from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import config
from app.agent_prompts import resolve_system_prompt
from app.agent_types import AgentResult
from app.auth import get_current_user
from app.automation import router
from app.automation_config import WorkflowConfig, get_workflow_config
from app.automation_runner import run_automation_task
from app.db import get_conn, init_db
from app.html_report import is_complete_html_report
from app.workflow.migrate import GRAPH_SCHEMA_V2, migrate_graph
from app.workflow_notifications import append_notification_footer
from app.workflow_runner import (
    _DATA_API_ALL_FAILED,
    _DATA_API_MATERIAL_PREFIX,
    _DATA_API_SYSTEM_EXTRA,
    _FACTOR_ALL_FAILED,
    _FACTOR_MATERIAL_PREFIX,
    _FACTOR_SYSTEM_EXTRA,
    _SCREEN_EXECUTE_PATH,
    _factor_target_kind,
    _is_screen_factor,
    _normalize_screen_condition,
    _normalize_screen_value,
    _resolve_screen_window,
    _screen_condition_summary,
    parse_workflow,
    validate_workflow_report,
)


def graph(fmt="markdown", text="分析当日市场并给出结论"):
    return {
        "version": 1,
        "mode": "workflow",
        "nodes": [
            {"id": "p", "type": "prompt", "data": {"text": text}},
            {
                "id": "o",
                "type": "output",
                "data": {"format": fmt, "supplement": "保留来源"},
            },
        ],
        "edges": [{"id": "e", "source": "p", "target": "o"}],
    }


def factor_graph(
    fmt="markdown",
    text="分析 600519.SH 的 RSI 并给出结论",
    factor_key="rsi",
    window=14,
    symbol=None,
    label="RSI",
    condition=None,
    extra_factors=None,
):
    data = {"factorKey": factor_key, "factorLabel": label}
    if window is not None:
        data["window"] = window
    if symbol is not None:
        data["symbol"] = symbol
    if condition is not None:
        data["condition"] = condition
    nodes = [
        {"id": "f", "type": "data_factor", "data": data},
        {"id": "p", "type": "prompt", "data": {"text": text}},
        {
            "id": "o",
            "type": "output",
            "data": {"format": fmt, "supplement": "保留来源"},
        },
    ]
    edges = [
        {"id": "ef", "source": "f", "target": "p"},
        {"id": "e", "source": "p", "target": "o"},
    ]
    for index, item in enumerate(extra_factors or []):
        node_id = f"f{index + 2}"
        nodes.insert(index + 1, {"id": node_id, "type": "data_factor", "data": item})
        edges.insert(
            index + 1, {"id": f"ef{index + 2}", "source": node_id, "target": "p"}
        )
    return {"version": 1, "mode": "workflow", "nodes": nodes, "edges": edges}


def data_api_graph(
    fmt="markdown",
    text="分析当日行情并给出结论",
    api_key="aspd_quote_realtime",
    label="通达信实时盘口",
    endpoint="/api/v1/aspd/quote/realtime",
    params=None,
    extra_apis=None,
):
    data = {
        "apiKey": api_key,
        "apiLabel": label,
        "endpoint": endpoint,
        "params": params or {},
    }
    nodes = [
        {"id": "a", "type": "data_api", "data": data},
        {"id": "p", "type": "prompt", "data": {"text": text}},
        {
            "id": "o",
            "type": "output",
            "data": {"format": fmt, "supplement": "保留来源"},
        },
    ]
    edges = [
        {"id": "ea", "source": "a", "target": "p"},
        {"id": "e", "source": "p", "target": "o"},
    ]
    for index, item in enumerate(extra_apis or []):
        node_id = f"a{index + 2}"
        nodes.insert(index + 1, {"id": node_id, "type": "data_api", "data": item})
        edges.insert(
            index + 1, {"id": f"ea{index + 2}", "source": node_id, "target": "p"}
        )
    return {"version": 1, "mode": "workflow", "nodes": nodes, "edges": edges}


def notify_graph(channel="feishu", fmt="markdown"):
    value = graph(fmt=fmt)
    value["nodes"].append({"id": "n", "type": "notify", "data": {"channel": channel}})
    value["edges"].append({"id": "en", "source": "o", "target": "n"})
    return value


def _insight_payload(material="RSI 600519.SH 55 | 市场分位 40%(中位) | source=tushare"):
    return {
        "material_text": material,
        "insights": [{"source": "tushare", "factor_key": "rsi", "current": 55}],
        "gaps": [],
    }


class GraphTests(unittest.TestCase):
    def test_prompt_output(self):
        objective, contract, factors, data_apis, notifies = parse_workflow(
            {"params": {"workflow": graph()}}
        )
        self.assertEqual(objective, "分析当日市场并给出结论")
        self.assertEqual(
            contract,
            {
                "artifact_type": "report",
                "format": "markdown",
                "instructions": "保留来源",
            },
        )
        self.assertEqual(factors, [])
        self.assertEqual(data_apis, [])
        self.assertEqual(notifies, [])

    def test_unsupported_nodes(self):
        value = graph()
        value["nodes"].append({"id": "x", "type": "unknown", "data": {}})
        with self.assertRaisesRegex(ValueError, "工作流包含不支持的节点类型"):
            parse_workflow({"params": {"workflow": value}})

    def test_data_factor_parse_and_topo(self):
        value = factor_graph(
            symbol="600519.SH",
            extra_factors=[
                {"factorKey": "roe_ttm", "factorLabel": "ROE", "window": "quarterly"}
            ],
        )
        objective, contract, factors, data_apis, notifies = parse_workflow(
            {"params": {"workflow": value}}
        )
        self.assertEqual(objective, "分析 600519.SH 的 RSI 并给出结论")
        self.assertEqual(contract["format"], "markdown")
        self.assertEqual(
            factors,
            [
                {
                    "factorKey": "rsi",
                    "label": "RSI",
                    "window": 14,
                    "symbol": "600519.SH",
                },
                {
                    "factorKey": "roe_ttm",
                    "label": "ROE",
                    "window": "quarterly",
                },
            ],
        )
        self.assertEqual(data_apis, [])
        self.assertEqual(notifies, [])

    def test_screen_condition_parse_and_routing(self):
        value = factor_graph(
            factor_key="volume_ratio",
            label="量比",
            window="5d",
            condition={"op": "gt", "value": "2"},
        )
        _, _, factors, *_ = parse_workflow({"params": {"workflow": value}})
        self.assertEqual(
            factors,
            [
                {
                    "factorKey": "volume_ratio",
                    "label": "量比",
                    "window": "5d",
                    "condition": {"op": "gt", "value": 2},
                }
            ],
        )
        self.assertTrue(_is_screen_factor(factors[0]))
        self.assertFalse(_is_screen_factor({"factorKey": "rsi", "label": "RSI"}))
        self.assertFalse(
            _is_screen_factor({"factorKey": "volume_ratio", "label": "量比"})
        )
        self.assertTrue(
            _is_screen_factor(
                {"factorKey": "rsi", "condition": {"op": "lt", "value": 30}}
            )
        )
        self.assertFalse(
            _is_screen_factor(
                {
                    "factorKey": "earnings_to_price",
                    "condition": {"op": "gt", "value": 1},
                }
            )
        )
        self.assertFalse(
            _is_screen_factor(
                {
                    "factorKey": "volume_ratio",
                    "condition": {"op": "crosses_above", "value": 1},
                }
            )
        )

    def test_between_condition_parse_sorts_and_rejects_illegal(self):
        value = factor_graph(
            factor_key="volume_ratio",
            label="量比",
            window="5d",
            condition={"op": "between", "value": [3, "1.2"]},
        )
        _, _, factors, *_ = parse_workflow({"params": {"workflow": value}})
        self.assertEqual(factors[0]["condition"], {"op": "between", "value": [1.2, 3]})
        self.assertTrue(_is_screen_factor(factors[0]))
        self.assertEqual(_normalize_screen_value([3, 1]), [1, 3])
        self.assertEqual(_normalize_screen_value(["2", "8"]), [2, 8])
        self.assertIsNone(_normalize_screen_value([1]))
        self.assertIsNone(_normalize_screen_value([1, 2, 3]))
        self.assertIsNone(_normalize_screen_value([1, "x"]))
        self.assertIsNone(_normalize_screen_value([1, float("nan")]))
        self.assertIsNone(_normalize_screen_value([1, float("inf")]))
        self.assertIsNone(_normalize_screen_condition({"op": "between", "value": 2}))
        self.assertIsNone(_normalize_screen_condition({"op": "gt", "value": [1, 2]}))
        self.assertEqual(_normalize_screen_value("15%"), 15)
        self.assertEqual(_normalize_screen_value("15％"), 15)
        self.assertEqual(
            _normalize_screen_condition({"op": "gt", "value": "15%"})["value"], 15
        )
        self.assertEqual(
            _screen_condition_summary(
                [
                    {
                        "field_id": "volume_ratio",
                        "op": "between",
                        "value": [1.2, 3],
                    }
                ]
            ),
            "volume_ratio区间 1.2–3",
        )

    def test_screen_window_guard_skips_unsupported_defaults(self):
        self.assertEqual(_resolve_screen_window("volume_ratio", "5d"), "5d")
        self.assertEqual(_resolve_screen_window("volume_ratio", None), "5d")
        self.assertEqual(_resolve_screen_window("drawdown", None), "20d")
        self.assertEqual(_resolve_screen_window("drawdown", "3y/5y/20d"), "20d")
        self.assertIsNone(_resolve_screen_window("drawdown", "3y"))
        self.assertEqual(_resolve_screen_window("drawdown", "250d"), "250d")
        self.assertEqual(_resolve_screen_window("roe", None), "latest_quarter")
        self.assertEqual(
            _resolve_screen_window("roe", "ttm/latest_quarter"), "latest_quarter"
        )
        self.assertIsNone(_resolve_screen_window("roe", "ttm"))
        self.assertEqual(
            _resolve_screen_window("roe", "latest_quarter"), "latest_quarter"
        )
        self.assertEqual(_resolve_screen_window("pe_percentile", None), "3y")
        self.assertEqual(_resolve_screen_window("pe_ttm", None), "ttm")
        self.assertIsNone(_resolve_screen_window("free_cash_flow", None))
        self.assertIsNone(_resolve_screen_window("free_cash_flow", "ttm"))

    def test_unsupported_drawdown_window_rejected_at_parse(self):
        with self.assertRaises(ValueError) as ctx:
            parse_workflow(
                {
                    "params": {
                        "workflow": factor_graph(
                            factor_key="drawdown",
                            window="3y",
                            condition={"op": "between", "value": [10, 20]},
                        )
                    }
                }
            )
        self.assertIn("3y", str(ctx.exception))

    def test_pe_percentile_accepts_0_100_input(self):
        from app.workflow.nodes.data_factor import screen_predicate_from_spec

        pred = screen_predicate_from_spec(
            {
                "factorKey": "pe_percentile",
                "window": "3y",
                "condition": {"op": "lte", "value": 30},
            }
        )
        self.assertIsNotNone(pred)
        self.assertEqual(pred["value"], 0.3)
        self.assertEqual(pred["window"], "3y")

    def test_factor_target_kind_splits_metal_and_market(self):
        self.assertEqual(_factor_target_kind("rsi"), "security")
        self.assertEqual(_factor_target_kind("volume_ratio"), "security")
        self.assertEqual(_factor_target_kind("mkt_limit_up_cnt"), "market")
        self.assertEqual(_factor_target_kind("gold_etf_entry"), "metal")
        self.assertEqual(_factor_target_kind("silver_etf_flow"), "metal")

    def test_data_factor_must_reach_prompt(self):
        value = graph()
        value["nodes"].append(
            {"id": "f", "type": "data_factor", "data": {"factorKey": "rsi"}}
        )
        with self.assertRaisesRegex(ValueError, "因子节点必须连接到提示词节点"):
            parse_workflow({"params": {"workflow": value}})
        value["edges"].append({"id": "ef", "source": "f", "target": "o"})
        with self.assertRaisesRegex(ValueError, "因子 → 提示词 → 输出"):
            parse_workflow({"params": {"workflow": value}})

    def test_data_api_parse_and_topo(self):
        extra = {
            "apiKey": "a_share_overview",
            "apiLabel": "市场总览",
            "endpoint": "/api/v1/composite/a-share-overview",
            "params": {"limit": 3},
        }
        value = data_api_graph(params={"symbol": "600519.SH"}, extra_apis=[extra])
        objective, contract, factors, data_apis, notifies = parse_workflow(
            {"params": {"workflow": value}}
        )
        self.assertEqual(objective, "分析当日行情并给出结论")
        self.assertEqual(contract["format"], "markdown")
        self.assertEqual(factors, [])
        self.assertEqual(notifies, [])
        self.assertEqual(
            data_apis,
            [
                {
                    "apiKey": "aspd_quote_realtime",
                    "label": "通达信实时盘口",
                    "endpoint": "/api/v1/aspd/quote/realtime",
                    "params": {"symbol": "600519.SH"},
                    "method": "GET",
                },
                {
                    "apiKey": "a_share_overview",
                    "label": "市场总览",
                    "endpoint": "/api/v1/composite/a-share-overview",
                    "params": {"limit": 3},
                    "method": "GET",
                },
            ],
        )

    def test_data_api_must_reach_prompt(self):
        value = graph()
        value["nodes"].append(
            {
                "id": "a",
                "type": "data_api",
                "data": {"apiKey": "aspd_quote_realtime"},
            }
        )
        with self.assertRaisesRegex(ValueError, "数据接口节点必须连接到提示词节点"):
            parse_workflow({"params": {"workflow": value}})
        value["edges"].append({"id": "ea", "source": "a", "target": "o"})
        with self.assertRaisesRegex(ValueError, "因子 → 提示词 → 输出"):
            parse_workflow({"params": {"workflow": value}})

    def test_notify_parse_as_output_terminal(self):
        value = notify_graph("email")
        objective, _contract, factors, data_apis, notifies = parse_workflow(
            {"params": {"workflow": value}}
        )
        self.assertEqual(objective, "分析当日市场并给出结论")
        self.assertEqual(factors, [])
        self.assertEqual(data_apis, [])
        self.assertEqual(
            notifies, [{"id": "n", "channel": "email", "input_types": ["output"]}]
        )

    def test_notify_must_follow_output(self):
        value = graph()
        value["nodes"].append(
            {"id": "n", "type": "notify", "data": {"channel": "feishu"}}
        )
        with self.assertRaisesRegex(
            ValueError, "通知节点必须连接在输出节点或提示词节点之后"
        ):
            parse_workflow({"params": {"workflow": value}})
        value["edges"][0] = {"id": "en", "source": "p", "target": "n"}
        with self.assertRaisesRegex(ValueError, "所有提示词节点必须连接到输出节点"):
            parse_workflow({"params": {"workflow": value}})

    def test_prompt_can_branch_to_output_and_notify(self):
        value = notify_graph()
        value["edges"][-1]["source"] = "p"
        original = copy.deepcopy(value)
        notifies = parse_workflow({"params": {"workflow": value}})[-1]
        self.assertEqual(notifies[0]["input_types"], ["prompt"])
        self.assertEqual(value, original)
        self.assertEqual(len(value["edges"]), 2)

    def test_notify_dual_inputs_preserved(self):
        value = notify_graph()
        value["edges"].append({"id": "pn", "source": "p", "target": "n"})
        self.assertEqual(
            parse_workflow({"params": {"workflow": value}})[-1][0]["input_types"],
            ["output", "prompt"],
        )

    def test_duplicate_signature_with_distinct_ids_rejected(self):
        value = graph()
        value["edges"].append({**value["edges"][0], "id": "another"})
        with self.assertRaisesRegex(ValueError, "工作流连线重复"):
            parse_workflow({"params": {"workflow": value}})

    def test_duplicate_destination_type_with_different_handles_rejected(self):
        value = notify_graph()
        value["edges"].append(
            {"id": "another", "source": "p", "target": "o", "sourceHandle": "other"}
        )
        with self.assertRaisesRegex(ValueError, "同类型节点只能有一条出边"):
            parse_workflow({"params": {"workflow": value}})

    def test_illegal_edge_type_combinations(self):
        for source, target in [("p", "p"), ("o", "o"), ("n", "p"), ("o", "p")]:
            with self.subTest(source=source, target=target):
                value = notify_graph()
                value["edges"].append({"id": "bad", "source": source, "target": target})
                with self.assertRaises(ValueError):
                    parse_workflow({"params": {"workflow": value}})

    def test_sources_and_output_keep_single_outgoing_edge(self):
        for value, source, target in [
            (data_api_graph(), "a", "p2"),
            (factor_graph(), "f", "p2"),
            (notify_graph(), "o", "n2"),
        ]:
            with self.subTest(source=source):
                if target == "p2":
                    value["nodes"].append(
                        {"id": "p2", "type": "prompt", "data": {"text": "分析"}}
                    )
                    value["edges"].append({"id": "p2o", "source": "p2", "target": "o"})
                else:
                    value["nodes"].append(
                        {"id": "n2", "type": "notify", "data": {"channel": "email"}}
                    )
                value["edges"].append(
                    {"id": "extra", "source": source, "target": target}
                )
                with self.assertRaisesRegex(ValueError, "同类型节点只能有一条出边"):
                    parse_workflow({"params": {"workflow": value}})

    def test_missing_output(self):
        value = graph()
        value["nodes"].pop()
        with self.assertRaisesRegex(ValueError, "输出节点"):
            parse_workflow({"params": {"workflow": value}})

    def test_invalid_graphs(self):
        cases = []
        for change in (
            "empty",
            "duplicate",
            "disconnected",
            "cycle",
            "dangling",
            "format",
            "multiple",
        ):
            value = graph()
            if change == "empty":
                value["nodes"][0]["data"]["text"] = " "
            elif change == "duplicate":
                value["nodes"][1]["id"] = "p"
            elif change == "disconnected":
                value["edges"] = []
            elif change == "cycle":
                value["edges"].append({"id": "back", "source": "o", "target": "p"})
            elif change == "dangling":
                value["edges"][0]["source"] = "missing"
            elif change == "format":
                value["nodes"][1]["data"]["format"] = "json"
            else:
                value["nodes"].append({"id": "o2", "type": "output", "data": {}})
            cases.append((change, value))
        for change, value in cases:
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_workflow({"params": {"workflow": value}})

    def test_report_validation(self):
        self.assertEqual(
            validate_workflow_report("<p>市场温和上涨。</p>", {"format": "html"}),
            "<p>市场温和上涨。</p>",
        )
        for text in (
            '{"结论":"上涨"}',
            "",
            "<style>中文</style>",
            "# 结论\n子代理使用预算完成工具调用",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_workflow_report(text, {"format": "markdown"})

    def test_report_validation_allows_business_words(self):
        # 旧轨宽正则会把「IT预算」「工具」等正常业务词误判为内部细节。
        text = "<p>下游金融机构IT预算受市场行情影响，订单工具链承压。</p>"
        self.assertEqual(validate_workflow_report(text, {"format": "html"}), text)
        for leak in ("由子代理完成", "第 3 轮执行", "harness 校验", "checkpoint.json"):
            with self.subTest(leak=leak), self.assertRaises(ValueError):
                validate_workflow_report(
                    f"<p>市场上涨。</p><p>{leak}</p>", {"format": "html"}
                )

    def test_config_defaults_and_overrides(self):
        self.assertEqual(WorkflowConfig().workflow_input_tokens, 300_000)
        self.assertEqual(WorkflowConfig().workflow_output_tokens, 30_000)
        self.assertEqual(WorkflowConfig().workflow_wrapup_window_sec, 300)
        with patch.dict(
            "os.environ",
            {
                "MYFUND_WORKFLOW_INPUT_TOKENS": "1234",
                "MYFUND_WORKFLOW_MAX_ROUNDS": "9",
                "MYFUND_WORKFLOW_WRAPUP_WINDOW_SEC": "180",
            },
        ):
            settings = get_workflow_config()
            self.assertEqual(settings.workflow_input_tokens, 1234)
            self.assertEqual(settings.workflow_max_rounds, 9)
            self.assertEqual(settings.workflow_wrapup_window_sec, 180)
        with (
            patch.dict("os.environ", {"MYFUND_WORKFLOW_OUTPUT_TOKENS": "0"}),
            self.assertRaises(ValueError),
        ):
            get_workflow_config()
        with (
            patch.dict("os.environ", {"MYFUND_WORKFLOW_WRAPUP_WINDOW_SEC": "0"}),
            self.assertRaises(ValueError),
        ):
            get_workflow_config()

    def test_workflow_prompt_skips_old_executor_instructions(self):
        text = resolve_system_prompt("executor", mode="workflow")
        self.assertIn("独立分析", text)
        self.assertNotIn("默认报告诚实性底线", text)
        self.assertIn("禁止暴露", text)


class WorkflowIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (id, username, password_hash) VALUES (1, ?, ?)",
                ("workflow_test_owner", "unused-test-hash"),
            )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="workflow-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, value in (
            ("ARTIFACTS_ROOT", self.root),
            ("OBSERVABILITY_DIR", self.root / "obs"),
        ):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.notify = self.patch("app.automation_runner._notify_run_result")
        self.patch("app.points.get_balance", return_value=1000)
        from app.tests import set_points_balance

        set_points_balance(1, 1_000_000)
        self.summary_llm = self.patch(
            "app.workflow_notifications.chat_completion",
            new_callable=AsyncMock,
            return_value={"content": "市场温和上涨。仍需关注波动。"},
        )
        self.charge = self.patch("app.automation_runner.charge_automation_run")
        self.patch(
            "app.automation_runner.resolve_automation_backend", return_value="flash"
        )
        self.build = self.patch("app.build_service.submit_build")
        self.old = self.patch(
            "app.scripts_runner.run_task_with_scripts",
            side_effect=AssertionError("old runner called"),
        )
        self.calls = []

        def agent(backend, prompt, **kwargs):
            self.calls.append(
                (
                    prompt,
                    copy.deepcopy(
                        {
                            k: v
                            for k, v in kwargs.items()
                            if k not in {"context", "on_event"}
                        }
                    ),
                    dict(kwargs["context"]),
                )
            )
            content = (
                "<article><h1>市场结论</h1><p>市场温和上涨，仍需关注波动。</p></article>"
                if "输出格式：html" in kwargs["system_extra"]
                else "# 市场结论\n\n市场温和上涨，仍需关注波动。"
            )
            return AgentResult(
                answer=content,
                finish_reason="stop",
                usage={"input_tokens": 100, "output_tokens": 50},
            )

        self.agent = self.patch(
            "app.workflow.harness.run_agent_sync", side_effect=agent
        )

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def create(self, fmt="markdown", **extra):
        payload = {
            "name": "工作流测试",
            "task_type": "workflow",
            "source": "workflow",
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "prompt": "旧拼装文本不得作为目标",
            "params": {"workflow": graph(fmt)},
            "output_contract": {"artifact_type": "structured", "format": "html"},
            **extra,
        }
        response = self.client.post("/api/automations", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        task = response.json()
        self.assertEqual(task["status"], "active")
        saved = ((task.get("definition") or {}).get("params") or {}).get("workflow")
        if isinstance(saved, dict):
            self.assertEqual(saved.get("graph_schema_version"), GRAPH_SCHEMA_V2)
        self.build.assert_not_called()
        return task

    def assert_completed(self, task, fmt, trigger="manual", *, status="completed"):
        result = run_automation_task(task["id"], trigger)
        self.assertEqual(result["status"], status, result)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_run WHERE id = ?", (result["run_id"],)
            ).fetchone()
        storage = "success" if status == "completed" else status
        self.assertEqual(row["status"], storage)  # Existing CHECK contract, no DDL.
        self.assertIsNotNone(row["finished_at"])
        manifest = json.loads(Path(result["manifest_path"]).read_text())
        relative = "final/report.html" if fmt == "html" else "final/report.md"
        self.assertEqual(manifest["final"]["path"], relative)
        self.assertEqual(manifest["status"], status)
        report = Path(result["manifest_path"]).parent / relative
        copied = self.root / "1" / "artifacts" / result["output_path"]
        self.assertEqual(report.read_text(), copied.read_text())
        self.assertEqual(manifest["artifact_copy"]["path"], result["output_path"])
        events = (report.parent.parent / "events.jsonl").read_text()
        self.assertIn("workflow_finished", events)
        self.assertIn('"track": "workflow"', (self.root / "obs/runs.jsonl").read_text())
        self.old.assert_not_called()
        self.assert_node_results(task, result, manifest, events)
        return result

    def assert_node_results(self, task, result, manifest, events):
        """每个节点每次 run 至少一条 NodeResult：返回值、manifest 与 trace 三处一致。"""
        node_results = result["node_results"]
        self.assertEqual(manifest["node_results"], node_results)
        definition = task["definition"]["params"]["workflow"]
        expected_ids = {node["id"] for node in definition["nodes"]}
        self.assertEqual({item["node_id"] for item in node_results}, expected_ids)
        types = {node["id"]: node["type"] for node in definition["nodes"]}
        traced = [
            json.loads(line)
            for line in events.splitlines()
            if '"kind": "workflow_node"' in line
        ]
        self.assertEqual(len(traced), len(node_results))
        for item in node_results:
            self.assertEqual(item["type"], types[item["node_id"]])
            self.assertIn(item["status"], {"ok", "failed", "skipped"})
            self.assertIn(
                item["stage"],
                {"sentinel", "material", "harness", "notify", "unreached"},
            )
            self.assertGreaterEqual(item["duration_ms"], 0)
            self.assertTrue(item["produced_at"])
        # 成稿是一次 LLM 运行：提示词与输出节点共享同一时长与 ok 状态。
        harness = [item for item in node_results if item["stage"] == "harness"]
        self.assertEqual({item["type"] for item in harness}, {"prompt", "output"})
        self.assertEqual(len({item["duration_ms"] for item in harness}), 1)
        self.assertTrue(all(item["status"] == "ok" for item in harness))

    def test_markdown_completed_with_legacy_structured_contract(self):
        self.assert_completed(self.create(), "markdown")
        self.assertEqual(self.agent.call_count, 2)
        self.assertEqual(self.calls[0][0], "分析当日市场并给出结论")
        for _, _, context in self.calls:
            self.assertNotIn("_regular_token_budget", context)
            self.assertIn("_hard_deadline_monotonic", context)
        self.assertEqual(self.calls[0][1]["max_tokens"], 12_000)
        self.assertEqual(self.calls[1][1]["max_tokens"], 8_192)
        self.assertEqual(self.calls[1][1]["tools_allowlist"], [])
        self.assertIn("Humanizer-zh", self.calls[1][1]["system_extra"])
        self.assertNotIn("dispatch_subagent", self.calls[0][1]["tools_allowlist"])
        self.assertNotIn("ask_user", self.calls[0][1]["tools_allowlist"])

    def test_html_completed_from_schedule_and_notified(self):
        self.assert_completed(
            self.create("html", notify_channel="email"), "html", "schedule"
        )
        self.notify.assert_called_once()
        self.assertEqual(self.notify.call_args.args[1], "success")

    def test_html_writer_markdown_is_repaired_before_humanizer(self):
        html = "<html><body><h1>市场结论</h1><p>市场温和上涨。</p></body></html>"
        self.agent.side_effect = [
            AgentResult(
                answer=answer,
                finish_reason="stop",
                usage={
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cached_input_tokens": 10,
                },
                llm_round_ms=[12],
            )
            for answer in ("# 市场结论\n市场温和上涨。", html, html)
        ]
        result = self.assert_completed(self.create("html"), "html")
        self.assertEqual(self.agent.call_count, 3)
        writer, repair, humanizer = self.agent.call_args_list
        self.assertEqual(
            repair.args[1],
            "上一稿未通过程序校验：工作流产物不是 HTML 文档。"
            "必须按输出格式要求重新输出完整结论文档。\n\n" + writer.args[1],
        )
        self.assertEqual(repair.kwargs["max_iter"], 1)
        self.assertEqual(repair.kwargs["max_tokens"], 12_000)
        self.assertEqual(repair.kwargs["tools_allowlist"], [])
        self.assertEqual(repair.kwargs["system_extra"], writer.kwargs["system_extra"])
        self.assertEqual(repair.kwargs["on_event"], writer.kwargs["on_event"])
        self.assertIs(repair.kwargs["context"], writer.kwargs["context"])
        from app.agent_tool_registry import bind_tool_context_args
        from app.automation_config import get_automation_config

        for call in (writer, repair, humanizer):
            bound = bind_tool_context_args(
                "fin_data_query",
                {},
                {**call.kwargs["context"], "_agent_role": call.kwargs["role"]},
            )
            self.assertEqual(
                bound["_automation_tool_groups"], get_automation_config().tool_groups
            )
        self.assertTrue(humanizer.args[1].endswith(html))
        self.assertEqual(humanizer.kwargs["max_tokens"], 8_192)
        self.assertEqual(
            self.charge.call_args.kwargs["usage"],
            {"input_tokens": 300, "output_tokens": 150, "cached_input_tokens": 30},
        )
        content = (
            Path(result["manifest_path"]).parent / "final/report.html"
        ).read_text()
        self.assertTrue(is_complete_html_report(content), content[:400])
        self.assertIn("市场温和上涨。", content)
        self.assertEqual(
            validate_workflow_report(content, {"format": "html"}), content.strip()
        )

    def test_html_writer_repair_still_markdown_fails(self):
        self.agent.side_effect = [
            AgentResult(answer="# 市场结论\n市场温和上涨。", finish_reason="stop")
            for _ in range(2)
        ]
        result = run_automation_task(self.create("html")["id"], "manual")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "工作流产物不是 HTML 文档")
        self.assertIsNone(result["output_path"])
        self.assertEqual(self.agent.call_count, 2)

    def test_writer_max_iter_partial_answer_is_repaired(self):
        html = "<article><h1>市场结论</h1><p>市场温和上涨。</p></article>"
        fallback = "执行未完整完成。已确认的有限结论：市场温和上涨。"
        for finish_reason in ("max_iter_partial", "wall_timeout_partial"):
            with self.subTest(finish_reason=finish_reason):
                self.agent.reset_mock()
                self.agent.side_effect = [
                    AgentResult(answer=fallback, finish_reason=finish_reason),
                    AgentResult(answer=html, finish_reason="stop"),
                    AgentResult(answer=html, finish_reason="stop"),
                ]
                result = self.assert_completed(self.create("html"), "html")
                self.assertEqual(self.agent.call_count, 3)
                _, repair, humanizer = self.agent.call_args_list
                self.assertIn("上一稿未通过程序校验", repair.args[1])
                self.assertEqual(repair.kwargs["max_iter"], 1)
                self.assertEqual(repair.kwargs["tools_allowlist"], [])
                self.assertTrue(humanizer.args[1].endswith(html))
                content = (
                    Path(result["manifest_path"]).parent / "final/report.html"
                ).read_text()
                self.assertTrue(is_complete_html_report(content), content[:400])
                self.assertIn("市场温和上涨。", content)

    def test_writer_max_iter_partial_empty_answer_fails(self):
        # 空 answer → 修复轮救援；修复轮仍空才失败（error 改为修复轮口径）。
        self.agent.side_effect = None
        for answer in ("", " \n\t"):
            with self.subTest(answer=answer):
                self.agent.reset_mock()
                self.agent.return_value = AgentResult(
                    answer=answer, finish_reason="max_iter_partial"
                )
                result = run_automation_task(self.create()["id"], "manual")
                self.assertEqual(result["status"], "failed", result)
                self.assertEqual(
                    result["error"], "修复轮未产出有效文档（max_iter_partial）"
                )
                self.assertIsNone(result["output_path"])
                self.assertEqual(self.agent.call_count, 2)

    def test_html_writer_repair_nonstandard_finish_with_answer_completes(self):
        html = "<article><h1>修复结论</h1><p>市场温和上涨。</p></article>"
        for finish_reason in ("length", "max_iter_partial"):
            with self.subTest(finish_reason=finish_reason):
                self.agent.reset_mock()
                self.agent.side_effect = [
                    AgentResult(
                        answer="# 市场结论\n市场温和上涨。", finish_reason="stop"
                    ),
                    AgentResult(answer=html, finish_reason=finish_reason),
                    AgentResult(answer=html, finish_reason="stop"),
                ]
                result = self.assert_completed(self.create("html"), "html")
                self.assertEqual(self.agent.call_count, 3)
                content = (
                    Path(result["manifest_path"]).parent / "final/report.html"
                ).read_text()
                self.assertTrue(is_complete_html_report(content), content[:400])
                self.assertIn("市场温和上涨。", content)

    def test_html_writer_valid_draft_skips_repair(self):
        result = self.assert_completed(self.create("html"), "html")
        self.assertEqual(self.agent.call_count, 2)
        self.assertIn("Humanizer-zh", self.calls[1][1]["system_extra"])
        content = (
            Path(result["manifest_path"]).parent / "final/report.html"
        ).read_text()
        self.assertTrue(is_complete_html_report(content), content[:400])
        self.assertIn("市场温和上涨", content)
        self.assertEqual(
            validate_workflow_report(content, {"format": "html"}), content.strip()
        )

    def test_zero_balance_does_not_complete(self):
        from app.tests import set_points_balance

        set_points_balance(1, 0)
        self.patch("app.points.get_balance", return_value=0)
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "insufficient_points", result)
        self.assertEqual(result.get("storage_status"), "insufficient_points")
        error = result.get("error") or ""
        self.assertIn("预估消耗", error)
        self.assertIn("当前余额 0", error)
        self.agent.assert_not_called()
        self.charge.assert_not_called()

    def test_charge_failure_marks_partial_and_keeps_artifact(self):
        self.charge.side_effect = RuntimeError("ledger down")
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "partial", result)
        self.assertIn("计费失败，待补扣", result.get("warning") or "")
        self.assertIsNotNone(result.get("output_path"))
        self.charge.assert_called()

    def test_html_writer_invalid_draft_repair_runs_even_when_budget_spent(self):
        # 修复轮独立保底：writer 预算耗尽也要给救援机会；修复稿仍不合格才报原错。
        self.agent.side_effect = None
        for usage in (
            {"input_tokens": 300_000, "output_tokens": 50},
            {"input_tokens": 100, "output_tokens": 30_000},
        ):
            with self.subTest(usage=usage):
                self.agent.reset_mock()
                self.agent.return_value = AgentResult(
                    answer="# 市场结论\n市场温和上涨。",
                    finish_reason="stop",
                    usage=usage,
                )
                result = run_automation_task(self.create("html")["id"], "manual")
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"], "工作流产物不是 HTML 文档")
                self.assertIsNone(result["output_path"])
                self.assertEqual(self.agent.call_count, 2)

    def test_html_writer_invalid_draft_repair_succeeds_when_budget_spent(self):
        # 修复轮不占 writer 剩余预算：
        # writer 预算耗尽 + 首稿不合格，修复稿合格 → completed。
        html = "<html><body><h1>市场结论</h1><p>市场温和上涨。</p></body></html>"
        self.agent.side_effect = [
            AgentResult(
                answer="# 市场结论\n市场温和上涨。",
                finish_reason="stop",
                usage={"input_tokens": 100, "output_tokens": 30_000},
            ),
            AgentResult(
                answer=html,
                finish_reason="stop",
                usage={"input_tokens": 100, "output_tokens": 50},
            ),
            AgentResult(
                answer=html,
                finish_reason="stop",
                usage={"input_tokens": 100, "output_tokens": 50},
            ),
        ]
        self.assert_completed(self.create("html"), "html")
        self.assertEqual(self.agent.call_count, 3)

    def test_html_writer_repair_runtime_failure_is_not_published(self):
        for repaired, error in (
            (
                AgentResult(answer="", finish_reason="length"),
                "修复轮未产出有效文档（length）",
            ),
            (
                AgentResult(
                    answer="<p>市场结论。</p>", finish_reason="stop", error="修复失败"
                ),
                "修复失败",
            ),
            (
                AgentResult(answer="", finish_reason="stop"),
                "修复轮未产出有效文档（stop）",
            ),
        ):
            with self.subTest(error=error):
                self.agent.reset_mock()
                self.agent.side_effect = [
                    AgentResult(
                        answer="# 市场结论\n市场温和上涨。", finish_reason="stop"
                    ),
                    repaired,
                ]
                result = run_automation_task(self.create("html")["id"], "manual")
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"], error)
                self.assertIsNone(result["output_path"])
                self.assertEqual(self.agent.call_count, 2)

    def test_patch_params_replaces_graph_and_rerun_uses_it(self):
        task = self.create(params={"workflow": graph(), "obsolete": True})
        self.assert_completed(task, "markdown")
        params = {"workflow": graph("html", "改为分析市场波动")}
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"params": params}
        )
        self.assertEqual(response.status_code, 200, response.text)
        stored = response.json()["definition"]["params"]
        self.assertEqual(stored["workflow"], migrate_graph(params["workflow"]))
        self.assertEqual(response.json()["prompt"], task["prompt"])
        self.assert_completed(task, "html")
        self.assertEqual(self.calls[2][0], "改为分析市场波动")

    def test_patch_extra_fields_remain_forbidden(self):
        task = self.create()
        response = self.client.patch(
            f"/api/automations/{task['id']}", json={"not_allowed": {}}
        )
        self.assertEqual(response.status_code, 422)

    def test_unsupported_graph_fails_before_agent(self):
        value = graph()
        value["nodes"].append({"id": "x", "type": "unknown", "data": {}})
        task = self.create()
        # Historical/corrupt definitions remain rejected at runtime; saves now validate.
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM strategy_binding WHERE automation_task_id = ?",
                (task["id"],),
            )
            conn.execute(
                "UPDATE automation_task SET definition = ? WHERE id = ?",
                (json.dumps({"params": {"workflow": value}}), task["id"]),
            )
        result = run_automation_task(task["id"], "manual")
        self.assertEqual(result["status"], "failed")
        self.assertIn("工作流包含不支持的节点类型", result["error"])
        self.agent.assert_not_called()
        self.assertTrue(Path(result["manifest_path"]).is_file())

    def test_pure_json_fails_without_artifact(self):
        self.agent.side_effect = None
        self.agent.return_value = AgentResult(
            answer='{"结论":"上涨"}', finish_reason="stop"
        )
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(result["output_path"])

    def test_humanizer_failure_is_partial(self):
        self.agent.side_effect = [
            AgentResult(answer="# 结论\n市场温和上涨。", finish_reason="stop"),
            RuntimeError("edit failed"),
        ]
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "partial", result)
        self.assertIsNotNone(result["output_path"])

    def test_humanizer_max_iter_partial_answer_is_validated(self):
        draft = "# 结论\n市场温和上涨。"
        edited = "# 市场观察\n市场温和上涨，仍需关注波动。"
        for answer, status, expected_content, warning in (
            (edited, "completed", edited, None),
            (
                '{"结论":"上涨"}',
                "partial",
                draft,
                "成稿编辑未完成：工作流产物不能是纯 JSON",
            ),
        ):
            with self.subTest(status=status):
                self.agent.reset_mock()
                self.agent.side_effect = [
                    AgentResult(answer=draft, finish_reason="stop"),
                    AgentResult(answer=answer, finish_reason="max_iter_partial"),
                ]
                result = run_automation_task(self.create()["id"], "manual")
                self.assertEqual(result["status"], status, result)
                self.assertEqual(result["warning"], warning)
                self.assertEqual(self.agent.call_count, 2)
                content = (
                    Path(result["manifest_path"]).parent / "final/report.md"
                ).read_text()
                self.assertEqual(content, expected_content)

    def test_cancelled_run_is_failed(self):
        event = threading.Event()
        event.set()
        result = run_automation_task(self.create()["id"], "manual", cancel_event=event)
        self.assertEqual(result["status"], "failed")
        self.agent.assert_not_called()

    def test_artifact_write_failure_is_failed(self):
        self.patch(
            "app.workflow_runner.write_artifact", side_effect=OSError("disk full")
        )
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "failed")

    def test_budget_exhaustion_never_starts_another_full_allowance(self):
        self.agent.side_effect = None
        # input 耗尽：writer 首稿合格，humanizer 前被拦 → partial。
        self.agent.return_value = AgentResult(
            answer="# 市场结论\n市场温和上涨。",
            finish_reason="stop",
            usage={"input_tokens": 300_000, "output_tokens": 50},
        )
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "partial", result)
        self.assertEqual(result["warning"], "成稿编辑未完成：工作流独立预算已耗尽")
        self.assertEqual(self.agent.call_count, 1)
        # output 超支不影响 humanizer 保底：仍跑 humanizer → completed。
        self.agent.reset_mock()
        self.agent.return_value = AgentResult(
            answer="# 市场结论\n市场温和上涨。",
            finish_reason="stop",
            usage={"input_tokens": 100, "output_tokens": 30_000},
        )
        result = run_automation_task(self.create()["id"], "manual")
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(self.agent.call_count, 2)

    def test_missing_output_run_is_failed(self):
        value = graph()
        value["nodes"].pop()
        task = self.create()
        # Historical/corrupt definitions remain rejected at runtime; saves now validate.
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM strategy_binding WHERE automation_task_id = ?",
                (task["id"],),
            )
            conn.execute(
                "UPDATE automation_task SET definition = ? WHERE id = ?",
                (json.dumps({"params": {"workflow": value}}), task["id"]),
            )
        result = run_automation_task(task["id"], "manual")
        self.assertEqual(result["status"], "failed")
        self.assertIn("输出节点", result["error"])
        self.agent.assert_not_called()

    def test_environment_budget_reaches_runtime(self):
        with patch.dict(
            "os.environ",
            {
                "MYFUND_WORKFLOW_INPUT_TOKENS": "6000",
                "MYFUND_WORKFLOW_OUTPUT_TOKENS": "2000",
                "MYFUND_WORKFLOW_MAX_ROUNDS": "8",
                "MYFUND_WORKFLOW_WRAPUP_WINDOW_SEC": "180",
            },
        ):
            self.assert_completed(self.create(), "markdown")
        self.assertNotIn("_regular_token_budget", self.calls[0][2])
        self.assertNotIn("_regular_token_budget", self.calls[1][2])
        self.assertEqual(self.calls[0][1]["max_tokens"], 2000)
        self.assertEqual(self.calls[1][1]["max_tokens"], 8_192)
        self.assertEqual(self.calls[0][1]["max_iter"], 8)
        self.assertEqual(self.calls[0][2].get("_workflow_wrapup_window_sec"), 180)

    def test_workflow_context_injects_automation_config(self):
        self.assert_completed(self.create(), "markdown")
        self.assertGreaterEqual(len(self.calls), 1)
        context = self.calls[0][2]
        config = context.get("_automation_config")
        self.assertIsInstance(config, dict)
        self.assertEqual(config["compress_threshold_chars"], 30_000)
        self.assertEqual(config["context_hard_limit_chars"], 400_000)
        self.assertEqual(config["context_output_reserve_chars"], 64_000)
        self.assertEqual(config["context_input_budget_chars"], 336_000)
        self.assertIs(context.get("_workflow_runtime"), True)
        self.assertEqual(context.get("_workflow_wrapup_window_sec"), 300)
        instruction = context.get("_workflow_final_instruction")
        self.assertIsInstance(instruction, str)
        self.assertIn("输出格式：markdown", instruction)
        self.assertIn("Markdown", instruction)
        self.assertIn("不得写计划", instruction)

    def test_workflow_fin_data_query_uses_trusted_groups_in_real_runtime(self):
        from app.agent_runtime import run_agent_sync
        from app.automation_policy import AUTOMATION_TOOL_GROUPS

        self.agent.side_effect = run_agent_sync
        self.patch("app.agent_runtime.register_user_data_mcp", return_value=None)
        self.patch("app.agent_runtime.register_ifund_mcp", return_value=None)
        self.patch("app.points.get_balance", return_value=1000)
        allowed = {name: True for name in AUTOMATION_TOOL_GROUPS}
        query_results = []

        async def completion(backend, messages, **kwargs):
            if kwargs.get("tools"):
                results = [m for m in messages if m.get("role") == "tool"]
                if not results:
                    return {
                        "content": "",
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                        "finish_reason": "tool_calls",
                        "tool_calls": [
                            {
                                "id": "workflow_macro",
                                "type": "function",
                                "function": {
                                    "name": "fin_data_query",
                                    "arguments": json.dumps(
                                        {
                                            "path": "/api/v1/composite/macro-series",
                                            "params": {"indicator": "cpi"},
                                            # A model must not be able to override policy.
                                            "_agent_role": "invest",
                                            "_automation_tool_groups": allowed,
                                        }
                                    ),
                                },
                            }
                        ],
                    }
                query_results.append(json.loads(results[-1]["content"]))
            return {
                "content": "# 市场结论\n\n材料已核验，仍需关注市场波动。",
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "finish_reason": "stop",
                "tool_calls": None,
            }

        self.patch("app.agent_runtime.chat_completion", side_effect=completion)
        for groups in (allowed, MappingProxyType(allowed), None):
            with (
                self.subTest(groups_type=type(groups).__name__),
                patch(
                    "app.workflow.harness.get_automation_config",
                    return_value=SimpleNamespace(tool_groups=groups),
                ),
                patch(
                    "app.agent_tools._proxy_get",
                    new=AsyncMock(return_value={"ok": True, "items": []}),
                ) as proxy,
            ):
                self.agent.reset_mock()
                query_results.clear()
                self.assert_completed(self.create(), "markdown")
                self.assertEqual(len(query_results), 1)
                if groups is None:
                    proxy.assert_not_awaited()
                    self.assertEqual(
                        query_results[0]["error"],
                        "fin_data_automation_config_missing",
                    )
                    self.assertEqual(query_results[0]["status"], 403)
                else:
                    proxy.assert_awaited_once()
                    self.assertTrue(query_results[0]["ok"])
                writer, humanizer = self.agent.call_args_list
                self.assertIs(writer.kwargs["context"], humanizer.kwargs["context"])
                self.assertEqual(humanizer.kwargs["tools_allowlist"], [])

    def test_workflow_context_rejects_missing_invalid_or_disabled_groups(self):
        from app.agent_tool_registry import bind_tool_context_args
        from app.automation_policy import AUTOMATION_TOOL_GROUPS
        from app.fin_data_catalog import endpoint_policy_error

        path = "/api/v1/composite/macro-series"
        disabled = {name: True for name in AUTOMATION_TOOL_GROUPS}
        disabled["general_data_web"] = False
        cases = (
            (SimpleNamespace(), "missing"),
            (SimpleNamespace(tool_groups=None), "missing"),
            (SimpleNamespace(tool_groups=[]), "missing"),
            (SimpleNamespace(tool_groups="all"), "missing"),
            (SimpleNamespace(tool_groups={}), "invalid"),
            (SimpleNamespace(tool_groups={"general_data_web": "true"}), "invalid"),
            (SimpleNamespace(tool_groups=disabled), "group_disabled"),
        )
        for settings, error in cases:
            with (
                self.subTest(settings=settings),
                patch(
                    "app.workflow.harness.get_automation_config", return_value=settings
                ),
                patch(
                    "app.workflow.harness.render_workflow_report",
                    return_value=("# 市场结论\n\n材料已核验。", None, {}, [], []),
                ) as render,
            ):
                self.assert_completed(self.create(), "markdown")
                context = render.call_args.kwargs["context"]
                bound = bind_tool_context_args(
                    "fin_data_query",
                    {
                        "path": path,
                        "_automation_tool_groups": {"general_data_web": True},
                    },
                    {**context, "_agent_role": "executor"},
                )
                if error == "missing":
                    self.assertNotIn("tool_groups", context["_automation_config"])
                    self.assertNotIn("_automation_tool_groups", bound)
                failure = endpoint_policy_error(
                    path,
                    automation_role=bound["_agent_role"],
                    automation_tool_groups=bound.get("_automation_tool_groups"),
                )
                expected = (
                    "fin_data_automation_group_disabled"
                    if error == "group_disabled"
                    else f"fin_data_automation_config_{error}"
                )
                self.assertEqual(failure["error"], expected)
                self.assertEqual(failure["status"], 403)

    def test_factor_material_injected_before_writer(self):
        material = (
            "RSI 600519.SH 55 | 市场分位 40%(中位) | 近3期平稳 | "
            "信号: 强弱中性 | source=tushare 数据日期：2026-09-12"
        )
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload(material)),
        )
        self.assert_completed(
            self.create(params={"workflow": factor_graph()}), "markdown"
        )
        insight.assert_called()
        self.assertEqual(insight.call_args.args[0], "600519.SH")
        self.assertEqual(insight.call_args.args[1], ["rsi"])
        writer_prompt = self.calls[0][0]
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn(material, writer_prompt)
        self.assertIn("分析 600519.SH 的 RSI 并给出结论", writer_prompt)
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])
        self.assertNotIn(_FACTOR_SYSTEM_EXTRA, self.calls[1][1]["system_extra"])
        self.assertEqual(
            self.calls[0][1]["max_iter"], WorkflowConfig().workflow_max_rounds
        )

    def test_factor_symbol_overrides_prompt_extract(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload()),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析 000001.SZ 的 RSI 并给出结论",
                        symbol="600519.SH",
                    )
                }
            ),
            "markdown",
        )
        self.assertEqual(insight.call_args.args[0], "600519.SH")

    def test_single_factor_failure_does_not_block(self):
        async def fake(_ts_code, factors, **_kwargs):
            if factors == ["roe_ttm"]:
                raise RuntimeError("upstream down")
            return _insight_payload("RSI 读数可用")

        self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=fake),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        extra_factors=[{"factorKey": "roe_ttm", "factorLabel": "ROE"}]
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn("RSI 读数可用", writer_prompt)
        self.assertIn("因子 ROE 取数失败：upstream down", writer_prompt)
        self.assertNotIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_all_factor_failures_degrade_without_blocking(self):
        self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        )
        self.assert_completed(
            self.create(params={"workflow": factor_graph()}),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertIn("因子 RSI 取数失败：boom", writer_prompt)
        self.assertIn("分析 600519.SH 的 RSI 并给出结论", writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_no_factor_nodes_omit_factor_material(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("should not fetch")),
        )
        self.assert_completed(self.create(), "markdown")
        insight.assert_not_called()
        writer_prompt = self.calls[0][0]
        self.assertEqual(writer_prompt, "分析当日市场并给出结论")
        self.assertFalse(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertNotIn(_FACTOR_MATERIAL_PREFIX, writer_prompt)
        self.assertNotIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertNotIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])
        self.assertNotIn(_FACTOR_SYSTEM_EXTRA, self.calls[1][1]["system_extra"])

    def test_factor_missing_ts_code_degrades(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("should not fetch")),
        )
        self.assert_completed(
            self.create(
                params={"workflow": factor_graph(text="分析当日市场并给出结论")}
            ),
            "markdown",
            status="partial",
        )
        insight.assert_not_called()
        writer_prompt = self.calls[0][0]
        self.assertIn("因子材料未能取得", writer_prompt)
        self.assertIn("因子 RSI 取数失败：未能确定标的代码", writer_prompt)

    def test_insight_call_forwards_node_window(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload()),
        )
        self.assert_completed(
            self.create(params={"workflow": factor_graph()}), "markdown"
        )
        self.assertEqual(insight.call_args.args[0], "600519.SH")
        self.assertEqual(insight.call_args.args[1], ["rsi"])
        self.assertEqual(insight.call_args.kwargs.get("window"), 14)

    def test_market_and_metal_factors_skip_a_share_extract(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload("市场宽度可读")),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析当日涨停家数并给出结论",
                        factor_key="mkt_limit_up_cnt",
                        label="涨停家数",
                        window="daily",
                    )
                }
            ),
            "markdown",
        )
        self.assertEqual(insight.call_args.args[0], "")
        self.assertEqual(insight.call_args.args[1], ["mkt_limit_up_cnt"])
        self.assertEqual(insight.call_args.kwargs.get("window"), "daily")
        writer_prompt = self.calls[0][0]
        self.assertNotIn("未能确定标的代码", writer_prompt)

        insight.reset_mock()
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析黄金进场信号并给出结论",
                        factor_key="gold_etf_entry",
                        label="黄金进场",
                        window="daily",
                        symbol="XAU",
                    )
                }
            ),
            "markdown",
        )
        self.assertEqual(insight.call_args.args[0], "XAU")
        self.assertEqual(insight.call_args.args[1], ["gold_etf_entry"])
        self.assertNotIn("未能确定标的代码", self.calls[0][0])

    def test_metal_factor_date_404_retries_latest_and_annotates(self):
        calls: list[tuple[str, dict]] = []

        async def fake_fetch(path, params):
            calls.append((path, dict(params)))
            if params.get("date"):
                raise HTTPException(status_code=404, detail="无该日因子数据")
            return {
                "success": True,
                "as_of": "2026-09-11",
                "items": [
                    {
                        "key": "gold_etf_entry",
                        "value": 0.42,
                        "as_of": "2026-09-11",
                        "note": "进场",
                    }
                ],
            }

        self.patch("app.factor_insight._fetch_fin_data", new=fake_fetch)
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析黄金进场信号并给出结论",
                        factor_key="gold_etf_entry",
                        label="黄金进场",
                        window="daily",
                    )
                }
            ),
            "markdown",
        )
        dated = [
            params.get("date")
            for path, params in calls
            if path.endswith("gold-factors")
        ]
        self.assertEqual(len(dated), 2)
        self.assertIsNotNone(dated[0])
        self.assertIsNone(dated[1])
        writer_prompt = self.calls[0][0]
        self.assertIn("数据截至 2026-09-11", writer_prompt)
        self.assertNotIn("黄金进场 取数失败", writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))

    def test_metal_factor_date_and_latest_both_fail_degrades(self):
        async def fake_fetch(_path, _params):
            raise HTTPException(status_code=404, detail="无该日因子数据")

        self.patch("app.factor_insight._fetch_fin_data", new=fake_fetch)
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析黄金进场信号并给出结论",
                        factor_key="gold_etf_entry",
                        label="黄金进场",
                        window="daily",
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn("因子 黄金进场 取数失败", writer_prompt)
        self.assertIn("分析黄金进场信号并给出结论", writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))

    def test_metal_data_api_date_404_retries_without_date(self):
        calls: list[tuple[str, dict]] = []

        async def fake(path, params=None, **_kwargs):
            query = dict(params or {})
            calls.append((path, query))
            if query.get("date"):
                raise HTTPException(status_code=404, detail="无该日因子数据")
            return {
                "success": True,
                "as_of": "2026-09-11",
                "items": [
                    {
                        "key": "gold_etf_entry",
                        "value": 0.42,
                        "as_of": "2026-09-11",
                    }
                ],
            }

        self.patch("app.workflow.fin_client.get_json", new=AsyncMock(side_effect=fake))
        self.assert_completed(
            self.create(
                params={
                    "workflow": data_api_graph(
                        text="分析黄金进场信号并给出结论",
                        api_key="gold_factors",
                        label="黄金因子",
                        endpoint="/api/v1/composite/gold-factors",
                        params={"factor": "gold_etf_entry", "date": "20260914"},
                    )
                }
            ),
            "markdown",
        )
        self.assertEqual(calls[0][1].get("date"), "20260914")
        self.assertNotIn("date", calls[1][1])
        writer_prompt = self.calls[0][0]
        self.assertIn("数据截至 2026-09-11", writer_prompt)
        self.assertNotIn("黄金因子 取数失败", writer_prompt)

    def test_metal_data_api_date_and_latest_both_fail_degrades(self):
        async def fake(_path, _params=None, **_kwargs):
            raise HTTPException(status_code=404, detail="无该日因子数据")

        self.patch("app.workflow.fin_client.get_json", new=AsyncMock(side_effect=fake))
        self.assert_completed(
            self.create(
                params={
                    "workflow": data_api_graph(
                        text="分析黄金进场信号并给出结论",
                        api_key="gold_factors",
                        label="黄金因子",
                        endpoint="/api/v1/composite/gold-factors",
                        params={"factor": "gold_etf_entry", "date": "20260914"},
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn("数据接口 黄金因子 取数失败", writer_prompt)
        self.assertIn(_DATA_API_ALL_FAILED, writer_prompt)
        self.assertIn("分析黄金进场信号并给出结论", writer_prompt)

    def test_non_metal_data_api_404_does_not_retry_without_date(self):
        calls: list[tuple[str, dict]] = []

        async def fake(path, params=None, **_kwargs):
            calls.append((path, dict(params or {})))
            raise HTTPException(status_code=404, detail="无该日因子数据")

        self.patch("app.workflow.fin_client.get_json", new=AsyncMock(side_effect=fake))
        self.assert_completed(
            self.create(
                params={
                    "workflow": data_api_graph(
                        params={"symbol": "600519.SH", "date": "20260914"}
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1].get("date"), "20260914")
        writer_prompt = self.calls[0][0]
        self.assertIn("数据接口 通达信实时盘口 取数失败", writer_prompt)
        self.assertNotIn("数据截至", writer_prompt)

    def _screen_payload(self, matched=34, results=None):
        return {
            "coverage": {"scanned": 5570, "matched": matched},
            "results": results
            if results is not None
            else [
                {
                    "symbol": "600609.SH",
                    "name": "金杯汽车",
                    "score": 1.0,
                    "evidence": {
                        "close_vs_high": 1.02,
                        "volume_ratio": 6.54,
                        "amplitude_5d": 5.67,
                    },
                }
            ],
        }

    def test_screen_factor_material_injected(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("insight should not run")),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload()),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场放量股并给出结论",
                        factor_key="volume_ratio",
                        label="量比",
                        window="5d",
                        condition={"op": "gt", "value": 2},
                    )
                }
            ),
            "markdown",
        )
        insight.assert_not_called()
        screen.assert_called_once()
        self.assertEqual(screen.call_args.args[0], _SCREEN_EXECUTE_PATH)
        body = screen.call_args.args[1]
        self.assertEqual(body["logic"], "AND")
        self.assertEqual(body["limit"], 100)
        self.assertEqual(
            body["sort"], {"field_id": "volume_ratio", "direction": "desc"}
        )
        self.assertEqual(body["predicates"][0]["field_id"], "volume_ratio")
        self.assertEqual(body["predicates"][0]["op"], "gt")
        self.assertEqual(body["predicates"][0]["window"], "5d")
        self.assertEqual(body["predicates"][0]["unit"], "ratio")
        self.assertEqual(body["predicates"][0]["value"], 2)
        writer_prompt = self.calls[0][0]
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn("全市场筛选（volume_ratio>2）", writer_prompt)
        self.assertIn("扫描 5570 只，匹配 34 只", writer_prompt)
        self.assertIn("600609.SH 金杯汽车", writer_prompt)
        self.assertIn("volume_ratio 6.54", writer_prompt)
        self.assertIn("close_vs_high 1.02", writer_prompt)
        self.assertIn("amplitude_5d 5.67%", writer_prompt)
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_between_screen_predicate_and_summary(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("insight should not run")),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload()),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场量比区间股并给出结论",
                        factor_key="volume_ratio",
                        label="量比",
                        window="5d",
                        condition={"op": "between", "value": [3, 1.2]},
                    )
                }
            ),
            "markdown",
        )
        insight.assert_not_called()
        body = screen.call_args.args[1]
        self.assertEqual(body["predicates"][0]["op"], "between")
        self.assertEqual(body["predicates"][0]["value"], [1.2, 3])
        self.assertEqual(body["predicates"][0]["window"], "5d")
        writer_prompt = self.calls[0][0]
        self.assertIn("全市场筛选（volume_ratio区间 1.2–3）", writer_prompt)

    def test_screen_default_window_avoids_unsupported_ttm(self):
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload(matched=0, results=[])),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场 ROE 并给出结论",
                        factor_key="roe",
                        label="ROE",
                        window="latest_quarter/ttm",
                        condition={"op": "gt", "value": 15},
                    )
                }
            ),
            "markdown",
        )
        self.assertEqual(
            screen.call_args.args[1]["predicates"][0]["window"], "latest_quarter"
        )

    def test_screen_skips_field_with_no_supported_window(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("insight should not run")),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(side_effect=AssertionError("screen should not run")),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场自由现金流并给出结论",
                        factor_key="free_cash_flow",
                        label="自由现金流",
                        window="ttm",
                        condition={"op": "gt", "value": 0},
                    )
                }
            ),
            "markdown",
        )
        insight.assert_not_called()
        screen.assert_not_called()
        writer_prompt = self.calls[0][0]
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn(
            "字段 free_cash_flow 数据源不支持（可用窗口：ttm）", writer_prompt
        )
        self.assertNotIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_screen_skips_unsupported_field_keeps_other_predicates(self):
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload()),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场自由现金流与放量股并给出结论",
                        factor_key="free_cash_flow",
                        label="自由现金流",
                        window="ttm",
                        condition={"op": "gt", "value": 0},
                        extra_factors=[
                            {
                                "factorKey": "volume_ratio",
                                "factorLabel": "量比",
                                "window": "5d",
                                "condition": {"op": "gt", "value": 2},
                            }
                        ],
                    )
                }
            ),
            "markdown",
        )
        screen.assert_called_once()
        body = screen.call_args.args[1]
        self.assertEqual(len(body["predicates"]), 1)
        self.assertEqual(body["predicates"][0]["field_id"], "volume_ratio")
        self.assertEqual(body["predicates"][0]["window"], "5d")
        writer_prompt = self.calls[0][0]
        self.assertIn(
            "字段 free_cash_flow 数据源不支持（可用窗口：ttm）", writer_prompt
        )
        self.assertIn("全市场筛选（volume_ratio>2）", writer_prompt)
        self.assertNotIn(_FACTOR_ALL_FAILED, writer_prompt)

    def test_free_cash_flow_without_condition_stays_insight(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload("自由现金流可读")),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(side_effect=AssertionError("screen should not run")),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="分析 600519.SH 的自由现金流并给出结论",
                        factor_key="free_cash_flow",
                        label="自由现金流",
                        window="ttm",
                    )
                }
            ),
            "markdown",
        )
        insight.assert_called()
        self.assertEqual(insight.call_args.args[1], ["free_cash_flow"])
        self.assertEqual(insight.call_args.kwargs.get("window"), "ttm")
        screen.assert_not_called()
        writer_prompt = self.calls[0][0]
        self.assertIn("自由现金流可读", writer_prompt)
        self.assertNotIn("数据源不支持", writer_prompt)

    def test_screen_http_failure_degrades_without_blocking(self):
        self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=AssertionError("insight should not run")),
        )
        self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(side_effect=TimeoutError("slow")),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场放量股并给出结论",
                        factor_key="volume_ratio",
                        label="量比",
                        window="5d",
                        condition={"op": "gt", "value": 2},
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertIn("全市场筛选失败：超时", writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_screen_no_hit_does_not_block(self):
        self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload(matched=0, results=[])),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        text="筛选全市场放量股并给出结论",
                        factor_key="volume_ratio",
                        label="量比",
                        window="5d",
                        condition={"op": "gt", "value": 2},
                    )
                }
            ),
            "markdown",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn("扫描 5570 只，匹配 0 只。无命中", writer_prompt)
        self.assertNotIn(_FACTOR_ALL_FAILED, writer_prompt)
        self.assertTrue(writer_prompt.startswith(_FACTOR_MATERIAL_PREFIX))

    def test_mixed_screen_and_insight_keep_topo_order(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload("RSI 读数可用")),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(return_value=self._screen_payload()),
        )
        self.assert_completed(
            self.create(
                params={
                    "workflow": factor_graph(
                        extra_factors=[
                            {
                                "factorKey": "volume_ratio",
                                "factorLabel": "量比",
                                "window": "5d",
                                "condition": {"op": "gt", "value": 2},
                            }
                        ]
                    )
                }
            ),
            "markdown",
        )
        insight.assert_called()
        screen.assert_called_once()
        writer_prompt = self.calls[0][0]
        rsi_at = writer_prompt.find("RSI 读数可用")
        screen_at = writer_prompt.find("全市场筛选（volume_ratio>2）")
        self.assertGreater(rsi_at, 0)
        self.assertGreater(screen_at, rsi_at)

    def test_rsi_without_condition_stays_insight(self):
        insight = self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload()),
        )
        screen = self.patch(
            "app.workflow.fin_client.post_json",
            new=AsyncMock(side_effect=AssertionError("screen should not run")),
        )
        self.assert_completed(
            self.create(params={"workflow": factor_graph()}), "markdown"
        )
        insight.assert_called()
        screen.assert_not_called()

    def test_data_api_material_injected_before_writer(self):
        payload = {"last": 1688.0, "name": "贵州茅台"}
        fetch = self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(return_value=payload),
        )
        self.assert_completed(
            self.create(
                params={"workflow": data_api_graph(params={"symbol": "600519.SH"})}
            ),
            "markdown",
        )
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], "/api/v1/aspd/quote/realtime")
        self.assertEqual(fetch.call_args.args[1], {"symbol": "600519.SH"})
        writer_prompt = self.calls[0][0]
        self.assertTrue(writer_prompt.startswith(_DATA_API_MATERIAL_PREFIX))
        self.assertIn(
            "数据接口 通达信实时盘口（/api/v1/aspd/quote/realtime）",
            writer_prompt,
        )
        self.assertIn("1688", writer_prompt)
        self.assertIn("分析当日行情并给出结论", writer_prompt)
        self.assertIn(_DATA_API_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])
        self.assertNotIn(_DATA_API_SYSTEM_EXTRA, self.calls[1][1]["system_extra"])

    def test_data_api_failure_degrades_without_blocking(self):
        self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(side_effect=TimeoutError("slow")),
        )
        self.assert_completed(
            self.create(params={"workflow": data_api_graph()}),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn(_DATA_API_ALL_FAILED, writer_prompt)
        self.assertIn("数据接口 通达信实时盘口 取数失败：超时", writer_prompt)
        self.assertTrue(writer_prompt.startswith(_DATA_API_MATERIAL_PREFIX))
        self.assertIn(_DATA_API_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])
        self.assertIn("分析当日行情并给出结论", writer_prompt)

    def test_data_api_missing_params_infers_from_workflow_prompt(self):
        import httpx

        request = httpx.Request("GET", "http://fin-data/api/v1/aspd/quote/realtime")
        error = httpx.HTTPStatusError(
            "raw validation error",
            request=request,
            response=httpx.Response(
                422,
                request=request,
                json={"detail": [{"loc": ["query", "ts_code"], "type": "missing"}]},
            ),
        )
        fetch = self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(side_effect=[error, {"last": 1688}]),
        )
        self.assert_completed(
            self.create(
                params={"workflow": data_api_graph(text="分析 600519.SH 当日行情")}
            ),
            "markdown",
        )
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(fetch.call_args.args[1], {"ts_code": "600519.SH"})
        self.assertIn("参数由运行时推断：ts_code=600519.SH", self.calls[0][0])
        self.assertIn('"last":1688', self.calls[0][0])
        self.assertNotIn("raw validation error", self.calls[0][0])

    def test_data_api_missing_params_handoff_does_not_block_writer(self):
        import httpx

        request = httpx.Request("GET", "http://fin-data/api/v1/aspd/quote/realtime")
        error = httpx.HTTPStatusError(
            "raw validation error",
            request=request,
            response=httpx.Response(
                422,
                request=request,
                json={"detail": [{"loc": ["query", "ts_code"], "type": "missing"}]},
            ),
        )
        fetch = self.patch(
            "app.workflow.fin_client.get_json", new=AsyncMock(side_effect=error)
        )
        self.assert_completed(
            self.create(params={"workflow": data_api_graph()}),
            "markdown",
            status="partial",
        )
        self.assertEqual(fetch.await_count, 1)
        self.assertIn("缺少必填参数：ts_code；本次未注入材料", self.calls[0][0])
        self.assertIn("fin_data_query", self.calls[0][0])
        self.assertNotIn("raw validation error", self.calls[0][0])

    def test_single_data_api_failure_keeps_other_material(self):
        async def fake(path, params=None, **_kwargs):
            if path.endswith("overview"):
                raise RuntimeError("upstream down")
            return {"last": 10}

        self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(side_effect=fake),
        )
        extra = {
            "apiKey": "a_share_overview",
            "apiLabel": "市场总览",
            "endpoint": "/api/v1/composite/a-share-overview",
        }
        self.assert_completed(
            self.create(params={"workflow": data_api_graph(extra_apis=[extra])}),
            "markdown",
            status="partial",
        )
        writer_prompt = self.calls[0][0]
        self.assertIn("数据接口 通达信实时盘口", writer_prompt)
        self.assertIn("数据接口 市场总览 取数失败：upstream down", writer_prompt)
        self.assertNotIn(_DATA_API_ALL_FAILED, writer_prompt)
        self.assertTrue(writer_prompt.startswith(_DATA_API_MATERIAL_PREFIX))

    def test_data_api_invalid_path_degrades(self):
        fetch = self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(side_effect=AssertionError("should not fetch")),
        )
        # 非 /api/v1/ 数据面路径：保存不拦（历史定义兼容），运行期降级且不发请求。
        self.assert_completed(
            self.create(
                params={
                    "workflow": data_api_graph(
                        endpoint="/api/data-board/overview", api_key=""
                    )
                }
            ),
            "markdown",
            status="partial",
        )
        fetch.assert_not_called()
        writer_prompt = self.calls[0][0]
        self.assertIn("未指定或非法接口路径", writer_prompt)
        self.assertIn(_DATA_API_ALL_FAILED, writer_prompt)

    def test_data_api_traversal_path_rejected_at_save(self):
        for endpoint in ("https://evil.example/x", "/api/../api/v1/cron/tasks/5/run"):
            with self.subTest(endpoint=endpoint):
                response = self.client.post(
                    "/api/automations",
                    json={
                        "name": "工作流穿越路径",
                        "task_type": "workflow",
                        "source": "workflow",
                        "schedule_type": "daily",
                        "schedule_value": "08:30",
                        "prompt": "x",
                        "params": {
                            "workflow": data_api_graph(endpoint=endpoint, api_key="")
                        },
                        "output_contract": {
                            "artifact_type": "structured",
                            "format": "html",
                        },
                    },
                )
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIn("路径穿越", response.text)

    def test_factor_and_data_api_materials_both_injected(self):
        self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(return_value=_insight_payload("RSI 读数可用")),
        )
        self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(return_value={"last": 1}),
        )
        value = factor_graph()
        value["nodes"].append(
            {
                "id": "a",
                "type": "data_api",
                "data": {
                    "apiKey": "aspd_quote_realtime",
                    "apiLabel": "通达信实时盘口",
                    "endpoint": "/api/v1/aspd/quote/realtime",
                    "params": {},
                },
            }
        )
        value["edges"].append({"id": "ea", "source": "a", "target": "p"})
        self.assert_completed(self.create(params={"workflow": value}), "markdown")
        writer_prompt = self.calls[0][0]
        self.assertIn(_FACTOR_MATERIAL_PREFIX, writer_prompt)
        self.assertIn(_DATA_API_MATERIAL_PREFIX, writer_prompt)
        self.assertIn("RSI 读数可用", writer_prompt)
        self.assertIn("通达信实时盘口", writer_prompt)
        self.assertIn(_FACTOR_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])
        self.assertIn(_DATA_API_SYSTEM_EXTRA, self.calls[0][1]["system_extra"])

    def test_node_results_capture_material_outcomes_per_node(self):
        """材料节点各自留下结构化结果：成功带 payload/rendered，失败带 reason，通知带渠道。"""
        self.patch(
            "app.workflow.nodes.data_factor.build_factor_insight",
            new=AsyncMock(side_effect=RuntimeError("factor upstream down")),
        )
        self.patch(
            "app.workflow.fin_client.get_json",
            new=AsyncMock(return_value={"last": 1688, "name": "贵州茅台"}),
        )
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        value = factor_graph()
        value["nodes"] += [
            {
                "id": "a",
                "type": "data_api",
                "data": {
                    "apiKey": "aspd_quote_realtime",
                    "apiLabel": "通达信实时盘口",
                    "endpoint": "/api/v1/aspd/quote/realtime",
                    "params": {"ts_code": "600519.SH"},
                },
            },
            {"id": "n", "type": "notify", "data": {"channel": "feishu"}},
        ]
        value["edges"] += [
            {"id": "ea", "source": "a", "target": "p"},
            {"id": "en", "source": "o", "target": "n"},
        ]
        result = self.assert_completed(
            self.create(params={"workflow": value}),
            "markdown",
            status="partial",
        )
        by_node = {item["node_id"]: item for item in result["node_results"]}
        factor = by_node["f"]
        self.assertEqual((factor["stage"], factor["status"]), ("material", "failed"))
        self.assertEqual(factor["reason"], "factor upstream down")
        self.assertEqual(factor["rendered"], "因子 RSI 取数失败：factor upstream down")
        api = by_node["a"]
        self.assertEqual((api["stage"], api["status"]), ("material", "ok"))
        self.assertEqual(api["payload"], {"last": 1688, "name": "贵州茅台"})
        self.assertEqual(api["path"], "/api/v1/aspd/quote/realtime")
        self.assertTrue(api["rendered"].startswith("数据接口 通达信实时盘口"))
        self.assertEqual(api["reason"], "")
        notify = by_node["n"]
        self.assertEqual((notify["stage"], notify["status"]), ("unreached", "skipped"))
        send.assert_not_called()
        self.assertEqual(by_node["p"]["payload"]["llm_rounds"], 0)
        self.assertEqual(by_node["o"]["payload"]["format"], "markdown")
        self.assertGreater(by_node["o"]["payload"]["chars"], 0)
        self.assertIn("材料缺失", result.get("warning") or "")
        # 结构化结果不改变旧的哨兵结果契约（这张图没有哨兵）。
        self.assertEqual(result["sentinel_results"], [])

    def test_node_results_mark_unreached_nodes_when_harness_fails(self):
        self.agent.side_effect = [
            AgentResult(answer="# 市场结论\n市场温和上涨。", finish_reason="stop")
            for _ in range(2)
        ]
        value = notify_graph("feishu", fmt="html")
        result = run_automation_task(
            self.create("html", params={"workflow": value})["id"], "manual"
        )
        self.assertEqual(result["status"], "failed")
        by_node = {item["node_id"]: item for item in result["node_results"]}
        self.assertEqual(set(by_node), {"p", "o", "n"})
        for node_id in ("p", "o"):
            self.assertEqual(by_node[node_id]["stage"], "harness")
            self.assertEqual(by_node[node_id]["status"], "failed")
            self.assertEqual(by_node[node_id]["reason"], "工作流产物不是 HTML 文档")
        self.assertEqual(by_node["n"]["status"], "skipped")
        self.assertEqual(by_node["n"]["stage"], "unreached")
        self.assertIn("render", by_node["n"]["reason"])
        manifest = json.loads(Path(result["manifest_path"]).read_text())
        self.assertEqual(manifest["node_results"], result["node_results"])
        self.assertEqual(manifest["status"], "failed")

    def test_notify_node_sends_via_service(self):
        send = self.patch(
            "app.notify.send_notification",
            return_value={"ok": True, "sent": [{"ok": True}]},
        )
        result = self.assert_completed(
            self.create(params={"workflow": notify_graph("feishu")}), "markdown"
        )
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], 1)
        self.assertEqual(send.call_args.args[1], "workflow_notify")
        self.assertEqual(send.call_args.kwargs["task_notify_channel"], "feishu")
        self.assertIn("市场温和上涨", send.call_args.args[2]["body"])
        self.assertIn(
            "\n\n完整产物：https://myfund.work/share/artifact/",
            send.call_args.args[2]["body"],
        )
        self.notify.assert_not_called()
        self.assertIsNone(result["warning"])

    def test_direct_notify_saved_graph_uses_prompt_llm_output(self):
        value = notify_graph()
        value["edges"][-1]["source"] = "p"
        task = self.create(params={"workflow": value})
        self.assertEqual(
            task["definition"]["params"]["workflow"]["edges"], value["edges"]
        )
        self.agent.side_effect = [
            AgentResult(answer="# 分析\n分析阶段独有结论。", finish_reason="stop"),
            AgentResult(answer="# 成稿\n编辑之后成稿结论。", finish_reason="stop"),
        ]
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        result = run_automation_task(task["id"], "manual")
        self.assertEqual(result["status"], "completed", result)
        self.summary_llm.assert_not_called()
        self.assertEqual(
            send.call_args.args[2]["body"],
            append_notification_footer("分析阶段独有结论。"),
        )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM artifact_share WHERE run_id=?",
                (result["run_id"],),
            ).fetchone()
        self.assertEqual(row["n"], 0)

    def test_dual_notify_prefers_prompt_llm_output_and_logs(self):
        value = notify_graph()
        value["edges"].append({"id": "pn", "source": "p", "target": "n"})
        self.agent.side_effect = [
            AgentResult(answer="# 分析\n分析阶段独有结论。", finish_reason="stop"),
            AgentResult(answer="# 成稿\n编辑之后成稿结论。", finish_reason="stop"),
        ]
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        with self.assertLogs("app.workflow.nodes.notify", level="WARNING") as logs:
            result = run_automation_task(
                self.create(params={"workflow": value})["id"], "manual"
            )
        self.assertEqual(result["status"], "completed", result)
        self.assertIn("prompt takes priority", " ".join(logs.output))
        self.summary_llm.assert_not_called()
        self.assertEqual(
            send.call_args.args[2]["body"],
            append_notification_footer("分析阶段独有结论。"),
        )
        send.assert_called_once()

    def test_prompt_notify_truncates_mock_llm_output_at_whole_sentence(self):
        value = notify_graph()
        value["edges"][-1]["source"] = "p"
        sentence = "当前读数为1300元，介于1200元和1400元之间，条件满足。"
        self.agent.side_effect = [
            AgentResult(answer="# 汇报\n" + sentence * 20, finish_reason="stop"),
            AgentResult(answer="# 成稿\n不应发送的产物内容。", finish_reason="stop"),
        ]
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        result = run_automation_task(
            self.create(params={"workflow": value})["id"], "manual"
        )
        self.assertEqual(result["status"], "completed", result)
        body = send.call_args.args[2]["body"]
        expected = sentence * min(4, 200 // len(sentence))
        self.assertEqual(body, append_notification_footer(expected))
        self.assertLessEqual(len(expected), 200)
        self.summary_llm.assert_not_called()

    def test_notify_node_failure_does_not_block_draft(self):
        send = self.patch(
            "app.notify.send_notification",
            return_value={"ok": False, "reason": "no_channel"},
        )
        result = run_automation_task(
            self.create(params={"workflow": notify_graph("email")})["id"],
            "manual",
        )
        self.assertEqual(result["status"], "partial", result)
        self.assertIsNotNone(result["output_path"])
        self.assertIn("通知发送失败：no_channel", result["warning"])
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["task_notify_channel"], "email")
        self.notify.assert_not_called()

    def test_summary_failure_still_completes_and_sends_artifact(self):
        self.summary_llm.side_effect = RuntimeError("summary backend down")
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        with self.assertLogs("app.workflow_notifications", level="WARNING"):
            result = self.assert_completed(
                self.create(params={"workflow": notify_graph()}), "markdown"
            )
        self.assertIsNone(result["warning"])
        self.assertTrue(
            send.call_args.args[2]["body"].startswith(
                "市场温和上涨，仍需关注波动。\n\n完整产物："
            )
        )

    def test_share_failure_does_not_prevent_notification(self):
        self.patch(
            "app.share_routes.ensure_artifact_share",
            side_effect=RuntimeError("share unavailable"),
        )
        send = self.patch("app.notify.send_notification", return_value={"ok": True})
        with self.assertLogs("app.workflow.nodes.notify", level="WARNING"):
            result = run_automation_task(
                self.create(params={"workflow": notify_graph()})["id"], "manual"
            )
        self.assertEqual(result["status"], "partial", result)
        self.assertIsNotNone(result["output_path"])
        self.assertIn("产物分享链接生成失败", result["warning"])
        self.assertEqual(
            send.call_args.args[2]["body"],
            append_notification_footer("市场温和上涨。仍需关注波动。"),
        )

    def test_notify_node_exception_does_not_block_draft(self):
        send = self.patch(
            "app.notify.send_notification",
            side_effect=RuntimeError("smtp down"),
        )
        result = run_automation_task(
            self.create(params={"workflow": notify_graph("email")})["id"],
            "manual",
        )
        self.assertEqual(result["status"], "partial", result)
        self.assertIsNotNone(result["output_path"])
        self.assertIn("通知发送失败：smtp down", result["warning"])
        send.assert_called_once()

    def test_one_off_completion_uses_existing_storage_status(self):
        task = self.create(plan_type="once", completion_policy="success_only")
        self.assert_completed(task, "markdown", "schedule")
        response = self.client.get(f"/api/automations/{task['id']}")
        self.assertEqual(response.json()["status"], "completed")
        self.assertFalse(response.json()["enabled"])

    def test_legacy_route_unchanged(self):
        self.old.side_effect = None
        self.old.return_value = {"skipped": False, "status": "success"}
        response = self.client.post(
            "/api/automations",
            json={
                "name": "旧任务",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
            },
        )
        self.build.assert_called_once()
        run_automation_task(response.json()["id"], "manual")
        self.old.assert_called_once()
        self.agent.assert_not_called()

    def test_writer_round_eight_with_large_tool_context_completes(self):
        from app.agent_runtime import _request_input_bound, run_agent_sync

        self.agent.side_effect = run_agent_sync
        self.patch("app.agent_runtime.register_user_data_mcp", return_value=None)
        self.patch("app.agent_runtime.register_ifund_mcp", return_value=None)
        self.patch("app.points.get_balance", return_value=1000)
        # Keep the large fixture inline so round eight exercises the request gate.
        self.patch("app.agent_runtime.COMPRESS_CHAR_LIMIT", new=1_000_000)
        self.patch("app.agent_runtime.CONTEXT_INPUT_LIMIT", new=1_000_000)
        # 本用例验证大工具上下文仍能穿过 request gate；阈值/就地归档由专项测试覆盖。
        self.patch(
            "app.agent_runtime._automation_context_limits",
            return_value=(1_000_000, 1_000_000),
        )
        self.patch(
            "app.agent_runtime.compress_consumed_tool_results",
            side_effect=lambda _messages, keep_pairs=6: None,
        )
        handler = self.patch(
            "app.agent_runtime._run_handler", return_value=("行情数据。" * 1000, None)
        )
        writer_bounds = []

        async def completion(backend, messages, **kwargs):
            if kwargs.get("tools"):
                writer_bounds.append(_request_input_bound(messages, kwargs["tools"]))
                round_no = len(writer_bounds)
                if round_no < 8:
                    return {
                        "content": "",
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                        "finish_reason": "tool_calls",
                        "tool_calls": [
                            {
                                "id": f"read_{round_no}_{index}",
                                "type": "function",
                                "function": {
                                    "name": "read_run_file",
                                    "arguments": json.dumps(
                                        {
                                            "path": (
                                                f"inputs/market_{round_no}_{index}.txt"
                                            )
                                        }
                                    ),
                                },
                            }
                            for index in range(4 if round_no == 1 else 3)
                        ],
                    }
                self.assertEqual(round_no, 8)
                tool_messages = [m for m in messages if m.get("role") == "tool"]
                self.assertEqual(len(tool_messages), 22)
                self.assertGreater(
                    sum(len(m["content"].encode("utf-8")) for m in tool_messages),
                    300_000,
                )
            return {
                "content": "# 市场结论\n市场温和上涨，仍需关注波动。",
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "finish_reason": "stop",
                "tool_calls": None,
            }

        transport = self.patch(
            "app.agent_runtime.chat_completion", side_effect=completion
        )
        self.assert_completed(self.create(), "markdown")
        self.assertEqual(len(writer_bounds), 8)
        self.assertGreater(writer_bounds[-1], WorkflowConfig().workflow_input_tokens)
        self.assertEqual(handler.call_count, 22)
        self.assertEqual(transport.call_count, 9)  # Eight writer rounds + humanizer.
        for call in self.agent.call_args_list:
            self.assertNotIn("_regular_token_budget", call.kwargs["context"])

    def test_real_runtime_loop_with_mock_llm_renders_both_formats(self):
        from app.agent_runtime import run_agent_sync

        self.agent.side_effect = run_agent_sync
        self.patch("app.agent_runtime.register_user_data_mcp", return_value=None)
        self.patch("app.agent_runtime.register_ifund_mcp", return_value=None)
        self.patch("app.points.get_balance", return_value=1000)

        async def completion(backend, messages, **kwargs):
            content = (
                "市场温和上涨，成交量变化仍需观察。"
                "结论依据当日公开行情，后续波动可能影响判断。"
            )
            if "输出格式：html" in messages[0]["content"]:
                content = f"<article><h1>市场结论</h1><p>{content}</p></article>"
            else:
                content = f"# 市场结论\n\n{content}"
            return {
                "content": content,
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "finish_reason": "stop",
                "tool_calls": None,
            }

        transport = self.patch(
            "app.agent_runtime.chat_completion", side_effect=completion
        )
        for fmt in ("markdown", "html"):
            self.assert_completed(self.create(fmt), fmt)
        self.assertEqual(transport.call_count, 4)
        for call in transport.call_args_list:
            tool_names = [
                item["function"]["name"] for item in call.kwargs.get("tools") or []
            ]
            self.assertNotIn("dispatch_subagent", tool_names)
            self.assertNotIn("ask_user", tool_names)
