"""前端目录漂移守护（Phase 0-C → Phase 2-A）：dataFactors.js / dataInterfaces.js 必须能追溯到后端真相。

两个前端目录都自称「自动抽取」，但生成脚本不在仓内；这里把它们钉在可审计的后端来源上：

- 因子：``data/factors/factor_catalog.json`` ∪ ``screen_spec.PREDICATE_FIELD_REGISTRY``。
  可筛选字段的 ops / windows / units / source 必须与注册表逐项一致。
- 数据接口：``scripts/fin_data_openapi_baseline.json``（fin-data 路由快照）是清单真相；
  ``dataInterfaces.js`` 不得虚构。画布上**可选**的子集由前端 ``finRequestPolicy.js`` 按契约
  ``data_api`` 节派生（ADR-0002「工作流可见面 = 策略可运行面」），必须与后端
  ``app.workflow.fin_policy`` 对同一路由集合给出逐条相同的结论——Phase 0 的「已知不可调用
  账本」因此归零并删除。

前端模块是 ES module，用 node 导出为 JSON 读取；没有 node 的环境跳过（与 test_ifund_mcp 同策略）。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from app.findata_http import public_brand_path
from app.screen_spec import PREDICATE_FIELD_REGISTRY
from app.workflow import fin_policy

SERVICE_DIR = Path(__file__).resolve().parents[1]
WEB_DIR = SERVICE_DIR.parents[1] / "apps" / "myfund-web"
FACTOR_CATALOG = SERVICE_DIR / "data" / "factors" / "factor_catalog.json"
OPENAPI_BASELINE = SERVICE_DIR / "scripts" / "fin_data_openapi_baseline.json"

_TYPED_PARAM_RE = re.compile(r"\{(\w+):\w+\}")
# 两端策略必须同判的对抗样本（形状覆盖每一个违规码）。
ADVERSARIAL_PATHS = (
    "/api/../api/v1/admin/stats/reset",
    "/api/v1/../cron/tasks/5/run",
    "/api/v1/./composite/a-share-overview",
    "/api/v1//composite/a-share-overview",
    "/api/v1/composite/a-share-overview/",
    "/api/v1/composite/a-share-overview?x=1",
    "/api/v1/composite/a-share-overview#frag",
    "/api/v1/composite/a share",
    "/api/v1/composite/%2e%2e/admin",
    "/api/v1/kline/stock/{code}",
    "/api/v1/x/{a}b",
    "/api/v1/x/{A}",
    "/api/v1/cron/tasks/{task_id}",
    "/api/v1/paper-trade/positions/{position_id}/close",
    "/api/v1/qieman/tools/{tool_name}",
    "/api/data-board/overview",
    "/flash/latest",
    "/flash/{flash_id:int}",
    "/onepage",
    "https://evil.example/api/v1/x",
    "",
    "/api/v1/screen/execute",
    "/api/v1/sentiment/refresh",
    "/api/v1/quote",
)


def _normalize_path(path: str) -> str:
    """FastAPI 的 ``{id:int}`` 与 OpenAPI 的 ``{id}`` 是同一条路由。"""
    return _TYPED_PARAM_RE.sub(r"{\1}", path)


def _canonical_route_pair(method: str, path: str) -> tuple[str, str]:
    """findata / tushare 双挂是同一 handler；比较时归一到公共前缀。"""
    return (str(method).upper(), public_brand_path(_normalize_path(path)))


def _dump_frontend(pairs: list[list[str]]) -> dict:
    script = (
        "import { DATA_INTERFACES } from './src/data/dataInterfaces.js';"
        "import { DATA_FACTORS } from './src/data/dataFactors.js';"
        "import { WORKFLOW_DATA_INTERFACES, finRequestPolicyViolation, finRequestRunnableViolation }"
        " from './src/lib/finRequestPolicy.js';"
        "const pairs = JSON.parse(process.argv[1]);"
        "console.log(JSON.stringify({"
        " interfaces: DATA_INTERFACES, factors: DATA_FACTORS,"
        " visible: WORKFLOW_DATA_INTERFACES.map((item) => item.key),"
        " verdicts: pairs.map(([method, path]) => [finRequestPolicyViolation(path, method),"
        " finRequestRunnableViolation(path, method)]),"
        "}));"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(pairs)],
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
        baseline = json.loads(OPENAPI_BASELINE.read_text(encoding="utf-8"))["paths"]
        cls.baseline_pairs = {
            _canonical_route_pair(method, path)
            for path, record in baseline.items()
            for method in record.get("methods", [])
        }
        cls.parity_pairs = sorted(cls.baseline_pairs) + [
            (method, path) for path in ADVERSARIAL_PATHS for method in ("GET", "POST")
        ]
        dumped = _dump_frontend([list(pair) for pair in cls.parity_pairs])
        cls.interfaces = dumped["interfaces"]
        cls.visible_keys = dumped["visible"]
        cls.verdicts = dumped["verdicts"]
        cls.factors = {item["key"]: item for item in dumped["factors"]}
        cls.catalog = {
            item["factor_key"]: item
            for item in json.loads(FACTOR_CATALOG.read_text(encoding="utf-8"))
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

    def test_frontend_factor_snapshot_matches_the_in_repo_generator(self):
        proc = subprocess.run(
            ["node", "scripts/generate-data-factors.mjs", "--check"],
            cwd=WEB_DIR,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    # ---- data interfaces -----------------------------------------------------------

    def _frontend_pairs(self) -> dict[tuple[str, str], dict]:
        pairs: dict[tuple[str, str], dict] = {}
        for item in self.interfaces:
            pair = _canonical_route_pair(item["method"], item["path"])
            self.assertNotIn(pair, pairs, f"前端接口重复：{pair}")
            pairs[pair] = item
        return pairs

    def test_frontend_interfaces_exist_in_the_fin_data_route_baseline(self):
        from app.workflow.open_reads import is_open_workflow_path

        phantom = {
            pair
            for pair in set(self._frontend_pairs()) - self.baseline_pairs
            if not is_open_workflow_path(pair[1])
        }
        self.assertEqual(phantom, set(), "前端目录含 fin-data 基线中不存在的路由")

    def test_frontend_method_field_is_a_supported_verb(self):
        # 画布只把 POST 写进节点 data.method；其余一律按 GET 调用，因此目录不能出现别的动词。
        self.assertEqual(
            {str(item["method"]).upper() for item in self.interfaces}, {"GET", "POST"}
        )

    def test_policy_mirror_agrees_with_backend_on_every_route_and_adversarial_shape(
        self,
    ):
        """前端 finRequestPolicy.js 与后端 fin_policy 对 fin-data 全部路由 × {GET, POST}
        以及对抗样本逐条同判（策略码与可运行面码都比）。"""
        mismatches = []
        for (method, path), (policy_js, runnable_js) in zip(
            self.parity_pairs, self.verdicts, strict=True
        ):
            policy_py = fin_policy.fin_request_policy_violation(path, method)
            runnable_py = fin_policy.fin_request_runnable_violation(path, method)
            if (policy_py, runnable_py) != (policy_js, runnable_js):
                mismatches.append(
                    (method, path, (policy_py, runnable_py), (policy_js, runnable_js))
                )
        self.assertEqual(mismatches, [], "两端策略结论不一致")
        self.assertGreater(len(self.parity_pairs), 500)

    def test_workflow_visible_interfaces_are_exactly_the_runnable_face(self):
        """ADR-0002：画布可选 == 后端可运行（含可绑定模板）；不可调用账本归零。"""
        expected = [
            item["key"]
            for item in self.interfaces
            if fin_policy.fin_request_runnable_violation(item["path"], item["method"])
            is None
        ]
        self.assertEqual(self.visible_keys, expected)
        hidden = [
            (
                item["method"],
                item["path"],
                fin_policy.fin_request_runnable_violation(item["path"], item["method"]),
            )
            for item in self.interfaces
            if item["key"] not in set(self.visible_keys)
        ]
        # 下架的只能是三类：/api/v1/ 之外（/flash/*、/onepage）、写操作 POST、运维族。
        self.assertEqual(
            {code for _method, _path, code in hidden} <= {"prefix", "post", "deny"},
            True,
            hidden,
        )
        self.assertGreater(len(self.visible_keys), 400)

    def test_every_runnable_baseline_route_is_selectable_in_the_frontend(self):
        visible_pairs = {
            _canonical_route_pair(item["method"], item["path"])
            for item in self.interfaces
            if item["key"] in set(self.visible_keys)
        }
        from app.open_cutover import legacy_paths
        from app.open_same_name import ROUTES
        from app.workflow.open_reads import DAILY_LEGACY

        replaced = set(ROUTES) | {DAILY_LEGACY} | set(legacy_paths())
        missing = {
            (method, path)
            for method, path in self.baseline_pairs - visible_pairs
            if method in {"GET", "POST"}
            and path not in replaced
            and fin_policy.fin_request_runnable_violation(path, method) is None
        }
        # 这 16 条在改目录之前就不在画布里，本批没有新增遗漏。
        already_absent = {
            ("GET", "/api/v1/composite/product-analysis"),
            ("GET", "/api/v1/composite/product-analysis/monitor"),
            ("GET", "/api/v1/composite/product-analysis/section"),
            ("GET", "/api/v1/findata/fina/bank-indicator"),
            ("GET", "/api/v1/kaipanla/auction"),
            ("GET", "/api/v1/kaipanla/capabilities"),
            ("GET", "/api/v1/kaipanla/coverage"),
            ("GET", "/api/v1/kaipanla/dragon-tiger"),
            ("GET", "/api/v1/kaipanla/institution-ranking"),
            ("GET", "/api/v1/kaipanla/monitor"),
            ("GET", "/api/v1/kaipanla/sector-members"),
            ("GET", "/api/v1/kaipanla/stock-deep-analysis"),
            ("GET", "/api/v1/kaipanla/stock-plates"),
            ("GET", "/api/v1/kaipanla/stock-profile"),
            ("GET", "/api/v1/kaipanla/tag-stocks"),
            ("GET", "/api/v1/kaipanla/tags"),
        }
        self.assertEqual(
            missing - already_absent,
            set(),
            "策略可运行的数据面路由未出现在画布可选目录",
        )

    def test_visible_templates_declare_their_path_params_for_the_inspector(self):
        """可选的模板条目，其路径参数必须出现在参数表（in=path），否则检查器无处填值。"""
        params_module = WEB_DIR / "src" / "data" / "dataInterfaceParams.js"
        proc = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                (
                    "import { DATA_INTERFACE_PARAMS } from './src/data/dataInterfaceParams.js';"
                    "console.log(JSON.stringify(DATA_INTERFACE_PARAMS));"
                ),
            ],
            cwd=WEB_DIR,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        declared = json.loads(proc.stdout)
        self.assertTrue(params_module.exists())
        visible = set(self.visible_keys)
        checked = 0
        for item in self.interfaces:
            if item["key"] not in visible:
                continue
            slots = fin_policy.path_template_params(item["path"])
            if not slots:
                continue
            checked += 1
            with self.subTest(path=item["path"]):
                specs = declared.get(
                    f"{item['method']} {_normalize_path(item['path'])}"
                )
                self.assertIsNotNone(specs, "参数表缺少该模板路由")
                path_params = {
                    spec["name"]: spec for spec in specs if spec.get("in") == "path"
                }
                self.assertEqual(set(path_params), set(slots))
                self.assertTrue(all(spec["required"] for spec in path_params.values()))
        self.assertGreater(checked, 10)


if __name__ == "__main__":
    unittest.main()
