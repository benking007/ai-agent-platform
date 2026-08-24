"""快照回写 / 探针分档 / 实时超时（不连库、不打服务）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from composite_routes.a_share_market_dashboard import _should_write_snapshot
from routes.realtime_routes import _REALTIME_TIMEOUT, _REALTIME_TIMEOUTS, _timeout_for
from strategies.health_probe import filter_endpoints_by_tier, is_safe_tier_path


def test_should_write_snapshot_three_gates():
    assert _should_write_snapshot(True, False, False) is True
    assert _should_write_snapshot(True, True, False) is False
    assert _should_write_snapshot(True, False, True) is False
    assert _should_write_snapshot(False, False, False) is False


def test_health_probe_safe_tier_skips_a_share_composite():
    assert is_safe_tier_path("/api/v1/sources") is True
    assert is_safe_tier_path("/api/v1/aspd/health") is True
    assert is_safe_tier_path("/api/v1/composite/a-share-overview") is False
    assert is_safe_tier_path("/api/v1/composite/a-share-ai-daily-brief") is False
    assert is_safe_tier_path("/api/v1/tushare/stock/quote") is False
    eps = [
        {"path": "/api/v1/sources", "path_template": "/api/v1/sources"},
        {"path": "/api/v1/aspd/health", "path_template": "/api/v1/aspd/health"},
        {"path": "/api/v1/composite/a-share-overview", "path_template": "/api/v1/composite/a-share-overview"},
        {"path": "/api/v1/tushare/daily", "path_template": "/api/v1/tushare/daily"},
    ]
    safe = filter_endpoints_by_tier(eps, "safe")
    assert [e["path"] for e in safe] == ["/api/v1/sources", "/api/v1/aspd/health"]
    full = filter_endpoints_by_tier(eps, "full")
    assert len(full) == 4


def test_realtime_timeouts_per_endpoint():
    assert _REALTIME_TIMEOUTS["market-breadth"] == 45.0
    assert _REALTIME_TIMEOUTS["market-flow"] == 45.0
    assert _timeout_for("market-breadth") == 45.0
    assert _timeout_for("market-flow") == 45.0
    assert _timeout_for("quotes") == _REALTIME_TIMEOUT
    assert _timeout_for(None) == _REALTIME_TIMEOUT
