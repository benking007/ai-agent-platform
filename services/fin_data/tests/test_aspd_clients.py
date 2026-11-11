"""ASPD client 单元测试 — 用 monkeypatch 避免打真上游。

聚焦三个最容易回归的点：
  1. aspd_em_client: 网络异常 / HTTP 非 2xx / 非 JSON 都归一为 EmHttpError，
     并在 health 上正确上报
  2. aspd_mootdx_client._with_client: idle 重建 + TCP 异常重连重试一次
  3. aspd_health / aspd_pdf_cache 基础状态
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests

# 确保能导入项目根模块
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ─── aspd_em_client ──────────────────────────────────────────────────────────


def test_common_normalize_code_aliases():
    """ASPD 入口应兼容常见 code/symbol/ts_code/orgId 写法。"""
    from aspd_routes._common import normalize_code, split_codes

    assert normalize_code("000001") == "000001"
    assert normalize_code("sz000001") == "000001"
    assert normalize_code("000001.SZ") == "000001"
    assert normalize_code("0.000001") == "000001"
    assert normalize_code("gssz000001") == "000001"
    assert normalize_code("bad") is None

    codes, bad = split_codes("sh600519,000001.SZ,bad")
    assert codes == ["600519", "000001"]
    assert bad == ["bad"]


def _reset_em_health():
    """每个测试前清空 health 状态，避免互相干扰。"""
    from clients import aspd_health
    aspd_health._snapshots.clear()


def test_em_get_json_network_error_to_em_http_error(monkeypatch):
    """socket 层异常应被归一为 EmHttpError(status_code=None) + health record_fail。"""
    from clients import aspd_em_client
    from clients import aspd_health
    _reset_em_health()

    def fail_get(*a, **kw):
        raise requests.exceptions.ConnectionError("simulated TCP drop")

    monkeypatch.setattr(aspd_em_client._SESSION, "get", fail_get)
    # 防真的睡 1 秒节流
    monkeypatch.setattr(aspd_em_client, "EM_MIN_INTERVAL", 0.0)

    with pytest.raises(aspd_em_client.EmHttpError) as exc_info:
        aspd_em_client.em_get_json("https://push2.eastmoney.com/api/foo")
    assert exc_info.value.status_code is None
    assert "TCP drop" in str(exc_info.value)

    snap = aspd_health.snapshot()
    assert "eastmoney.push2" in snap
    assert snap["eastmoney.push2"]["status"] == "fail"


def test_em_get_json_http_500_to_em_http_error(monkeypatch):
    """HTTP 非 2xx 应包成 EmHttpError(status_code=502)。"""
    from clients import aspd_em_client
    from clients import aspd_health
    _reset_em_health()

    fake = MagicMock(status_code=502, text="<html>502 Bad Gateway</html>")
    monkeypatch.setattr(aspd_em_client._SESSION, "get", lambda *a, **kw: fake)
    monkeypatch.setattr(aspd_em_client, "EM_MIN_INTERVAL", 0.0)

    with pytest.raises(aspd_em_client.EmHttpError) as exc_info:
        aspd_em_client.em_get_json("https://reportapi.eastmoney.com/report/list")
    assert exc_info.value.status_code == 502

    snap = aspd_health.snapshot()
    assert snap["eastmoney.reportapi"]["status"] == "fail"
    assert snap["eastmoney.reportapi"]["last_status_code"] == 502


def test_em_get_json_success_records_ok(monkeypatch):
    """200 + 合法 JSON 应返回 dict 且 health record_ok。"""
    from clients import aspd_em_client
    from clients import aspd_health
    _reset_em_health()

    fake = MagicMock(status_code=200, text='{"data": "ok"}')
    fake.json.return_value = {"data": "ok"}
    monkeypatch.setattr(aspd_em_client._SESSION, "get", lambda *a, **kw: fake)
    monkeypatch.setattr(aspd_em_client, "EM_MIN_INTERVAL", 0.0)

    data = aspd_em_client.em_get_json(
        "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
    )
    assert data == {"data": "ok"}

    snap = aspd_health.snapshot()
    assert snap["eastmoney.news"]["status"] == "ok"
    assert snap["eastmoney.news"].get("latency_ms") is not None


def test_research_reports_accepts_symbol_alias(monkeypatch):
    """research/reports 的旧 symbol 参数不应再由 FastAPI 422 拦截。"""
    from aspd_routes.em import aspd_research_reports
    import aspd_routes.em as em_routes

    monkeypatch.setattr(
        em_routes,
        "em_get_json",
        lambda *a, **kw: {"data": [{"title": "ok"}], "TotalPage": 1},
    )

    resp = aspd_research_reports(symbol="000001", max_pages=1)
    assert resp["code"] == "000001"
    assert resp["total"] == 1


def test_moneyflow_daily120_quick_mode_skips_retry_and_tushare(monkeypatch):
    """Dossier quick mode must fail fast without consuming the Tushare fallback."""
    from aspd_routes import em as em_routes
    from clients.aspd_em_client import EmHttpError

    def fail_once(*_args, **kwargs):
        assert kwargs["timeout"] == em_routes._MF_QUICK_TIMEOUT
        raise EmHttpError("simulated timeout", url=em_routes.MONEYFLOW_DAILY_URL)

    monkeypatch.setattr(em_routes, "em_get_json", fail_once)
    monkeypatch.setattr(
        em_routes,
        "_retry_em_json",
        lambda *_args, **_kwargs: pytest.fail("quick mode must not retry"),
    )
    monkeypatch.setattr(
        em_routes,
        "_tushare_moneyflow_daily",
        lambda *_args, **_kwargs: pytest.fail("quick mode must not call Tushare"),
    )

    response = em_routes.aspd_moneyflow_daily120(code="000001", quick=True)
    body = json.loads(response.body)

    assert response.status_code == 503
    assert body["error"] == "upstream_unavailable"
    assert body["source"] == "eastmoney.push2his.fflow"


def test_moneyflow_daily120_default_mode_keeps_existing_fallback(monkeypatch):
    """The new quick option must not change behavior for existing callers."""
    from aspd_routes import em as em_routes
    from clients.aspd_em_client import EmHttpError

    def fail_with_retry(*_args, **_kwargs):
        raise EmHttpError("simulated failure", url=em_routes.MONEYFLOW_DAILY_URL)

    monkeypatch.setattr(
        em_routes,
        "_retry_em_json",
        fail_with_retry,
    )
    monkeypatch.setattr(
        em_routes,
        "_tushare_moneyflow_daily",
        lambda *_args, **_kwargs: [{"time": "2026-09-04", "main_net": 1.0}],
    )
    monkeypatch.setattr(
        em_routes,
        "em_get_json",
        lambda *_args, **_kwargs: pytest.fail("default mode must use retry helper"),
    )

    result = em_routes.aspd_moneyflow_daily120(code="000001", quick=False)

    assert result["fallback_source"] == "tushare"
    assert result["records"][0]["main_net"] == 1.0


# ─── aspd_mootdx_client._with_client ─────────────────────────────────────────


def _reset_mootdx_state():
    """清 mootdx client 单例 + last_used_at，方便每个测试自己控状态。"""
    from clients import aspd_mootdx_client
    aspd_mootdx_client._client = None
    aspd_mootdx_client._last_used_at = 0.0


def test_mootdx_with_client_idle_triggers_rebuild(monkeypatch):
    """超过 idle 阈值应让 _build_client 被再次调用。"""
    from clients import aspd_mootdx_client
    _reset_em_health()
    _reset_mootdx_state()

    build_calls = []

    def fake_build():
        m = MagicMock()
        build_calls.append(time.time())
        return m

    monkeypatch.setattr(aspd_mootdx_client, "_build_client", fake_build)
    monkeypatch.setattr(aspd_mootdx_client, "MOOTDX_IDLE_RESET_SEC", 0.1)

    # 第一次调用：建一个 client
    aspd_mootdx_client._with_client(lambda c: "ok1", "test_op1")
    assert len(build_calls) == 1

    # 模拟过了 idle 阈值
    aspd_mootdx_client._last_used_at = time.time() - 1.0

    aspd_mootdx_client._with_client(lambda c: "ok2", "test_op2")
    assert len(build_calls) == 2  # 重建一次


def test_mootdx_with_client_tcp_error_retries_once(monkeypatch):
    """第一次操作抛 TCP 类异常，应自动重建 + 重试一次成功。"""
    from clients import aspd_mootdx_client
    _reset_em_health()
    _reset_mootdx_state()

    build_count = {"n": 0}

    def fake_build():
        build_count["n"] += 1
        return MagicMock()

    monkeypatch.setattr(aspd_mootdx_client, "_build_client", fake_build)

    call_count = {"n": 0}

    def flaky_op(client):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise ConnectionResetError("simulated TCP reset")
        return "second_call_ok"

    result = aspd_mootdx_client._with_client(flaky_op, "test_flaky")
    assert result == "second_call_ok"
    assert call_count["n"] == 2  # 试了两次
    assert build_count["n"] == 2  # 初始 + 重建


def test_mootdx_with_client_non_tcp_error_does_not_retry(monkeypatch):
    """ValueError 这种业务异常不应触发重连，直接冒泡。"""
    from clients import aspd_mootdx_client
    _reset_em_health()
    _reset_mootdx_state()

    monkeypatch.setattr(aspd_mootdx_client, "_build_client", lambda: MagicMock())

    call_count = {"n": 0}

    def boom(client):
        call_count["n"] += 1
        raise ValueError("biz error, not TCP")

    with pytest.raises(ValueError, match="biz error"):
        aspd_mootdx_client._with_client(boom, "test_biz_err")
    assert call_count["n"] == 1  # 没重试


def test_mootdx_f10_filters_mootdx_fallback_dict(monkeypatch):
    """mootdx F10 name 未命中会返回全量 dict；客户端必须只保留真实分类文本。"""
    from clients import aspd_mootdx_client

    class FakeClient:
        def F10(self, symbol="", name=""):
            assert name == ""
            return {"最新提示": "latest text"}

    monkeypatch.setattr(aspd_mootdx_client, "_with_client", lambda op, name: op(FakeClient()))

    assert aspd_mootdx_client.f10("000001", None) == {"最新提示": "latest text"}
    with pytest.raises(aspd_mootdx_client.MootdxError, match="returned empty"):
        aspd_mootdx_client.f10("000001", ["公司概况"])


def test_f10_empty_catalog_does_not_repeat_per_category(monkeypatch):
    """目录和全文都是空的时候，不要再按 9 个分类各打一遍同一条目录请求。"""
    from clients import aspd_mootdx_client

    calls = []

    class FakeClient:
        def F10C(self, symbol=""):
            calls.append(("F10C", symbol))
            return []

        def F10(self, symbol="", name=""):
            calls.append(("F10", symbol, name))
            return None

    monkeypatch.setattr(aspd_mootdx_client, "_with_client", lambda op, name: op(FakeClient()))

    with pytest.raises(aspd_mootdx_client.MootdxError, match="该股不存在"):
        aspd_mootdx_client.f10("600519")

    assert calls == [("F10C", "600519"), ("F10", "600519", "")]
    assert aspd_mootdx_client.is_empty_f10_error(
        aspd_mootdx_client.MootdxError("f10 returned empty for 600519: 请求分类无内容 / 该股不存在")
    )
    assert not aspd_mootdx_client.is_empty_f10_error(
        aspd_mootdx_client.MootdxError("f10(600519) failed after reconnect: TimeoutError: timed out")
    )
    assert not aspd_mootdx_client.is_empty_f10_error(
        aspd_mootdx_client.MootdxError("TCP failed: timed out; 请求分类无内容 / 该股不存在")
    )


def test_f10_without_f10c_still_tries_categories(monkeypatch):
    """老客户端没有 F10C 时，全文失败后仍按分类兜底，不能把有正文的股票当成不存在。"""
    from clients import aspd_mootdx_client

    class FakeClient:
        def F10(self, symbol="", name=""):
            if name == "":
                raise AttributeError("no full dump")
            if name == "公司概况":
                return "白酒酿造"
            return None

    monkeypatch.setattr(aspd_mootdx_client, "_with_client", lambda op, name: op(FakeClient()))

    assert aspd_mootdx_client.f10("600519", ["公司概况", "最新提示"]) == {"公司概况": "白酒酿造"}


def test_quote_realtime_falls_back_to_tencent_when_mootdx_empty(monkeypatch):
    """mootdx quotes 空结果时应使用腾讯五档 fallback，而不是返回空 records。"""
    from clients import aspd_mootdx_client

    fallback = [{
        "source": "tencent.qt.gtimg.cn",
        "code": "000001",
        "price": 11.11,
        "bid1": 11.10,
        "ask1": 11.12,
    }]
    monkeypatch.setattr(
        aspd_mootdx_client,
        "_with_client",
        lambda op, name: pd.DataFrame(),
    )
    monkeypatch.setattr(aspd_mootdx_client, "_fetch_tencent_quote_rows", lambda codes: fallback)

    assert aspd_mootdx_client.quotes_realtime(["000001"]) == fallback


def test_empty_tencent_quote_is_data_not_found_not_503(monkeypatch):
    from aspd_routes import mootdx as mootdx_routes
    from clients.aspd_mootdx_client import MootdxError

    def empty(_codes):
        raise MootdxError("tencent quote returned empty")

    monkeypatch.setattr(mootdx_routes, "mootdx_quotes_realtime", empty)
    response = mootdx_routes.aspd_quote_realtime(codes="000001")
    body = json.loads(response.body)

    assert response.status_code == 404
    assert body["error"] == "data_not_found"
    assert body["fail_code"] == "data_not_found"
    assert "tencent quote returned empty" in body["message"]


def test_tcp_failure_with_empty_fallback_stays_upstream_unavailable(monkeypatch):
    from aspd_routes import mootdx as mootdx_routes
    from clients.aspd_mootdx_client import MootdxError

    def failed(_codes):
        raise MootdxError(
            "quotes TCP failed: TimeoutError: timed out; "
            "fallback failed: tencent quote returned empty"
        )

    monkeypatch.setattr(mootdx_routes, "mootdx_quotes_realtime", failed)
    response = mootdx_routes.aspd_quote_realtime(codes="000001")
    body = json.loads(response.body)

    assert response.status_code == 503
    assert body["error"] == "upstream_unavailable"
    assert "fail_code" not in body


def test_f10_missing_stock_is_data_not_found(monkeypatch):
    from aspd_routes import mootdx as mootdx_routes
    from clients.aspd_mootdx_client import MootdxError

    def missing(_code, _cats):
        raise MootdxError("f10 returned empty for 000001: 请求分类无内容 / 该股不存在")

    monkeypatch.setattr(mootdx_routes, "mootdx_f10", missing)
    response = mootdx_routes.aspd_f10(code="000001")
    body = json.loads(response.body)

    assert response.status_code == 404
    assert body["error"] == "data_not_found"
    assert body["fail_code"] == "data_not_found"
    assert "该股不存在" in body["message"]


# ─── aspd_health ─────────────────────────────────────────────────────────────


def test_health_record_and_snapshot():
    """record_ok/fail → snapshot 返回带 age_seconds 的字典。"""
    from clients import aspd_health
    _reset_em_health()

    aspd_health.record_ok("test.source.alpha", extra={"count": 42})
    aspd_health.record_fail("test.source.beta", error="boom", status_code=500)

    snap = aspd_health.snapshot()
    assert snap["test.source.alpha"]["status"] == "ok"
    assert snap["test.source.alpha"]["count"] == 42
    assert snap["test.source.alpha"]["age_seconds"] >= 0
    assert snap["test.source.beta"]["status"] == "fail"
    assert snap["test.source.beta"]["last_status_code"] == 500


# ─── aspd_pdf_cache ──────────────────────────────────────────────────────────


def test_pdf_lru_under_cap_returns_not_triggered(monkeypatch, tmp_path):
    """缓存未到 cap 时 lru_sweep_if_over 应返回 triggered=False，不派 thread。"""
    from clients import aspd_pdf_cache
    monkeypatch.setenv("ASPD_CACHE_ROOT", str(tmp_path))
    monkeypatch.setenv("ASPD_PDF_CACHE_MAX_MB", "1024")  # 1 GB cap, 空目录远低于
    # 重置可能被 module-load 时算的内部状态（cache_root 是 lazy）

    result = aspd_pdf_cache.lru_sweep_if_over()
    assert result["triggered"] is False
    assert result["reason"] == "under_cap"


def test_pdf_lru_concurrent_dispatch_blocked(monkeypatch, tmp_path):
    """已经有 sweep 在跑时第二次调用应直接返回 already_running。"""
    from clients import aspd_pdf_cache
    monkeypatch.setenv("ASPD_CACHE_ROOT", str(tmp_path))
    # 让 size 检查永远认为超 cap：mock _dir_size_bytes 返回 10 GB
    monkeypatch.setattr(aspd_pdf_cache, "_dir_size_bytes",
                        lambda root: 10 * 1024 * 1024 * 1024)

    sweep_event = threading.Event()
    release_event = threading.Event()

    def slow_sweep():
        sweep_event.set()
        # 等测试主动放行，避免依赖 sleep 时长
        release_event.wait(timeout=3.0)
        return {"removed": 0, "freed_mb": 0, "still_used_mb": 0}

    monkeypatch.setattr(aspd_pdf_cache, "_do_sweep", slow_sweep)

    # 第一次 dispatch — 派 thread + 拿锁
    r1 = aspd_pdf_cache.lru_sweep_if_over()
    assert r1["triggered"] is True, f"first dispatch should trigger, got {r1}"
    # 等后台线程真的拿到锁
    assert sweep_event.wait(timeout=2.0), "background sweep never started"

    try:
        # 第二次 dispatch — 应该看到锁已占
        r2 = aspd_pdf_cache.lru_sweep_if_over()
        assert r2["triggered"] is False, f"second dispatch should be blocked, got {r2}"
        assert r2["reason"] == "already_running"
    finally:
        release_event.set()  # 放行后台线程，避免 daemon 残留
