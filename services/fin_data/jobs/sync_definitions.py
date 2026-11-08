"""Versioned, database-persisted Phase 2a sync definitions.

The code registry is the reviewed source of truth for immutable definition
versions.  ``ops_sync_definitions`` persists those versions and, separately,
the operator-controlled activation state.  Seeding never enables a schedule.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from core.db_connection import get_connection


@dataclass(frozen=True)
class SyncDefinition:
    key: str
    version: int
    dataset: str
    market: str
    cron_expr: str | None
    concurrency_key: str
    source_policy: dict[str, Any]
    watermark_spec: dict[str, Any]
    retry_policy: dict[str, Any]
    rate_limit: dict[str, Any]
    sla: dict[str, Any]
    params: dict[str, Any] = field(default_factory=dict)
    handler: str = "versioned_sync"


_WATERMARK = {
    "granularity": "dataset×market×instrument×source",
    "key_format": "{dataset}::{market}::{instrument}::{source}",
    "advance_when": "write_committed_and_integrity_passed",
    "empty_response": "never_advance",
}

_RETRY = {
    "max_attempts": 3,
    "backoff": "exponential",
    "retryable": ["rate_limit", "timeout", "connection"],
}

# us_daily 在北京时间 10:00 首次拉取上一美股交易日。空表，或覆盖率低于独立基线
# 的 95%（相对前一开市日跌超 20% 同样算失败），都走 upstream_empty 延迟重试。
# 水位只在覆盖率 PASS 且权益闭环 PASS 后推进。
# max_attempts 写入 ops_jobs.max_retry：worker 在 retry_count < max_retry 时重新入队。
# 7 表示首次失败后再每小时重试 7 次：10:00、11:00、12:00、13:00、14:00、15:00、16:00、17:00。
US_DAILY_EMPTY_RETRY_DELAY_SECONDS = 3600
US_DAILY_INCOMPLETE_RETRY_MAX_ATTEMPTS = 7
_US_DAILY_RETRY = {
    "max_attempts": US_DAILY_INCOMPLETE_RETRY_MAX_ATTEMPTS,
    "backoff": "fixed",
    "delay_seconds": US_DAILY_EMPTY_RETRY_DELAY_SECONDS,
    "retryable": ["rate_limit", "timeout", "connection", "upstream_empty"],
}


def _definition(
    key: str,
    dataset: str,
    market: str,
    cron_expr: str | None,
    concurrency_key: str,
    *,
    version: int = 1,
    adapter: str,
    api: Iterable[str],
    mirror: Iterable[str] = (),
    canonical: Iterable[str] = (),
    readiness: str = "ready",
    blocker: str | None = None,
    rate_per_min: int = 60,
    sla_minutes: int = 120,
    params: dict[str, Any] | None = None,
    retry_policy: dict[str, Any] | None = None,
) -> SyncDefinition:
    payload = {
        "adapter": adapter,
        "api": list(api),
        "write_targets": {
            "mirror": list(mirror),
            "canonical": list(canonical),
        },
        "readiness": readiness,
    }
    if blocker:
        payload["blocker"] = blocker
    if params:
        payload.update(params)
    return SyncDefinition(
        key=key,
        version=version,
        dataset=dataset,
        market=market,
        cron_expr=cron_expr,
        concurrency_key=concurrency_key,
        source_policy={
            "primary": "tushare"
            if any("tushare" in x for x in api)
            else "existing_crawl",
            "fallback": [],
            "empty_is_failure": True,
            "lineage_required": True,
        },
        watermark_spec=dict(_WATERMARK),
        retry_policy=dict(retry_policy or _RETRY),
        rate_limit={"global_source_limiter": True, "per_minute": rate_per_min},
        sla={"finish_within_minutes": sla_minutes, "gap_count_max": 0},
        params=payload,
    )


# APScheduler in this repository treats 0 as Monday.  Every definition is
# seeded disabled/registered; activating one is a separate operator action.
SYNC_DEFINITIONS: tuple[SyncDefinition, ...] = (
    _definition(
        "a_eod_bundle",
        "a_daily+a_daily_basic+adj_factor",
        "A",
        "5 21 * * 0-4",
        "tushare:A:eod",
        adapter="legacy_mirror_refresh",
        api=("tushare.daily", "tushare.daily_basic", "tushare.adj_factor"),
        mirror=("mirror_a_daily", "mirror_a_daily_basic", "mirror_adj_factor"),
        canonical=("market_daily_kline", "market_daily_basic", "market_adj_factor"),
        rate_per_min=500,
        sla_minutes=45,
        params={"sources": ["a_daily", "a_daily_basic", "adj_factor"]},
    ),
    _definition(
        "a_daily",
        "a_daily",
        "A",
        None,
        "tushare:A:eod",
        adapter="bundle_component",
        api=("tushare.daily",),
        mirror=("mirror_a_daily",),
        canonical=("market_daily_kline",),
        params={"parent": "a_eod_bundle"},
    ),
    _definition(
        "a_daily_basic",
        "a_daily_basic",
        "A",
        None,
        "tushare:A:eod",
        adapter="bundle_component",
        api=("tushare.daily_basic",),
        mirror=("mirror_a_daily_basic",),
        canonical=("market_daily_basic",),
        params={"parent": "a_eod_bundle"},
    ),
    _definition(
        "adj_factor",
        "adj_factor",
        "A",
        None,
        "tushare:A:eod",
        adapter="bundle_component",
        api=("tushare.adj_factor",),
        mirror=("mirror_adj_factor",),
        canonical=("market_adj_factor",),
        params={"parent": "a_eod_bundle"},
    ),
    # 完整性不再把本次上游行数当成 expected。见 sync_runtime 港股分支：
    # hk_basic list_status=L，78% PASS、74% WARN、再低 FAIL。水位只在 PASS 推进。
    # 整批 hk_daily(trade_date=) 之后，对上市但缺 bar 的代码再按 ts_code 补一轮。
    # 夜间上限 240 只 / 720 秒，避免占住 sync_definition。更长的补抓用独立 CLI。
    # 间隔见 jobs/hk_daily_gap_fill.py。上面的 bps 阈值不变。
    # 夜间 240 只 / 720 秒不变。Tushare 为空才问备用源，vol>0 才补缺行。
    _definition(
        "hk_daily",
        "hk_daily",
        "HK",
        "20 20 * * 0-4",
        "tushare:HK:eod",
        adapter="legacy_mirror_refresh",
        api=("tushare.hk_daily",),
        mirror=("mirror_hk_daily",),
        canonical=("market_daily_kline",),
        rate_per_min=1,
        params={"sources": ["hk_daily"]},
    ),
    _definition(
        "fund_nav",
        "fund_nav",
        "CN_FUND",
        "35 21 * * 0-4",
        "tushare:CN_FUND:nav",
        adapter="registered_only",
        api=("tushare.fund_nav",),
        mirror=("mirror_fund_nav",),
        canonical=("fund_nav_daily",),
        readiness="blocked",
        blocker="fund_nav_daily canonical table is not present in production",
    ),
    _definition(
        "sw_sector",
        "sw_sector_daily",
        "SW",
        "45 21 * * 0-4",
        "tushare:SW:eod",
        adapter="registered_only",
        api=("tushare.sw_daily",),
        mirror=("mirror_sw_sector_daily",),
        canonical=("market_daily_kline",),
        readiness="blocked",
        blocker="SW instruments/canonical sink coverage is not ready",
    ),
    _definition(
        "us_daily",
        "us_daily",
        "US",
        # 周二至周六 10:00（Asia/Shanghai）。美东收盘约在次日 04:00（夏令时）或
        # 05:00（冬令时）。06:10 早于 us_daily 全市场入库，会拿到空表。
        # 10:00 仍早于下一美股交易日收盘，market_cutoff 指向的还是上一交易日。
        # 2026-10-08 在北京 10:00 只回到约 60% 行。不完整日由覆盖率门禁拦住，
        # 并按上面的 retry_policy 每小时重试到北京 17:00。本次不改钟点。
        # 可选的一行改点（不启用）：把下面 cron 改成 "0 16 * * 1-5"，
        # 即北京 16:00 再拉上一美股交易日。不改 event_us_basic（06:00）和 event_us_etf（06:20）。
        "0 10 * * 1-5",
        "market:US:eod",
        version=2,
        adapter="us_daily_incremental",
        api=("tushare.us_daily",),
        mirror=("mirror_us_daily",),
        canonical=("market_daily_kline",),
        # 按目标交易日分页拉全市场，每轮约 3 次请求。
        rate_per_min=60,
        sla_minutes=240,
        retry_policy=_US_DAILY_RETRY,
        params={"source": "tushare", "mode": "per_trade_date_paged"},
    ),
    _definition(
        "financial",
        "financial_statement+fina_indicator",
        "GLOBAL",
        "20 17 * * 0-4",
        "tushare:GLOBAL:financial",
        adapter="registered_only",
        api=(
            "tushare.income",
            "tushare.balancesheet",
            "tushare.cashflow",
            "tushare.fina_indicator",
        ),
        mirror=("mirror_*_fina_indicator",),
        canonical=("fundamental_financial_statement", "fundamental_fina_indicator"),
        readiness="blocked",
        blocker="daily statement command is currently absent from SOURCE_COMMANDS",
        rate_per_min=60,
        sla_minutes=240,
    ),
    _definition(
        "event_a_stock_basic",
        "a_stock_basic",
        "A",
        # 与 BUILTIN cron_tasks.a_stock_basic 同一时刻。seed 保持 enabled=0，
        # 真正在跑的是那条内置任务（不带 --backfill，不降级 core-only）。
        "10 16 * * 0-4",
        "crawl:a_stock_basic",
        adapter="legacy_crawl",
        api=("tushare.stock_basic",),
        mirror=("a_stock_basic",),
        canonical=("core_instruments",),
        params={
            "source_id": "a_stock_basic",
            "completion_probes": [{"table": "a_stock_basic", "date_column": "cached_at"}],
            "apply_master": "listed_snapshot_no_demote",
            "live_writer": "cron_tasks.a_stock_basic",
        },
    ),
    _definition(
        "event_hk_basic",
        "hk_basic",
        "HK",
        "20 16 * * *",
        "crawl:hk_basic",
        adapter="legacy_crawl",
        api=("tushare.hk_basic",),
        mirror=("hk_basic",),
        canonical=("core_instruments",),
        params={
            "source_id": "hk_basic",
            "completion_probes": [{"table": "hk_basic", "date_column": "cached_at"}],
            # 本定义 seed 后仍是 registered + enabled=0。真正在跑的是已有 cron_tasks。
            # 那条命令不带 --backfill，所以只做上市范围回写，不降级 core-only。
            "apply_master": "listed_snapshot_no_demote",
        },
    ),
    _definition(
        "event_hk_etf_index",
        "hk_etf_basic",
        "HK",
        # APScheduler 0=周一。0-4 = 周一到周五 16:45，晚于 16:20 的 hk_basic。
        # seed 不启用。命令读港交所 List of Securities，不调用 Tushare。
        # 指数探测仍是 crawl_hk_etf_index.py --backfill，不在这条命令里。
        "45 16 * * 0-4",
        "crawl:hk_etf_index",
        adapter="legacy_crawl",
        api=("hkex.list_of_securities",),
        mirror=("hk_etf_basic",),
        canonical=("core_instruments",),
        rate_per_min=60,
        sla_minutes=60,
        params={
            "source_id": "hk_etf_index",
            "mode": "hkex_list_of_securities",
            "category_map": "Exchange Traded Products + Exchange Traded Funds|Leveraged and Inverse",
            "index_probe": "manual crawl_hk_etf_index.py --backfill; not this command",
            "completion_probes": [
                {"table": "hk_etf_basic", "date_column": "cached_at"},
            ],
        },
    ),
    _definition(
        "event_us_basic",
        "us_basic",
        "US",
        # APScheduler 0=周一，1-5=周二到周六，与 us_daily 同一组交易日。
        # 06:00 先刷主数据。us_daily 在 10:00 拉上一交易日行情。seed 不启用。
        "0 6 * * 1-5",
        "crawl:us_basic",
        adapter="legacy_crawl",
        api=("tushare.us_basic",),
        mirror=("us_basic",),
        canonical=("core_instruments",),
        rate_per_min=60,
        sla_minutes=60,
        params={
            "source_id": "us_basic",
            "mode": "paginated_full",
            "venue_source": "tushare.us_daily_adj exchange=NAS|NYS|OTC; trade_date output column exchange (ARC→NYSEARCA)",
            "venue_gaps": "AMEX/BATS/IEX have no documented code; assigned only when the output column hits an existing alias. NYSEARCA is covered by ARC. Unmatched symbols stay unclassified",
            "completion_probes": [{"table": "us_basic", "date_column": "cached_at"}],
        },
    ),
    _definition(
        "event_us_etf",
        "us_etf_basic",
        "US",
        # 周二至周六 06:20，晚于 06:00 的 us_basic。单独命令，不并进 crawl_us_basic。
        # seed 不启用，也不进 BUILTIN_CRON_TASKS。
        "20 6 * * 1-5",
        "crawl:us_etf",
        adapter="legacy_crawl",
        api=("nasdaq.nasdaqlisted", "nasdaq.otherlisted"),
        mirror=("us_etf_basic",),
        canonical=("core_instruments",),
        rate_per_min=60,
        sla_minutes=60,
        params={
            "source_id": "us_etf",
            "mode": "nasdaq_trader_symbol_directory",
            "venue_map": "nasdaqlisted Q/G/S=NASDAQ; otherlisted A/N/P/Z/V; F/M unclassified",
            "reconcile": "only US etf rows previously accepted in us_etf_basic",
            "completion_probes": [{"table": "us_etf_basic", "date_column": "cached_at"}],
        },
    ),
    _definition(
        "event_etf",
        "etf_basic+etf_daily",
        "A",
        "35 16 * * 0-4",
        "crawl:etf_daily",
        adapter="legacy_crawl",
        api=("tushare.etf_basic", "tushare.fund_daily"),
        mirror=("etf_basic", "etf_daily"),
        canonical=("core_instruments",),
        params={
            "source_id": "etf_daily",
            "apply_master": "etf_upsert_no_demote",
            "satellite": "track_index/fund_type/unit stay on etf_basic",
            "completion_probes": [{"table": "etf_daily", "date_column": "trade_date"}],
        },
    ),
    _definition(
        "event_fina",
        "fina_event",
        "A",
        "25 17 * * 0-4",
        "crawl:fina_event_daily",
        adapter="legacy_crawl",
        api=("tushare.dividend", "tushare.repurchase", "tushare.share_float"),
        mirror=("fina_dividend", "fina_repurchase", "fina_share_float"),
        params={
            "source_id": "fina_event_daily",
            "completion_probes": [
                {"table": "fina_dividend", "date_column": "ann_date"},
                {"table": "fina_repurchase", "date_column": "ann_date"},
                {"table": "fina_share_float", "date_column": "ann_date"},
            ],
        },
    ),
    _definition(
        "event_hsgt",
        "hsgt",
        "A_HK",
        # 活调度是 cron_tasks.hsgt_daily（工作日 08:20，见 cron_store）。
        # 本版本保持 registered/disabled，不要启用，否则会和内置任务双跑。
        # 表达式仍是历史 17:30；真要启用必须先发新版本，不能靠改这一行。
        "30 17 * * 0-4",
        "crawl:hsgt_daily",
        adapter="legacy_crawl",
        api=("tushare.moneyflow_hsgt",),
        params={
            "source_id": "hsgt_daily",
            "completion_probes": [
                {"table": "flow_hsgt_flow", "date_column": "trade_date"}
            ],
        },
    ),
    _definition(
        "event_block_trade",
        "block_trade",
        "A",
        "40 17 * * 0-4",
        "crawl:block_trade_daily",
        adapter="legacy_crawl",
        api=("tushare.block_trade",),
        params={
            "source_id": "block_trade_daily",
            "completion_probes": [
                {"table": "flow_block_trade", "date_column": "trade_date"}
            ],
        },
    ),
    _definition(
        "event_rate",
        "rate",
        "CN",
        "45 17 * * 0-4",
        "crawl:rate_daily",
        adapter="legacy_crawl",
        api=("tushare.shibor", "tushare.lpr", "akshare.bond_yield"),
        params={
            "source_id": "rate_daily",
            "completion_probes": [
                {"table": "rate_shibor", "date_column": "date"},
                {"table": "rate_lpr", "date_column": "date"},
                {"table": "rate_yc", "date_column": "date"},
            ],
        },
    ),
    _definition(
        "conditional_repair",
        "daily_integrity_repair",
        "A",
        "10 22 * * 0-4",
        "repair:A:eod",
        adapter="conditional_repair",
        api=("local.integrity", "tushare.daily"),
        canonical=("market_daily_kline", "market_daily_basic", "market_adj_factor"),
        params={
            "datasets": ["a_daily", "a_daily_basic", "adj_factor"],
            "max_symbols": 100,
        },
    ),
    _definition(
        "quality_gate",
        "phase2a_quality_gate",
        "GLOBAL",
        "30 23 * * *",
        "quality:phase2a",
        adapter="quality_gate",
        api=("local.integrity", "local.ops_sync_runs"),
        canonical=("ops_quality_results", "ops_quality_alerts"),
        params={
            "datasets": [
                "a_daily",
                "a_daily_basic",
                "adj_factor",
                "hk_daily",
                "us_daily",
            ]
        },
    ),
)

DEFINITIONS_BY_KEY = {item.key: item for item in SYNC_DEFINITIONS}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _loads(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    return json.loads(value)


def definition_payload(item: SyncDefinition) -> dict[str, Any]:
    return asdict(item)


def validate_definition(item: SyncDefinition) -> list[str]:
    errors: list[str] = []
    if not item.key or item.version < 1:
        errors.append("definition key/version invalid")
    if not item.dataset or not item.market:
        errors.append("dataset/market required")
    if not item.concurrency_key:
        errors.append("concurrency_key required")
    if item.watermark_spec.get("granularity") != "dataset×market×instrument×source":
        errors.append("watermark granularity mismatch")
    if item.source_policy.get("empty_is_failure") is not True:
        errors.append("empty response must be failure")
    if item.cron_expr:
        try:
            from apscheduler.triggers.cron import CronTrigger

            CronTrigger.from_crontab(item.cron_expr, timezone="Asia/Shanghai")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"invalid cron: {exc}")
    return errors


_SQLITE_OPS_DDL = """
CREATE TABLE IF NOT EXISTS ops_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    scope TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    last_cursor TEXT,
    processed_key TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retry INTEGER NOT NULL DEFAULT 3,
    priority INTEGER NOT NULL DEFAULT 0,
    depends_on TEXT,
    cron_expr TEXT,
    params TEXT,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT,
    log TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON ops_jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_type_status ON ops_jobs(type, status);
