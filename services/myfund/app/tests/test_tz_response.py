"""API JSON 响应中的 UTC → 北京时间转换。"""

import json
import unittest

from app.main import CNJSONResponse, _annotate_cn_ts


class AnnotateCnTimestampTests(unittest.TestCase):
    def test_recurses_through_nested_dicts_and_lists(self):
        payload = {
            "created_at": "2026-09-01 09:16:00",
            "nested": [
                {"updated_at": "2026-09-01T10:17:00"},
                {"items": [{"completed_at": "2026-09-01 11:18:00"}]},
            ],
        }

        annotated = _annotate_cn_ts(payload)

        self.assertEqual(annotated["created_at"], "2026-09-01 17:16:00+08:00")
        self.assertEqual(
            annotated["nested"][0]["updated_at"], "2026-09-01T18:17:00+08:00"
        )
        self.assertEqual(
            annotated["nested"][1]["items"][0]["completed_at"],
            "2026-09-01 19:18:00+08:00",
        )

    def test_annotates_only_whitelisted_dict_keys(self):
        payload = {
            "created": "2026-09-01 09:16:00",
            "updated": "2026-09-01 09:17:00",
            "timestamp": "2026-09-01 09:18:00",
            "message": "created at 2026-09-01 09:19:00",
        }

        annotated = _annotate_cn_ts(payload)

        self.assertEqual(annotated["created"], "2026-09-01 17:16:00+08:00")
        self.assertEqual(annotated["updated"], "2026-09-01 17:17:00+08:00")
        self.assertEqual(annotated["timestamp"], "2026-09-01 17:18:00+08:00")
        self.assertEqual(annotated["message"], "created at 2026-09-01 09:19:00")

    def test_skips_non_timestamp_string_formats(self):
        payload = {
            "created_at": "2026-09-01",
            "updated_at": "2026-09-01 09:16",
            "started_at": "not a timestamp",
            "finished_at": 123,
            "occurred_at": None,
        }

        self.assertEqual(_annotate_cn_ts(payload), payload)

    def test_converts_values_that_already_have_timezone_information(self):
        payload = {
            "created_at": "2026-09-01 09:16:00+08:00",
            "updated_at": "2026-09-01T09:16:00Z",
            "started_at": "2026-09-01T09:16:00+00:00",
            "finished_at": "2026-09-01T09:16:00.000000",
        }

        self.assertEqual(
            _annotate_cn_ts(payload),
            {
                "created_at": "2026-09-01 09:16:00+08:00",
                "updated_at": "2026-09-01T17:16:00+08:00",
                "started_at": "2026-09-01T17:16:00+08:00",
                "finished_at": "2026-09-01T17:16:00.000000+08:00",
            },
        )

    def test_adds_suffix_for_each_whitelisted_timestamp_key(self):
        keys = (
            "created_at",
            "updated_at",
            "started_at",
            "finished_at",
            "completed_at",
            "sent_at",
            "approved_at",
            "last_run_at",
            "build_started_at",
            "occurred_at",
            "created",
            "updated",
        )
        payload = {key: "2026-09-01 09:16:00" for key in keys}

        annotated = _annotate_cn_ts(payload)

        for key in keys:
            with self.subTest(key=key):
                self.assertEqual(annotated[key], "2026-09-01 17:16:00+08:00")


class CnJsonResponseTests(unittest.TestCase):
    def test_body_contains_annotated_timestamp_after_json_render(self):
        response = CNJSONResponse(
            {
                "created_at": "2026-09-01 09:16:00",
                "entries": [{"updated_at": "2026-09-01T09:17:00"}],
            }
        )

        payload = json.loads(response.body)

        self.assertEqual(payload["created_at"], "2026-09-01 17:16:00+08:00")
        self.assertEqual(
            payload["entries"][0]["updated_at"], "2026-09-01T17:17:00+08:00"
        )


if __name__ == "__main__":
    unittest.main()
