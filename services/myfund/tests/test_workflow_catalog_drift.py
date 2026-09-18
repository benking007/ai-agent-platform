"""前端目录漂移守护（Phase 0-C）：dataFactors.js / dataInterfaces.js 必须能追溯到后端真相。

两个前端目录都自称「自动抽取」，但生成脚本不在仓内；这里把它们钉在可审计的后端来源上：

- 因子：``data/factors/factor_catalog.json`` ∪ ``screen_spec.PREDICATE_FIELD_REGISTRY``。
  可筛选字段的 ops / windows / units / source 必须与注册表逐项一致。
- 数据接口：``scripts/fin_data_openapi_baseline.json``（fin-data 路由快照）。前端条目不得
  虚构；工作流策略放行的每条数据面路由都必须在前端可选；前端可选但运行期必被
  ``fin_request_policy_error`` 拒绝的条目只允许两类已知漂移（路径模板未替换、非查询型
  POST），数量钉死——生成器再跑一次不能悄悄扩大这块「点得到、跑不通」的面。

前端模块是 ES module，用 node 导出为 JSON 读取；没有 node 的环境跳过（与 test_ifund_mcp 同策略）。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.screen_spec import PREDICATE_FIELD_REGISTRY
from app.workflow_runner import fin_request_policy_error

SERVICE_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = SERVICE_DIR.parents[1] / "apps" / "myfund-web"
FACTOR_CATALOG = SERVICE_DIR / "data" / "factors" / "factor_catalog.json"
OPENAPI_BASELINE = SERVICE_DIR / "scripts" / "fin_data_openapi_baseline.json"

TEMPLATE_REASON = "模板参数未替换"
POST_REASON = "该 POST 端点不在查询型白名单"
PREFIX_REASON = "仅允许 /api/v1/ 下的数据接口"
# 已知漂移账本：前端目录里工作流运行期必然拒绝的条目数（合计 43 / 481）。只能减少；
# 增加必须先改生成器或策略。三类的处置见 docs/workflow-architecture-review §7 Phase 2。
KNOWN_UNCALLABLE = {
    TEMPLATE_REASON: 17,  # /api/v1/kline/stock/{code} 一类：后端不替换路径模板
    POST_REASON: 18,  # 导入/刷新/纸面交易/策略动作等写操作 POST
    PREFIX_REASON: 8,  # /flash/*、/onepage：fin-data 挂在 /api/v1/ 之外的只读路由
}
_TYPED_PARAM_RE = re.compile(r"\{(\w+):\w+\}")


def _normalize_path(path: str) -> str:
    """FastAPI 的 ``{id:int}`` 与 OpenAPI 的 ``{id}`` 是同一条路由。"""
    return _TYPED_PARAM_RE.sub(r"{\1}", path)


def _dump_frontend_catalogs() -> dict:
    script = (
        "import { DATA_INTERFACES } from './src/data/dataInterfaces.js';"
        "import { DATA_FACTORS } from './src/data/dataFactors.js';"
        "console.log(JSON.stringify({ interfaces: DATA_INTERFACES, factors: DATA_FACTORS }));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=WEB_DIR,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(proc.stdout)


@unittest.skipUnless(shutil.which("node"), "需要 node 读取前端 ES module 目录")
class FrontendCatalogDriftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dumped = _dump_frontend_catalogs()
        cls.interfaces = dumped["interfaces"]
        cls.factors = {item["key"]: item for item in dumped["factors"]}
        cls.catalog = {
            item["factor_key"]: item
            for item in json.loads(FACTOR_CATALOG.read_text(encoding="utf-8"))
        }
        baseline = json.loads(OPENAPI_BASELINE.read_text(encoding="utf-8"))["paths"]
        cls.baseline_pairs = {
            (method.upper(), path)
            for path, record in baseline.items()
            for method in record.get("methods", [])
        }

    # ---- factors -------------------------------------------------------------------

    def test_factor_keys_are_exactly_catalog_union_predicate_registry(self):
        expected = set(self.catalog) | set(PREDICATE_FIELD_REGISTRY)
        self.assertEqual(set(self.factors), expected)
        self.assertEqual(len(self.factors), len(expected), "前端因子 key 重复")

    def test_catalog_factors_keep_display_names_without_hash_prefix(self):
        for key, item in self.catalog.items():
            if key in PREDICATE_FIELD_REGISTRY:
                continue  # 可筛选字段以注册表为准，见下一个用例
            with self.subTest(factor=key):
                fe = self.factors[key]
                self.assertEqual(fe["labelZh"], item["display_name"].lstrip("#"))
                self.assertEqual(fe["labelEn"], item["display_name_en"].lstrip("#"))
                self.assertTrue(
                    fe["source"].startswith("factor_catalog/"), fe["source"]
                )

    def test_screenable_fields_mirror_the_predicate_registry(self):
        for key, reg in PREDICATE_FIELD_REGISTRY.items():
            with self.subTest(field=key):
                fe = self.factors[key]
                self.assertEqual(fe["source"], f"screen_spec/{reg.source}")
                self.assertEqual(set(fe.get("ops") or []), set(reg.ops))
                self.assertEqual(set(fe.get("units") or []), set(reg.units))
                windows = {w for w in str(fe.get("window", "")).split("/") if w}
                self.assertEqual(windows, set(reg.windows))
                self.assertIn(fe.get("valueType"), {"number", "boolean", "enum"})

    # ---- data interfaces -----------------------------------------------------------

    def _frontend_pairs(self) -> dict[tuple[str, str], dict]:
        pairs: dict[tuple[str, str], dict] = {}
        for item in self.interfaces:
            pair = (str(item["method"]).upper(), _normalize_path(item["path"]))
            self.assertNotIn(pair, pairs, f"前端接口重复：{pair}")
            pairs[pair] = item
        return pairs

    def test_frontend_interfaces_exist_in_the_fin_data_route_baseline(self):
        phantom = set(self._frontend_pairs()) - self.baseline_pairs
        self.assertEqual(phantom, set(), "前端目录含 fin-data 基线中不存在的路由")

    def test_every_policy_allowed_baseline_route_is_selectable_in_the_frontend(self):
        frontend = set(self._frontend_pairs())
        missing = {
            (method, path)
            for method, path in self.baseline_pairs - frontend
            if method in {"GET", "POST"}
            and fin_request_policy_error(path, method) is None
        }
        self.assertEqual(missing, set(), "策略放行的数据面路由未出现在前端目录")

    def test_uncallable_frontend_entries_match_the_known_drift_ledger(self):
        rejected: dict[str, list[str]] = {}
        for (method, path), item in self._frontend_pairs().items():
            reason = fin_request_policy_error(path, method)
            if reason is not None:
                rejected.setdefault(reason, []).append(item["key"])
        self.assertEqual(
            {reason: len(keys) for reason, keys in rejected.items()},
            KNOWN_UNCALLABLE,
            "运行期拒绝类别或数量变化：先改生成器/策略，再更新账本",
        )

    def test_frontend_method_field_is_a_supported_verb(self):
        # 画布只把 POST 写进节点 data.method；其余一律按 GET 调用，因此目录不能出现别的动词。
        self.assertEqual(
            {str(item["method"]).upper() for item in self.interfaces}, {"GET", "POST"}
        )


if __name__ == "__main__":
    unittest.main()