CREATE TABLE IF NOT EXISTS ops_job_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    step_name TEXT NOT NULL,
    status TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    details TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE(job_id, step_name)
);
CREATE TABLE IF NOT EXISTS ops_job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    step_id INTEGER,
    level TEXT,
    message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_job_logs_job_id ON ops_job_logs(job_id);
CREATE TABLE IF NOT EXISTS ops_quality_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    name TEXT NOT NULL,
    check_type TEXT NOT NULL,
    rule TEXT,
    threshold TEXT,
    schedule TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    UNIQUE(scope, name)
);
CREATE TABLE IF NOT EXISTS ops_quality_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id INTEGER NOT NULL,
    run_at TEXT NOT NULL,
    scope TEXT,
    result TEXT NOT NULL,
    score REAL,
    details TEXT
);
CREATE INDEX IF NOT EXISTS idx_quality_results_check_run ON ops_quality_results(check_id, run_at);
CREATE TABLE IF NOT EXISTS ops_quality_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    result_id INTEGER NOT NULL,
    level TEXT,
    message TEXT,
    channel TEXT,
    sent_at TEXT,
    status TEXT
);
CREATE INDEX IF NOT EXISTS idx_quality_alerts_result_id ON ops_quality_alerts(result_id);
CREATE TABLE IF NOT EXISTS ops_sync_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    definition_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    dataset TEXT NOT NULL,
    market TEXT NOT NULL,
    handler TEXT NOT NULL,
    cron_expr TEXT,
    concurrency_key TEXT NOT NULL,
    source_policy TEXT NOT NULL,
    watermark_spec TEXT NOT NULL,
    retry_policy TEXT NOT NULL,
    rate_limit TEXT NOT NULL,
    sla TEXT NOT NULL,
    params TEXT NOT NULL,
    activation_state TEXT NOT NULL DEFAULT 'registered',
    enabled INTEGER NOT NULL DEFAULT 0,
    is_current INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(definition_key, version)
);
CREATE INDEX IF NOT EXISTS ix_sync_definition_active
    ON ops_sync_definitions(is_current, enabled, activation_state);
