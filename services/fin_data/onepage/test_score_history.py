"""OnePage 评分历史：append-only / 按 code 分文件 / API。"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.routes as routes_module
import onepage.score_history as history_module


def _freeze_now(monkeypatch, instant: datetime) -> None:
    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.replace(tzinfo=None)
            return instant.astimezone(tz)

    monkeypatch.setattr(history_module, "datetime", _FrozenDateTime)


def test_append_is_append_only_and_skips_identical_consecutive(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    first = datetime(2026, 8, 16, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    second = datetime(2026, 8, 17, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    third = datetime(2026, 8, 18, 10, 0, tzinfo=timezone(timedelta(hours=8)))

    _freeze_now(monkeypatch, first)
    history_module.append("600519", as_of="2026-08-16", score=70.0, rating="良好", breakdown={"business": 80})
    _freeze_now(monkeypatch, second)
    history_module.append("600519", as_of="2026-08-17", score=72.0, rating="良好", breakdown={"business": 82})
    _freeze_now(monkeypatch, third)
    history_module.append("600519", as_of="2026-08-17", score=72.0, rating="良好", breakdown={"business": 82})

    items = history_module.list_history("600519")
    assert [item["as_of"] for item in items] == ["2026-08-16", "2026-08-17"]
    assert items[0]["score"] == 70.0
    assert items[1]["rating"] == "良好"
    assert items[1]["breakdown"]["business"] == 82.0
    assert items[0]["style"] is None
    assert items[0]["industry_class"] is None
    assert (tmp_path / "600519.json").is_file()


def test_append_keeps_optional_style_and_industry_class(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    history_module.append(
        "002371",
        as_of="2026-08-18",
        score=52.6,
        rating="中性",
        style="进攻型",
        industry_class="成长型",
    )
    items = history_module.list_history("002371")
    assert items[0]["style"] == "进攻型"
    assert items[0]["industry_class"] == "成长型"


def test_append_ignores_invalid_code_and_missing_score(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    assert history_module.append("abc", as_of="2026-08-18", score=70) == []
    assert history_module.append("600519", as_of="2026-08-18", score=None) == []
    assert history_module.list_history("600519") == []


def test_list_history_respects_limit_and_clear(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    monkeypatch.setattr(history_module, "MAX_HISTORY_ITEMS", 3)
    for index, score in enumerate((60.0, 65.0, 70.0, 75.0)):
        _freeze_now(
            monkeypatch,
            datetime(2026, 8, 15 + index, 10, 0, tzinfo=timezone(timedelta(hours=8))),
        )
        history_module.append(
            "000858",
            as_of=f"2026-08-{15 + index:02d}",
            score=score,
            rating="良好",
        )
    items = history_module.list_history("000858", limit=2)
    assert [item["score"] for item in items] == [70.0, 75.0]
    assert history_module.clear("000858") == []
    assert history_module.list_history("000858") == []


def test_score_history_api_get(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    history_module.append("600519", as_of="2026-08-17", score=71.0, rating="良好")
    history_module.append("600519", as_of="2026-08-18", score=73.5, rating="良好")

    app = FastAPI()
    app.include_router(routes_module.router)
    client = TestClient(app)

    bad = client.get("/api/v1/composite/onepage/score-history", params={"code": "abc"})
    assert bad.status_code == 400

    response = client.get("/api/v1/composite/onepage/score-history", params={"code": "600519"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["code"] == "600519"
    assert [item["score"] for item in body["items"]] == [71.0, 73.5]
    assert set(body["items"][0]) >= {"code", "as_of", "score", "rating", "breakdown"}


def test_aggregate_generate_appends_score_history(monkeypatch, tmp_path) -> None:
    history_dir = tmp_path / "scores"
    monkeypatch.setattr(history_module, "HISTORY_DIR", history_dir)
    monkeypatch.setattr(routes_module.score_history, "HISTORY_DIR", history_dir)
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path / "cache")

    async def fake_sources(code: str, ts_code: str):
        return {
            "snapshot_realtime": ({"items": [{"name": "贵州茅台", "last": 100.0}]}, None),
            "snapshot_daily_basic": (
                {"items": [{"trade_date": "20260818", "close": 100.0, "pe_ttm": 20.0}]},
                None,
            ),
            "kline_daily": ({"items": [{"trade_date": "20260818", "close": 100.0}]}, None),
            "kline_factor": ({"items": [{"trade_date": "20260818", "close_qfq": 100.0}]}, None),
            "fundamental": ({"items": []}, None),
            "cashflow": ({"items": []}, None),
            "balance_sheet": ({"items": []}, None),
            "income": ({"items": []}, None),
            "pledge": ({"items": []}, None),
            "flow": ({"items": []}, None),
            "northbound": ({"items": []}, None),
            "events_dividend": ({"items": []}, None),
            "events_share_float": ({"items": []}, None),
            "events_repurchase": ({"items": []}, None),
            "forecast": ({"items": []}, None),
            "research": ({"items": []}, None),
            "benchmark": ({"items": []}, None),
            "mainbz": ({"items": []}, None),
            "sw_industry": ({"items": []}, None),
            "announcements": ({"items": []}, None),
            "fund_portfolio": ({"items": []}, None),
        }

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    first = asyncio.run(routes_module.onepage(code="600519"))
    asyncio.run(routes_module.onepage(code="600519"))
    items = history_module.list_history("600519")
    assert first["score"]["total"] == items[-1]["score"]
    assert items[-1]["rating"] == first["score"]["rating"]
    assert items[-1]["as_of"] == "2026-08-18"


def test_frontend_contains_score_history_and_export_controls() -> None:
    onepage_dir = Path(__file__).parent
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage_phase2.js").read_text(encoding="utf-8")
    stylesheet = (onepage_dir / "static" / "onepage.css").read_text(encoding="utf-8")
    core = (onepage_dir / "static" / "onepage.js").read_text(encoding="utf-8")

    assert 'id="score-history-section"' in template
    assert 'id="hero-profile-class"' in template
    assert 'id="hero-profile-cycle"' in template
    assert 'id="hero-profile-style"' in template
    assert 'id="profile-core-metrics"' in template
    assert "renderProfileTags" in core
    assert "renderConclusionText" in core
    assert 'id="export-image"' in template
    assert 'id="export-pdf"' in template
    assert "/api/v1/composite/onepage/score-history" in javascript
    assert "window.print" in javascript
    assert "html2canvas" in javascript
    assert "@media print" in stylesheet
    assert "onepage:rendered" in core
    assert "onepage:rendered" in javascript


def test_score_history_details_collapsed_by_default() -> None:
    """明细表格默认收起：只露折线+概要，点「查看明细」才展开日期/评分表。"""
    onepage_dir = Path(__file__).parent
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage_phase2.js").read_text(encoding="utf-8")
    stylesheet = (onepage_dir / "static" / "onepage.css").read_text(encoding="utf-8")

    assert 'id="score-history-chart"' in template
    assert 'id="score-history-summary"' in template
    assert 'id="score-history-details"' in template
    assert "查看明细" in template
    assert 'id="score-history-list"' in template
    # <details> 默认 closed：模板不得写 open
    details_open = re.search(
        r'<details[^>]*id="score-history-details"[^>]*>',
        template,
    )
    assert details_open is not None
    assert "open" not in details_open.group(0)
    assert "score-history-list" in template[details_open.end() : template.find("</details>", details_open.end())]

    assert "details.open = false" in javascript
    assert "score-history-latest-score" in javascript
    assert "fmt(latest.score, 2)" in javascript
    assert "fmt(item.score, 2)" in javascript
    assert "score-history-count" in javascript
    assert 'id="score-history-table"' in javascript
    assert "<th>日期</th><th>评分</th>" in javascript
    assert ".score-history-details" in stylesheet
    assert ".score-history-summary" in stylesheet
    assert ".score-history-details:not([open]) .mini-table-wrap" in stylesheet


def test_score_history_details_expand_exposes_table_markup() -> None:
    """展开 <details> 后，日期+评分表格仍在 DOM 里可查。"""
    from html.parser import HTMLParser

    template = (Path(__file__).parent / "template.html").read_text(encoding="utf-8")

    class _DetailsProbe(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.stack: list[tuple[str, dict[str, str]]] = []
            self.target_open = False
            self.has_open_attr = False
            self.contains_list = False
            self.summary = ""
            self._in_summary = False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            mapping = {key: (value or "") for key, value in attrs}
            if tag == "details" and mapping.get("id") == "score-history-details":
                self.target_open = True
                self.has_open_attr = "open" in mapping
            if tag == "summary" and self.target_open:
                self._in_summary = True
            if tag == "div" and mapping.get("id") == "score-history-list" and self.target_open:
                self.contains_list = True
            self.stack.append((tag, mapping))

        def handle_endtag(self, tag: str) -> None:
            if tag == "summary":
                self._in_summary = False
            if tag == "details" and self.target_open:
                self.target_open = False
            if self.stack and self.stack[-1][0] == tag:
                self.stack.pop()

        def handle_data(self, data: str) -> None:
            if self._in_summary:
                self.summary += data

    probe = _DetailsProbe()
    probe.feed(template)
    assert probe.has_open_attr is False
    assert probe.contains_list is True
    assert "查看明细" in probe.summary


def test_list_history_collapses_adjacent_duplicates(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    path = tmp_path / "600519.json"
    path.write_text(
        json.dumps(
            {
                "code": "600519",
                "items": [
                    {"code": "600519", "as_of": "2026-08-14", "score": 53.4, "rating": "中性", "breakdown": {}, "recorded_at": "a"},
                    {"code": "600519", "as_of": "2026-08-14", "score": 53.4, "rating": "中性", "breakdown": {}, "recorded_at": "b"},
                    {"code": "600519", "as_of": "2026-08-18", "score": 79.16, "rating": "良好", "breakdown": {"business": 80}, "recorded_at": "c"},
                ],
            }
        ),
        encoding="utf-8",
    )
    items = history_module.list_history("600519")
    assert [(item["as_of"], item["score"]) for item in items] == [("2026-08-14", 53.4), ("2026-08-18", 79.16)]


def test_concurrent_appends_dedup_identical(monkeypatch, tmp_path) -> None:
    import threading

    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    errors: list[str] = []

    def _writer() -> None:
        try:
            history_module.append("600519", as_of="2026-08-18", score=70.0, rating="良好")
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    threads = [threading.Thread(target=_writer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    items = history_module.list_history("600519")
    assert len(items) == 1
    assert items[0]["score"] == 70.0


def test_placeholder_scores_are_skipped_and_hidden(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_DIR", tmp_path)
    history_module.append(
        "600519",
        as_of="2026-08-18",
        score=52.0,
        rating="中性",
        breakdown={"business": 50, "company": 50, "finance": 50, "price": 50, "catalyst": 70},
    )
    history_module.append(
        "600519",
        as_of="2026-08-18",
        score=79.16,
        rating="良好",
        breakdown={"business": 80, "company": 100, "finance": 50, "price": 80, "catalyst": 100},
    )
    items = history_module.list_history("600519")
    assert [item["score"] for item in items] == [79.16]
    assert items[0]["rating"] == "良好"
