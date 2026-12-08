"""Generated fin-data catalogue, strict query membership, and automation policy."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
os.environ["DB_PATH"] = _db_path
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_tools as at
from app.agent_tools import TOOL_REGISTRY, invoke_tool
from app.fin_data_catalog import (
    catalog_payload,
    catalog_runtime_metadata,
    catalog_text,
    data_index_search_payload,
    data_index_search_text,
    endpoint_key_parameters,
    endpoint_policy_error,
    endpoint_record,
    load_catalog,
    render_catalog_prompt_context,
)
from scripts import generate_fin_data_index as generator
from scripts.generate_fin_data_index import (
    DEFAULT_MANIFEST,
    DEFAULT_OPENAPI,
    FIN_DATA_DIR,
    PARAM_CONSTRAINT_OVERRIDES,
    QUERY_AUTOMATION_GROUPS,
    build_catalog,
    load_openapi_baseline,
    parse_manifest,
    scan_deprecated_routes,
    scan_tushare_routes,
)


class FinDataCatalogCoverageTests(unittest.TestCase):
    def test_product_analysis_package_sections_and_monitor_are_discoverable(self):
        paths = {
            "/api/v1/composite/product-analysis",
            "/api/v1/composite/product-analysis/section",
            "/api/v1/composite/product-analysis/monitor",
        }
        for path in paths:
            self.assertIsNone(endpoint_policy_error(path))
            record = endpoint_record(path)
            self.assertEqual(set(record["automation_groups"]),
                             {"market_quotes", "financials", "capital_flows", "research_news"})
        query = "/api/v1/composite/product-analysis"
        self.assertIn(query, json.dumps(data_index_search_payload("产品研究 股票分析 数据包", limit=20), ensure_ascii=False))
        params = {p["name"]: p for p in endpoint_key_parameters(query)}
        self.assertTrue(params["query"]["required"])
        section = {p["name"]: p for p in endpoint_key_parameters(query + "/section")}
        self.assertTrue(section["snapshot_id"]["required"])
        self.assertTrue(section["section"]["required"])

    def test_stock_deep_analysis_is_named_discoverable_and_read_only(self):
        path = "/api/v1/kaipanla/stock-deep-analysis"
        self.assertIsNone(endpoint_policy_error(path))
        self.assertIn(path, json.dumps(data_index_search_payload("个股深度分析", limit=20), ensure_ascii=False))
        params = {item["name"]: item for item in endpoint_key_parameters(path)}
        self.assertTrue(params["symbol"]["required"])
        self.assertFalse(params["date"]["required"])
        entry = next(item for item in load_catalog(force=True)["query_endpoints"] if item["path"] == path)
        self.assertIn("sections", entry["returns"]["fields"])
        monitor = next(item for item in load_catalog(force=True)["query_endpoints"] if item["path"] == "/api/v1/kaipanla/monitor")
        self.assertIn("health", monitor["returns"]["fields"])

    def test_kaipanla_tag_pools_are_queryable_with_explicit_scope_and_semantic_limits(self):
        path = "/api/v1/kaipanla/tag-stocks"
        self.assertIsNone(endpoint_policy_error(path))
        self.assertIn(path, json.dumps(data_index_search_payload("开盘啦 高股息 低PE 标签股票", limit=20), ensure_ascii=False))
        params = {item["name"]: item for item in endpoint_key_parameters(path)}
        self.assertEqual({name for name, item in params.items() if item["required"]}, {"plate_id", "tag_id", "date"})
        entry = next(item for item in load_catalog(force=True)["query_endpoints"] if item["path"] == path)
        self.assertIn("semantic_warnings", entry["returns"]["fields"])
        self.assertEqual(endpoint_record(path)["automation_groups"], ["financials"])

    def test_kaipanla_monitor_and_business_reads_are_discoverable_and_approved(self):
        path = "/api/v1/kaipanla/monitor"
        self.assertIsNone(endpoint_policy_error(path))
        hits = data_index_search_payload("开盘啦 数据接入 健康监控", limit=20)
        self.assertIn(path, json.dumps(hits, ensure_ascii=False))
        entry = next(item for item in load_catalog(force=True)["query_endpoints"] if item["path"] == path)
        self.assertIn("state_token", entry["returns"]["fields"])
        ranking = "/api/v1/kaipanla/institution-ranking"
        self.assertEqual(endpoint_record(ranking)["automation_groups"], ["capital_flows"])
        self.assertIsNone(endpoint_policy_error(ranking))
        params = {item["name"]: item for item in endpoint_key_parameters(ranking)}
        self.assertTrue(params["plate_id"]["required"])
        self.assertTrue(params["date"]["required"])
        self.assertIsNotNone(endpoint_policy_error("/api/v1/kaipanla/refresh"))

    def test_generated_coverage_is_243_calls_and_250_paths(self):
        catalog = load_catalog(force=True)
        counts = catalog["counts"]
        self.assertEqual(counts["tushare_calls"], 243)
        self.assertEqual(counts["tushare_business_paths"], 247)
        self.assertEqual(counts["tushare_diagnostic_paths"], 3)
        self.assertEqual(counts["tushare_paths"], 250)
        self.assertEqual(counts["raw_paths"], 90)
        self.assertEqual(counts["raw_get_paths"], 88)
        self.assertEqual(counts["raw_post_paths"], 2)
        self.assertEqual(counts["query_source_paths"], 523)
        self.assertEqual(counts["queryable_get_paths"], 438)
        self.assertEqual(counts["queryable_template_paths"], 11)
        self.assertEqual(counts["query_excluded_paths"], 85)
        self.assertEqual(counts["query_excluded_deprecated"], 20)
        self.assertEqual(len({item["call_name"] for item in catalog["endpoints"]}), 243)
        self.assertEqual(len(catalog["paths"]), counts["queryable_get_paths"])
        self.assertEqual(len(catalog["query_endpoints"]), counts["queryable_get_paths"])
        self.assertEqual(catalog["schema_version"], 3)
        self.assertEqual(counts["semantic_paths"], counts["queryable_get_paths"])

    def test_semantic_metadata_covers_every_query_member(self):
        catalog = load_catalog(force=True)
        self.assertGreaterEqual(
            catalog["counts"]["semantic_paths"],
            catalog["counts"]["queryable_get_paths"],
        )
        for entry in catalog["query_endpoints"]:
            self.assertTrue(entry["name"], entry["path"])
            self.assertTrue(entry["purpose"], entry["path"])
            self.assertTrue(entry["use_cases"], entry["path"])
            self.assertIsInstance(entry["key_parameters"], list, entry["path"])
            for parameter in entry["key_parameters"]:
                self.assertTrue(parameter["name"], entry["path"])
                self.assertIn(parameter["in"], {"query", "path", "header"})
                self.assertTrue(parameter["type"], entry["path"])
            self.assertTrue(entry["returns"]["description"], entry["path"])
            self.assertTrue(entry["returns"]["source"], entry["path"])
            self.assertTrue(entry["example"]["path"], entry["path"])
            self.assertIsInstance(entry["example"]["params"], dict)
            self.assertTrue(entry["semantic_source"], entry["path"])

    def test_loader_and_rendering_follow_catalog_metadata_not_fixed_counts(self):
        catalog = deepcopy(load_catalog(force=True))
        catalog["counts"]["tushare_calls"] = 9
        catalog["counts"]["tushare_paths"] = 11
        catalog["render_policy"]["data_index_search_max_items"] = 3
        with tempfile.TemporaryDirectory() as raw_tmp:
            path = Path(raw_tmp) / "catalog.json"
            path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")

            loaded = load_catalog(catalog_path=path, force=True)
            metadata = catalog_runtime_metadata(catalog_path=path)
            prompt = render_catalog_prompt_context(catalog_path=path)
            limited = data_index_search_payload("资金流", limit=99, catalog_path=path)

        self.assertEqual(loaded["counts"]["tushare_calls"], 9)
        self.assertEqual(metadata["data_index_search_max_items"], 3)
        self.assertLessEqual(limited["returned"], 3)
        self.assertIn(metadata["version"], prompt)
        self.assertIn(str(metadata["queryable_get_paths"]), prompt)

    def test_data_index_search_semantic_hits_empty_no_hit_and_limit(self):
        expected = {
            "个股资金流": "/api/v1/findata/raw/moneyflow",
            "ETF日线": "/api/v1/findata/etf/daily",
            "龙虎榜": "/api/v1/findata/flow/top-list",
            "机构调研": "/api/v1/findata/raw/stk_surv",
            "股东数据": "/api/v1/findata/fina/holdernumber",
            "港股通": "/api/v1/findata/hk/ggt/daily",
        }
        for query, path in expected.items():
            payload = data_index_search_payload(query, limit=10)
            self.assertTrue(payload["ok"], query)
            self.assertIn(path, {item["path"] for item in payload["items"]}, query)
            for item in payload["items"]:
                self.assertTrue(item["purpose"])
                self.assertTrue(item["use_cases"])
                self.assertIn("path", item["example"])

        limited = data_index_search_payload("资金流", limit=2)
        self.assertEqual(limited["returned"], 2)
        self.assertEqual(len(limited["items"]), 2)
        empty = data_index_search_payload("   ")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error"], "data_index_empty_query")
        missing = data_index_search_payload("zzzz-no-match-987654321")
        self.assertTrue(missing["ok"])
        self.assertEqual(missing["matched"], 0)
        self.assertEqual(missing["items"], [])

    def test_data_index_search_recalls_realtime_conditions_for_screening_terms(self):
        conditions_path = "/api/v1/realtime/conditions"
        queries = (
            "扫描",
            "新高",
            "放量",
            "量比",
            "突破",
            "选股器",
            "全市场",
            "筛选",
            "扫描 新高 放量",
            "全市场选股 20日新高 放量",
            "选股器 全市场扫描",
        )
        for query in queries:
            payload = data_index_search_payload(query)
            items_by_path = {item["path"]: item for item in payload["items"]}
            self.assertIn(conditions_path, items_by_path, query)
            self.assertGreater(items_by_path[conditions_path]["score"], 0, query)

        northbound = data_index_search_payload("北向资金")
        self.assertIn(
            "/api/v1/findata/flow/hsgt/hold",
            {item["path"] for item in northbound["items"]},
        )

    def test_data_index_search_recalls_metals_composite_endpoints(self):
        expected = {
            "金银铜期货": "/api/v1/composite/metals-futures",
            "会员持仓 仓单": "/api/v1/composite/metals-futures",
            "GLD 持仓": "/api/v1/composite/metals-etf-flow",
            "GLDM IAU SLV": "/api/v1/composite/metals-etf-flow",
            "内外盘含税价差": "/api/v1/composite/metals-import-spread",
            "同日异步报价": "/api/v1/composite/metals-import-spread",
        }
        for query, path in expected.items():
            payload = data_index_search_payload(query, limit=20)
            self.assertTrue(payload["ok"], query)
            self.assertIn(path, {item["path"] for item in payload["items"]}, query)

    def test_data_index_search_recalls_bond_domain_synonyms(self):
        expected = {
            "美债": {
                "/api/v1/findata/rate/us-tycr",
                "/api/v1/findata/rate/us-tbr",
                "/api/v1/findata/rate/us-tltr",
                "/api/v1/findata/rate/us-trltr",
                "/api/v1/findata/rate/us-trycr",
            },
            "柜台债": {
                "/api/v1/findata/bond/otc-quote",
                "/api/v1/findata/bond/otc-best-quote",
            },
            "OTC": {"/api/v1/findata/bond/otc-quote"},
            "DR007": {"/api/v1/findata/bond/repo"},
            "R007": {"/api/v1/findata/bond/repo"},
            "回购": {"/api/v1/findata/bond/repo"},
            "国债期货": {
                "/api/v1/findata/fut/daily",
                "/api/v1/composite/bond-overview",
            },
            "同业存单": {"/api/v1/findata/rate/shibor-quote"},
            "存单": {"/api/v1/findata/rate/shibor-quote"},
            "债券基金": {"/api/v1/composite/fund-dossier"},
            "可转债指数": {
                "/api/v1/findata/cb/basic",
                "/api/v1/realtime/quotes",
            },
            "转债": {
                "/api/v1/findata/cb/basic",
                "/api/v1/realtime/quotes",
            },
            "convertible": {
                "/api/v1/findata/cb/basic",
                "/api/v1/realtime/quotes",
            },
        }
        for query, wanted in expected.items():
            payload = data_index_search_payload(query, limit=20)
            paths = {item["path"] for item in payload["items"]}
            self.assertTrue(wanted.issubset(paths), (query, wanted - paths))

        self.assertIn(
            "交易所债券回购",
            " ".join(data_index_search_payload("DR007")["notes"]),
        )
        self.assertIn(
            "无同业存单",
            " ".join(data_index_search_payload("同业存单")["notes"]),
        )
        self.assertIn(
            "symbols=sh000832",
            " ".join(data_index_search_payload("可转债指数")["notes"]),
        )

    def test_bond_group_and_rate_keyword_do_not_match_strategies_substring(self):
        for kwargs in (
            {"group": "bond"},
            {"group": "bond", "keyword": "rate"},
            {"keyword": "rate"},
        ):
            payload = catalog_payload(max_bytes=100_000, **kwargs)
            self.assertGreater(payload["matched"], 0, kwargs)
            self.assertFalse(
                any("/strategies/" in line for line in payload["items"]), kwargs
            )
        rate_paths = catalog_payload(group="bond", keyword="rate", max_bytes=100_000)[
            "items"
        ]
        self.assertTrue(any("/api/v1/findata/rate/" in line for line in rate_paths))

    def test_default_inputs_are_repository_local_and_regeneration_is_identical(self):
        self.assertTrue(DEFAULT_MANIFEST.is_relative_to(ROOT))
        self.assertTrue(DEFAULT_OPENAPI.is_relative_to(ROOT))
        self.assertTrue(DEFAULT_MANIFEST.is_file())
        self.assertTrue(DEFAULT_OPENAPI.is_file())
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            generated_catalog = tmp / "catalog.json"
            generated_index = tmp / "index.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/generate_fin_data_index.py"),
                    "--catalog-output",
                    str(generated_catalog),
                    "--index-output",
                    str(generated_index),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                generated_catalog.read_bytes(),
                (ROOT / "FIN_DATA_CATALOG.json").read_bytes(),
            )
            self.assertEqual(
                generated_index.read_bytes(), (ROOT / "FIN_DATA_INDEX.md").read_bytes()
            )

    def test_inventory_hash_changes_when_a_query_member_is_added(self):
        entries, verified = parse_manifest(DEFAULT_MANIFEST)
        baseline, _captured_at = load_openapi_baseline(DEFAULT_OPENAPI)
        code_paths = scan_tushare_routes(FIN_DATA_DIR)
        without_new_member = deepcopy(baseline)
        removed = without_new_member.pop("/api/v1/xtick/kline-local")
        self.assertIn("get", removed["methods"])
        old = build_catalog(
            entries,
            verified,
            code_paths,
            without_new_member,
            generated_at="2026-09-03T00:00:00+08:00",
        )
        new = build_catalog(
            entries,
            verified,
            code_paths,
            baseline,
            generated_at="2026-09-03T00:00:00+08:00",
        )
        self.assertEqual(new["counts"]["query_source_paths"], old["counts"]["query_source_paths"] + 1)
        self.assertEqual(
            new["counts"]["queryable_get_paths"],
            old["counts"]["queryable_get_paths"] + 1,
        )
        self.assertNotEqual(old["inventory_hash"], new["inventory_hash"])

        changed_methods = deepcopy(baseline)
        changed_methods["/api/v1/xtick/kline-local"]["methods"].append("post")
        method_catalog = build_catalog(
            entries,
            verified,
            code_paths,
            changed_methods,
            generated_at="2026-09-03T00:00:00+08:00",
        )
        self.assertEqual(
            method_catalog["counts"]["queryable_get_paths"],
            new["counts"]["queryable_get_paths"],
        )
        self.assertNotEqual(method_catalog["inventory_hash"], new["inventory_hash"])

        original_classifier = generator.automation_groups_for

        def changed_classifier(route: str, **kwargs):
            if route == "/api/v1/xtick/kline-local":
                return ["catalog_watchlist"]
            return original_classifier(route, **kwargs)

        with patch.object(
            generator, "automation_groups_for", side_effect=changed_classifier
        ):
            group_catalog = build_catalog(
                entries,
                verified,
                code_paths,
                baseline,
                generated_at="2026-09-03T00:00:00+08:00",
            )
        self.assertNotEqual(group_catalog["inventory_hash"], new["inventory_hash"])

    def test_nested_manifest_titles_are_complete(self):
        entries, _verified = parse_manifest(DEFAULT_MANIFEST)
        by_name = {entry["call_name"]: entry["title"] for entry in entries}
        nested_expected: dict[str, str] = {}
        for line in DEFAULT_MANIFEST.read_text(encoding="utf-8").splitlines():
            if not re.match(r"^\|\s*\d+\s*\|", line):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            call = re.search(r"`pro\.([A-Za-z0-9_]+)`", cells[3])
            if call is None:
                continue
            expected = cells[3].split("（", 1)[1].rsplit("）", 1)[0]
            if "（" in expected or "(" in expected:
                nested_expected[call.group(1)] = expected
        self.assertEqual(len(nested_expected), 37)
        self.assertEqual(sum("（" in title for title in nested_expected.values()), 25)
        for call_name, expected in nested_expected.items():
            self.assertEqual(by_name[call_name], expected, call_name)
        self.assertEqual(by_name["cn_pmi"], "采购经理指数（PMI）")

    def test_every_query_member_is_catalog_discoverable_and_classified(self):
        catalog = load_catalog(force=True)
        listed = {item["path"] for item in catalog["query_endpoints"]}
        self.assertEqual(listed, set(catalog["paths"]))
        for path, record in catalog["paths"].items():
            self.assertEqual(record["methods"], ["get"], path)
            self.assertTrue(record["automation_groups"], path)
            self.assertTrue(
                set(record["automation_groups"]).issubset(QUERY_AUTOMATION_GROUPS),
                path,
            )
            detail = catalog_payload(keyword=path)
            self.assertGreaterEqual(detail["matched"], 1, path)
            self.assertTrue(any(path in line for line in detail["items"]), path)

    def test_deprecated_source_paths_are_stripped_from_agent_catalog(self):
        catalog = load_catalog(force=True)
        stripped = {
            "/api/v1/sources/tushare_finance/stock-daily",
            "/api/v1/sources/tushare_finance/index-daily",
            "/api/v1/sources/tushare_finance/financial-indicator",
            "/api/v1/sources/tushare_finance/income",
            "/api/v1/findata/etf/health",
            "/api/v1/findata/etf/cache-stats",
            "/api/v1/composite/a-share-sentiment",
            "/api/v1/composite/a-share-dragon-tiger",
            "/api/v1/composite/a-share-valuation-risk",
            "/api/v1/composite/a-share-ai-sentiment-cycle",
            "/api/v1/decision/score/{stock_code}",
            "/api/v1/decision/strategies",
        }
        listed = {item["path"] for item in catalog["query_endpoints"]}
        admin = {item["path"] for item in catalog["deprecated_endpoints"]}
        for path in stripped:
            self.assertNotIn(path, catalog["paths"], path)
            self.assertNotIn(path, listed, path)
            self.assertIn(path, admin, path)
        self.assertNotIn(
            "/api/v1/sources/tushare_finance/stock-daily",
            json.dumps(catalog["query_endpoints"], ensure_ascii=False),
        )

    def test_conditions_constraint_override_mentions_at_least_one(self):
        catalog = load_catalog(force=True)
        conditions = next(
            item
            for item in catalog["query_endpoints"]
            if item["path"] == "/api/v1/realtime/conditions"
        )
        self.assertIn("至少提供一个", conditions["purpose"])
        by_name = {item["name"]: item for item in conditions["key_parameters"]}
        self.assertIn("至少提供一个", by_name["strategy"]["description"])
        self.assertIn("至少提供一个", by_name["q"]["description"])
        self.assertIn("query_is_empty", by_name["strategy"]["description"])
        self.assertIn("strategy", conditions["example"]["params"])
        self.assertIn(
            "/api/v1/realtime/conditions",
            PARAM_CONSTRAINT_OVERRIDES,
        )

    def test_badcase_constraints_reach_both_model_visible_tools(self):
        expected = {
            **{
                f"/api/v1/findata/macro/{endpoint}": [
                    "至少提供 m/start_m/end_m 之一",
                ]
                for endpoint in ("m", "pmi", "sf")
            },
            "/api/v1/composite/gold-factors": [
                "gold_etf_entry",
                "gold_smart_money",
                "gold_crowding",
                "gold_anchoring",
                "gold_sge_premium",
                "gold_gsr",
            ],
            "/api/v1/composite/gold-extra-history": ["days ≤365"],
        }
        for path, constraints in expected.items():
            with self.subTest(path=path):
                search = json.loads(data_index_search_text(path, limit=20))
                item = next(item for item in search["items"] if item["path"] == path)
                descriptions = " ".join(
                    param["description"] for param in item["key_parameters"]
                )
                text = catalog_text(keyword=path)
                self.assertLessEqual(len(text.encode("utf-8")), 2048)
                line = next(line for line in json.loads(text)["items"] if path in line)
                for constraint in constraints:
                    self.assertIn(constraint, descriptions)
                    self.assertIn(constraint, line)
                if "/macro/" in path:
                    params = {p["name"]: p for p in item["key_parameters"]}
                    for name in ("m", "start_m", "end_m"):
                        self.assertFalse(params[name]["required"])
                        self.assertIn(constraints[0], params[name]["description"])
                    self.assertEqual(item["example"]["params"]["m"], "202604")
                if path.endswith("/macro/pmi"):
                    fields = next(
                        param
                        for param in item["key_parameters"]
                        if param["name"] == "fields"
                    )
                    self.assertIn("pmi020101", fields["description"])
                    self.assertIn("month,pmi020101,pmi020301,pmi020202", line)
                    self.assertNotIn("PMI020101", fields["description"])
                    self.assertNotIn("MONTH", fields["description"])
                    self.assertNotIn("pmi010000,pmi010400", fields["description"])

    def test_rate_any_of_constraints_reach_search_parameter_descriptions(self):
        catalog = load_catalog(force=True)
        paths = [
            item["path"]
            for item in catalog["query_endpoints"]
            if item["path"].startswith("/api/v1/findata/rate/")
        ]
        self.assertEqual(len(paths), 13)
        for path in paths:
            with self.subTest(path=path):
                search = json.loads(data_index_search_text(path, limit=20))
                item = next(item for item in search["items"] if item["path"] == path)
                params = {param["name"]: param for param in item["key_parameters"]}
                names = (
                    ("ts_code", "trade_date", "start_date", "end_date")
                    if path.endswith("/yc-cb")
                    else ("date", "start_date", "end_date")
                )
                for name in names:
                    self.assertFalse(params[name]["required"])
                    self.assertIn("至少提供一个", params[name]["description"])
                    for alternative in names:
                        self.assertIn(alternative, params[name]["description"])

    def test_p1_badcase_constraints_reach_catalog_purpose_and_search(self):
        """生产 P1 缺参端点：required / any_of / one_of 要进补丁表和模型可见目录。"""
        expected = {
            "/api/v1/findata/raw/p_get": {
                "param": "name",
                "required": True,
                "phrases": ["name 必填", "自选组合名"],
            },
            "/api/v1/composite/watchlist-calendar": {
                "param": "codes",
                "required": True,
                "phrases": ["必填参数 codes", ".SH/.SZ/.BJ/.HK"],
            },
            "/api/v1/findata/flow/top-list": {
                "param": "trade_date",
                "required": True,
                "phrases": ["trade_date 必填", "YYYYMMDD"],
            },
            "/api/v1/findata/stock/daily-basic": {
                "params": ("ts_code", "trade_date", "start_date", "end_date"),
                "required": False,
                "phrases": [
                    "ts_code / trade_date / start_date / end_date 至少提供一个"
                ],
            },
            "/api/v1/composite/industry-valuation": {
                "params": ("ind", "keyword"),
                "required": False,
                "phrases": ["必须且只能提供 ind / keyword 之一"],
            },
        }
        patches = generator.PARAM_CONSTRAINT_PATCHES
        for path, spec in expected.items():
            with self.subTest(path=path):
                self.assertIn(path, patches)
                names = spec.get("params") or (spec["param"],)
                for name in names:
                    self.assertIn(name, patches[path])
                search = json.loads(data_index_search_text(path, limit=20))
                item = next(item for item in search["items"] if item["path"] == path)
                params = {param["name"]: param for param in item["key_parameters"]}
                text = catalog_text(keyword=path)
                self.assertLessEqual(len(text.encode("utf-8")), 2048)
                # industry-valuation 是 rank/summary 的前缀；raw 路径带 [raw] 后缀。
                line = next(
                    line
                    for line in json.loads(text)["items"]
                    if (
                        f"GET {path} |" in line
                        or f"GET {path} [" in line
                    )
                )
                for name in names:
                    self.assertEqual(params[name]["required"], spec["required"])
                    for phrase in spec["phrases"]:
                        self.assertIn(phrase, params[name]["description"])
                        self.assertIn(phrase, line)
                self.assertNotIn(path, PARAM_CONSTRAINT_OVERRIDES)

    def test_top_list_patch_forces_trade_date_when_openapi_omits_required(self):
        parameters = [
            {"name": "trade_date", "required": False, "description": "交易日"},
            {"name": "ts_code", "required": False, "description": "代码"},
        ]
        original = deepcopy(parameters)
        patched = generator.apply_param_constraint_patches(
            "/api/v1/findata/flow/top-list", parameters
        )
        self.assertEqual(parameters, original)
        self.assertTrue(patched[0]["required"])
        self.assertIn("trade_date 必填", patched[0]["description"])
        self.assertIn("YYYYMMDD", patched[0]["description"])
        self.assertFalse(patched[1]["required"])
        self.assertEqual(patched[1]["description"], "代码")

    def test_constraint_patch_preserves_input_and_unrelated_parameters(self):
        parameters = [
            {"name": "factor", "required": False, "description": "x" * 360},
            {"name": "date", "description": "日期"},
        ]
        original = deepcopy(parameters)
        path = "/api/v1/composite/gold-factors"
        patched = generator.apply_param_constraint_patches(path, parameters)
        self.assertEqual(parameters, original)
        self.assertEqual(patched[1], original[1])
        self.assertIn("gold_gsr", patched[0]["description"])
        self.assertEqual(len(patched[0]["enum"]), 6)
        self.assertEqual(
            generator.apply_param_constraint_patches(path, patched), patched
        )
        self.assertEqual(
            generator.apply_param_constraint_patches("/unknown", parameters), original
        )

    def test_daily_basic_family_and_factor_value_use_fin_data_descriptions(self):
        catalog = load_catalog(force=True)
        withdrawn = (
            "/api/v1/findata/stock/daily-basic",
            "/api/v1/findata/stock/index-daily-basic",
            "/api/v1/findata/stock/premarket",
            "/api/v1/findata/stock/suspend",
            "/api/v1/findata/factor/value",
        )
        for path in withdrawn:
            self.assertNotIn(path, PARAM_CONSTRAINT_OVERRIDES)
        by_path = {item["path"]: item for item in catalog["query_endpoints"]}

        daily = by_path["/api/v1/findata/stock/daily-basic"]
        daily_ts = next(
            item for item in daily["key_parameters"] if item["name"] == "ts_code"
        )
        self.assertEqual(daily_ts["description"].count("不是 symbol"), 1)
        self.assertIn("至少提供一个", daily_ts["description"])
        self.assertNotIn("query_is_empty", daily["purpose"])

        premarket = by_path["/api/v1/findata/stock/premarket"]
        premarket_ts = next(
            item for item in premarket["key_parameters"] if item["name"] == "ts_code"
        )
        self.assertEqual(premarket_ts["description"].count("不是 symbol"), 1)
        self.assertIn("至少提供一个", premarket_ts["description"])

        factor = by_path["/api/v1/findata/factor/value"]
        factor_name = next(
            item for item in factor["key_parameters"] if item["name"] == "factor_name"
        )
        factor_ts = next(
            item for item in factor["key_parameters"] if item["name"] == "ts_code"
        )
        self.assertIn("/list", factor_name["description"])
        self.assertEqual(
            factor_name["description"].count("/api/v1/findata/factor/list"), 1
        )
        self.assertIn("unknown_factor", factor_name["description"])
        self.assertIn("ma_250", factor_name["description"])
        self.assertIn("由 fin-data 直接计算提供", factor_name["description"])
        self.assertIn("with_pct", factor_name["description"])
        self.assertIn("moneyflow_net", factor_name["description"])
        self.assertIn("Technical", factor_name["description"])
        self.assertIn("pro_*", factor_name["description"])
        self.assertNotIn("local_factor_not_served", factor_name["description"])
        self.assertNotIn("/value 不提供", factor_name["description"])
        self.assertNotIn("数值由 myfund", factor_name["description"])
        self.assertNotIn("factor_screen", factor_name["description"])
        self.assertNotIn("不要猜测 moneyflow_net", factor_name["description"])
        self.assertIn("至少提供一个", factor_ts["description"])
        self.assertIn("至少一个", factor["purpose"])

        factor_list = by_path["/api/v1/findata/factor/list"]
        self.assertIn("/api/v1/findata/factor/list", PARAM_CONSTRAINT_OVERRIDES)
        self.assertIn("合法因子名", factor_list["purpose"])
        self.assertIn("factor/value", factor_list["purpose"])
        self.assertIn("本地计算因子", factor_list["purpose"])
        self.assertIn("由 fin-data 直接计算提供", factor_list["purpose"])
        self.assertIn("Technical 技术指标（pro_*）", factor_list["purpose"])
        self.assertIn("Event/Holder/Flow/Heat", factor_list["purpose"])
        self.assertIn("evt_*/act_*/flow_*/heat_*", factor_list["purpose"])
        self.assertNotIn("/value 不提供", factor_list["purpose"])
        self.assertNotIn("数值由 myfund", factor_list["purpose"])
        by_name = {item["name"]: item for item in factor_list["key_parameters"]}
        self.assertIn("q", by_name)
        self.assertIn("brief", by_name)

    def test_ast_scan_finds_decorator_deprecated_true(self):
        found = scan_deprecated_routes(FIN_DATA_DIR)
        self.assertIn("/api/v1/sources/tushare_finance/stock-daily", found)
        self.assertIn("/api/v1/composite/a-share-sentiment", found)
        self.assertIn("/flash/{flash_id}", found)
        self.assertEqual(len(found), 20)

    def test_index_lists_stripped_deprecated_endpoints(self):
        text = (ROOT / "FIN_DATA_INDEX.md").read_text(encoding="utf-8")
        self.assertIn("已剔除的 deprecated 端点", text)
        self.assertIn("/api/v1/sources/tushare_finance/stock-daily", text)
        self.assertIn("能力缺口检查", text)

    def test_non_v1_and_operational_paths_are_not_query_members(self):
        catalog = load_catalog(force=True)
        for path in (
            "/health",
            "/flash/latest",
            "/api/v1/admin/stats/usage",
            "/api/v1/jobs",
            "/api/v1/jobs/{job_id}",
            "/api/v1/cron/tasks",
            "/api/v1/paper-trade/runs/{run_id}",
            "/api/v1/decision/run",
            "/api/v1/us-backtest/run",
            "/api/v1/qieman/tools/{tool_name}",
        ):
            self.assertNotIn(path, catalog["paths"])

    def test_overview_and_expansion_never_exceed_2kb(self):
        max_bytes = catalog_runtime_metadata()["catalog_response_max_bytes"]
        for kwargs in ({}, {"group": "stock"}, {"group": "raw"}, {"keyword": "资金"}):
            text = catalog_text(**kwargs)
            self.assertLessEqual(len(text.encode("utf-8")), max_bytes, kwargs)
            payload = json.loads(text)
            self.assertTrue(payload["ok"])
        overview = json.loads(catalog_text())
        self.assertEqual(overview["coverage"]["tushare_calls"], 243)
        self.assertEqual(overview["coverage"]["paths"], 250)
        self.assertEqual(overview["coverage"]["queryable_get"], 438)
        self.assertEqual(
            {item["name"] for item in overview["query_groups"]},
            QUERY_AUTOMATION_GROUPS,
        )
        self.assertFalse(overview["runtime"]["stale"])

    def test_write_only_raw_endpoints_are_inventory_only_and_denied(self):
        catalog = load_catalog(force=True)
        for call_name in ("p_save", "p_delete"):
            path = f"/api/v1/findata/raw/{call_name}"
            self.assertNotIn(path, catalog["paths"])
            error = endpoint_policy_error(path)
            self.assertEqual(error["error"], "fin_data_endpoint_not_found")
            self.assertEqual(error["status"], 404)

    def test_template_paths_resolve_concrete_values_only(self):
        concrete = "/api/v1/kline/stock/600519"
        self.assertIsNone(endpoint_policy_error(concrete))
        record = endpoint_record(concrete)
        self.assertEqual(record["path_template"], "/api/v1/kline/stock/{code}")
        literal = endpoint_policy_error("/api/v1/kline/stock/{code}")
        self.assertEqual(literal["error"], "fin_data_path_template_unresolved")
        invalid = endpoint_policy_error("/api/v1/kline/stock/600519%2Fadmin")
        self.assertEqual(invalid["error"], "fin_data_path_parameter_invalid")
        numeric = endpoint_record("/api/v1/industry-leaders/leaders/123/history")
        self.assertEqual(
            numeric["path_template"],
            "/api/v1/industry-leaders/leaders/{leader_id}/history",
        )
        self.assertIsNone(
            endpoint_record("/api/v1/industry-leaders/leaders/not-a-number/history")
        )


class FinDataToolIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_kaipanla_query_keeps_valid_json_warnings_and_page_continuation(self):
        path = "/api/v1/kaipanla/tag-stocks"
        params = {"plate_id": "801159", "tag_id": "20", "date": "2026-11-02", "offset": 5}
        rows = [{"symbol": f"{600000+i}", "name": "样本股票" * 10,
                 "raw_row": list(range(70)), "metrics": {"increase_ratio": 12.48}}
                for i in range(50)]
        reply = {"available": True, "items": rows, "offset": 5, "total_matches": 1310,
                 "row_count": 1310, "is_complete": True, "semantic_status": "partial",
                 "semantic_warnings": ["institution_period_conflict"],
                 "institution_context": {"report_period": None, "increase_amount": None},
                 "field_schema": [{"key": "increase_ratio", "label": "增仓比例", "unit": None}]}
        with patch.object(at, "_proxy_get", new=AsyncMock(return_value=reply)) as mocked:
            text = await invoke_tool("fin_data_query", {"path": path, "params": params})
        mocked.assert_awaited_once()
        result = json.loads(text)
        self.assertLessEqual(len(text), at.MAX_CHARS)
        self.assertEqual(result["semantic_warnings"], ["institution_period_conflict"])
        self.assertIsNone(result["institution_context"]["report_period"])
        self.assertEqual(result["next_offset"], 5 + result["displayed_count"])
        self.assertNotIn("raw_row", result["items"][0])

    def test_catalog_tool_descriptions_are_rendered_at_mount_time(self):
        dynamic = {
            "version": "runtime-v9",
            "generated_at": "runtime",
            "queryable_get_paths": 31,
            "semantic_paths": 29,
            "catalog_response_max_bytes": 1536,
            "data_index_search_max_items": 7,
            "endpoint_example": {
                "path": "/api/v1/runtime/example",
                "params": {"subject": "runtime"},
            },
            "registered_assets": [{"name": "runtime", "label": "运行时对象"}],
        }
        with patch.object(
            at, "_fin_data_catalog_runtime_metadata", return_value=dynamic
        ):
            tools = {
                item["function"]["name"]: item["function"] for item in at.openai_tools()
            }

        self.assertIn("runtime-v9", tools["fin_data_catalog"]["description"])
        self.assertIn("31", tools["fin_data_catalog"]["description"])
        self.assertEqual(
            tools["data_index_search"]["parameters"]["properties"]["limit"]["maximum"],
            7,
        )
        self.assertIn(
            "/api/v1/runtime/example",
            tools["fin_data_query"]["parameters"]["properties"]["path"]["description"],
        )
        self.assertIn(
            "strategy 必须是 fin-data 预设策略 key",
            tools["fin_data_query"]["description"],
        )
        self.assertIn("39 个", tools["fin_data_query"]["description"])
        self.assertIn("不要自造策略名", tools["fin_data_query"]["description"])

    async def test_catalog_tool_is_registered(self):
        self.assertIn("fin_data_catalog", TOOL_REGISTRY)
        text = await invoke_tool("fin_data_catalog", {})
        max_bytes = catalog_runtime_metadata()["catalog_response_max_bytes"]
        self.assertLessEqual(len(text.encode("utf-8")), max_bytes)
        self.assertEqual(json.loads(text)["coverage"]["tushare_calls"], 243)

    async def test_data_index_search_tool_is_registered_and_local(self):
        self.assertIn("data_index_search", TOOL_REGISTRY)
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "data_index_search", {"query": "ETF日线", "limit": 1}
            )
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["returned"], 1)
        self.assertEqual(payload["items"][0]["path"], "/api/v1/findata/etf/daily")

    async def test_unknown_openapi_member_returns_structured_404_without_proxy(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool("fin_data_query", {"path": "/api/v1/not-real"})
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["status"], 404)
        self.assertEqual(payload["error"], "fin_data_endpoint_not_found")
        self.assertIn("fin_data_catalog", payload["hint"])

    async def test_automation_switch_blocks_generic_market_query(self):
        context = {
            "_agent_role": "automation_child",
            "_automation_config": {
                "tool_groups": {"general_data_web": True, "market_quotes": False}
            },
        }
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {"path": "/api/v1/findata/stock/quote/daily"},
                context=context,
            )
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_automation_group_disabled")
        self.assertIn("market_quotes", payload["disabled_groups"])

    async def test_template_concrete_path_is_proxied_but_literal_is_not(self):
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            text = await invoke_tool(
                "fin_data_query", {"path": "/api/v1/kline/stock/600519"}
            )
        mocked.assert_awaited_once()
        self.assertTrue(json.loads(text)["ok"])
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query", {"path": "/api/v1/kline/stock/{code}"}
            )
        mocked.assert_not_awaited()
        self.assertEqual(json.loads(text)["error"], "fin_data_path_template_unresolved")

    async def test_automation_roles_fail_closed_without_config(self):
        path = "/api/v1/findata/stock/quote/daily"
        contexts = (
            {"_agent_role": "automation_child"},
            {"_agent_role": "automation_parent"},
            {
                "_agent_role": "automation_child",
                "_automation_config": {"tool_groups": None},
            },
            {"_agent_role": "executor", "_automation_config": {}},
        )
        for context in contexts:
            with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
                text = await invoke_tool(
                    "fin_data_query", {"path": path}, context=context
                )
            mocked.assert_not_awaited()
            self.assertEqual(
                json.loads(text)["error"],
                "fin_data_automation_config_missing",
                context,
            )

        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {"path": path},
                context={
                    "_agent_role": "executor",
                    "_automation_config": {"tool_groups": {"general_data_web": True}},
                },
            )
        mocked.assert_not_awaited()
        self.assertEqual(
            json.loads(text)["error"], "fin_data_automation_config_invalid"
        )

    async def test_private_policy_arguments_cannot_be_forged(self):
        path = "/api/v1/findata/stock/quote/daily"
        forged = {
            "path": path,
            "_agent_role": "invest",
            "_automation_tool_groups": {
                "general_data_web": True,
                "market_quotes": True,
            },
        }
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                forged,
                context={"_agent_role": "automation_child"},
            )
        mocked.assert_not_awaited()
        self.assertEqual(
            json.loads(text)["error"], "fin_data_automation_config_missing"
        )

        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {
                    "path": path,
                    "_agent_role": "automation_child",
                    "_automation_tool_groups": {},
                },
            )
        mocked.assert_awaited_once()
        self.assertTrue(json.loads(text)["ok"])

    async def test_invest_query_is_not_affected_by_automation_switches(self):
        context = {
            "_agent_role": "invest",
            "_automation_config": {
                "tool_groups": {"general_data_web": False, "market_quotes": False}
            },
        }
        fake = {"ok": True, "items": [{"close": 1.0}]}
        with patch.object(at, "_proxy_get", new=AsyncMock(return_value=fake)) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {"path": "/api/v1/findata/stock/quote/daily"},
                context=context,
            )
        mocked.assert_awaited_once()
        self.assertTrue(json.loads(text)["ok"])

    async def test_long_single_symbol_kline_is_compact_before_truncation(self):
        rows = [
            {
                "ts_code": "600570.SH",
                "trade_date": str(20260101 + index),
                "open": index + 0.5,
                "high": index + 1.5,
                "low": index + 0.25,
                "close": index + 1.0,
                "vol": (index + 1) * 1000,
                "padding": "大数组字段" * 40,
            }
            for index in range(120)
        ]
        fake = {"ok": True, "count": len(rows), "items": list(reversed(rows))}
        with patch.object(at, "_proxy_get", new=AsyncMock(return_value=fake)) as mocked:
            text = await invoke_tool(
                "fin_data_query",
                {
                    "path": "/api/v1/findata/stock/quote/daily",
                    "params": {
                        "ts_code": "600570.SH",
                        "start_date": "20260101",
                        "end_date": "20260501",
                    },
                },
            )

        mocked.assert_awaited_once()
        payload = json.loads(text)
        self.assertLessEqual(len(text), at.MAX_CHARS)
        self.assertNotIn("已截断", text)
        self.assertNotIn("truncated", text.lower())
        self.assertEqual(payload["schema"], "kline_compact/v1")
        self.assertEqual(payload["source_row_count"], 120)
        self.assertEqual(payload["coverage"]["statistics"], "all_valid_rows")
        self.assertEqual(payload["coverage"]["recent_rows"], 30)
        self.assertEqual(payload["moving_averages"]["ma20"], 110.5)
        self.assertEqual(payload["moving_averages"]["ma60"], 90.5)
        self.assertEqual(payload["moving_averages"]["state"], "ma20_above_ma60")
        self.assertEqual(payload["recent"][-1]["close"], 120.0)

    def test_non_kline_payload_does_not_use_kline_compactor(self):
        fake = {
            "items": [
                {"trade_date": str(20260101 + index), "close": index + 1.0}
                for index in range(120)
            ]
        }

        self.assertIsNone(at._compact_kline_response("/api/v1/macro/query", fake, {}))

    async def test_fina_indicator_symbol_is_normalized_before_proxy(self):
        path = "/api/v1/findata/fina/indicator"
        opened = {
            "dataset_id": "fina_indicator",
            "items": [{"ts_code": "600150", "roe": "1.2"}],
            "decimal_json": "passthrough",
        }
        with (
            patch("app.open_same_name.fetch_point", return_value=opened) as opened_read,
            patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
        ):
            text = await invoke_tool(
                "fin_data_query",
                {"path": path, "params": {"symbol": "600150"}},
            )
        opened_read.assert_called_once()
        self.assertEqual(opened_read.call_args.kwargs["code"], "600150")
        proxied.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["dataset_id"], "fina_indicator")
        self.assertEqual(payload["items"][0]["roe"], "1.2")

    async def test_fina_indicator_ts_code_is_proxied(self):
        path = "/api/v1/findata/fina/indicator"
        opened = {
            "dataset_id": "fina_indicator",
            "items": [{"ts_code": "600150.SH"}],
            "decimal_json": "passthrough",
        }
        with (
            patch("app.open_same_name.fetch_point", return_value=opened) as opened_read,
            patch.object(at, "_proxy_get", new=AsyncMock()) as proxied,
        ):
            text = await invoke_tool(
                "fin_data_query",
                {"path": path, "params": {"ts_code": "600150.SH"}},
            )
        opened_read.assert_called_once()
        self.assertEqual(opened_read.call_args.kwargs["code"], "600150.SH")
        proxied.assert_not_awaited()
        self.assertEqual(json.loads(text)["dataset_id"], "fina_indicator")

    async def test_empty_key_parameters_skips_contract_and_proxies(self):
        path = "/api/v1/findata/raw/st"
        self.assertIsNone(endpoint_key_parameters(path))
        with patch.object(
            at, "_proxy_get", new=AsyncMock(return_value={"ok": True})
        ) as mocked:
            text = await invoke_tool("fin_data_query", {"path": path})
        mocked.assert_awaited_once()
        self.assertTrue(json.loads(text)["ok"])

    async def test_fina_indicator_empty_params_mentions_ts_code(self):
        path = "/api/v1/findata/fina/indicator"
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool("fin_data_query", {"path": path, "params": {}})
        mocked.assert_not_awaited()
        payload = json.loads(text)
        self.assertEqual(payload["error"], "fin_data_param_contract")
        self.assertIn("ts_code", payload["message"])


if __name__ == "__main__":
    unittest.main()
