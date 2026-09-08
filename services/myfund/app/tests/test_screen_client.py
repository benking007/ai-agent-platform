"""Typed screen client and deterministic sector grouping tests."""

from __future__ import annotations

import json
import unittest

import httpx

from app.screen_client import (
    DEFAULT_SCREEN_TIMEOUT_SEC,
    ScreenConnectionError,
    ScreenHTTPError,
    ScreenReceiptParseError,
    SectorGroupMappingError,
    aggregate_sector_groups,
    execute_screen_spec,
    execute_screen_spec_sync,
    resolve_sector_groups,
)
from app.screen_spec import validate_screen_spec


def _spec() -> dict:
    return {
        "schema_version": 1,
        "stage": "screen",
        "kind": "screen_then_analyze",
        "universe": {
            "mode": "screening",
            "asset_type": "stock",
            "filters": {"market": "A"},
        },
        "as_of": "2026-09-08",
        "logic": "AND",
        "predicates": [
            {
                "field_id": "rsi",
                "op": "lt",
                "window": "14d",
                "unit": "score",
                "value": 30,
                "missing": "drop",
            }
        ],
        "sort": {"field_id": "rsi", "direction": "asc"},
        "limit": 1,
        "scope": "A",
    }


def _receipt() -> dict:
    return {
        "as_of": "2026-09-08",
        "coverage": {
            "scanned": 2,
            "matched": 2,
            "returned": 1,
            "truncated": True,
            "truncated_count": 1,
            "per_predicate": [{"field_id": "rsi", "matched": 2}],
        },
        "results": [
            {
                "symbol": "600519.SH",
                "name": "贵州茅台",
                "score": 1.0,
                "evidence": {"rsi": 27.1},
            }
        ],
        "partial_failures": [
            {"field_id": "turnover_rate", "code": "predicate_data_unavailable"}
        ],
    }


class AsyncScreenClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_post_sends_validated_spec_and_returns_receipt(self):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, request=request, json=_receipt())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await execute_screen_spec(_spec(), client=client)

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].method, "POST")
        self.assertEqual(requests[0].url.path, "/api/v1/screen/execute")
        self.assertEqual(
            json.loads(requests[0].content),
            validate_screen_spec(_spec()).model_dump(mode="json"),
        )
        self.assertEqual(result, _receipt())
        self.assertEqual(DEFAULT_SCREEN_TIMEOUT_SEC, 120.0)

    async def test_connection_http_and_receipt_failures_are_distinct(self):
        def disconnected(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(disconnected)
        ) as client:
            with self.assertRaises(ScreenConnectionError) as caught:
                await execute_screen_spec(_spec(), client=client)
            self.assertTrue(caught.exception.retryable)

        def rejected(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                422,
                request=request,
                json={"error": "all_predicates_unsupported"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(rejected)) as client:
            with self.assertRaises(ScreenHTTPError) as caught:
                await execute_screen_spec(_spec(), client=client)
            self.assertEqual(caught.exception.status_code, 422)
            self.assertEqual(
                caught.exception.payload["error"], "all_predicates_unsupported"
            )
            self.assertFalse(caught.exception.retryable)

        def invalid_json(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, request=request, content=b"not-json")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(invalid_json)
        ) as client:
            with self.assertRaises(ScreenReceiptParseError):
                await execute_screen_spec(_spec(), client=client)

        malformed = _receipt()
        malformed["coverage"] = {**malformed["coverage"], "truncated": 1}

        def invalid_contract(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, request=request, json=malformed)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(invalid_contract)
        ) as client:
            with self.assertRaises(ScreenReceiptParseError):
                await execute_screen_spec(_spec(), client=client)

    async def test_resolve_sector_groups_fetches_current_sw_members_once(self):
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                request=request,
                json={
                    "count": 2,
                    "items": [
                        {
                            "ts_code": "600519.SH",
                            "l1_code": "801120.SI",
                            "l1_name": "食品饮料",
                            "is_new": "Y",
                        },
                        {
                            "ts_code": "000001.SZ",
                            "l1_code": "801780.SI",
                            "l1_name": "银行",
                            "is_new": "Y",
                        },
                    ],
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await resolve_sector_groups(
                ["600519.SH", "000001.SZ"], client=client
            )

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.path, "/api/v1/tushare/index/member/sw")
        self.assertEqual(requests[0].url.params["is_new"], "Y")
        self.assertEqual(requests[0].url.params["limit"], "10000")
        self.assertEqual(result["group_keys"], ["801120.SI", "801780.SI"])
        self.assertEqual(result["mapped_count"], 2)


class SyncScreenClientTests(unittest.TestCase):
    def test_sync_post_uses_the_same_contract(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, request=request, json=_receipt())

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            result = execute_screen_spec_sync(_spec(), client=client)

        self.assertEqual(result["coverage"]["truncated"], True)
        self.assertEqual(result["coverage"]["truncated_count"], 1)


class SectorAggregationTests(unittest.TestCase):
    def test_grouping_is_complete_deduplicated_and_deterministic(self):
        result = aggregate_sector_groups(
            ["000001.SZ", "600519.sh", "000001.SZ"],
            [
                {
                    "ts_code": "600519.SH",
                    "l1_code": "801120.SI",
                    "l1_name": "食品饮料",
                    "is_new": "Y",
                },
                {
                    "ts_code": "000001.SZ",
                    "l1_code": "801780.SI",
                    "l1_name": "银行",
                    "is_new": "Y",
                },
                {
                    "ts_code": "000001.SZ",
                    "l1_code": "OLD.SI",
                    "l1_name": "旧行业",
                    "is_new": "N",
                },
            ],
        )

        self.assertEqual(result["group_keys"], ["801120.SI", "801780.SI"])
        self.assertEqual(result["mapped_count"], 2)
        self.assertEqual(result["groups"][0]["symbols"], ["600519.SH"])
        self.assertEqual(result["groups"][1]["symbols"], ["000001.SZ"])

    def test_missing_or_ambiguous_mapping_fails_closed(self):
        rows = [
            {
                "ts_code": "600519.SH",
                "l1_code": "801120.SI",
                "l1_name": "食品饮料",
            },
            {
                "ts_code": "600519.SH",
                "l1_code": "801950.SI",
                "l1_name": "煤炭",
            },
        ]
        with self.assertRaises(SectorGroupMappingError) as caught:
            aggregate_sector_groups(["600519.SH", "000001.SZ"], rows)

        self.assertEqual(caught.exception.missing_symbols, ("000001.SZ",))
        self.assertEqual(caught.exception.ambiguous_symbols, ("600519.SH",))
        self.assertEqual(caught.exception.code, "sector_group_binding_unavailable")


if __name__ == "__main__":
    unittest.main()
