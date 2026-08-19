from __future__ import annotations

import json

from onepage import llm_file_store


def test_save_writes_json_and_keeps_original_structure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(llm_file_store, "CACHE_DIR", tmp_path)
    summary = {
        "code": "600519",
        "factors": {"history": [{"date": "2026-08-14", "macd": 1.2}]},
    }

    path = llm_file_store.save("600519", summary)

    assert path is not None
    assert path.exists()
    assert path.parent == tmp_path
    assert json.loads(path.read_text(encoding="utf-8")) == summary


def test_build_file_index_lists_key_fields_counts_and_descriptions(tmp_path) -> None:
    path = tmp_path / "600519_20260817000000.json"
    summary = {
        "factors": {"history": [{"id": 1}] * 3},
        "research": {"records": [{"id": 1}] * 2},
        "valuation": {"history": [{"id": 1}]},
        "kline": {"ohlc_qfq": [{"close": 1}] * 4},
        "northbound": {"items": [{"ratio": 1}] * 5},
        "events": {"dividend": {"items": [{"amount": 1}] * 6}},
    }

    index = llm_file_store.build_file_index(path, summary)

    assert str(path) in index
    assert "factors.history" in index
    assert "3 条" in index
    assert "完整技术因子历史" in index
    assert "research.records" in index
    assert "2 条" in index
    assert "events.dividend.items" in index


def test_save_removes_older_same_code_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(llm_file_store, "CACHE_DIR", tmp_path)

    first = llm_file_store.save("600519", {"version": 1})
    second = llm_file_store.save("600519", {"version": 2})

    assert first is not None and second is not None
    assert not first.exists()
    assert second.exists()
    assert list(tmp_path.glob("600519_*.json")) == [second]


def test_file_store_invalid_input_is_non_throwing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(llm_file_store, "CACHE_DIR", tmp_path)

    assert llm_file_store.save(None, object()) is None
    assert llm_file_store.save("../escape", {}) is None
    assert isinstance(llm_file_store.build_file_index(None, object()), str)
