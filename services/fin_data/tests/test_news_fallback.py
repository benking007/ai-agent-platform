"""ths_flash 搜索源停滞时的服务端回退测试。"""

from datetime import datetime

from routes import api_routes


def test_ths_flash_search_falls_back_when_latest_index_is_stalled(monkeypatch):
    handlers = {
        "search": lambda _q, limit: [{"title": "旧黄金快讯", "date": "2020-01-01"}][
            :limit
        ],
        "get_latest": lambda limit: [{"title": "旧索引", "date": "2020-01-01"}][:limit],
    }
    monkeypatch.setattr(api_routes, "get_source_handlers", lambda _source: handlers)
    monkeypatch.setattr(
        api_routes,
        "_global_news_fallback",
        lambda keyword, limit: {
            "source": "/api/v1/aspd/news/global",
            "count": 1,
            "items": [
                {
                    "title": f"今日{keyword}快讯",
                    "date": datetime.now(api_routes.BEIJING_TZ).date().isoformat(),
                }
            ][:limit],
        },
    )

    result = api_routes.api_source_search("ths_flash", q="黄金", limit=10)

    assert result["source_stalled"] is True
    assert result["active_source"] == "/api/v1/aspd/news/global"
    assert result["fallback"]["ok"] is True
    assert result["items"][0]["title"] == "今日黄金快讯"


def test_ths_flash_search_keeps_primary_when_index_is_fresh(monkeypatch):
    today = datetime.now(api_routes.BEIJING_TZ).date().isoformat()
    handlers = {
        "search": lambda _q, limit: [{"title": "今日黄金快讯", "date": today}][:limit],
        "get_latest": lambda limit: [{"title": "今日索引", "date": today}][:limit],
    }
    monkeypatch.setattr(api_routes, "get_source_handlers", lambda _source: handlers)
    monkeypatch.setattr(
        api_routes,
        "_global_news_fallback",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("fresh source must not use fallback")
        ),
    )

    result = api_routes.api_source_search("ths_flash", q="黄金", limit=10)

    assert result["source_stalled"] is False
    assert result["active_source"] == "ths_flash"
    assert result["fallback"] == {"attempted": False}
