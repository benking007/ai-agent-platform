"""Script eligibility, recorded live fields, and the sentinel subprocess protocol."""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.auth import get_current_user
from app.automation import router
from app.db import init_db
from app.script_fields import cache_fields, discover_fields
from app.scripts_runner import run_script

ROOT = config.SERVICE_DIR
TEMPLATES = ROOT / "templates/task_scripts"
AUDIT = json.loads((ROOT / "docs/examples/script-library-audit.json").read_text())
RECORDS = {record["scriptKey"]: record for record in AUDIT["records"]}
INTERNAL = {
    "compute_alert",
    "compute_concentration",
    "compute_event",
    "compute_exposure",
    "compute_overlap",
    "compute_style_drift",
    "compute_threshold",
    "fetch_estimates",
    "fetch_fund_profiles",
    "fetch_market_quotes",
    "fetch_watchlist_funds",
    "render_report",
}
PUBLIC = {"fetch_industry", "fetch_multi"}
AVAILABLE = PUBLIC | {
    "metals_snapshot",
    "tech_snapshot",
    "market_quote",
    "trend_scan",
    "redk_guard",
    "stock_meta",
    "fetch_quote",
    "fetch_kline",
    "fetch_moneyflow",
    "fetch_news",
}
WATCH_VISIBLE = {
    "market_quote",
    "tech_snapshot",
    "metals_snapshot",
    "trend_scan",
    "redk_guard",
}
# 4–8 字的中文短标题；允许产品术语中的字母/数字（如「红K」）。
TITLE_RE = r"^[\u4e00-\u9fff][\u4e00-\u9fffA-Za-z0-9]{3,7}$"


class ScriptLibraryMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if config.DB_ENGINE != "mysql" or config.MYFUND_DB_NAME != "myfund_test_local":
            raise AssertionError("Run via run_tests.sh against myfund_test_local only")
        init_db()
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        cls.client = TestClient(app)
        cls.addClassCleanup(cls.client.close)

    def test_all_scripts_have_bilingual_names_and_descriptions(self):
        paths = {
            path.stem: path
            for path in TEMPLATES.glob("*.json")
            if not path.name.endswith(".task.json")
        }
        self.assertEqual(set(paths), INTERNAL | AVAILABLE)
        self.assertEqual(len(paths), 24)
        for key, path in paths.items():
            with self.subTest(script=key):
                metadata = json.loads(path.read_text())
                for field in ("title", "titleEn", "description", "descriptionEn"):
                    self.assertIsInstance(metadata[field], str)
                    self.assertTrue(metadata[field].strip())
                self.assertRegex(metadata["title"], TITLE_RE)
                for field in ("titleEn", "descriptionEn"):
                    self.assertRegex(metadata[field], r"^[A-Z]")
                    self.assertNotRegex(metadata[field], r"[\u4e00-\u9fff]")
                self.assertIs(metadata.get("internal", False), key in INTERNAL)
                self.assertIs(metadata["watchVisible"], key in WATCH_VISIBLE)

    def test_all_available_outputs_have_bilingual_labels(self):
        total = 0
        for key in AVAILABLE:
            with self.subTest(script=key):
                metadata = json.loads((TEMPLATES / f"{key}.json").read_text())
                self.assertTrue(metadata["outputs"])
                for field in metadata["outputs"]:
                    self.assertTrue(field["label"].strip())
                    self.assertTrue(field["labelEn"].strip(), field["path"])
                    self.assertNotRegex(field["labelEn"], r"[\u4e00-\u9fff]")
                total += len(metadata["outputs"])
        self.assertEqual(total, 206)

    def test_all_fourteen_scripts_have_explicit_eligibility(self):
        self.assertEqual(set(RECORDS), INTERNAL | PUBLIC)
        for key in INTERNAL | PUBLIC:
            with self.subTest(script=key):
                metadata = json.loads((TEMPLATES / f"{key}.json").read_text())
                self.assertIs(metadata["internal"], key in INTERNAL)
                if key in INTERNAL:
                    self.assertIn("不建议作为画布脚本", metadata["description"])

    def test_public_metadata_matches_recorded_live_output_types_and_examples(self):
        for key in PUBLIC:
            with self.subTest(script=key):
                metadata = json.loads((TEMPLATES / f"{key}.json").read_text())
                record = RECORDS[key]
                self.assertTrue(record["result"]["ok"])
                data = record["result"]["data"]
                self.assertGreater(data["last"], 0)
                fields = metadata["outputs"]
                self.assertTrue(fields)
                self.assertEqual(metadata["paramsSchema"]["type"], "object")
                for param in record["params"]:
                    self.assertIn(param, metadata["paramsSchema"]["properties"])
                actual = {field["path"]: field for field in discover_fields(data)}
                self.assertEqual({field["path"] for field in fields}, set(actual))
                self.assertEqual(len(fields), len(actual))
                for field in fields:
                    self.assertEqual(
                        set(field),
                        {"path", "type", "label", "labelEn", "unit", "example", "role"},
                    )
                    self.assertIn(field["type"], {"number", "string", "bool", "object"})
                    self.assertEqual(field["type"], actual[field["path"]]["type"])
                    self.assertEqual(field["example"], actual[field["path"]]["example"])
                    self.assertTrue(field["label"])
                    self.assertIsInstance(field["unit"], str)
                price = next(field for field in fields if field["path"] == "last")
                self.assertEqual(price["type"], "number")
                self.assertIn("元", price["unit"])
        multi = json.loads((TEMPLATES / "fetch_multi.json").read_text())
        self.assertEqual(multi["paramsSchema"]["required"], ["symbols"])

    def test_endpoint_adds_bilingual_fields_and_preserves_existing_contract(self):
        response = self.client.get("/api/automations/script-library")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"scripts"})
        scripts = response.json()["scripts"]
        items = {item["scriptKey"]: item for item in scripts}
        self.assertEqual([item["scriptKey"] for item in scripts], sorted(items))
        self.assertTrue((INTERNAL | AVAILABLE).issubset(items))
        self.assertEqual(
            {key for key, item in items.items() if item["watchVisible"]}, WATCH_VISIBLE
        )
        for key, item in items.items():
            with self.subTest(script=key):
                self.assertEqual(
                    set(item),
                    {
                        "scriptKey",
                        "title",
                        "titleEn",
                        "description",
                        "descriptionEn",
                        "paramsSchema",
                        "outputs",
                        "metadataMissing",
                        "source",
                        "internal",
                        "watchVisible",
                    },
                )
                self.assertIsInstance(item["internal"], bool)
                self.assertIs(item["watchVisible"], key in WATCH_VISIBLE)
                if key in INTERNAL | AVAILABLE:
                    metadata = json.loads((TEMPLATES / f"{key}.json").read_text())
                    for field in ("title", "titleEn", "description", "descriptionEn"):
                        self.assertEqual(item[field], metadata[field])
                    self.assertEqual(
                        item["paramsSchema"],
                        metadata.get("paramsSchema", {"type": "object"}),
                    )
                    declared = metadata.get("outputs", [])
                    self.assertEqual(item["outputs"][: len(declared)], declared)
                    self.assertIs(item["internal"], key in INTERNAL)
                    self.assertIs(item["metadataMissing"], key in INTERNAL)
                    self.assertEqual(item["source"], "template")

    def test_watch_visibility_defaults_and_library_metadata_precedence(self):
        metadata = {
            "missing_metadata": None,
            "missing_field": {},
            "visible": {"watchVisible": True},
            "hidden": {"watchVisible": False},
            "internal_visible": {"internal": True, "watchVisible": True},
            "library_override": {"watchVisible": True},
        }
        for index, value in enumerate(
            (None, "true", "false", "", 0, 1, 1.0, [], [True], {}, {"value": True})
        ):
            metadata[f"invalid_{index}"] = {"watchVisible": value}
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root = Path(folder)
            templates = root / "templates/task_scripts"
            templates.mkdir(parents=True)
            for key, value in metadata.items():
                (templates / f"{key}.py").write_text("pass\n")
                if value is not None:
                    (templates / f"{key}.json").write_text(json.dumps(value))
            library = root / "data/scripts/library_override"
            library.mkdir(parents=True)
            (library / "main.py").write_text("pass\n")
            (library / "metadata.json").write_text('{"watchVisible": false}')
            with patch.object(config, "SERVICE_DIR", root):
                response = self.client.get("/api/automations/script-library")
        self.assertEqual(response.status_code, 200)
        items = {item["scriptKey"]: item for item in response.json()["scripts"]}
        self.assertEqual(set(items), set(metadata))
        for key, item in items.items():
            with self.subTest(script=key):
                self.assertIs(
                    item["watchVisible"], key in {"visible", "internal_visible"}
                )
                self.assertIs(item["internal"], key == "internal_visible")
        self.assertEqual(items["library_override"]["source"], "library")

    def test_internal_is_independent_of_missing_metadata_and_cached_fields(self):
        cache_fields("internal_only", discover_fields({"observed": 1}))
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root = Path(folder)
            templates = root / "templates/task_scripts"
            templates.mkdir(parents=True)
            metadata = {
                "absent": None,
                "internal_only": {"internal": True},
                "documented_internal": {
                    "title": "模板脚本",
                    "titleEn": "Template script",
                    "descriptionEn": "Template description.",
                    "internal": True,
                    "paramsSchema": {"type": "object"},
                    "outputs": [{"path": "last", "type": "number"}],
                },
                "string_flag": {"internal": "false"},
                "null_translations": {
                    "title": None,
                    "titleEn": None,
                    "descriptionEn": None,
                    "outputs": [{"path": "value", "labelEn": None}],
                },
            }
            for key, value in metadata.items():
                (templates / f"{key}.py").write_text("pass\n")
                if value is not None:
                    (templates / f"{key}.json").write_text(json.dumps(value))
            # Library-local metadata must win over the same template key.
            library = root / "data/scripts/documented_internal"
            library.mkdir(parents=True)
            (library / "main.py").write_text("pass\n")
            (library / "metadata.json").write_text(
                json.dumps(
                    {
                        "internal": False,
                        "description": "本地脚本",
                        "title": "本地脚本",
                        "titleEn": "Local script",
                        "descriptionEn": "Local library description.",
                        "paramsSchema": {"type": "object"},
                        "outputs": [
                            {
                                "path": "last",
                                "type": "number",
                                "label": "最新价",
                                "labelEn": "Last price",
                            }
                        ],
                    }
                )
            )
            with patch.object(config, "SERVICE_DIR", root):
                response = self.client.get("/api/automations/script-library")
                self.assertEqual(response.status_code, 200)
                items = {item["scriptKey"]: item for item in response.json()["scripts"]}
            for key in ("absent", "internal_only", "null_translations"):
                for field in ("title", "titleEn", "descriptionEn"):
                    self.assertEqual(items[key][field], "")
            self.assertEqual(items["internal_only"]["outputs"][0]["labelEn"], "")
            self.assertEqual(items["null_translations"]["outputs"][0]["labelEn"], "")
            self.assertEqual(
                items["absent"]["description"], "脚本库引用：absent（未提供参数说明）"
            )
            self.assertTrue(items["internal_only"]["internal"])
            self.assertTrue(items["internal_only"]["metadataMissing"])
            self.assertEqual(items["internal_only"]["outputs"][0]["path"], "observed")
            self.assertFalse(items["absent"]["internal"])
            self.assertTrue(items["absent"]["metadataMissing"])
            self.assertFalse(items["string_flag"]["internal"])
            self.assertFalse(items["documented_internal"]["internal"])
            self.assertFalse(items["documented_internal"]["metadataMissing"])
            self.assertEqual(items["documented_internal"]["source"], "library")
            self.assertEqual(items["documented_internal"]["title"], "本地脚本")
            self.assertEqual(items["documented_internal"]["titleEn"], "Local script")
            self.assertEqual(
                items["documented_internal"]["descriptionEn"],
                "Local library description.",
            )
            self.assertEqual(
                items["documented_internal"]["outputs"][0]["labelEn"], "Last price"
            )

    def test_internal_scripts_fail_or_have_no_useful_snapshot_in_sentinel(self):
        for key in INTERNAL:
            with self.subTest(script=key):
                result = run_script(
                    TEMPLATES / f"{key}.py",
                    {
                        "task_id": 0,
                        "_workflow_params": RECORDS[key]["params"],
                        "_runtime_timeout_sec": 10,
                        "retry": 0,
                    },
                )
                if key == "compute_event":
                    self.assertEqual(result["data"]["matched"], [])
                    self.assertFalse(result["data"]["hit"])
                elif key == "render_report":
                    self.assertIn("未取到行情", result["data"]["report"])
                elif key == "fetch_market_quotes":
                    self.assertEqual(result["data"]["quotes"], [])
                    self.assertEqual(result["data"]["industry_daily"], [])
                else:
                    self.assertFalse(result["ok"])
                    self.assertIn(
                        "--date" if key == "compute_threshold" else "拒绝启动：DB 目标",
                        result["error"],
                    )

    def test_public_scripts_accept_params_in_real_sentinel_subprocess(self):
        # Replay recorded data through the real SDK's HTTP boundary. No upstream
        # network dependency, mocked SDK import, task snapshot, or DB credentials.
        data = RECORDS["fetch_industry"]["result"]["data"]
        requests = []

        raw = data["fundamentals"]["raw"]
        fina_row = {
            key: (str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value)
            for key, value in raw.items()
        }

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                requests.append((parsed.path, parse_qs(parsed.query)))
                payloads = {
                    "/v1/realtime/rt_k": {
                        "dataset_id": "rt_k",
                        "rows": [
                            {
                                "ts_code": "600519.SH",
                                "name": data["quote"]["name"],
                                "close": data["quote"]["last"],
                                "pre_close": data["quote"]["prev_close"],
                                "source_time": data["quote"]["time"],
                            }
                        ],
                    },
                    "/v1/datasets/news/rows": {
                        "dataset_id": "news",
                        "rows": data["news"]["records"],
                        "page_count": data["news"]["count"],
                    },
                    "/v1/datasets/fina_indicator/rows": {
                        "dataset_id": "fina_indicator",
                        "rows": [fina_row],
                    },
                }
                payload = payloads.get(parsed.path)
                self.send_response(200 if payload is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(
                    os.environ,
                    {
                        "MYFUND_FIN_DATA_BASE": f"http://127.0.0.1:{server.server_port}",
                        "FINANCEDB_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                        "FINANCEDB_API_KEY": "fixture-open-key",
                    },
                ):
                    for key in PUBLIC:
                        with self.subTest(script=key):
                            result = run_script(
                                TEMPLATES / f"{key}.py",
                                {
                                    "task_id": 0,
                                    "_workflow_params": RECORDS[key]["params"],
                                    "_runtime_timeout_sec": 10,
                                    "retry": 0,
                                },
                            )
                            self.assertTrue(result["ok"], result)
                            self.assertEqual(result["data"]["last"], data["last"])
                            metadata = json.loads(
                                (TEMPLATES / f"{key}.json").read_text()
                            )
                            actual = {
                                field["path"]: field["type"]
                                for field in discover_fields(result["data"])
                            }
                            self.assertEqual(
                                actual,
                                {
                                    field["path"]: field["type"]
                                    for field in metadata["outputs"]
                                },
                            )
            finally:
                server.shutdown()
                thread.join(timeout=5)
        quotes = [params for path, params in requests if path == "/v1/realtime/rt_k"]
        self.assertEqual(quotes, [{"codes": ["600519.SH"]}] * 2)
        self.assertIn(("/v1/datasets/news/rows", {"limit": ["10"]}), requests)
