"""工作流契约守护：前后端节点常量一致 + 脚本元数据满足冻结契约。

这是 ADR-0001 的机器表述：automation-architecture.md §14 里每条「冻结契约」都应在
这里（或同类文件）有断言。测试只读文件与模块常量，不触库、不起子进程。
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from app.workflow_runner import _ALLOWED_WORKFLOW_TYPES
from app.workflow_sentinels import OPS, SENTINEL_TYPES

SERVICE_DIR = Path(__file__).resolve().parents[1]
WEB_SRC = SERVICE_DIR.parents[1] / "apps" / "myfund-web" / "src"
GRAPH_JS = WEB_SRC / "lib" / "workflowGraph.js"
SCHEDULER_JS = WEB_SRC / "lib" / "workflowScheduler.js"
PAYLOAD_JS = WEB_SRC / "lib" / "automationCreatePayload.js"
SCRIPTS_DIR = SERVICE_DIR / "templates" / "task_scripts"

FIELD_ROLES = frozenset({"threshold", "base", "state", "meta"})
WATCH_ACTIONS = frozenset({"trigger_run", "notify_only"})
# 数组 / 字典读数不能做阈值或枚举判定，只能是元信息（automation-architecture §6.2 / §14-5）。
CONTAINER_TYPES = frozenset({"object", "array"})


def _js_string_list(source: str, name: str) -> list[str]:
    """抽取 `export const NAME = Object.freeze([...])` 或 `= [...]` 里的字符串项。"""
    pattern = re.compile(
        rf"export const {re.escape(name)}\s*=\s*(?:Object\.freeze\()?\[(.*?)\]",
        re.DOTALL,
    )
    match = pattern.search(source)
    if match is None:
        raise AssertionError(f"{name} 未在前端源码中找到，契约测试需要它保持字面量形式")
    return re.findall(r"['\"]([A-Za-z0-9_]+)['\"]", match.group(1))


def _script_metadata() -> dict[str, dict]:
    items = {}
    for path in sorted(SCRIPTS_DIR.glob("*.json")):
        if path.name.endswith(".task.json"):
            continue
        items[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return items


class FrontendBackendParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph_js = GRAPH_JS.read_text(encoding="utf-8")
        cls.scheduler_js = SCHEDULER_JS.read_text(encoding="utf-8")
        cls.payload_js = PAYLOAD_JS.read_text(encoding="utf-8")

    def test_node_type_sets_match(self):
        frontend = _js_string_list(self.graph_js, "NODE_TYPES")
        self.assertEqual(len(frontend), len(set(frontend)), "NODE_TYPES 有重复")
        self.assertEqual(set(frontend), set(_ALLOWED_WORKFLOW_TYPES))

    def test_duplicate_frontend_type_table_stays_in_sync(self):
        # automationCreatePayload.js 仍维护第二份类型表；Phase 0 去重前先钉住一致。
        frontend = _js_string_list(self.graph_js, "NODE_TYPES")
        payload = _js_string_list(self.payload_js, "WORKFLOW_NODE_TYPES")
        self.assertEqual(set(payload), set(frontend))

    def test_sentinel_subset_matches(self):
        frontend = _js_string_list(self.scheduler_js, "SENTINEL_NODE_TYPES")
        self.assertEqual(set(frontend), set(SENTINEL_TYPES))
        self.assertTrue(set(SENTINEL_TYPES) <= set(_ALLOWED_WORKFLOW_TYPES))

    def test_condition_operators_match(self):
        frontend = _js_string_list(self.scheduler_js, "GATE_OPS")
        self.assertEqual(set(frontend), set(OPS))

    def test_watch_actions_and_field_roles_are_frozen(self):
        self.assertEqual(
            set(_js_string_list(self.scheduler_js, "WATCH_ACTIONS")), WATCH_ACTIONS
        )
        self.assertEqual(
            set(_js_string_list(self.scheduler_js, "FIELD_ROLES")), FIELD_ROLES
        )
        # 后端校验集与前端动作表同源：validate_node 只接受这两个动作。
        from app.workflow_sentinels import validate_node

        for action in WATCH_ACTIONS:
            validate_node(
                {
                    "id": "w",
                    "type": "watch",
                    "data": {
                        "scriptKey": "market_quote",
                        "params": {},
                        "intervalSec": 60,
                        "field": "last",
                        "op": "gt",
                        "value": 0,
                        "action": action,
                    },
                }
            )
        with self.assertRaises(ValueError):
            validate_node(
                {
                    "id": "w",
                    "type": "watch",
                    "data": {
                        "scriptKey": "market_quote",
                        "params": {},
                        "intervalSec": 60,
                        "field": "last",
                        "op": "gt",
                        "value": 0,
                        "action": "email_me",
                    },
                }
            )


class ScriptMetadataContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.metadata = _script_metadata()
        if not cls.metadata:
            raise AssertionError("templates/task_scripts 下没有脚本元数据")

    def test_every_script_has_metadata_file(self):
        scripts = {
            p.stem for p in SCRIPTS_DIR.glob("*.py") if not p.name.startswith("_")
        }
        self.assertEqual(scripts - set(self.metadata), set())

    def test_output_fields_are_well_formed(self):
        for key, meta in self.metadata.items():
            for field in meta.get("outputs") or []:
                with self.subTest(script=key, path=field.get("path")):
                    for required in ("path", "type", "label", "labelEn", "role"):
                        self.assertTrue(field.get(required), f"缺少 {required}")
                    self.assertIn(field["role"], FIELD_ROLES)
                    if field["type"] in CONTAINER_TYPES:
                        self.assertEqual(field["role"], "meta")
                    if field["role"] == "state":
                        options = field.get("options") or []
                        self.assertTrue(options, "state 字段必须提供 options")
                        for option in options:
                            self.assertIn("value", option)
                            self.assertTrue(option.get("label"))
                            self.assertTrue(option.get("labelEn"))
                    else:
                        self.assertNotIn("options", field)

    def test_watch_visible_scripts_are_fully_described_and_public(self):
        for key, meta in self.metadata.items():
            if meta.get("watchVisible") is not True:
                continue
            with self.subTest(script=key):
                self.assertIsNot(
                    meta.get("internal"), True, "internal 与 watchVisible 互斥"
                )
                schema = meta.get("paramsSchema") or {}
                self.assertEqual(schema.get("type"), "object")
                self.assertTrue(meta.get("outputs"), "监听源脚本必须声明 outputs")
                self.assertTrue(meta.get("title") and meta.get("titleEn"))

    def test_internal_scripts_never_leak_into_watch_picker(self):
        for key, meta in self.metadata.items():
            if meta.get("internal") is True:
                with self.subTest(script=key):
                    self.assertIsNot(meta.get("watchVisible"), True)

    def test_numeric_params_declare_upper_bounds(self):
        # P2-2 教训：无上限的窗口参数会把快照撑过 64 KiB。
        for key, meta in self.metadata.items():
            props = (meta.get("paramsSchema") or {}).get("properties") or {}
            for name, spec in props.items():
                if spec.get("type") not in {"integer", "number"}:
                    continue
                if name not in {"days", "page_size", "limit", "window", "count"}:
                    continue
                with self.subTest(script=key, param=name):
                    self.assertIn("maximum", spec, f"{key}.{name} 缺少 maximum")


if __name__ == "__main__":
    unittest.main()
