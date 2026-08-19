from __future__ import annotations

import copy

import onepage.interpret as interpret_module


def _summary_with_large_arrays(row_payload: str = "") -> dict:
    def row(index: int, date: str) -> dict[str, object]:
        item: dict[str, object] = {"id": index, "date": date}
        if row_payload:
            item["payload"] = row_payload
        return item

    return {
        "factors": {
            "history": [
                row(index, f"2026-{index // 28 + 1:02d}-{index % 28 + 1:02d}")
                for index in range(100)
            ]
        },
        "research": {
            "records": [
                row(index, f"2026-{index // 28 + 1:02d}-{index % 28 + 1:02d}")
                for index in range(100)
            ]
        },
        "valuation": {"history": [row(index, str(index)) for index in range(200)]},
        "fundamental": {
            "cashflow_history": [row(index, str(index)) for index in range(8)]
        },
        "kline": {
            "ohlc_qfq": [row(index, str(index)) for index in range(250)],
            "ohlc": [row(index, str(index)) for index in range(250)],
            "ma": {"ma20": [index for index in range(250)]},
        },
        "northbound": {"items": [row(index, str(index)) for index in range(120)]},
        "events": {
            "dividend": {"items": [row(index, str(index)) for index in range(50)]},
            "share_float": {"items": [row(index, str(index)) for index in range(50)]},
        },
    }


def test_truncate_summary_caps_large_arrays_and_sorts_research() -> None:
    summary = _summary_with_large_arrays()

    truncated = interpret_module._truncate_summary_for_llm(summary)

    assert len(truncated["factors"]["history"]) == 60
    assert len(truncated["research"]["records"]) == 10
    assert truncated["research"]["records"][0]["id"] == 99
    assert len(truncated["valuation"]["history"]) == 120
    assert len(truncated["fundamental"]["cashflow_history"]) == 4
    assert len(truncated["kline"]["ohlc_qfq"]) == 120
    assert len(truncated["kline"]["ohlc"]) == 120
    assert len(truncated["northbound"]["items"]) == 60
    assert len(truncated["events"]["dividend"]["items"]) == 20
    assert len(truncated["events"]["share_float"]["items"]) == 50


def test_build_user_prompt_stays_under_character_budget_for_large_rows() -> None:
    summary = _summary_with_large_arrays("x" * 1_000)

    prompt = interpret_module.build_user_prompt(summary)

    assert len(prompt) < 30_000
    assert len(interpret_module._truncate_summary_for_llm(summary)["factors"]["history"]) <= 60


def test_truncate_summary_handles_empty_missing_and_invalid_fields() -> None:
    samples = [
        {},
        {"factors": None, "research": [], "events": {"dividend": None}},
        {"factors": {"history": "not-a-list"}, "kline": {"ohlc": None}},
    ]

    for summary in samples:
        truncated = interpret_module._truncate_summary_for_llm(summary)
        assert truncated == summary
        assert isinstance(interpret_module.build_user_prompt(truncated), str)


def test_truncate_summary_does_not_modify_original() -> None:
    summary = _summary_with_large_arrays("original")
    original = copy.deepcopy(summary)

    truncated = interpret_module._truncate_summary_for_llm(summary)

    assert summary == original
    assert truncated is not summary
    assert truncated["factors"] is not summary["factors"]
    assert truncated["factors"]["history"] is not summary["factors"]["history"]
