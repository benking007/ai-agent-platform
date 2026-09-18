"""parse_workflow 黄金样本（Phase 1-C 第一刀的等价性护栏）。

``tests/fixtures/workflow/golden/*.json`` 每个文件是一份 ``definition`` 与抽取
``app/workflow/graph.py`` **之前**由旧实现产出的 ``expected``：合法图记录完整 5 元组
（objective / contract / factor specs / data_api specs / notify specs），非法图记录异常类型
与文案。任何图结构层的重构都必须让这 49 份样本逐字节相等——包括非法图的报错先后次序。

样本刻意覆盖：材料节点逆序（spec 必须按拓扑序）、双提示词拼接顺序、legacyEndpoint、
POST 方法保留、非法方法回落 GET、output_contract 旧信封回退、未知通知渠道降级为空、
以及每一条结构 / 产品规则各至少一个反例。

有意改变 parse_workflow 行为时：``MYFUND_REGEN_GOLDEN=1 python -m unittest
tests.test_workflow_parse_golden`` 重写 expected，并在 PR 里解释每一处 diff。
"""

from __future__ import annotations

import copy
import json
import os
import unittest
from pathlib import Path

from app.workflow_runner import parse_workflow

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "workflow" / "golden"
REGEN = os.getenv("MYFUND_REGEN_GOLDEN") == "1"


def _observe(definition: dict) -> dict:
    try:
        result = parse_workflow(copy.deepcopy(definition))
    except Exception as exc:  # noqa: BLE001 - 异常本身就是被固化的行为
        return {"ok": False, "error_type": type(exc).__name__, "message": str(exc)}
    return {
        "ok": True,
        "result": json.loads(json.dumps(list(result), ensure_ascii=False)),
    }


class ParseWorkflowGoldenTests(unittest.TestCase):
    def test_fixture_directory_is_populated(self):
        files = sorted(GOLDEN_DIR.glob("*.json"))
        self.assertGreaterEqual(len(files), 49)
        self.assertTrue(any(path.stem.startswith("valid_") for path in files))
        self.assertTrue(any(path.stem.startswith("invalid_") for path in files))

    def test_every_golden_sample_reproduces(self):
        for path in sorted(GOLDEN_DIR.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            observed = _observe(record["definition"])
            if REGEN and observed != record["expected"]:
                record["expected"] = observed
                path.write_text(
                    json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                continue
            with self.subTest(sample=path.stem):
                self.assertEqual(observed, record["expected"])
                self.assertEqual(
                    observed["ok"],
                    path.stem.startswith("valid_"),
                    "文件名前缀与合法性不一致",
                )

    def test_definitions_are_not_mutated_by_parsing(self):
        for path in sorted(GOLDEN_DIR.glob("valid_*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            definition = record["definition"]
            snapshot = copy.deepcopy(definition)
            parse_workflow(definition)
            with self.subTest(sample=path.stem):
                self.assertEqual(definition, snapshot)


if __name__ == "__main__":
    unittest.main()
