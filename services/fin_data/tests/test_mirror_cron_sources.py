"""The nightly mirror refresh leaves the A-share trio to ops_incremental_daily (D5)."""
import importlib

from data_mirror import _cron


def test_default_sources_exclude_the_a_share_trio():
    assert _cron._DEFAULT_SOURCES == ["hk_daily", "sw_sector_daily"]


def test_env_switch_restores_the_old_sources(monkeypatch):
    monkeypatch.setenv("FIN_DATA_MIRROR_CRON_SOURCES", "a_daily, a_daily_basic,adj_factor,hk_daily,bogus")
    try:
        assert importlib.reload(_cron)._DEFAULT_SOURCES == ["a_daily", "a_daily_basic", "adj_factor", "hk_daily"]
    finally:
        monkeypatch.delenv("FIN_DATA_MIRROR_CRON_SOURCES")
        importlib.reload(_cron)
