"""Versioned Tushare backfill job handlers.

This module owns the orchestration layer for financial, adjustment-factor,
and daily-kline backfills.  ``jobs.handlers`` remains the compatibility facade.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from core.job_errors import RetryableJobError
from jobs.handler_utils import (
    _raise_retryable_report_failures,
    cooperative_sleep,
)
from jobs.job_manager import JobContext
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync import adj_factor_backfill, daily_kline_backfill
from sync import tushare_financial_backfill as financial_backfill


def _financial_codes(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        values = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        values = (raw,)
    return tuple(str(value).strip().upper() for value in values if str(value).strip())


def _financial_universe_hash(instruments: list[Any]) -> str:
    payload = [
        [item.instrument_id, item.market, item.upstream_code] for item in instruments
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _financial_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    cooperative_sleep(ctx, seconds, financial_backfill.BackfillControlYield)


def _finalize_financial_job(
    ctx: JobContext, *, run_id: str, succeeded: int, failed: int
) -> str:
    status = "failed" if failed > 0 else "done"
    ctx.step(
        "financial_backfill",
        status=status,
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded, "failed": failed},
    )
    if failed > 0:
        raise RuntimeError(
            f"financial backfill partial failure: failed={failed} succeeded={succeeded}"
        )
    return "done"


def tushare_financial_backfill(ctx: JobContext) -> str:
    """A/HK/US finance parent handler with resumable symbol micro-shards."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    financial_backfill.require_mysql_production("jobs.tushare_financial_backfill")

    requested_phase = str(params.get("phase") or "all").lower()
    if requested_phase == "all":
        phases = financial_backfill.PHASE_ORDER
    elif requested_phase in financial_backfill.PHASES:
        phases = (requested_phase,)
    else:
        raise ValueError(f"unknown financial phase: {requested_phase}")
    micro_shard_size = int(
        params.get("micro_shard_size")
        or financial_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    if micro_shard_size <= 0:
        raise ValueError("micro_shard_size must be positive")
    rate_per_min = float(
        params.get("rate_per_min")
        or financial_backfill.DEFAULT_FINANCE_RATE_PER_MIN
    )
    start_date = str(
        params.get("start")
        or params.get("start_date")
        or financial_backfill.DEFAULT_START
    )
    end_date = str(
        params.get("end")
        or params.get("end_date")
        or financial_backfill.DEFAULT_END
    )

    markets = {financial_backfill.PHASES[phase][0] for phase in phases}
    instruments_by_market: dict[str, list[Any]] = {}
    for market in sorted(markets):
        default_limit = None
        if mode == "dry-run":
            default_limit = 3
        elif mode == "pilot":
            default_limit = 3 if market == "A" else 20 if market == "HK" else 50
        limit = params.get(f"{market.lower()}_limit", default_limit)
        codes = _financial_codes(params.get(f"symbols_{market.lower()}"))
        if codes is None and mode == "dry-run":
            codes = financial_backfill.DRY_RUN_CODES[market]
        elif codes is None and mode == "pilot":
            codes = financial_backfill.PILOT_CODES[market]
        instruments_by_market[market] = financial_backfill.load_instruments(
            market=market,
            codes=codes,
            limit=int(limit) if limit is not None else None,
        )

    all_instruments = [
        instrument
        for market in sorted(instruments_by_market)
        for instrument in instruments_by_market[market]
    ]
    universe_hash = _financial_universe_hash(all_instruments)
    shards = list(
        financial_backfill.iter_phase_micro_shards(
            instruments_by_market,
            phases=phases,
            micro_shard_size=micro_shard_size,
        )
    )
    cursor = ctx.cursor() if isinstance(ctx.cursor(), dict) else {}
    if cursor.get("universe_hash") and cursor["universe_hash"] != universe_hash:
        raise RuntimeError("financial universe changed; refusing unsafe cursor resume")
    completed_phase = cursor.get("phase")
    completed_shard = int(cursor.get("shard_no", -1))
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    manifest_dir = Path(
        str(
            params.get("manifest_dir")
            or "/root/.fin-data/tushare-financial-manifests"
        )
    )
    writers: dict[str, Any] = {}
    endpoint_rate_per_min = float(
        params.get("endpoint_rate_per_min")
        or financial_backfill.DEFAULT_ENDPOINT_RATE_PER_MIN
    )
    endpoint_names = tuple(
        endpoint for phase in phases for endpoint in financial_backfill.PHASES[phase][1]
    )
    endpoint_limiters = financial_backfill.build_endpoint_limiters(
        endpoint_names,
        global_rate_per_min=rate_per_min,
        endpoint_rate_per_min=endpoint_rate_per_min,
        sleep=lambda seconds: _financial_cooperative_sleep(ctx, seconds),
    )
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    succeeded = int(cursor.get("succeeded") or 0)
    failed = int(cursor.get("failed") or 0)

    ctx.step("financial_backfill", status="running", progress=0)
    ctx.log(
        f"financial backfill run={run_id} phases={list(phases)} "
        f"shards={len(shards)} micro={micro_shard_size} "
        f"global_rate={rate_per_min:.0f}/min endpoint_rate={endpoint_rate_per_min:.0f}/min "
        f"universe_hash={universe_hash}"
    )
    for done_index, shard in enumerate(shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        writer = None
        if mode != "dry-run":
            writer = writers.get(shard.phase)
            if writer is None:
                writer = financial_backfill.RepairManifestWriter(
                    manifest_dir / f"{run_id}.{shard.phase}.jsonl",
                    run_id=run_id,
                )
                writers[shard.phase] = writer
        shard_id = f"{shard.phase}-{shard.shard_no:05d}"
        report = financial_backfill.run_backfill(
            shard.instruments,
            start_date=start_date,
            end_date=end_date,
            dry_run=mode == "dry-run",
            rate_per_min=rate_per_min,
            replay=bool(params.get("idempotency_replay")),
            endpoints=shard.endpoints,
            endpoint_limiters=endpoint_limiters,
            history_window_years=int(
                params.get("history_window_years")
                or financial_backfill.DEFAULT_HISTORY_WINDOW_YEARS
            ),
            resume=bool(params.get("resume", True)),
            canonical_only=bool(params.get("canonical_only", shard.market == "A")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or financial_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            manifest_writer=writer,
            shard_id=shard_id,
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        _raise_retryable_report_failures(report, f"financial shard {shard_id}")
        succeeded += int(report["watermarks_advanced"])
        failed += int(report["failure_count"])
        last_instrument_id = (
            shard.instruments[-1].instrument_id if shard.instruments else None
        )
        shard_cursor = {
            "run_id": run_id,
            "dataset": shard.phase,
            "phase": shard.phase,
            "market": shard.market,
            "universe_hash": universe_hash,
            "shard_no": shard.shard_no,
            "last_instrument_id": last_instrument_id,
            "succeeded": succeeded,
            "failed": failed,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(shards),
            cursor=shard_cursor,
            processed_key=shard_id,
        )
        ctx.log(
            f"shard={shard_id} instruments={len(shard.instruments)} "
            f"watermarks={report['watermarks_advanced']} "
            f"failures={report['failure_count']} "
            f"rate_events={len(report['rate_limit_events'])}"
        )
    return _finalize_financial_job(
        ctx,
        run_id=run_id,
        succeeded=succeeded,
        failed=failed,
    )


def _adj_factor_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    cooperative_sleep(ctx, seconds, adj_factor_backfill.BackfillControlYield)


def tushare_adj_factor_backfill(ctx: JobContext) -> str:
    """Resumable A/HK/US adjustment-factor backfill handler."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    adj_factor_backfill.require_mysql_production("jobs.tushare_adj_factor_backfill")

    requested_phase = str(params.get("phase") or "all").lower()
    phases = (
        adj_factor_backfill.PHASE_ORDER
        if requested_phase == "all"
        else (requested_phase,)
    )
    if any(phase not in adj_factor_backfill.PHASES for phase in phases):
        raise ValueError(f"unknown adjustment-factor phase: {requested_phase}")
    raw_markets = params.get("markets")
    if raw_markets is None:
        markets = tuple(
            market for phase in phases for market in adj_factor_backfill.PHASES[phase]
        )
    else:
        markets = _financial_codes(raw_markets) or ()
    start_date = str(
        params.get("start")
        or params.get("start_date")
        or adj_factor_backfill.DEFAULT_START
    )
    end_date = str(
        params.get("end")
        or params.get("end_date")
        or adj_factor_backfill.DEFAULT_END
    )
    micro_shard_size = int(
        params.get("micro_shard_size") or adj_factor_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    date_shard_size = int(
        params.get("date_shard_size") or adj_factor_backfill.DEFAULT_DATE_SHARD_SIZE
    )
    rate_per_min = float(
        params.get("rate_per_min") or adj_factor_backfill.DEFAULT_RATE_PER_MIN
    )
    codes_by_market = {
        market: _financial_codes(params.get(f"symbols_{market.lower()}"))
        for market in adj_factor_backfill.ALL_MARKETS
    }
    limits_by_market = {
        market: (
            int(params[f"{market.lower()}_limit"])
            if params.get(f"{market.lower()}_limit") is not None
            else None
        )
        for market in adj_factor_backfill.ALL_MARKETS
    }
    limiter = GlobalAdaptiveLimiter(
        rate_per_min=rate_per_min,
        sleep=lambda seconds: _adj_factor_cooperative_sleep(ctx, seconds),
    )
    try:
        prepared = adj_factor_backfill.prepare_run(
            mode=mode,
            phases=phases,
            markets=markets,
            start_date=start_date,
            end_date=end_date,
            micro_shard_size=micro_shard_size,
            date_shard_size=date_shard_size,
            codes_by_market=codes_by_market,
            limits_by_market=limits_by_market,
            limiter=limiter,
        )
    except adj_factor_backfill.BackfillControlYield as exc:
        return exc.status

    cursor_value = ctx.cursor()
    cursor = cursor_value if isinstance(cursor_value, dict) else {}
    if (
        cursor.get("universe_hash")
        and cursor["universe_hash"] != prepared.universe_hash
    ):
        raise RuntimeError("adj-factor universe changed; refusing unsafe cursor resume")
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase = cursor.get("phase")
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    completed_shard = int(cursor.get("shard_no", -1))
    succeeded = int(cursor.get("succeeded") or 0)
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    ctx.step("adj_factor_backfill", status="running", progress=0)
    ctx.log(
        f"adj-factor backfill run={run_id} mode={mode} phases={list(phases)} "
        f"shards={len(prepared.shards)} micro={micro_shard_size} "
        f"date_shard={date_shard_size} rate={rate_per_min:.0f}/min "
        f"effective_end={dict(prepared.effective_end_by_market)} "
        f"universe_hash={prepared.universe_hash}"
    )
    for done_index, shard in enumerate(prepared.shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        report = adj_factor_backfill.run_prepared_shard(
            prepared,
            shard,
            mode=mode,
            start_date=start_date,
            limiter=limiter,
            replay=bool(params.get("idempotency_replay")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or adj_factor_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        if report["failure_count"]:
            ctx.log(
                f"shard={shard.shard_id} failed without cursor advance: "
                f"{json.dumps(report['failures'], ensure_ascii=False)}",
                level="ERROR",
            )
            _raise_retryable_report_failures(
                report, f"adj-factor shard {shard.shard_id}"
            )
            raise RuntimeError(
                f"adj-factor shard {shard.shard_id} has "
                f"{report['failure_count']} failure(s)"
            )
        succeeded += int(report["watermarks_advanced"])
        shard_cursor = {
            "run_id": run_id,
            "dataset": "adj_factor",
            "phase": shard.phase,
            "market": ",".join(shard.markets),
            "universe_hash": prepared.universe_hash,
            "shard_no": shard.shard_no,
            "succeeded": succeeded,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(prepared.shards),
            cursor=shard_cursor,
            processed_key=shard.shard_id,
        )
        ctx.log(
            f"shard={shard.shard_id} calls={report['api_calls']} "
            f"canonical={report['canonical_upserts']} "
            f"mirror={report['mirror_upserts']} "
            f"watermarks={report['watermarks_advanced']}"
        )
    ctx.step(
        "adj_factor_backfill",
        status="done",
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded},
    )
    return "done"


def _daily_kline_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    cooperative_sleep(ctx, seconds, daily_kline_backfill.BackfillControlYield)


def tushare_daily_kline_backfill(ctx: JobContext) -> str:
    """Resumable, Tushare-only HK/US canonical daily-kline backfill."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    daily_kline_backfill.require_mysql_production(
        "jobs.tushare_daily_kline_backfill"
    )

    requested_phase = str(params.get("phase") or "all").lower()
    phases = (
        daily_kline_backfill.PHASE_ORDER
        if requested_phase == "all"
        else (requested_phase,)
    )
    if any(phase not in daily_kline_backfill.PHASE_ORDER for phase in phases):
        raise ValueError(f"unknown daily-kline phase: {requested_phase}")
    start_date = str(
        params.get("start")
        or params.get("start_date")
        or daily_kline_backfill.DEFAULT_START
    )
    end_date = str(
        params.get("end")
        or params.get("end_date")
        or daily_kline_backfill.DEFAULT_END
    )
    micro_shard_size = int(
        params.get("micro_shard_size")
        or daily_kline_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    date_shard_size = int(
        params.get("date_shard_size")
        or daily_kline_backfill.DEFAULT_DATE_SHARD_SIZE
    )
    rate_per_min = float(
        params.get("rate_per_min") or daily_kline_backfill.DEFAULT_RATE_PER_MIN
    )
    us_limit = int(params["us_limit"]) if params.get("us_limit") is not None else None
    limiter = GlobalAdaptiveLimiter(
        rate_per_min=rate_per_min,
        sleep=lambda seconds: _daily_kline_cooperative_sleep(ctx, seconds),
    )
    try:
        prepared = daily_kline_backfill.prepare_run(
            mode=mode,
            phases=phases,
            start_date=start_date,
            end_date=end_date,
            micro_shard_size=micro_shard_size,
            date_shard_size=date_shard_size,
            us_codes=_financial_codes(params.get("symbols_us")),
            us_limit=us_limit,
            limiter=limiter,
        )
    except daily_kline_backfill.BackfillControlYield as exc:
        return exc.status

    cursor_value = ctx.cursor()
    cursor = cursor_value if isinstance(cursor_value, dict) else {}
    if (
        cursor.get("universe_hash")
        and cursor["universe_hash"] != prepared.universe_hash
    ):
        raise RuntimeError(
            "daily-kline universe changed; refusing unsafe cursor resume"
        )
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase = cursor.get("phase")
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    completed_shard = int(cursor.get("shard_no", -1))
    succeeded = int(cursor.get("succeeded") or 0)
    failed = int(cursor.get("failed") or 0)
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    ctx.step("daily_kline_backfill", status="running", progress=0)
    ctx.log(
        f"daily-kline backfill run={run_id} mode={mode} phases={list(phases)} "
        f"source=tushare_only shards={len(prepared.shards)} micro={micro_shard_size} "
        f"date_shard={date_shard_size} rate={rate_per_min:.0f}/min "
        f"effective_end={dict(prepared.effective_end_by_market)} "
        f"universe_hash={prepared.universe_hash}"
    )
    for done_index, shard in enumerate(prepared.shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        report = daily_kline_backfill.run_prepared_shard(
            prepared,
            shard,
            mode=mode,
            start_date=start_date,
            limiter=limiter,
            replay=bool(params.get("idempotency_replay")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or daily_kline_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        if report["retryable_failure_count"]:
            ctx.log(
                f"shard={shard.shard_id} failed without cursor advance: "
                f"{json.dumps(report['failures'], ensure_ascii=False)}",
                level="ERROR",
            )
            raise RetryableJobError(
                f"daily-kline shard {shard.shard_id} has "
                f"{report['retryable_failure_count']} retryable failure(s)"
            )
        succeeded += int(report["watermarks_advanced"])
        failed += int(report["failure_count"])
        shard_cursor = {
            "run_id": run_id,
            "dataset": "daily_kline",
            "phase": shard.phase,
            "market": shard.market,
            "universe_hash": prepared.universe_hash,
            "shard_no": shard.shard_no,
            "succeeded": succeeded,
            "failed": failed,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(prepared.shards),
            cursor=shard_cursor,
            processed_key=shard.shard_id,
        )
        ctx.log(
            f"shard={shard.shard_id} calls={report['api_calls']} "
            f"canonical={report['canonical_upserts']} "
            f"mirror={report['mirror_upserts']} "
            f"watermarks={report['watermarks_advanced']} "
            f"permanent_unsupported={report['permanent_unsupported']}"
        )
    ctx.step(
        "daily_kline_backfill",
        status="done",
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded, "failed": failed},
    )
    return "done"
