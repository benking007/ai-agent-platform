# -*- coding: utf-8 -*-
"""开放库只读客户端：路径、请求头、分页和错误。不访问真实网络。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="open-financedb-")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ.pop("FINANCEDB_API_KEY", None)
os.environ.pop("FINANCEDB_BASE_URL", None)

import httpx  # noqa: E402

from app.open_financedb import (  # noqa: E402
    API_KEY_ENV,
    BASE_URL_ENV,
    DEFAULT_BASE_URL,
    DatasetRows,
    OpenFinanceDbClient,
    OpenFinanceDbError,
    read_only_check,
    resolve_base_url,
)

FIXTURE_KEY = "fixture-key-not-a-secret"
APP_DIR = Path(__file__).resolve().parents[1] / "app"


def _json(status: int, payload: dict, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers or {})


class OpenFinanceDbTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ.pop(API_KEY_ENV, None)
        os.environ.pop(BASE_URL_ENV, None)

    def test_missing_key_does_not_call_transport(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"unexpected request {request.url}")

        client = OpenFinanceDbClient(api_key="", transport=httpx.MockTransport(handler))
        with self.assertRaises(OpenFinanceDbError) as caught:
            client.list_datasets()
        self.assertEqual(caught.exception.error_code, "missing_api_key")
        self.assertNotIn(FIXTURE_KEY, str(caught.exception))

    def test_check_skips_without_key(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"unexpected request {request.url}")

        report = read_only_check(
            client=OpenFinanceDbClient(api_key="", transport=httpx.MockTransport(handler))
        )
        # 显式传入空密钥的客户端仍会尝试调用；无密钥且不传 client 时必须跳过。
        self.assertFalse(report["skipped"])
        skipped = read_only_check()
        self.assertTrue(skipped["skipped"])
        self.assertFalse(skipped["online"])
        self.assertEqual(skipped["base_url"], DEFAULT_BASE_URL)
        self.assertEqual(skipped["reason"], f"missing {API_KEY_ENV}")

    def test_default_base_and_override(self) -> None:
        self.assertEqual(resolve_base_url(), DEFAULT_BASE_URL)
        self.assertNotIn("127.0.0.1", DEFAULT_BASE_URL)
        os.environ[BASE_URL_ENV] = "https://example.test/open/"
        self.assertEqual(resolve_base_url(), "https://example.test/open")
        self.assertEqual(
            OpenFinanceDbClient(base_url="https://other.test/").base_url,
            "https://other.test",
        )

    def test_repr_hides_key(self) -> None:
        client = OpenFinanceDbClient(api_key=FIXTURE_KEY)
        text = repr(client)
        self.assertNotIn(FIXTURE_KEY, text)
        self.assertIn("api_key_set=True", text)

    def test_list_definition_and_header(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/v1/datasets":
                return _json(200, {"datasets": [{"id": "daily", "title": "日线"}]})
            if request.url.path == "/v1/datasets/daily":
                return _json(
                    200,
                    {
                        "id": "daily",
                        "fields": [{"name": "ts_code"}, {"name": "close", "unit": "元"}],
                        "row_count": 12,
                    },
                )
            raise AssertionError(request.url.path)

        client = OpenFinanceDbClient(
            api_key=FIXTURE_KEY,
            transport=httpx.MockTransport(handler),
        )
        listed = client.list_datasets()
        defined = client.get_dataset("daily")
        self.assertEqual(listed["datasets"][0]["id"], "daily")
        self.assertEqual(defined["row_count"], 12)
        self.assertEqual([item.url.path for item in seen], ["/v1/datasets", "/v1/datasets/daily"])
        for request in seen:
            self.assertEqual(request.headers["x-api-key"], FIXTURE_KEY)
            self.assertNotIn("api_key", str(request.url))
            self.assertNotIn(FIXTURE_KEY, str(request.url))

    def test_rows_keep_decimal_strings_and_cursor(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            cursor = request.url.params.get("cursor")
            if cursor is None:
                return _json(
                    200,
                    {
                        "dataset_id": "daily",
                        "fields": ["ts_code", "close"],
                        "rows": [{"ts_code": "600000.SH", "close": "10.25"}],
                        "next_cursor": "page-2",
                        "page_count": 2,
                    },
                )
            if cursor == "page-2":
                return _json(
                    200,
                    {
                        "dataset_id": "daily",
                        "fields": ["ts_code", "close"],
                        "rows": [{"ts_code": "600000.SH", "close": "10.50"}],
                        "next_cursor": None,
                        "page_count": 2,
                    },
                )
            if cursor == "expired":
                return _json(
                    409,
                    {
                        "error_code": "cursor_expired",
                        "message": "游标已失效",
                        "request_id": "req-409",
                    },
                )
            raise AssertionError(cursor)

        client = OpenFinanceDbClient(
            api_key=FIXTURE_KEY,
            transport=httpx.MockTransport(handler),
        )
        first = client.get_rows("daily", code="600000.SH", limit=2)
        self.assertIsInstance(first, DatasetRows)
        self.assertEqual(first.rows[0]["close"], "10.25")
        self.assertIsInstance(first.rows[0]["close"], str)
        self.assertEqual(first.raw["rows"][0]["close"], "10.25")
        self.assertEqual(first.next_cursor, "page-2")
        second = client.get_rows("daily", code="600000.SH", limit=2, cursor=first.next_cursor)
        self.assertIsNone(second.next_cursor)
        self.assertEqual(seen[1].url.params["cursor"], "page-2")
        self.assertEqual(seen[0].url.params["code"], "600000.SH")
        self.assertEqual(seen[0].url.params["limit"], "2")
        with self.assertRaises(OpenFinanceDbError) as caught:
            client.get_rows("daily", cursor="expired", limit=1)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.error_code, "cursor_expired")
        self.assertEqual(caught.exception.request_id, "req-409")
        self.assertNotIn(FIXTURE_KEY, str(caught.exception))

    def test_unauthorized_redacts_key_and_rate_limit(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/rows"):
                return _json(429, {"error_code": "rate_limited", "message": "稍后重试"}, {"Retry-After": "3"})
            return _json(
                401,
                {
                    "error_code": "invalid_api_key",
                    "message": f"rejected {FIXTURE_KEY}",
                    "request_id": "req-401",
                },
            )

        client = OpenFinanceDbClient(
            api_key=FIXTURE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaises(OpenFinanceDbError) as denied:
            client.list_datasets()
        self.assertEqual(denied.exception.status, 401)
        self.assertEqual(denied.exception.error_code, "invalid_api_key")
        self.assertNotIn(FIXTURE_KEY, str(denied.exception))
        self.assertIn("[redacted]", str(denied.exception))
        with self.assertRaises(OpenFinanceDbError) as limited:
            client.get_rows("daily", limit=1)
        self.assertEqual(limited.exception.status, 429)
        self.assertEqual(limited.exception.retry_after, "3")
        self.assertEqual(limited.exception.error_code, "rate_limited")

    def test_realtime_partial_fixture(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/realtime/rt_k")
            self.assertEqual(request.url.params["codes"], "600000.SH,000001.SZ")
            return _json(
                200,
                {
                    "dataset_id": "rt_k",
                    "status": "partial",
                    "rows": [{"ts_code": "600000.SH", "close": "10.62"}],
                    "missing_codes": ["000001.SZ"],
                },
            )

        client = OpenFinanceDbClient(
            api_key=FIXTURE_KEY,
            transport=httpx.MockTransport(handler),
        )
        payload = client.get_realtime("rt_k", ["600000.sh", "000001.SZ", "600000.sh"])
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["missing_codes"], ["000001.SZ"])
        self.assertIsInstance(payload["rows"][0]["close"], str)

    def test_rejects_bad_id_limit_and_codes_before_network(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"unexpected request {request.url}")

        client = OpenFinanceDbClient(
            api_key=FIXTURE_KEY,
            transport=httpx.MockTransport(handler),
        )
        with self.assertRaises(OpenFinanceDbError):
            client.get_dataset("../daily")
        with self.assertRaises(OpenFinanceDbError):
            client.get_rows("daily", limit=1001)
        with self.assertRaises(OpenFinanceDbError):
            client.get_realtime("rt_k", [f"{i:06d}.SZ" for i in range(21)])

    def test_read_only_check_uses_four_gets(self) -> None:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/v1/datasets":
                return _json(200, {"datasets": [{"id": "daily", "title": "日线"}]})
            if request.url.path == "/v1/datasets/daily":
                return _json(200, {"id": "daily", "fields": [{"name": "close"}], "row_count": "9"})
            if request.url.path == "/v1/datasets/daily/rows":
                return _json(
                    200,
                    {
                        "dataset_id": "daily",
                        "fields": ["close"],
                        "rows": [{"close": "10.25"}],
                        "next_cursor": None,
                        "page_count": 1,
                    },
                )
            if request.url.path == "/v1/realtime":
                return _json(
                    200,
                    {
                        "platform_refresh_seconds": 120,
                        "datasets": [{"id": "rt_k", "frequency": "snapshot", "fields": [{"name": "close"}]}],
                    },
                )
            raise AssertionError(request.url.path)

        report = read_only_check(
            client=OpenFinanceDbClient(api_key=FIXTURE_KEY, transport=httpx.MockTransport(handler))
        )
        self.assertEqual(
            seen,
            ["/v1/datasets", "/v1/datasets/daily", "/v1/datasets/daily/rows", "/v1/realtime"],
        )
        names = [item["name"] for item in report["calls"]]
        self.assertEqual(names, ["list_datasets", "get_dataset", "get_rows", "list_realtime"])
        rows = report["calls"][2]
        self.assertEqual(rows["first_row_types"]["close"], "str")
        self.assertEqual(rows["decimal_fields_are_strings"], ["close"])
        self.assertNotIn(FIXTURE_KEY, str(report))
        self.assertEqual(report["calls"][3]["datasets"][0]["id"], "rt_k")

    def test_not_wired_into_existing_callers(self) -> None:
        source = (APP_DIR / "open_financedb.py").read_text(encoding="utf-8")
        self.assertNotIn("127.0.0.1", source)
        self.assertNotIn("8765", source)
        adapter = (APP_DIR / "a_share_open.py").read_text(encoding="utf-8")
        self.assertNotIn("127.0.0.1", adapter)
        self.assertNotIn("8765", adapter)
        master = (APP_DIR / "open_masterdata.py").read_text(encoding="utf-8")
        self.assertNotIn("127.0.0.1", master)
        self.assertNotIn("8765", master)
        lookthrough = (APP_DIR / "fund_lookthrough.py").read_text(encoding="utf-8")
        self.assertIn("fund_nav", lookthrough)
        self.assertNotIn("a_share_open", lookthrough)
        stayed = (
            "holdings.py",
            "fund_estimate.py",
            "instrument_detail.py",
            "factor_screen_tool.py",
        )
        for name in stayed:
            text = (APP_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn("a_share_open", text, name)
            self.assertNotIn("OpenFinanceDbClient", text, name)
        subprocess_env = (APP_DIR / "script_subprocess.py").read_text(encoding="utf-8")
        self.assertIn("FINANCEDB_API_KEY", subprocess_env)
        self.assertIn("FINANCEDB_BASE_URL", subprocess_env)


if __name__ == "__main__":
    unittest.main()
