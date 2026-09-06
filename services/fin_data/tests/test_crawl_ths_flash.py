"""ths_flash 增量爬虫窗口边界与先落盘回归测试。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from crawl import crawl_ths_flash as crawler


def test_default_state_path_is_fin_data_data_dir_and_cwd_independent(
    monkeypatch, tmp_path
):
    monkeypatch.delenv(crawler.DATA_DIR_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    expected = Path(crawler.__file__).resolve().parents[1] / "data" / "ths_flash"
    assert Path(crawler._data_dir()) == expected
    assert Path(crawler._state_path()) == expected / "state.json"


def test_scheduler_passes_the_same_canonical_data_dir(monkeypatch):
    from cron import cron_store

    monkeypatch.delenv(crawler.DATA_DIR_ENV, raising=False)
    command = cron_store.SOURCE_COMMANDS["ths_flash"]
    data_dir_arg = command[command.index("--data-dir") + 1]

    assert Path(data_dir_arg) == Path(crawler._data_dir())


def _item(item_id: int, day: str, seq: int) -> dict:
    dt = datetime.fromisoformat(f"{day}T12:00:00").replace(tzinfo=crawler.BEIJING_TZ)
    return {
        "id": item_id,
        "seq": seq,
        "title": f"news-{item_id}",
        "summary": "",
        "createTime": int(dt.timestamp()),
    }


def _page(item: dict) -> dict:
    return {"status_code": 0, "data": {"list": [item]}}


def _run_with_responses(monkeypatch, tmp_path, responses):
    monkeypatch.setattr(crawler, "_data_dir", lambda: str(tmp_path / "ths_flash"))
    calls = []

    def fake_fetch(seq, **_kwargs):
        calls.append(seq)
        response = responses[len(calls) - 1]
        if isinstance(response, BaseException):
            raise response
        return response

    monkeypatch.setattr(crawler, "fetch_page", fake_fetch)
    monkeypatch.setattr(crawler.time, "sleep", lambda _seconds: None)
    result = crawler.crawl(
        incremental=True,
        last_crawl_date="2026-08-19",
        init_days=0,
        verify_ssl=False,
        request_interval=0,
    )
    return result, calls


def test_empty_page_after_three_day_coverage_is_partial_success(monkeypatch, tmp_path):
    responses = [
        _page(_item(1, "2026-09-06", 400)),
        _page(_item(2, "2026-09-05", 300)),
        _page(_item(3, "2026-09-04", 200)),
        _page(_item(4, "2026-09-03", 100)),
        {"status_code": 0, "data": {"list": []}},
    ]

    (total, dates, boundary, partial_reason), calls = _run_with_responses(
        monkeypatch, tmp_path, responses
    )

    assert total == 4
    assert dates == ["2026-09-03", "2026-09-04", "2026-09-05", "2026-09-06"]
    assert boundary == "2026-08-19"
    assert "空页窗口边界" in partial_reason
    assert calls == [0, 400, 300, 200, 100]


def test_parse_failure_after_three_day_coverage_is_partial_success(
    monkeypatch, tmp_path
):
    responses = [
        _page(_item(1, "2026-09-06", 400)),
        _page(_item(2, "2026-09-05", 300)),
        _page(_item(3, "2026-09-04", 200)),
        _page(_item(4, "2026-09-03", 100)),
        json.JSONDecodeError("bad json", "", 0),
    ]

    (total, dates, _boundary, partial_reason), _calls = _run_with_responses(
        monkeypatch, tmp_path, responses
    )

    assert total == 4
    assert max(dates) == "2026-09-06"
    assert "bad json" in partial_reason


def test_window_boundary_requires_three_days(monkeypatch, tmp_path):
    responses = [
        _page(_item(1, "2026-09-06", 200)),
        _page(_item(2, "2026-09-05", 100)),
        {"status_code": 0, "data": {"list": []}},
    ]

    with pytest.raises(RuntimeError, match="不足 3 天"):
        _run_with_responses(monkeypatch, tmp_path, responses)


def test_page_is_persisted_before_next_fetch_fails(monkeypatch, tmp_path):
    responses = [
        _page(_item(1, "2026-09-06", 100)),
        json.JSONDecodeError("bad json", "", 0),
    ]

    with pytest.raises(RuntimeError, match="请求失败"):
        _run_with_responses(monkeypatch, tmp_path, responses)

    daily = tmp_path / "ths_flash" / "2026-09-06.json"
    payload = json.loads(daily.read_text(encoding="utf-8"))
    assert payload["count"] == 1
    assert payload["items"][0]["id"] == 1


def test_main_advances_state_after_partial_success(monkeypatch, tmp_path):
    data_dir = tmp_path / "ths_flash"
    responses = [
        _page(_item(1, "2026-09-06", 400)),
        _page(_item(2, "2026-09-05", 300)),
        _page(_item(3, "2026-09-04", 200)),
        _page(_item(4, "2026-09-03", 100)),
        json.JSONDecodeError("window edge", "", 0),
    ]
    response_iter = iter(responses)

    monkeypatch.setattr(crawler, "_data_dir", lambda: str(data_dir))
    monkeypatch.setattr(
        crawler, "load_state", lambda: {"last_crawl_date": "2026-08-19"}
    )
    monkeypatch.setattr(
        crawler, "fetch_page", lambda *_args, **_kwargs: next(response_iter)
    )
    monkeypatch.setattr(crawler.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr("sys.argv", ["crawl_ths_flash.py", "--interval", "0"])
    monkeypatch.setattr("core.db.upsert_items", lambda *_args, **_kwargs: 1)

    assert crawler.main() == 0
    state = json.loads((data_dir / "state.json").read_text(encoding="utf-8"))
    assert state["last_crawl_date"] == "2026-09-06"
    assert "last_error" not in state
