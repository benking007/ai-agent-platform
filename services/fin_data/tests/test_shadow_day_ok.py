"""quote/daily shadow：行数上限对齐，以及 5 日 streak 只看当日。"""

from __future__ import annotations

import json
from datetime import date, timedelta

from data_mirror._read_gate import format_cutover_summary, summarize_audits
from data_mirror._read_source import compare_rows


def _weekdays(n: int, start: date = date(2025, 9, 8)) -> list[str]:
    out: list[str] = []
    cursor = start
    while len(out) < n:
        if cursor.weekday() < 5:
            out.append(cursor.strftime("%Y%m%d"))
        cursor += timedelta(days=1)
    return out


def _bars(symbol: str, days: list[str], *, close: float = 10.0) -> list[dict]:
    return [
        {
            "ts_code": symbol,
            "trade_date": day,
            "open": 1, "high": 1, "low": 1, "close": close,
            "pre_close": 1, "change": 0, "pct_chg": 0, "vol": 1, "amount": 1,
        }
        for day in days
    ]


def test_cap_drops_older_mirror_tail_for_a_daily():
    days = _weekdays(262)
    mirror = _bars("000636.SZ", days)
    canonical = _bars("000636.SZ", days[-250:])
    metrics = compare_rows("a_daily", mirror, canonical, limit=250)
    assert metrics["mirror_count"] == 262
    assert metrics["canonical_count"] == 250
    assert metrics["cap_excluded"] == 12
    assert metrics["missing_in_canonical"] == 0
    assert metrics["value_diff"] == 0
    assert metrics["historical_missing"] == 0
    assert metrics["day_ok"] is True
    assert metrics["samples"][0]["kind"] == "judgment"
    assert metrics["samples"][0]["mirror_fetched"] == 262
    assert metrics["samples"][0]["canonical_fetched"] == 250


def test_hk_daily_same_limit_hole_is_canonical_only_not_a_gap():
    days = _weekdays(251)
    # 两边都取满 250。mirror 缺最新日、多一个更早的交易日。
    canonical = _bars("00700.HK", days[-250:])
    mirror = _bars("00700.HK", days[:-1])
    assert len(mirror) == len(canonical) == 250
    metrics = compare_rows("hk_daily", mirror, canonical, limit=250)
    assert metrics["cap_excluded"] == 1
    assert metrics["missing_in_canonical"] == 0
    assert metrics["canonical_only"] == 1
    assert metrics["day_ok"] is True
    assert metrics["session_date"] == days[-1]


def test_hk_daily_same_day_hole_on_capped_window_still_fails():
    days = _weekdays(251)
    mirror = _bars("00700.HK", days[-250:])
    # canonical 缺最新日，用更早一天凑满 250。
    canonical = _bars("00700.HK", days[:-1])
    metrics = compare_rows("hk_daily", mirror, canonical, limit=250)
    assert metrics["cap_excluded"] == 1
    assert metrics["missing_in_canonical"] == 1
    assert metrics["day_ok"] is False
    assert metrics["session_date"] == days[-1]


def test_same_day_value_diff_fails_even_when_older_rows_match():
    days = _weekdays(4)
    mirror = _bars("600519.SH", days, close=10)
    canonical = _bars("600519.SH", days, close=10)
    canonical[-1]["close"] = 999
    metrics = compare_rows("a_daily", mirror, canonical, limit=None)
    assert metrics["value_diff"] == 1
    assert metrics["historical_value_diff"] == 0
    assert metrics["day_ok"] is False
    assert metrics["session_date"] == days[-1]


def test_older_value_diff_does_not_fail_the_session():
    days = _weekdays(4)
    mirror = _bars("600519.SH", days, close=10)
    canonical = _bars("600519.SH", days, close=10)
    canonical[0]["close"] = 999
    metrics = compare_rows("a_daily", mirror, canonical)
    assert metrics["value_diff"] == 0
    assert metrics["historical_value_diff"] == 1
    assert metrics["day_ok"] is True
    assert metrics["matched"] == 3


def _audit(day: str, *, status: str = "PASS", missing: int = 0, value: int = 0,
           historical: int = 11, canonical_only: int = 4) -> dict:
    return {
        "window_end": day,
        "status": status,
        "missing_in_canonical": missing,
        "value_diff": value,
        "canonical_only": canonical_only,
        "samples_json": json.dumps([{
            "kind": "judgment",
            "day_ok": status == "PASS" and not missing and not value,
            "historical_missing": historical,
            "historical_value_diff": 0,
            "canonical_only": canonical_only,
        }]),
    }


def test_historical_counts_do_not_break_five_day_streak():
    days = ["20261009", "20261010", "20261013", "20261014", "20261015"]
    rows = [_audit(day) for day in days]
    summary = summarize_audits(rows, mirror_only_by_day={day: 0 for day in days})
    assert summary["streak"] == 5
    assert summary["ready"] is True
    text = format_cutover_summary(summary)
    assert "historical_missing" in text
    assert "canonical_only" in text
    assert "5/5" in text
    assert all(item["historical_missing"] == 11 for item in summary["days"])


def test_same_day_diff_and_mirror_only_break_the_streak():
    days = ["20261009", "20261010", "20261013", "20261014", "20261015"]
    rows = [_audit(day) for day in days]
    rows[-1] = _audit("20261015", status="DIFF", value=1, historical=0)
    summary = summarize_audits(rows, mirror_only_by_day={day: 0 for day in days})
    assert summary["streak"] == 0
    assert summary["days"][0]["day"] == "20261015"
    assert summary["days"][0]["day_ok"] is False

    rows = [_audit(day) for day in days]
    mirror_only = {day: 0 for day in days}
    mirror_only["20261015"] = 1
    summary = summarize_audits(rows, mirror_only_by_day=mirror_only)
    assert summary["streak"] == 0
    assert summary["days"][0]["mirror_only"] == 1

    rows = [_audit(day) for day in days]
    rows[0] = _audit(days[0], status="DIFF", missing=1)
    summary = summarize_audits(rows, mirror_only_by_day={day: 0 for day in days})
    assert summary["streak"] == 4
    assert summary["ready"] is False


def test_empty_audits_are_not_a_streak():
    summary = summarize_audits([])
    assert summary["streak"] == 0
    assert summary["ready"] is False
    assert "没有可判定的 shadow 审计" in format_cutover_summary(summary)


def test_error_and_incomplete_fail_the_day():
    rows = [
        _audit("20261015", status="ERROR"),
        _audit("20261014", status="INCOMPLETE", missing=1),
        _audit("20261013"),
    ]
    summary = summarize_audits(rows)
    assert summary["streak"] == 0
    assert summary["days"][2]["day_ok"] is True
