"""公告入库与降级的回归验证，不访问真实上游或生产库。"""

from __future__ import annotations

import sqlite3
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aspd_routes import cninfo
from clients import aspd_local_announcements as local
from clients.aspd_cninfo_client import CninfoError
from crawl import crawl_tushare_announcements as crawl
from crawl._aspd_persist import build_instrument_index


def test_announcement_mapping_and_hash():
    index = build_instrument_index([{"id": 1, "code": "600570", "market": "SH"}])
    rec = {
        "ts_code": "600570.SH",
        "ann_date": "20260915",
        "title": " 公告 ",
        "url": "http://static.cninfo.com.cn/finalpage/2026-09-15/1225563061.PDF?x=1",
    }
    row = crawl.map_announcement_record(rec, index)
    assert row[:5] == ("1225563061", "公告", "2026-09-15", 1, None)
    rec["url"] = ""
    fallback = crawl.map_announcement_record(rec, {})
    assert len(fallback[0]) == 64
    assert fallback[3] is None
    assert fallback == crawl.map_announcement_record(dict(rec), {})
    assert crawl.map_announcement_record({**rec, "ann_date": "20260230"}, {}) is None
    assert crawl.map_announcement_record({**rec, "title": " "}, {}) is None


def test_announcement_date_guard(monkeypatch):
    monkeypatch.setattr(crawl, "beijing_today", lambda: "2026-09-16")
    assert crawl.date_window() == (date(2026, 9, 14), date(2026, 9, 16))
    assert crawl.date_window(start_date="20260915") == (
        date(2026, 9, 15),
        date(2026, 9, 16),
    )
    with pytest.raises(ValueError, match="force"):
        crawl.date_window(days=61, limit_days_max=100)
    assert crawl.date_window(days=61, force=True)[0] == date(2026, 7, 18)
    with pytest.raises(ValueError):
        crawl.date_window(start_date="20260917")


@pytest.mark.parametrize("dry_run", [True, False])
def test_announcement_daily_requests_and_dedup(monkeypatch, dry_run):
    import tushare

    requests, sleeps, writes, commits = [], [], [], []
    rec = {"ts_code": "600570.SH", "ann_date": "20260915", "title": "公告", "url": ""}

    def fetch(**kwargs):
        requests.append(kwargs)
        return pd.DataFrame([rec, rec, {**rec, "title": ""}])

    conn = SimpleNamespace(
        close=lambda: None,
        executemany=lambda sql, rows: writes.extend(rows),
        commit=lambda: commits.append(True),
    )
    monkeypatch.setattr(crawl, "get_connection", lambda: conn)
    monkeypatch.setattr(crawl, "load_a_share_instruments", lambda *a, **kw: [])
    monkeypatch.setattr(crawl, "_read_env_token", lambda: "test")
    monkeypatch.setattr(tushare, "pro_api", lambda token: SimpleNamespace(anns_d=fetch))
    monkeypatch.setattr(crawl.time, "sleep", sleeps.append)
    stats = crawl.run_announcements(
        date(2026, 9, 15), date(2026, 9, 16), dry_run=dry_run
    )
    assert requests == [
        {"start_date": "20260915", "end_date": "20260915"},
        {"start_date": "20260916", "end_date": "20260916"},
    ]
    assert sleeps == [0.5]
    assert stats["fetched"] == 6 and stats["skipped"] == 4
    assert stats["mapped"] == 0 and stats["errors"] == 0
    assert stats["upserted"] == (0 if dry_run else 2)
    assert len(writes) == len(commits) == (0 if dry_run else 2)


def test_announcement_local_pagination_and_filters(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.create_function("LOCATE", 2, lambda needle, text: text.find(needle) + 1)
    conn.executescript(
        "CREATE TABLE core_instruments (id, code, market, is_index);"
        "CREATE TABLE text_announcement (id, instrument_id, ann_id, title, type, publish_date, url);"
        "INSERT INTO core_instruments VALUES (1, '600570', 'SH', 0), (2, '600570', 'SH', 1);"
        "INSERT INTO text_announcement VALUES "
        "(1, 1, 'a', '旧公告', NULL, '2026-09-14', 'finalpage/a.PDF'),"
        "(2, 1, 'b', '新公告', NULL, '2026-09-15', 'http://static.cninfo.com.cn/b.PDF'),"
        "(3, 1, 'c', '新公告2', NULL, '2026-09-15', ''),"
        "(4, 2, 'd', '指数', NULL, '2026-09-16', '');"
    )
    adapter = SimpleNamespace(
        execute=lambda sql, params: conn.execute(sql.replace("%s", "?"), params),
        close=lambda: None,
    )
    monkeypatch.setattr(local, "get_connection", lambda: adapter)
    try:
        kwargs = {"se_date": "2026-09-14~2026-09-16", "page_size": 1}
        assert local.query_local_announcements("600570", **kwargs)[0]["anno_id"] == "c"
        assert (
            local.query_local_announcements("600570", page_num=2, **kwargs)[0][
                "anno_id"
            ]
            == "b"
        )
        row = local.query_local_announcements("600570", search_key="旧", **kwargs)[0]
        assert row["url"] == "https://static.cninfo.com.cn/finalpage/a.PDF"
        assert row["type"] == row["adjunct_url"] == ""
        assert local.query_local_announcements("600570", page_num=4, **kwargs) == []
        assert local.query_local_announcements("000001", **kwargs) == []
    finally:
        conn.close()


@pytest.mark.parametrize(
    "query", ["code=600570", "symbol=600570.SH", "orgId=gssh0600570"]
)
def test_announcement_route_fallback(monkeypatch, query):
    def upstream(*a, **kw):
        raise CninfoError("403 " + "x" * 250, status_code=403)

    seen = []

    def cached(code, **kwargs):
        seen.append((code, kwargs))
        return [{"title": "公告", "anno_id": "1"}]

    monkeypatch.setattr(cninfo, "query_announcements", upstream)
    monkeypatch.setattr(cninfo, "query_local_announcements", cached)
    app = FastAPI()
    app.include_router(cninfo.router)
    with TestClient(app) as client:
        response = client.get(
            f"/announcements?{query}&page_size=5&page_num=2&search_key=公告"
        )
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "local" and body["count"] == 1
    assert len(body["fallback_reason"]) == 200
    assert seen == [
        ("600570", {"page_size": 5, "page_num": 2, "se_date": "", "search_key": "公告"})
    ]


def test_announcement_route_success_empty_and_db_failure(monkeypatch):
    kwargs = {
        "code": "600570",
        "symbol": None,
        "org_id": None,
        "page_size": 5,
        "page_num": 1,
        "se_date": "",
        "search_key": "",
    }
    monkeypatch.setattr(cninfo, "query_announcements", lambda *a, **kw: [])
    body = cninfo.aspd_announcements(**kwargs)
    assert body["source"] == "cninfo" and body["fallback_reason"] == ""

    def fail(*a, **kw):
        raise CninfoError("403", status_code=403)

    monkeypatch.setattr(cninfo, "query_announcements", fail)
    monkeypatch.setattr(cninfo, "query_local_announcements", lambda *a, **kw: [])
    assert cninfo.aspd_announcements(**kwargs).status_code == 503
    monkeypatch.setattr(cninfo, "query_local_announcements", fail)
    assert cninfo.aspd_announcements(**kwargs).status_code == 503