CREATE TABLE IF NOT EXISTS ops_sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL UNIQUE,
    definition_id INTEGER NOT NULL,
    definition_key TEXT NOT NULL,
    definition_version INTEGER NOT NULL,
    run_key TEXT NOT NULL,
    dataset TEXT NOT NULL,
    market TEXT NOT NULL,
    concurrency_key TEXT NOT NULL,
    trigger_kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    dry_run INTEGER NOT NULL DEFAULT 0,
    gap_count INTEGER NOT NULL DEFAULT 0,
    error_class TEXT,
    error_message TEXT,
    summary TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(definition_key, definition_version, run_key)
);
CREATE TABLE IF NOT EXISTS ops_job_leases (
    concurrency_key TEXT PRIMARY KEY,
    owner_token TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watermark (
    target TEXT NOT NULL,
    source TEXT NOT NULL,
    watermark_key TEXT NOT NULL,
    watermark_value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(target, source, watermark_key)
);
"""


def ensure_sqlite_ops_schema() -> None:
    """Create the Phase 2a/3 ops tables on the local SQLite database.

    Production MySQL already receives these tables from the checked-in
    migrations. SQLite development has no equivalent apply step, so the
    scheduler seed and job poller otherwise fail closed.
    """

    from core.db_config import is_mysql

    if is_mysql():
        return
    conn = get_connection()
    try:
        conn.executescript(_SQLITE_OPS_DDL)
        conn.commit()
    finally:
        conn.close()


def seed_sync_definitions() -> dict[str, int]:
    """Persist reviewed versions without changing activation/enabled flags."""
    from core.db_config import is_mysql

    ensure_sqlite_ops_schema()
    conn = get_connection()
    inserted = 0
    updated = 0
    upsert_sql = (
        "INSERT INTO `ops_sync_definitions` "
        "(`definition_key`,`version`,`dataset`,`market`,`handler`,`cron_expr`,"
        "`concurrency_key`,`source_policy`,`watermark_spec`,`retry_policy`,"
        "`rate_limit`,`sla`,`params`,`activation_state`,`enabled`,`is_current`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'registered',0,1) "
        + (
            "ON DUPLICATE KEY UPDATE `dataset`=VALUES(`dataset`),`market`=VALUES(`market`),"
            "`handler`=VALUES(`handler`),`cron_expr`=VALUES(`cron_expr`),"
            "`concurrency_key`=VALUES(`concurrency_key`),"
            "`source_policy`=VALUES(`source_policy`),`watermark_spec`=VALUES(`watermark_spec`),"
            "`retry_policy`=VALUES(`retry_policy`),`rate_limit`=VALUES(`rate_limit`),"
            "`sla`=VALUES(`sla`),`params`=VALUES(`params`),`is_current`=1"
            if is_mysql()
            else "ON CONFLICT(`definition_key`,`version`) DO UPDATE SET "
            "`dataset`=excluded.dataset,`market`=excluded.market,"
            "`handler`=excluded.handler,`cron_expr`=excluded.cron_expr,"
            "`concurrency_key`=excluded.concurrency_key,"
            "`source_policy`=excluded.source_policy,`watermark_spec`=excluded.watermark_spec,"
            "`retry_policy`=excluded.retry_policy,`rate_limit`=excluded.rate_limit,"
            "`sla`=excluded.sla,`params`=excluded.params,`is_current`=1"
        )
    )
    try:
        cur = conn.cursor()
        for item in SYNC_DEFINITIONS:
            errors = validate_definition(item)
            if errors:
                raise ValueError(f"invalid sync definition {item.key}: {errors}")
            cur.execute(
                upsert_sql,
                (
                    item.key,
                    item.version,
                    item.dataset,
                    item.market,
                    item.handler,
                    item.cron_expr,
                    item.concurrency_key,
                    _dumps(item.source_policy),
                    _dumps(item.watermark_spec),
                    _dumps(item.retry_policy),
                    _dumps(item.rate_limit),
                    _dumps(item.sla),
                    _dumps(item.params),
                ),
            )
            if int(cur.rowcount or 0) == 1:
                inserted += 1
            else:
                updated += 1
            cur.execute(
                "UPDATE `ops_sync_definitions` SET is_current=0 "
                "WHERE definition_key=%s AND version<>%s",
                (item.key, item.version),
            )
        conn.commit()
        return {
            "inserted": inserted,
            "updated": updated,
            "total": len(SYNC_DEFINITIONS),
        }
    finally:
        conn.close()


def _row(row: Any) -> dict[str, Any]:
    out = dict(row)
    for key in (
        "source_policy",
        "watermark_spec",
        "retry_policy",
        "rate_limit",
        "sla",
        "params",
    ):
        out[key] = _loads(out.get(key))
    for key in ("enabled", "is_current"):
        out[key] = bool(out.get(key))
    return out


def get_sync_definition(key: str, version: int | None = None) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        cur = conn.cursor()
        if version is None:
            cur.execute(
                "SELECT * FROM `ops_sync_definitions` "
                "WHERE definition_key=%s AND is_current=1 ORDER BY version DESC LIMIT 1",
                (key,),
            )
        else:
            cur.execute(
                "SELECT * FROM `ops_sync_definitions` WHERE definition_key=%s AND version=%s",
                (key, int(version)),
            )
        value = cur.fetchone()
        return _row(value) if value else None
    finally:
        conn.close()


def list_sync_definitions(*, active_only: bool = False) -> list[dict[str, Any]]:
    clause = (
        " WHERE is_current=1 AND enabled=1 AND activation_state='active'"
        if active_only
        else ""
    )
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM `ops_sync_definitions`"
            f"{clause} ORDER BY definition_key, version"
        )
        return [_row(value) for value in cur.fetchall()]
    finally:
        conn.close()
