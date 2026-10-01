"""A 股行情 read-through 默认只补 mirror，不在请求里写主表。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import data_mirror._cache as cache  # noqa: E402
from core.db_connection import get_connection as open_connection  # noqa: E402
from data_mirror._schema import A_DAILY_COLS  # noqa: E402


def test_sink_flag_defaults_off_for_a_share_only(monkeypatch) -> None:
    monkeypatch.delenv("FIN_DATA_A_SHARE_API_CANONICAL_SINK", raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
    assert cache.a_share_api_canonical_sink_enabled("a_daily") is False
    assert cache.a_share_api_canonical_sink_enabled("a_daily_basic") is False
    assert cache.a_share_api_canonical_sink_enabled("adj_factor") is False
    assert cache.a_share_api_canonical_sink_enabled("hk_daily") is True
    assert cache.a_share_api_canonical_sink_enabled("us_daily") is True
    monkeypatch.setenv("FIN_DATA_A_SHARE_API_CANONICAL_SINK", "1")
    assert cache.a_share_api_canonical_sink_enabled("a_daily") is True
    monkeypatch.setenv("FIN_DATA_A_SHARE_API_CANONICAL_SINK", "0")
    assert cache.a_share_api_canonical_sink_enabled("a_daily") is False


def test_mirror_only_upsert_does_not_call_sink(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / "mirror.db"
    conn = open_connection(str(path))
    columns = ", ".join(f"{col} TEXT" for col in A_DAILY_COLS)
    conn.execute(
        f"CREATE TABLE mirror_a_daily ({columns}, PRIMARY KEY (ts_code, trade_date))"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(cache, "get_connection", lambda: open_connection(str(path)))

    def _boom(*_args, **_kwargs):
        raise AssertionError("canonical sink should not run")

    monkeypatch.setattr(cache, "write_canonical_rows", _boom)
    row = {col: None for col in A_DAILY_COLS}
    row.update({"ts_code": "600000.SH", "trade_date": "20260930", "close": "10"})
    result = cache._upsert_mirror_result(
        "mirror_a_daily", A_DAILY_COLS, [row], canonical=False
    )
    assert result.canonical_status == "mirror_only"
    assert result.canonical_written == 0
    assert result.mirror_written == 1
    check = open_connection(str(path))
    try:
        stored = check.execute(
            "SELECT close FROM mirror_a_daily WHERE ts_code='600000.SH'"
        ).fetchone()["close"]
    finally:
        check.close()
    assert stored == "10"


def _patch_fetch(monkeypatch, calls: dict) -> None:
    monkeypatch.setattr(cache, "ensure_mirror_tables_inner", lambda: None)
    monkeypatch.setattr(cache, "start_shadow_probe", lambda *_a, **_k: None)
    monkeypatch.setattr(cache, "finish_shadow_probe", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cache,
        "_call_upstream",
        lambda *_a, **_k: [{"ts_code": "600000.SH", "trade_date": "20260930", "close": 10}],
    )
    state = {"n": 0}

    def _query(*_args, **_kwargs):
        state["n"] += 1
        if state["n"] == 1:
            return []
        return [{"ts_code": "600000.SH", "trade_date": "20260930", "close": 10}]

    monkeypatch.setattr(cache, "_query_mirror", _query)

    def _upsert(table, cols, rows, canonical=True, **_kwargs):
        calls["table"] = table
        calls["canonical"] = canonical
        calls["rows"] = rows
        return cache.MirrorWriteResult(len(rows), 0, "mirror_only", "run", ())

    monkeypatch.setattr(cache, "_upsert_mirror_result", _upsert)


def test_get_or_fetch_a_daily_skips_canonical_sink(monkeypatch) -> None:
    monkeypatch.delenv("FIN_DATA_A_SHARE_API_CANONICAL_SINK", raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    calls: dict = {}
    _patch_fetch(monkeypatch, calls)
    rows = cache.get_or_fetch_daily(
        "a_daily", "600000.SH", "20260901", "20260930", None
    )
    assert calls["canonical"] is False
    assert calls["table"] == "mirror_a_daily"
    assert rows[0]["close"] == 10


def test_get_or_fetch_hk_daily_still_sinks(monkeypatch) -> None:
    monkeypatch.delenv("FIN_DATA_A_SHARE_API_CANONICAL_SINK", raising=False)
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    calls: dict = {}
    _patch_fetch(monkeypatch, calls)
    cache.get_or_fetch_daily("hk_daily", "00700.HK", "20260901", "20260930", None)
    assert calls["canonical"] is True
    assert calls["table"] == "mirror_hk_daily"
