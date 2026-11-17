"""Aware UTC storage and configured display-time conversion."""

import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.time_semantics import (
    ensure_utc,
    format_timestamp_for_timezone,
    format_utc_storage,
    parse_timestamp,
)


class TimeSemanticsTests(unittest.TestCase):
    def test_aware_datetime_is_normalized_before_storage(self) -> None:
        tokyo = datetime(2026, 9, 1, 18, 30, tzinfo=ZoneInfo("Asia/Tokyo"))

        self.assertEqual(format_utc_storage(tokyo), "2026-09-01 09:30:00")
        self.assertEqual(
            ensure_utc(tokyo),
            datetime(2026, 9, 1, 9, 30, tzinfo=timezone.utc),
        )

    def test_naive_database_timestamp_is_utc_then_displayed_in_shanghai(
        self,
    ) -> None:
        self.assertEqual(
            format_timestamp_for_timezone("2026-09-01 09:30:00"),
            "2026-09-01 17:30:00+08:00",
        )

    def test_offsets_are_preserved_as_instants_for_cross_timezone_sorting(
        self,
    ) -> None:
        values = [
            "2026-09-01T09:00:00+09:00",
            "2026-09-01T00:30:00Z",
            "2026-08-31 23:45:00-04:00",
        ]

        ordered = sorted(values, key=parse_timestamp)

        self.assertEqual(ordered, [values[0], values[1], values[2]])


if __name__ == "__main__":
    unittest.main()
