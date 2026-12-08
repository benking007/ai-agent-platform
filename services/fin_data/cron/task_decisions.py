"""Which plane owns each collection task (docs/collection-task-architecture-review-20261110.md §8).

cron_store reads these sets to seed the builtin rows disabled on a fresh
database. Seeding never changes ``enabled`` on an existing row, so production
rows change only through scripts/apply_task_decisions.py.

Disabled builtins keep their SOURCE_COMMANDS entry: the event_* sync
definitions (legacy_crawl adapter) and run-now still call those commands.
"""
from __future__ import annotations

# D1: these source ids used to be refreshed by financial-collection.service.
# That unit is no longer in the repo. The ids stay here so a leftover
# cron_tasks row is still recognized, then deleted via REMOVED_SOURCES.
COLLECTOR_OWNED_BUILTINS = frozenset({
    "rt_a_stock_feed",
    "rt_index_feed",
    "rt_industry_feed",
    "rt_cls_concept_feed",
    "rt_stock_moneyflow",
    "rt_sz_etf_iopv",
    "eod_daily_screens",
    "eod_cb_and_tail_daily",
    "gov_margin_targets_esg",
    "text_news_rolling",
    "macro_economy_curves",
})
COLLECTOR_OWNED_PREFIXES = ("supp_", "mkt_")

# D4: master data and daily events run through the versioned sync definitions.
# The builtin must be stopped before its definition is activated.
SYNC_DEFINITION_OWNED_BUILTINS = {
    "a_stock_basic": "event_a_stock_basic",
    "hk_basic": "event_hk_basic",
    "etf_daily": "event_etf",
    "fina_event_daily": "event_fina",
    "hsgt_daily": "event_hsgt",
    "block_trade_daily": "event_block_trade",
    "rate_daily": "event_rate",
}

# D5: announcements have one source (ASPD).
SUPERSEDED_BUILTINS = {"tushare_announcements_daily": "aspd_announcements_daily"}

# D9: business data is kept. A retention period is a business decision, not a
# storage default, so the jobs that expire business rows by age are stopped.
RETENTION_RETIRED_BUILTINS = frozenset({"kaipanla_cleanup", "compat_diagnostics_prune"})

# These builtins only refreshed open_* tables. The commands are gone.
# apply_task_decisions.py --phase cleanup deletes leftover cron_tasks rows.
# This module does not run that script and does not touch a live database.
OPEN_PLATFORM_REMOVED_BUILTINS = frozenset({
    "rt_a_stock_feed",
    "rt_index_feed",
    "rt_industry_feed",
    "rt_cls_concept_feed",
    "rt_stock_moneyflow",
    "rt_sz_etf_iopv",
    "eod_market_cross_section",
    "eod_daily_screens",
    "eod_cb_and_tail_daily",
    "gov_margin_targets_esg",
    "text_news_rolling",
    "text_chain_and_proposals",
    "macro_economy_curves",
    "open_market_prune_daily",
    "ifund_extended_products",
})

# D5: the A-share daily trio has one writer, ops_incremental_daily. These
# definitions stay registered and disabled.
RETIRED_SYNC_DEFINITIONS = frozenset({
    "a_eod_bundle",
    "a_daily",
    "a_daily_basic",
    "adj_factor",
    "conditional_repair",
})

# Sources whose command is gone from the code. Their cron_tasks rows are deleted
# by scripts/apply_task_decisions.py --phase cleanup. Do not run that here.
def _open_catalog_source_ids() -> frozenset[str]:
    from open_products.market_snapshot_catalog import CATALOG as market
    from open_products.supplementary_catalog import CATALOG as supplementary

    return frozenset(item["source_id"] for item in (*supplementary, *market))


REMOVED_SOURCES = frozenset({
    "xtick_news",
    "xtick_limitboard",
    "xtick_emotion",
    "xtick_auction",
    "xtick_minute1m",
    "xtick_moneyflow",
    "xtick_amount",
    "xtick_fundamental",
    "red_k_pick",
    "stock_tracker_leader_pick",
}) | OPEN_PLATFORM_REMOVED_BUILTINS | _open_catalog_source_ids()

# Strategy and agent jobs now scheduled by cron/strategy_crontab.txt. Their
# cron_tasks rows are deleted once that crontab is installed on the host.
MIGRATED_STRATEGY_SOURCES = frozenset({
    "industry_leaders_daily",
    "industry_leaders_weekly",
    "paper_trade_daily_sell",
    "paper_trade_weekly_buy",
    "paper_trade_weekly_snapshot",
    "reversal_pick_v2",
    "stock_tracker_portfolio_view",
    "stock_tracker_morning_brief",
})


def is_collector_owned(source_id: str) -> bool:
    return source_id in COLLECTOR_OWNED_BUILTINS or source_id.startswith(COLLECTOR_OWNED_PREFIXES)


def disabled_builtin_reason(source_id: str) -> str | None:
    """Why a builtin source is seeded disabled, or None when it stays live."""
    if is_collector_owned(source_id):
        return "D1: scheduled by the independent collector"
    if source_id in SYNC_DEFINITION_OWNED_BUILTINS:
        return f"D4: scheduled by sync definition {SYNC_DEFINITION_OWNED_BUILTINS[source_id]}"
    if source_id in SUPERSEDED_BUILTINS:
        return f"D5: superseded by {SUPERSEDED_BUILTINS[source_id]}"
    if source_id in RETENTION_RETIRED_BUILTINS:
        return "D9: business data is kept; no age-based deletion"
    return None
