"""token / 费用测算：DeepSeek v4 峰谷价目、缓存命中、价格未配置。"""

from __future__ import annotations

from datetime import datetime, timezone

from onepage import token_cost

# 北京时区固定时刻（与代码内置判定一致）
_BJ_OFFPEAK = datetime(2026, 8, 18, 8, 0, 0, tzinfo=timezone.utc)  # 北京 16:00 → 空闲
_BJ_PEAK = datetime(2026, 8, 18, 2, 0, 0, tzinfo=timezone.utc)  # 北京 10:00 → 高峰


def test_parse_usage_reads_openai_and_deepseek_cache_fields() -> None:
    parsed = token_cost.parse_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 200,
            "total_tokens": 1200,
            "prompt_cache_hit_tokens": 400,
        }
    )
    assert parsed == {"prompt": 1000, "completion": 200, "total": 1200, "cache_hit": 400}

    openai = token_cost.parse_usage(
        {
            "prompt_tokens": 80,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 30},
        }
    )
    assert openai["total"] == 100
    assert openai["cache_hit"] == 30


def test_peak_hour_boundaries() -> None:
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 0, 59, tzinfo=timezone.utc)) is False  # 北京 08:59
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 1, 0, tzinfo=timezone.utc)) is True  # 北京 09:00
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 2, 30, tzinfo=timezone.utc)) is True  # 北京 10:30
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 4, 0, tzinfo=timezone.utc)) is False  # 北京 12:00（高峰结束）
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 5, 59, tzinfo=timezone.utc)) is False  # 北京 13:59
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 6, 0, tzinfo=timezone.utc)) is True  # 北京 14:00
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 9, 59, tzinfo=timezone.utc)) is True  # 北京 17:59
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 10, 0, tzinfo=timezone.utc)) is False  # 北京 18:00（高峰结束）
    assert token_cost.is_peak_hour(datetime(2026, 8, 18, 16, 0, tzinfo=timezone.utc)) is False  # 北京 00:00


def test_v4_flash_offpeak_cost_uses_cache_hit_rate(monkeypatch) -> None:
    monkeypatch.setattr(token_cost, "is_peak_hour", lambda now=None: False)
    payload = token_cost.build_usage_payload(
        {
            "prompt_tokens": 1_000_000,
            "completion_tokens": 1_000_000,
            "prompt_cache_hit_tokens": 500_000,
        },
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com",
    )
    # 空闲：50万 miss*1.5 + 50万 hit*0.05 + 100万*4.5 = 0.75+0.025+4.5 = 5.275
    assert payload["tokens"] == {"prompt": 1_000_000, "completion": 1_000_000, "total": 2_000_000}
    assert payload["cost_cny"] == 5.275
    assert payload["model"] == "deepseek-v4-flash"
    assert "空闲时段" in payload["price_note"]
    assert "deepseek-v4-flash" in payload["price_note"]


def test_v4_peak_hour_is_double_offpeak(monkeypatch) -> None:
    usage = {
        "prompt_tokens": 1_000_000,
        "completion_tokens": 1_000_000,
        "prompt_cache_hit_tokens": 500_000,
    }
    monkeypatch.setattr(token_cost, "is_peak_hour", lambda now=None: False)
    offpeak = token_cost.build_usage_payload(usage, model="deepseek-v4-flash", base_url="https://api.deepseek.com")
    monkeypatch.setattr(token_cost, "is_peak_hour", lambda now=None: True)
    peak = token_cost.build_usage_payload(usage, model="deepseek-v4-flash", base_url="https://api.deepseek.com")
    # 高峰：50万 miss*3.0 + 50万 hit*0.10 + 100万*9.0 = 1.5+0.05+9 = 10.55
    assert peak["cost_cny"] == 10.55
    assert "高峰时段" in peak["price_note"]
    assert peak["cost_cny"] == round(offpeak["cost_cny"] * 2, 4)


def test_v4_pro_offpeak_cost(monkeypatch) -> None:
    monkeypatch.setattr(token_cost, "is_peak_hour", lambda now=None: False)
    payload = token_cost.build_usage_payload(
        {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000, "total_tokens": 2_000_000},
        model="deepseek-v4-pro",
        base_url="https://api.deepseek.com",
    )
    # 空闲：100万*4.5 + 100万*13.5 = 18.0
    assert payload["cost_cny"] == 18.0
    assert "deepseek-v4-pro" in payload["price_note"]


def test_canonical_deepseek_model_maps_v4_tiers() -> None:
    assert token_cost.canonical_deepseek_model("deepseek-v4-flash") == "deepseek-v4-flash"
    assert token_cost.canonical_deepseek_model("foo-v4-flash-0731") == "deepseek-v4-flash"
    assert token_cost.canonical_deepseek_model("DeepSeek-V4-Pro-0813") == "deepseek-v4-pro"
    assert token_cost.canonical_deepseek_model("deepseek-chat") is None  # 旧模型不在 v4 价目


def test_unknown_deepseek_model_is_unconfigured() -> None:
    payload = token_cost.build_usage_payload(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        model="deepseek-r1",
        base_url="https://api.deepseek.com",
    )
    assert payload["cost_cny"] is None
    assert "价格未配置" in payload["price_note"]


def test_non_deepseek_without_price_is_unconfigured(monkeypatch) -> None:
    monkeypatch.delenv("ONEPAGE_LLM_INPUT_PRICE_PER_MILLION", raising=False)
    monkeypatch.delenv("ONEPAGE_LLM_OUTPUT_PRICE_PER_MILLION", raising=False)
    payload = token_cost.build_usage_payload(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
    )
    assert payload["cost_cny"] is None
    assert payload["price_note"] == "价格未配置"


def test_custom_env_price_overrides(monkeypatch) -> None:
    monkeypatch.setenv("ONEPAGE_LLM_INPUT_PRICE_PER_MILLION", "1")
    monkeypatch.setenv("ONEPAGE_LLM_OUTPUT_PRICE_PER_MILLION", "2")
    payload = token_cost.build_usage_payload(
        {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000, "total_tokens": 2_000_000},
        model="any-model",
        base_url="https://example.com",
    )
    assert payload["cost_cny"] == 3.0
    assert "自定义单价" in payload["price_note"]


def test_mark_cache_hit_zeroes_cost_and_keeps_tokens() -> None:
    marked = token_cost.mark_cache_hit(
        {
            "tokens": {"prompt": 12, "completion": 3, "total": 15},
            "cost_cny": 0.0123,
            "model": "deepseek-v4-flash",
            "from_cache": False,
        }
    )
    assert marked["from_cache"] is True
    assert marked["tokens"]["total"] == 15
    assert marked["cost_cny"] == 0.0
    assert "缓存" in marked["price_note"]


def test_apply_usage_fallback_zeroes_cost() -> None:
    result: dict = {"source": "rule-fallback"}
    token_cost.apply_usage(
        result,
        {"tokens": {"prompt": 9, "completion": 1, "total": 10}, "model": "deepseek-v4-flash"},
        is_fallback=True,
    )
    assert result["tokens"]["total"] == 0
    assert result["cost_cny"] == 0.0
    assert "未计费" in result["price_note"]
    assert "total=10" in result["price_note"]
