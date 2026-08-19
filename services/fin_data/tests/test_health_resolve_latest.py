# -*- coding: utf-8 -*-
"""health_routes._resolve_latest：fallback 仅在需要时查询。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from routes import health_routes as hr


def test_resolve_latest_skips_fallback_when_primary_present(monkeypatch):
    called = []

    def fake_query(table, col, conn):
        called.append((table, col))
        return "2026-01-01"

    monkeypatch.setattr(hr, "_query_latest_date", fake_query)
    ds = {
        "name": "ths_flash",
        "table": "text.news_flash",
        "fallback": ("ths_flash", "date"),
    }
    got = hr._resolve_latest(ds, "2026-08-19", conn=object())
    assert got["origin"] == "new"
    assert got["value"] == "2026-08-19"
    assert called == []


def test_resolve_latest_queries_fallback_when_primary_empty(monkeypatch):
    called = []

    def fake_query(table, col, conn):
        called.append((table, col))
        return "2026-01-01"

    monkeypatch.setattr(hr, "_query_latest_date", fake_query)
    ds = {
        "name": "ths_flash",
        "table": "text.news_flash",
        "fallback": ("ths_flash", "date"),
    }
    got = hr._resolve_latest(ds, None, conn=object())
    assert got["origin"] == "fallback"
    assert got["value"] == "2026-01-01"
    assert called == [("ths_flash", "date")]


def test_resolve_latest_dual_always_queries_fallback(monkeypatch):
    called = []

    def fake_query(table, col, conn):
        called.append((table, col))
        return "2026-08-20 10:00:00"

    monkeypatch.setattr(hr, "_query_latest_date", fake_query)
    ds = {
        "name": "emo_mover_interpret",
        "table": "text.opinion",
        "fallback": ("emo_mover_interpret", "date"),
        "dual": True,
    }
    got = hr._resolve_latest(ds, "2026-08-19 09:00:00", conn=object())
    assert called == [("emo_mover_interpret", "date")]
    assert got["origin"] == "fallback"
    assert got["note"] == "new_incomplete"
    assert got["new_latest"] == "2026-08-19 09:00:00"
