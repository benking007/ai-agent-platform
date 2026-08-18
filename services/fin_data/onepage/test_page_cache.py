from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from onepage import page_cache


def _aggregate(code: str = "600519") -> dict:
    return {"code": code, "name": "贵州茅台", "as_of": "2026-08-18", "score": {"total": 80}}


def test_save_writes_created_as_of_and_expires_at(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "4")
    monkeypatch.setenv("ONEPAGE_INTERPRET_TTL_HOURS", "24")

    page_cache.save("600519", aggregate=_aggregate(), interpret={"conclusion": "好：测试"})
    entry = page_cache.load("600519")

    assert entry is not None
    assert entry["as_of"] == "2026-08-18"
    assert entry["created_at"]
    assert entry["cached_at"]
    assert entry["expires_at"]
    assert entry["interpret_expires_at"]
    assert page_cache.is_aggregate_expired(entry) is False
    assert page_cache.is_interpret_expired(entry) is False


def test_missing_expires_at_is_treated_as_expired(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    page_cache.save("600519", aggregate=_aggregate(), interpret={"conclusion": "旧"})
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("expires_at", None)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    entry = page_cache.load("600519")
    assert entry is not None
    assert page_cache.is_aggregate_expired(entry) is True
    # 旧解读无 interpret_expires_at 时不强制重算 LLM
    payload.pop("interpret_expires_at", None)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    entry = page_cache.load("600519")
    assert page_cache.is_interpret_expired(entry) is False


def test_expired_expires_at_is_stale_and_load_still_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    page_cache.save("600519", aggregate=_aggregate(), interpret={"conclusion": "旧"})
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    payload["expires_at"] = past
    payload["interpret_expires_at"] = past
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    entry = page_cache.load("600519")
    assert entry is not None
    assert entry["aggregate"]["name"] == "贵州茅台"
    assert page_cache.is_aggregate_expired(entry) is True
    assert page_cache.is_interpret_expired(entry) is True


def test_expires_at_equal_now_is_expired(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """now == expires_at 视为过期（闭区间：current >= expires）。"""
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    now = datetime(2026, 8, 18, 10, 0, tzinfo=timezone.utc)
    page_cache.save("600519", aggregate=_aggregate())
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["expires_at"] = now.isoformat(timespec="seconds")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    entry = page_cache.load("600519")
    assert entry is not None
    assert page_cache.is_aggregate_expired(entry, now=now) is True
    assert page_cache.is_aggregate_expired(entry, now=now + timedelta(seconds=1)) is True
    assert page_cache.is_aggregate_expired(entry, now=now - timedelta(seconds=1)) is False


def test_just_written_cache_is_not_expired(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "4")
    page_cache.save("000858", aggregate=_aggregate("000858"))
    entry = page_cache.load("000858")
    assert entry is not None
    assert page_cache.is_aggregate_expired(entry) is False
    expires = datetime.fromisoformat(entry["expires_at"])
    cached = datetime.fromisoformat(entry["cached_at"])
    assert expires > cached


def test_ttl_hours_are_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "6")
    monkeypatch.setenv("ONEPAGE_INTERPRET_TTL_HOURS", "12")
    assert page_cache.aggregate_ttl_hours() == 6
    assert page_cache.interpret_ttl_hours() == 12
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "0")
    assert page_cache.aggregate_ttl_hours() == page_cache.DEFAULT_AGGREGATE_TTL_HOURS
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "nope")
    assert page_cache.aggregate_ttl_hours() == page_cache.DEFAULT_AGGREGATE_TTL_HOURS


def test_degraded_aggregate_uses_partial_ttl(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("ONEPAGE_CACHE_TTL_HOURS", "4")
    monkeypatch.setenv("ONEPAGE_CACHE_PARTIAL_TTL_MIN", "30")
    page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-18",
            "errors": {"income": {"error": "HTTP 503"}},
            "degraded": True,
            "status": "degraded",
        },
    )
    entry = page_cache.load("600519")
    assert entry is not None
    assert entry["degraded"] is True
    assert entry["status"] == "degraded"
    cached = datetime.fromisoformat(entry["cached_at"])
    expires = datetime.fromisoformat(entry["expires_at"])
    delta = expires - cached
    assert timedelta(minutes=29) <= delta <= timedelta(minutes=31)
    assert page_cache.is_degraded_entry(entry) is True
    assert page_cache.is_aggregate_expired(entry) is True


def test_legacy_errors_without_degraded_flag_are_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path)
    page_cache.save("600519", aggregate=_aggregate())
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("degraded", None)
    payload.pop("status", None)
    payload["aggregate"]["errors"] = {"income": {"error": "HTTP 503"}, "cashflow": {"error": "HTTP 503"}}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    entry = page_cache.load("600519")
    assert entry is not None
    assert "degraded" not in entry
    assert page_cache.is_degraded_entry(entry) is True
    assert page_cache.is_aggregate_expired(entry) is True
