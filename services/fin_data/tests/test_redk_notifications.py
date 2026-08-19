from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from cron import cron_store
from strategies.redk import common, daily_stop_check, weekly_pick_and_buy


def test_build_buy_plan_requires_positive_intraday_change() -> None:
    candidate = {
        "code": "600001",
        "name": "测试股票",
        "budget": 2500.0,
        "half_position": False,
        "industry": "测试行业",
        "consecutive_red_days": 2,
    }

    positive = weekly_pick_and_buy.build_buy_plan(
        [candidate],
        {
            "600001": {
                "price": 10.0,
                "pct_chg": 1.2,
                "trade_time": "2026-08-12T10:30:00+08:00",
            }
        },
        Counter(),
    )
    assert len(positive) == 1
    assert positive[0]["buy_price"] == 10.0

    stats = Counter()
    non_positive = weekly_pick_and_buy.build_buy_plan(
        [candidate],
        {"600001": {"price": 10.0, "pct_chg": 0.0}},
        stats,
    )
    assert non_positive == []
    assert stats["not_positive_intraday"] == 1


def test_buy_markdown_contains_trade_details() -> None:
    markdown = weekly_pick_and_buy.render_buy_markdown(
        trade_date="2026-08-12",
        signal_date="2026-08-10",
        buy_plan=[
            {
                "code": "300001",
                "name": "测试创业板",
                "buy_price": 12.34,
                "quantity": 100,
                "buy_amount": 1234.0,
                "budget": 1250.0,
                "half_position": True,
                "industry": "测试行业",
            }
        ],
    )

    assert "300001" in markdown
    assert "买入价" in markdown
    assert "数量" in markdown
    assert "预算" in markdown
    assert "半仓" in markdown
    assert "测试行业" in markdown
    assert "2026-08-10" in markdown


def test_action_markdown_contains_remaining_position() -> None:
    markdown = daily_stop_check.render_action_markdown(
        {
            "position_id": 7,
            "code": "600001",
            "name": "测试股票",
            "action": "close_half",
            "latest_price": 11.0,
            "return_pct": 10.0,
            "remaining_quantity": 50,
            "reason": "止盈1",
        }
    )

    assert "止盈50%半仓" in markdown
    assert "11.00" in markdown
    assert "10.00%" in markdown
    assert "剩余持仓" in markdown
    assert "50" in markdown


def test_notification_state_is_idempotent(tmp_path, monkeypatch) -> None:
    state_path = tmp_path / "redk_push_state.json"
    monkeypatch.setattr(common, "PUSH_STATE_PATH", state_path)

    assert common.notification_sent("selection:2026-08-12") is False
    common.mark_notification_sent("selection:2026-08-12")
    assert common.notification_sent("selection:2026-08-12") is True


def test_dispatch_markdown_marks_only_successful_event(tmp_path, monkeypatch) -> None:
    state_path = tmp_path / "redk_push_state.json"
    report_dir = tmp_path / "reports"
    monkeypatch.setattr(common, "PUSH_STATE_PATH", state_path)
    monkeypatch.setattr(common, "REPORT_DIR", report_dir)
    monkeypatch.setattr(
        common,
        "DISPATCH_PATH",
        Path("/root/workspace/ai-agent-platform/agents/stock-tracker/scripts/dispatch.py"),
    )
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True}), stderr="")

    monkeypatch.setattr(common.subprocess, "run", fake_run)
    first = common.dispatch_markdown(
        "测试推送",
        "# 测试\n",
        event_key="event:1",
        report_name="event-1.md",
    )
    second = common.dispatch_markdown(
        "测试推送",
        "# 测试\n",
        event_key="event:1",
        report_name="event-1.md",
    )

    assert first["ok"] is True
    assert second["reason"] == "already_sent"
    assert len(calls) == 1
    assert (report_dir / "event-1.md").read_text(encoding="utf-8") == "# 测试\n"


def test_daily_run_dispatches_after_successful_tp1(monkeypatch) -> None:
    position = {
        "id": 7,
        "symbol": "600001",
        "stock_name": "测试股票",
        "buy_price": 10.0,
        "quantity": 100,
        "strategy_name": "redk-short-wave",
    }
    notifications: list[dict] = []

    monkeypatch.setattr(daily_stop_check, "refresh_positions", lambda dry_run: None)
    monkeypatch.setattr(daily_stop_check, "redk_open_positions", lambda: [position])
    monkeypatch.setattr(
        daily_stop_check,
        "fetch_realtime_quotes",
        lambda codes: {"600001": {"price": 11.0}},
    )
    monkeypatch.setattr(
        daily_stop_check,
        "close_position",
        lambda *args, **kwargs: {
            "ok": True,
            "partial_closed": True,
            "sell_quantity": 50,
            "remaining_quantity": 50,
        },
    )

    def fake_dispatch(title, content, **kwargs):
        notifications.append({"title": title, "content": content, **kwargs})
        return {"ok": True}

    monkeypatch.setattr(daily_stop_check, "dispatch_markdown", fake_dispatch)
    result = daily_stop_check.run(SimpleNamespace(base_url="", dry_run=False))

    assert result == 0
    assert len(notifications) == 1
    assert "止盈50%半仓" in notifications[0]["content"]
    assert "剩余持仓：50 股" in notifications[0]["content"]


def test_redk_cron_schedule_has_intraday_checks() -> None:
    # APScheduler 星期语义：0=周一。周三选股=2，周一~五=0-4，周五清仓=4。
    assert cron_store.BUILTIN_CRON_TASKS["redk_weekly_buy"]["cron_expr"] == "30 10 * * 2"
    assert cron_store.BUILTIN_CRON_TASKS["redk_daily_check"]["cron_expr"] == "0 10,11 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["redk_daily_check_pm"]["cron_expr"] == "30 13,14 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["redk_friday_close"]["cron_expr"] == "55 14 * * 4"
