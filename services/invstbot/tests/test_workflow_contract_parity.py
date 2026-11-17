"""工作流契约守护：前后端节点常量与 JSON 契约同源 + 脚本元数据满足冻结契约。

这是 ADR-0001 的机器表述：automation-architecture.md §14 里每条「冻结契约」都应在
这里（或同类文件）有断言。测试只读文件与模块常量，不触库、不起子进程。

Phase 0-A 后前后端都从 ``contracts/workflow-node-contract.json`` 派生；这里不再让两端
互相比对，而是各自对照 JSON 真相：后端比模块常量，前端比生成副本 ``workflowContract.js``
是否与 JSON 逐字段相等（前端自身常量与副本的关系由 ``workflowContract.test.js`` 断言）。
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from app.workflow import contract as contract_module
from app.workflow.contract import CONTRACT_PATH
from app.workflow_runner import _ALLOWED_WORKFLOW_TYPES, _NOTIFY_CHANNELS
from app.workflow_sentinels import NUMERIC_OPS, OPS, SENTINEL_TYPES

SERVICE_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = SERVICE_DIR.parents[1] / "apps" / "myfund-web"
WEB_SRC = WEB_DIR / "src"
GRAPH_JS = WEB_SRC / "lib" / "workflowGraph.js"
SCHEDULER_JS = WEB_SRC / "lib" / "workflowScheduler.js"
PAYLOAD_JS = WEB_SRC / "lib" / "automationCreatePayload.js"
CONTRACT_COPY_JS = WEB_SRC / "lib" / "workflowContract.js"
SYNC_SCRIPT = WEB_DIR / "scripts" / "sync-workflow-contract.mjs"
SCRIPTS_DIR = SERVICE_DIR / "templates" / "task_scripts"

CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
FIELD_ROLES = frozenset(CONTRACT["sentinel"]["field_roles"])
WATCH_ACTIONS = frozenset(CONTRACT["sentinel"]["watch_actions"])
# 数组 / 字典读数不能做阈值或枚举判定，只能是元信息（automation-architecture §6.2 / §14-5）。
CONTAINER_TYPES = frozenset({"object", "array"})


def _frontend_contract_copy() -> dict:
    """从生成的 JS 模块里取回 JSON 字面量（生成器把契约原样内嵌在 deepFreeze(...) 中）。"""
    source = CONTRACT_COPY_JS.read_text(encoding="utf-8")
    match = re.search(
        r"export const WORKFLOW_NODE_CONTRACT = deepFreeze\((\{.*\})\);",
        source,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError(
            "workflowContract.js 不是 sync-workflow-contract.mjs 的产物"
        )
    return json.loads(match.group(1))


def _script_metadata() -> dict[str, dict]:
    items = {}
    for path in sorted(SCRIPTS_DIR.glob("*.json")):
        if path.name.endswith(".task.json"):
            continue
        items[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return items


class ContractSingleSourceTests(unittest.TestCase):
    """两端都必须能追溯到同一份 JSON；任何一端硬编码都会在这里被抓住。"""

    def test_backend_constants_mirror_the_json_contract(self):
        self.assertEqual(set(_ALLOWED_WORKFLOW_TYPES), set(CONTRACT["node_types"]))
        self.assertEqual(set(SENTINEL_TYPES), set(CONTRACT["sentinel"]["types"]))
        self.assertEqual(set(OPS), set(CONTRACT["sentinel"]["ops"]))
        self.assertEqual(
            set(NUMERIC_OPS) - {"between", "not_between"},
            set(CONTRACT["sentinel"]["compare_field_ops"]),
        )
        self.assertEqual(set(_NOTIFY_CHANNELS), set(CONTRACT["notify_channels"]))
        self.assertEqual(
            contract_module.OUTPUT_FORMATS, set(CONTRACT["output_formats"])
        )
        self.assertEqual(contract_module.GRAPH_VERSION, CONTRACT["graph"]["version"])

    def test_data_api_policy_constants_mirror_the_json_contract(self):
        from app.workflow import fin_policy
        from app.workflow_runner import (
            _FIN_DATA_PREFIX,
            _FIN_DENY_SEGMENTS,
            _FIN_POST_ALLOW_EXACT,
            _FIN_POST_ALLOW_PREFIXES,
        )

        section = CONTRACT["data_api"]
        self.assertEqual(fin_policy.PATH_PREFIX, section["path_prefix"])
        self.assertEqual(_FIN_DATA_PREFIX, section["path_prefix"])
        self.assertEqual(set(_FIN_DENY_SEGMENTS), set(section["deny_segments"]))
        self.assertEqual(set(_FIN_POST_ALLOW_EXACT), set(section["post_allow_exact"]))
        self.assertEqual(
            tuple(_FIN_POST_ALLOW_PREFIXES), tuple(section["post_allow_prefixes"])
        )
        self.assertEqual(fin_policy.SEGMENT_RE.pattern, section["path_segment_pattern"])
        self.assertEqual(
            fin_policy.PATH_PARAM_RE.pattern, section["path_param_pattern"]
        )
        self.assertEqual(
            set(fin_policy.SECURITY_PARAM_NAMES),
            set(section["path_param_inference"]["security"]),
        )
        self.assertEqual(
            set(fin_policy.DATE_PARAM_NAMES),
            set(section["path_param_inference"]["date"]),
        )
        # 前端镜像必须从契约副本派生，而不是再抄一份常量。
        policy_js = (WEB_SRC / "lib" / "finRequestPolicy.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("from './workflowContract.js'", policy_js)
        self.assertIn("WORKFLOW_NODE_CONTRACT.data_api", policy_js)
        for literal in ('"/api/v1/screen/execute"', "'/api/v1/screen/execute'"):
            self.assertNotIn(literal, policy_js, "POST 白名单不应在前端再写一份")

    def test_frontend_copy_is_byte_synced_with_the_json_contract(self):
        self.assertEqual(_frontend_contract_copy(), CONTRACT)
        self.assertTrue(SYNC_SCRIPT.exists(), "同步脚本缺失")
        self.assertIn("GENERATED FILE", CONTRACT_COPY_JS.read_text(encoding="utf-8"))

    def test_frontend_modules_import_the_contract_copy_instead_of_literals(self):
        for path in (GRAPH_JS, SCHEDULER_JS):
            source = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertIn("from './workflowContract.js'", source)
        graph_js = GRAPH_JS.read_text(encoding="utf-8")
        for literal in ("'data_script', 'gate', 'watch', 'output', 'notify'",):
            self.assertNotIn(literal, graph_js, "NODE_TYPES 不应再是字面量数组")
        payload_js = PAYLOAD_JS.read_text(encoding="utf-8")
        self.assertNotIn(
            "WORKFLOW_NODE_TYPES", payload_js, "第二份类型表应已删除（Phase 0-B）"
        )
        self.assertNotIn(
            "export function defaultNodeData", payload_js, "节点默认值只能有一处"
        )

    def test_sentinel_subset_and_categories_are_consistent(self):
        self.assertTrue(set(SENTINEL_TYPES) <= set(_ALLOWED_WORKFLOW_TYPES))
        for name, spec in CONTRACT["node_types"].items():
            with self.subTest(node=name):
                self.assertEqual(spec["category"] == "sentinel", name in SENTINEL_TYPES)

    def test_watch_actions_are_enforced_by_validate_node(self):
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
