"""SEC companyfacts refuses to run without a fair-access User-Agent."""

from __future__ import annotations

import pytest
from fastapi.responses import JSONResponse

from clients import us_sparse_fina as sparse
from routes import tushare_us_routes as us_routes


def test_sec_user_agent_reads_configured_value(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "ai-agent-platform fin-data ops@example.com")
    assert sparse.sec_user_agent() == "ai-agent-platform fin-data ops@example.com"
    assert sparse._headers()["User-Agent"] == "ai-agent-platform fin-data ops@example.com"
    assert sparse._headers()["Accept"] == "application/json"


@pytest.mark.parametrize("value", ["", "   ", "Mozilla/5.0"])
def test_sec_user_agent_rejects_unset_blank_and_email_less(monkeypatch, value):
    if value == "":
        monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    else:
        monkeypatch.setenv("SEC_USER_AGENT", value)
    with pytest.raises(sparse.SecUserAgentError, match="SEC_USER_AGENT"):
        sparse.sec_user_agent()


def test_yfinance_hit_does_not_need_sec_user_agent(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)

    def frames(symbol):
        return {
            "income": [{
                "end": "2025-12-31",
                "fields": {"Total Revenue": 10.0, "Net Income": 1.0},
            }],
        }

    def refuse(*args, **kwargs):
        raise AssertionError("SEC must not be called when yfinance has rows")

    monkeypatch.setattr(sparse, "_yf_frames", frames)
    monkeypatch.setattr(sparse.urllib.request, "urlopen", refuse)
    bundle = sparse._live_bundle("BRK.B", limit=3)
    assert bundle["indicator"][0]["operate_income"] == 10.0
    assert bundle["indicator"][0]["_source"] == sparse.YF_SOURCE


def test_sec_leg_fails_before_any_request_and_marks_error(tmp_path, monkeypatch):
    monkeypatch.setenv("US_SPARSE_FINA_DB", str(tmp_path / "us.sqlite"))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(sparse, "_yf_frames", lambda symbol: {})

    def refuse(*args, **kwargs):
        raise AssertionError("SEC request must not be sent without SEC_USER_AGENT")

    monkeypatch.setattr(sparse.urllib.request, "urlopen", refuse)
    sparse.clear_cache()
    with pytest.raises(sparse.SecUserAgentError, match="SEC_USER_AGENT"):
        sparse.refresh_sparse_fina("BRK.B")
    status = sparse.read_status("BRK.B")
    assert status["status"] == "error"
    assert "SEC_USER_AGENT" in status["error"]
    assert sparse.read_store("BRK.B") == {}


def test_read_path_also_raises_instead_of_empty_success(tmp_path, monkeypatch):
    monkeypatch.setenv("US_SPARSE_FINA_DB", str(tmp_path / "us.sqlite"))
    monkeypatch.setenv("US_SPARSE_FINA_LIVE", "1")
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(sparse, "_yf_frames", lambda symbol: {})
    monkeypatch.setattr(
        sparse.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no request")),
    )
    sparse.clear_cache()
    with pytest.raises(sparse.SecUserAgentError):
        sparse.bundle_for("BRK.B", refresh=False)
    assert sparse.read_status("BRK.B")["status"] == "error"


def test_sparse_route_returns_503_for_missing_user_agent(monkeypatch):
    def boom(*args, **kwargs):
        raise sparse.SecUserAgentError("SEC_USER_AGENT 未配置或未包含联系邮箱。")

    monkeypatch.setattr(sparse, "rows_for", boom)
    result = us_routes._sparse_us_fallback("BRK.B", "indicator", 3)
    assert isinstance(result, JSONResponse)
    assert result.status_code == 503
    assert b"SEC_USER_AGENT" in result.body


def test_sparse_route_still_swallows_unrelated_fetch_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise TimeoutError("upstream slow")

    monkeypatch.setattr(sparse, "rows_for", boom)
    assert us_routes._sparse_us_fallback("BRK.B", "indicator", 3) is None
