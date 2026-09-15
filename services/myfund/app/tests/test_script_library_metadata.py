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
from app.workflow_sentinels import script_library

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
                        set(field), {"path", "type", "label", "unit", "example"}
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

    def test_endpoint_preserves_all_entries_and_adds_boolean_internal(self):
        response = self.client.get("/api/automations/script-library")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"scripts"})
        items = {item["scriptKey"]: item for item in response.json()["scripts"]}
        self.assertTrue((INTERNAL | PUBLIC).issubset(items))
        for key, item in items.items():
            with self.subTest(script=key):
                self.assertEqual(
                    set(item),
                    {
                        "scriptKey",
                        "description",
                        "paramsSchema",
                        "outputs",
                        "metadataMissing",
                        "source",
                        "internal",
                    },
                )
                self.assertIsInstance(item["internal"], bool)
                if key in INTERNAL | PUBLIC:
                    self.assertIs(item["internal"], key in INTERNAL)
                    self.assertIs(item["metadataMissing"], key in INTERNAL)
                    self.assertEqual(item["source"], "template")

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
                    "internal": True,
                    "paramsSchema": {"type": "object"},
                    "outputs": [{"path": "last", "type": "number"}],
                },
                "string_flag": {"internal": "false"},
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
                        "paramsSchema": {"type": "object"},
                    }
                )
            )
            with patch.object(config, "SERVICE_DIR", root):
                items = {item["scriptKey"]: item for item in script_library()}
            self.assertTrue(items["internal_only"]["internal"])
            self.assertTrue(items["internal_only"]["metadataMissing"])
            self.assertEqual(items["internal_only"]["outputs"][0]["path"], "observed")
            self.assertFalse(items["absent"]["internal"])
            self.assertTrue(items["absent"]["metadataMissing"])
            self.assertFalse(items["string_flag"]["internal"])
            self.assertFalse(items["documented_internal"]["internal"])
            self.assertFalse(items["documented_internal"]["metadataMissing"])
            self.assertEqual(items["documented_internal"]["source"], "library")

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

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                requests.append((parsed.path, parse_qs(parsed.query)))
                payloads = {
                    "/api/v1/realtime/quotes": {
                        "items": [data["quote"]],
                        "source": data["quote"]["source"],
                    },
                    "/api/v1/aspd/news/global": data["news"],
                    "/api/v1/tushare/fina/indicator": {
                        "items": [data["fundamentals"]["raw"]],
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
        quotes = [params for path, params in requests if path.endswith("/quotes")]
        self.assertEqual(quotes, [{"symbols": ["sh600519"]}] * 2)
        self.assertIn(("/api/v1/aspd/news/global", {"page_size": ["10"]}), requests)
