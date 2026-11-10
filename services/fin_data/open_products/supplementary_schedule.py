"""Run one supplementary catalog job. Public requests never call this module.

Tushare jobs read only FIN_DATA_TUSHARE_TOKEN_FILE. When that variable is unset,
the file is missing, or it has no single token, the process logs the reason and
exits EXIT_SKIPPED_CONFIG; the scheduler records skipped_config, not success.
A sweep that runs out of budget, or where more than PARTIAL_FAILURE_RATIO of the
scopes fail, exits EXIT_PARTIAL and is recorded as partial.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from datetime import date, timedelta
from pathlib import Path

from cron.exit_codes import EXIT_PARTIAL, EXIT_SKIPPED_CONFIG

from .supplementary_catalog import CATALOG

log = logging.getLogger("fin-data.supplementary-schedule")
JOBS = {item["job"]: item for item in CATALOG}
SWEEP_BUDGET_SECONDS = 3000
PARTIAL_FAILURE_RATIO = 0.1
_BENIGN = (
    "An unobserved upstream empty result is not a ready dataset",
    "No verified source facts",
    "No actual spot quote observation",
    "No verified question source",
)
_JOB_DIR = Path(__file__).parent / "jobs"


def load_token():
    """Return (token, None) or (None, reason). Never log the token."""
    path = os.environ.get("FIN_DATA_TUSHARE_TOKEN_FILE", "").strip()
    if not path:
        return None, "FIN_DATA_TUSHARE_TOKEN_FILE is not set"
    file = Path(path)
    if not file.is_file():
        return None, "FIN_DATA_TUSHARE_TOKEN_FILE does not exist"
    if not file.read_text(encoding="utf-8", errors="replace").strip():
        return None, "FIN_DATA_TUSHARE_TOKEN_FILE is empty"
    from .tushare_macro_cache import token_from_file
    try:
        return token_from_file(path), None
    except ValueError:
        return None, "FIN_DATA_TUSHARE_TOKEN_FILE does not contain exactly one token"


def refresh_order(items):
    """Refresh batches that already exist before filling scopes that have none.

    Soonest expiry goes first, so a run that cannot finish the universe keeps
    published batches inside their TTL.
    """
    return sorted(
        items,
        key=lambda item: (
            item.get("valid_until") is None,
            item.get("valid_until") or 0,
            str(item.get("code")),
        ),
    )


def ranked_codes(conn, product_id, codes):
    from . import supplementary_cache as cache
    if not codes:
        return []
    rows = cache._rows(
        conn,
        "SELECT scope_key, MAX(valid_until) AS valid_until FROM open_supplementary_batch "
        "WHERE product_id=%s GROUP BY scope_key",
        (product_id,),
    )
    known = {row["scope_key"]: row["valid_until"] for row in rows}
    ordered = refresh_order([{"code": code, "valid_until": known.get(code)} for code in codes])
    return [item["code"] for item in ordered]


def sweep(conn, product_id, codes, collect_one, *, budget_seconds, clock=time.time):
    started = clock()
    stats = {"ok": 0, "empty": 0, "failed": 0, "errors": [], "selected": len(codes), "unfinished": 0}
    ordered = ranked_codes(conn, product_id, codes)
    for index, code in enumerate(ordered):
        if clock() - started > budget_seconds:
            stats["unfinished"] = len(ordered) - index
            break
        try:
            collect_one(code)
            stats["ok"] += 1
        except Exception as exc:
            _rollback(conn)
            message = str(exc)
            if any(snippet in message for snippet in _BENIGN):
                stats["empty"] += 1
                continue
            stats["failed"] += 1
            if len(stats["errors"]) < 8:
                stats["errors"].append({"code": str(code), "error_type": type(exc).__name__})
    return stats


def _rollback(conn):
    rollback = getattr(conn, "rollback", None)
    if rollback is None:
        return
    try:
        rollback()
    except Exception:
        pass


def _window(days):
    end = date.today()
    start = end - timedelta(days=days)
    return {"beginDate": start.isoformat(), "endDate": end.isoformat()}


def _connect():
    from core.db_connection import get_connection
    from . import supplementary_cache as cache
    conn = get_connection()
    cache.initialize(conn)
    return conn


def _emit(status, **payload):
    body = {"status": status, **payload}
    text = json.dumps(body, ensure_ascii=False, default=str)
    print(text, flush=True)
    return text


def _finish_stats(job, stats):
    if stats["selected"] == 0:
        _emit("failed", job=job, reason="no governed instruments")
        return 1
    if stats["ok"] == 0 and stats["empty"] == 0 and stats["failed"] > 0:
        _emit("failed", job=job, **stats)
        return 1
    if is_partial(stats):
        _emit("partial", job=job, **stats)
        return EXIT_PARTIAL
    _emit("ok", job=job, **stats)
    return 0


def is_partial(stats):
    """Budget ran out before every scope, or too many scopes failed."""
    processed = stats["ok"] + stats["empty"] + stats["failed"]
    if stats.get("unfinished"):
        return True
    return processed > 0 and stats["failed"] / processed > PARTIAL_FAILURE_RATIO


def _codes(conn, where):
    from . import supplementary_cache as cache
    rows = cache._rows(conn, "SELECT code FROM core_instruments WHERE " + where + " ORDER BY code")
    return [row["code"] for row in rows]


def _equity(markets):
    listed = ",".join("'" + market + "'" for market in markets)
    return (
        "instrument_type='equity' AND is_index=0 AND governance_flag='active' "
        "AND currency='CNY' AND market IN (" + listed + ")"
    )


def _collect_number(conn, number, query, token):
    from . import supplementary_collectors as collectors
    return collectors.collect(conn, number, query, token)


def _run_remaining(names, token, query_extra=None):
    from .remaining_worker import collect
    conn = _connect()
    try:
        results = []
        for name in names:
            job = json.loads((_JOB_DIR / name).read_text(encoding="utf-8"))
            query = dict(job.get("query") or {})
            if query_extra:
                query.update(query_extra)
            job["query"] = query
            results.append(collect(conn, job, token))
        return results
    finally:
        conn.close()


def _session_days(today=None, count=6):
    """Completed weekdays before today. An open session has no full minute grid."""
    cursor = today or date.today()
    found = []
    while len(found) < count and (cursor - (today or date.today())).days > -21:
        cursor -= timedelta(days=1)
        if cursor.weekday() < 5:
            found.append(cursor.isoformat())
    return found


def execute(job, token, *, budget_seconds=SWEEP_BUDGET_SECONDS):
    if job == "esg":
        return _sweep_esg(budget_seconds)
    if job == "margin-targets":
        return _hk("targets")
    if job == "hk-names":
        return _hk("names")
    if job == "hk-transfers":
        return _hk("transfers")
    if job == "hk-shares":
        return _sweep_hk_shares(budget_seconds)
    if job == "sf-stock":
        return _one(190, _window(120), token)
    if job == "repo":
        return _one(191, _window(12), token)
    if job == "retail":
        return _remaining(("remaining-192.json",), token)
    if job == "cfets":
        # Empty dates default to 2020 and eventually exceed the ten-year guard.
        # Ten days still contains the latest fixing; older days are not invented.
        return _one(193, _window(10), "")
    if job == "fai":
        return _remaining(("remaining-194.json",), token)
    if job == "goods-trade":
        return _remaining(("remaining-195.json",), token)
    if job == "sf-flow":
        return _one(196, {**_window(120), "indCodes": ["150000075"]}, token)
    if job == "fiscal":
        return _remaining(("remaining-197.json",), token)
    if job == "real-estate":
        return _remaining(("remaining-198.json",), token)
    if job == "rmb-credit":
        return _remaining(("remaining-199.json",), token)
    if job == "dr":
        from .supplementary_mappings import DR
        return _one(200, {**_window(12), "indicatorCodes": sorted(DR)}, token)
    if job == "bpm6":
        return _remaining(("remaining-201.json",), token)
    if job == "employment":
        return _remaining(("remaining-205.json",), token)
    if job == "etf-flow":
        return _sweep_funds(budget_seconds)
    if job == "equity-pe":
        return _remaining(("remaining-210.json",), token, _window(20))
    if job == "tic":
        return _remaining(("remaining-211.json",), token)
    if job == "bis":
        return _remaining(("remaining-212-CA.json", "remaining-212-SE.json"), token)
    if job == "wsts":
        return _remaining(("remaining-213.json",), token)
    if job == "bundesbank":
        return _remaining(("remaining-214.json",), token)
    if job == "eia-crude":
        return _remaining(("remaining-215.json",), token)
    if job == "eia-steo":
        return _remaining(("remaining-216.json",), token)
    if job == "eia-refinery":
        return _eia(218, 40, token)
    if job == "eia-stocks":
        return _eia(219, 40, token)
    if job == "wti":
        return _eia(220, 14, token)
    if job == "consultations":
        return _sweep_stocks(221, ("SH", "SZ"), lambda code: {**_window(14), "stockCode": code}, token, budget_seconds)
    if job == "sec-basic":
        return _sweep_stocks(276, ("SH", "SZ", "BJ"), lambda code: {"stockCodes": [code]}, "", budget_seconds)
    if job == "industry":
        return _one(277, {"industryCode": "110000"}, token)
    if job == "main-products":
        return _sweep_stocks(281, ("SH", "SZ", "BJ"), lambda code: {**_window(400), "stockCodes": [code]}, token, budget_seconds)
    if job == "fut-mins":
        return _sweep_minutes(token, budget_seconds)
    if job == "shfe-wsr":
        from .supplementary_mappings import METALS
        return _sweep_fixed(287, sorted(METALS), lambda code: {**_window(12), "futureCode": code}, token, budget_seconds)
    if job == "lme":
        return _lme()
    if job == "cb-basic":
        return _sweep_bonds(token, budget_seconds)
    if job == "spot-fx":
        from .supplementary_collectors import FX
        return _sweep_fixed(299, sorted(FX), lambda code: {**_window(14), "spotCode": code}, token, budget_seconds)
    raise ValueError("Unknown supplementary schedule job")


def _one(number, query, token):
    conn = _connect()
    try:
        result = _collect_number(conn, number, query, token)
    finally:
        conn.close()
    _emit("ok", job=number, rows=_row_count(result))
    return 0


def _row_count(result):
    if isinstance(result, list):
        return sum(int(item.get("rows") or 0) for item in result if isinstance(item, dict))
    quality = (result or {}).get("quality") or {}
    return quality.get("row_count")


def _remaining(names, token, query_extra=None):
    result = _run_remaining(names, token, query_extra)
    _emit("ok", job=names[0], rows=_row_count(result))
    return 0


def _eia(number, days, token):
    from .supplementary_eia import SERIES
    query = {**_window(days), "indicatorCodes": sorted(SERIES[number])}
    return _one(number, query, token)


def _hk(kind, **kwargs):
    import httpx
    from .hk_margin_worker import collect
    conn = _connect()
    try:
        with httpx.Client() as client:
            result = collect(conn, kind, client, **kwargs)
    finally:
        conn.close()
    _emit("ok", job=kind, rows=_row_count(result))
    return 0


def _lme():
    from .lme_native import collect
    conn = _connect()
    try:
        result = collect(conn)
    finally:
        conn.close()
    _emit("ok", job="lme", rows=_row_count(result))
    return 0


def _sweep_esg(budget_seconds):
    import httpx
    from .stock_signals_worker import collect_esg
    conn = _connect()
    try:
        codes = _codes(conn, _equity(("SH", "SZ", "BJ")))
        with httpx.Client() as client:
            stats = sweep(
                conn, 93, codes,
                lambda code: collect_esg(conn, code, client),
                budget_seconds=budget_seconds,
            )
    finally:
        conn.close()
    return _finish_stats("esg", stats)


def _sweep_hk_shares(budget_seconds):
    import httpx
    from .hk_margin_worker import collect
    conn = _connect()
    try:
        codes = _codes(
            conn,
            "instrument_type='equity' AND is_index=0 AND governance_flag<>'quarantine' AND market='HK'",
        )
        with httpx.Client() as client:
            stats = sweep(
                conn, 185, codes,
                lambda code: collect(conn, "shares", client, stock_code=code),
                budget_seconds=budget_seconds,
            )
    finally:
        conn.close()
    return _finish_stats("hk-shares", stats)


def _sweep_stocks(number, markets, query_for, token, budget_seconds):
    conn = _connect()
    try:
        codes = _codes(conn, _equity(markets))
        stats = sweep(
            conn, number, codes,
            lambda code: _collect_number(conn, number, query_for(code), token),
            budget_seconds=budget_seconds,
        )
    finally:
        conn.close()
    return _finish_stats(str(number), stats)


def _sweep_fixed(number, codes, query_for, token, budget_seconds):
    conn = _connect()
    try:
        stats = sweep(
            conn, number, list(codes),
            lambda code: _collect_number(conn, number, query_for(code), token),
            budget_seconds=budget_seconds,
        )
    finally:
        conn.close()
    return _finish_stats(str(number), stats)


def _sweep_funds(budget_seconds):
    from .remaining_worker import collect
    conn = _connect()
    try:
        codes = _codes(
            conn,
            "asset_type IN ('ETF','LOF','REIT') AND currency='CNY' AND is_index=0 "
            "AND governance_flag='active' AND market IN ('SH','SZ')",
        )
        job = json.loads((_JOB_DIR / "remaining-209.json").read_text(encoding="utf-8"))

        def one(code):
            current = dict(job)
            current["query"] = {"fundCode": code, **_window(20)}
            return collect(conn, current, "")

        stats = sweep(conn, 209, codes, one, budget_seconds=budget_seconds)
    finally:
        conn.close()
    return _finish_stats("etf-flow", stats)


def _sweep_minutes(token, budget_seconds):
    from .remaining_worker import universe
    conn = _connect()
    try:
        members = universe(conn, kind="futures", token=token)["members"]
        codes = [item["future_code"] for item in members]
        days = _session_days()

        def one(code):
            last = None
            for day in days:
                try:
                    return _collect_number(
                        conn, 286,
                        {"futureCode": code, "klinePeriod": 1, "beginDate": day, "endDate": day},
                        token,
                    )
                except ValueError as exc:
                    last = exc
                    if "business day" not in str(exc):
                        raise
            raise last or ValueError("No completed futures session")

        stats = sweep(conn, 286, codes, one, budget_seconds=budget_seconds)
    finally:
        conn.close()
    return _finish_stats("fut-mins", stats)


def _sweep_bonds(token, budget_seconds):
    import re
    from core.db_config import is_mysql
    from . import cb_cache
    from .supplementary_collectors import fetch
    conn = _connect()
    try:
        cb_cache.initialize(conn, mysql=is_mysql())
        rows = fetch("cb_basic", {}, token)
        by_code = {}
        for row in rows:
            symbol = str(row.get("ts_code") or "")
            if re.fullmatch(r"\d{6}\.(SH|SZ)", symbol):
                by_code.setdefault(symbol[:6], row)

        def one(code):
            row = by_code[code]
            cb_cache.publish(conn, "basic", row["ts_code"], None, None, [row])
            return _collect_number(conn, 291, {"bondCode": code}, token)

        stats = sweep(conn, 291, list(by_code), one, budget_seconds=budget_seconds)
    finally:
        conn.close()
    return _finish_stats("cb-basic", stats)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=sorted(JOBS))
    args = parser.parse_args(argv)
    spec = JOBS[args.job]
    token = ""
    if spec["needs_token"]:
        token, reason = load_token()
        if not token:
            log.warning("supplementary cron skipped job=%s reason=%s", args.job, reason)
            _emit("skipped_config", job=args.job, reason=reason)
            return EXIT_SKIPPED_CONFIG
    try:
        return execute(args.job, token)
    except Exception as exc:
        text = f"{type(exc).__name__}: {exc}"
        if token and token in text:
            text = text.replace(token, "[redacted]")
        log.warning("supplementary cron failed job=%s error=%s", args.job, text[:180])
        _emit("failed", job=args.job, error=text[:180])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
