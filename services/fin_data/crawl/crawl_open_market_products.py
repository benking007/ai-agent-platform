#!/usr/bin/env python3
"""Collect reviewed Tushare windows locally before serving market products.

No arbitrary URL or API names are accepted. A complete paginated result is
published atomically; provider errors never create a successful empty window.
Use --config for repeatable bounded batches, --sqlite for an isolated database.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, timedelta
import hashlib
import json
import logging
from pathlib import Path
import re
import subprocess
import sys
import time

log = logging.getLogger("fin-data.market-collect")

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
from core import open_market_products as store


REALTIME_FIELDS='ts_code,name,pre_close,open,high,low,close,vol,amount,trade_time'

class CollectionError(ValueError):
    """Sanitized collection failure; no request body, URL token or credentials."""


def records(value):
    if hasattr(value, "to_dict"):
        value = value.to_dict("records")
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise CollectionError("Provider did not return records")
    return [{k: (None if v != v else v) for k, v in row.items()} for row in value]


def pages(call, api, kwargs):
    output, seen, limit = [], set(), 1000
    for offset in range(0, 200000, limit):
        batch = records(call(api, **kwargs, limit=limit, offset=offset))
        digest = hashlib.sha256(json.dumps(batch, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        if batch and digest in seen:
            raise CollectionError("Provider ignored pagination; snapshot not published")
        seen.add(digest)
        output.extend(batch)
        if len(batch) < limit:
            return output
    raise CollectionError("Collection exceeds bounded record count")


def collect(dataset, subject, start, end, *, call=None, sync_mirrors=False, metadata_only=False):
    if dataset not in store.DATASETS:
        raise ValueError("Dataset is not approved")
    start, end = store.iso(start), store.iso(end)
    if start > end or end > date.today().isoformat() or ((date.fromisoformat(end) - date.fromisoformat(start)).days > (15000 if dataset in {'etf_daily','etf_factor'} else 3660) and store.DATASETS[dataset][2] is not False):
        raise ValueError("Collection window must be ordered and at most3660 days")
    if not isinstance(subject, str) or not re.fullmatch(r"\*|[0-9]{5,6}\.(?:SH|SZ|BJ|HK|CSI|SI|TI)", subject):
        raise ValueError("Invalid reviewed provider subject")
    if dataset=='hk_dividends':
        from crawl.open_hk_dividends import collect as collect_dividends
        return collect_dividends(subject,start,end)
    if call is None:
        from clients.tushare_client_pool import call
    api, _, mode = store.DATASETS[dataset]
    if mode=='computed':raise ValueError('Use --build-screenings for native calculations')
    if mode in (False, "classification", "members"):
        start = "1900-01-01"
    codes = {} if subject == "*" else {"ts_code": subject}
    if mode=='industry_realtime':
        if subject=='*':raise ValueError('Industry RT scope must be fixed')
        master=store.industry_master(subject,end)
        members=store.member_rows(master,'2020-01-01',end)
        symbols=sorted({r['ts_code'] for r in members if r['in_date']<=end and (r['out_date'] is None or r['out_date']>=end)})
        if not symbols or len(symbols)>2000:raise CollectionError('Invalid constituent scope')
        output=[]
        for i in range(0,len(symbols),50):output.extend(records(call(api,ts_code=','.join(symbols[i:i+50]),ttl=1,fields=REALTIME_FIELDS)))
        if len(output)!=len(symbols) or {r.get('ts_code') for r in output}!=set(symbols):raise CollectionError('Incomplete constituent quote batch')
    elif mode == "realtime":
        if subject == "*":
            raise ValueError("Realtime collection requires one reviewed instrument")
        output = records(call(api, ts_code=subject, ttl=1,fields=REALTIME_FIELDS))
        # RT endpoints may ignore offset/limit; a subject must resolve to exactly
        # one quote. An empty upstream answer does not attest a live quote.
        if len(output) != 1:
            raise CollectionError("Realtime quote not available")
    elif mode == "members":
        master, output = store.industry_master(subject, end), []
        for state in ("Y", "N"):
            output.extend(pages(call, api, {f'l{master["level"]}_code': master["symbol"], "is_new": state}))
    elif mode == "daily":
        output, day = [], date.fromisoformat(start)
        while day <= date.fromisoformat(end):
            output.extend(pages(call, api, {**codes, "trade_date": day.strftime("%Y%m%d")}))
            day += timedelta(days=1)
    elif mode == "classification":
        if subject != "*":
            raise ValueError("Industry dictionary is global")
        output = []
        for level in ("L1", "L2", "L3"):
            output.extend(pages(call, api, {"level": level, "src": "SW2021"}))
    else:
        params = {**codes}
        if dataset == "stock_executive_changes":
            params['holder_type']='G'
            params['fields']='ts_code,ann_date,holder_name,holder_type,in_de,change_vol,change_ratio,after_share,after_ratio,avg_price,total_share,begin_date,close_date,cur_stage'
        if dataset == "stock_concepts":
            if subject == '*':raise ValueError('Stock concepts require a security')
            params['con_code']=params.pop('ts_code')
        if dataset in {'stock_float_holders','stock_major_holders'}:
            params['fields']='ts_code,ann_date,end_date,holder_name,hold_amount,hold_ratio'+(',hold_float_ratio' if dataset=='stock_float_holders' else '')
        if dataset=='etf_daily':params['fields']='ts_code,trade_date,pre_close,open,high,low,close,vol,amount'
        if dataset=='etf_factor':params['fields']='ts_code,trade_date,adj_factor'
        if dataset=='stock_forecasts':params['fields']='ts_code,name,report_date,report_title,report_type,classify,org_name,author_name,quarter,op_rt,op_pr,tp,np,eps,pe,rd,roe,ev_ebitda,rating,max_price,min_price,create_time'
        if dataset == "concept_tree":
            params.update(exchange="A", type="N")
        if mode:
            params.update(start_date=start.replace("-", ""), end_date=end.replace("-", ""))
        if dataset == "index_weights":
            if subject == "*":
                raise ValueError("Index weights require one reviewed index")
            params["index_code"] = params.pop("ts_code")
        output = pages(call, api, params)
    if subject != "*" and mode not in {"members","industry_realtime"} and any(row.get('con_code' if dataset=='stock_concepts' else 'index_code' if dataset=='index_weights' else 'ts_code') != subject for row in output):
        raise CollectionError("Provider returned a different security")
    if dataset=='stock_executive_changes' and any(row.get('holder_type')!='G' for row in output):
        raise CollectionError('Provider executive identity does not match G filter')
    if len(output) > 200000:
        raise CollectionError("Collection exceeds bounded record count")
    synced = False
    if sync_mirrors:
        if mirror_table_ready(dataset):
            sync_existing_mirrors(dataset, output)
            synced = True
        else:
            # a_daily / industry_daily / hk_daily (and the same mirror map) must
            # still publish a snapshot when the mirror table was never created.
            log.warning("mirror table missing; skip sync dataset=%s", dataset)
            print(json.dumps({"status": "mirror_skipped", "dataset": dataset}, ensure_ascii=False), flush=True)
    use_watermark = metadata_only or (synced and dataset in store.CANONICAL_BACKED_DATASETS)
    return store.save_snapshot(dataset, subject, start, end, output, metadata_only=use_watermark)


def mirror_table_ready(dataset):
    """True when this dataset has no mirror, or the mirror table already exists."""
    source = {"a_daily": "a_daily", "a_daily_basic": "a_daily_basic", "a_factor": "adj_factor", "hk_daily": "hk_daily", "industry_daily": "sw_sector_daily"}.get(dataset)
    if source is None:
        return True
    from data_mirror._schema import TABLE_COLS
    from core.db_config import is_mysql
    from core.db_connection import get_connection
    table = TABLE_COLS[source][0]
    conn = get_connection()
    try:
        cur = conn.cursor()
        if is_mysql():
            cur.execute(
                "SELECT COUNT(*) AS n FROM information_schema.tables "
                "WHERE table_schema=DATABASE() AND table_name=%s",
                (table,),
            )
        else:
            cur.execute(
                "SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table' AND name=%s",
                (table,),
            )
        row = cur.fetchone()
        count = row["n"] if isinstance(row, dict) else row[0]
        return int(count) > 0
    finally:
        close = getattr(conn, "close", None)
        if close is not None:
            close()


def sync_existing_mirrors(dataset, rows):
    """Reuse the existing mirror/canonical worker, not an independent writer.

    A-share strict canonical failures abort the publication. Partial/unmapped
    sink results abort too; the existing worker records its audit independently.
    HK/sector use their reviewed mirror path and the separate complete manifest.
    """
    source = {"a_daily": "a_daily", "a_daily_basic": "a_daily_basic", "a_factor": "adj_factor", "hk_daily": "hk_daily", "industry_daily": "sw_sector_daily"}.get(dataset)
    if source is None:
        return
    from data_mirror._schema import TABLE_COLS
    from data_mirror._cache import _upsert_mirror_result
    table, columns = TABLE_COLS[source]
    result = _upsert_mirror_result(table, columns, rows, lineage_source="tushare")
    if source in {"a_daily", "a_daily_basic", "adj_factor"} and result.canonical_status != "ok":
        raise CollectionError("Canonical mirror sync incomplete; snapshot not published")


class OfficialClient:
    """Operator-only HTTPS client. A token lives solely in process memory."""
    def __init__(self, token, *, max_calls=200, interval_seconds=0.25):
        import httpx
        self._token = token
        self._http = httpx.Client(timeout=40, follow_redirects=False)
        self.remaining = max_calls
        self.interval = interval_seconds
        self.last = 0.0
        self.calls = 0
        self.allowed = {spec[0] for dataset,spec in store.DATASETS.items() if spec[2]!='computed' and dataset!='hk_dividends'}

    def __call__(self, api, **params):
        if api not in self.allowed or self.remaining <= 0:
            raise CollectionError("Approved provider call budget exhausted")
        self.remaining -= 1
        self.calls += 1
        time.sleep(max(0, self.interval - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        params.pop("ttl", None)
        fields=params.pop("fields","")
        try:
            from clients.tushare_transport import post
            response = post(self._http, json={"api_name": api, "token": self._token, "params": params, "fields": fields})
            response.raise_for_status()
            body = response.json()
            if body.get("code") != 0:
                failure=CollectionError("Provider rejected collection")
                failure.provider_code=body.get('code')
                message=str(body.get('msg') or '').lower()
                failure.provider_reason=('permission_denied' if '权限' in message else 'unsupported_api' if '不存在' in message else 'rate_limit' if '频' in message or '每分钟' in message else 'provider_rejected')
                raise failure
            data = body.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("fields"), list) or not isinstance(data.get("items"), list):
                raise CollectionError("Invalid provider records")
            fields = data["fields"]
            if len(fields) != len(set(fields)) or any(not isinstance(field, str) for field in fields):
                raise CollectionError("Invalid provider fields")
            if any(not isinstance(row, list) or len(row) != len(fields) for row in data["items"]):
                raise CollectionError("Provider field count mismatch")
            return [dict(zip(fields, row)) for row in data["items"]]
        except CollectionError:
            raise
        except Exception:
            # Never print upstream exception repr: it can contain request bodies.
            raise CollectionError("Provider request failed; snapshot not published") from None

    def close(self):
        self._token = None
        self._http.close()


def token_from_file(path):
    path = Path(path)
    text = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(path)], capture_output=True, text=True, check=True).stdout if path.suffix.lower() == ".rtf" else path.read_text()
    candidates = set(re.findall(r"(?<![0-9A-Za-z])[0-9a-fA-F]{40,80}(?![0-9A-Za-z])", text))
    if len(candidates) != 1:
        raise CollectionError("Credential file must contain one token")
    return candidates.pop()


@contextmanager
def local_database(path):
    """Explicit SQLite override never changes the process DB environment."""
    if path is None:
        yield
        return
    from core.db_connection import get_connection
    previous = store.get_connection
    store.get_connection = lambda: get_connection(db_path=str(Path(path).resolve()))
    try:
        yield
    finally:
        store.get_connection = previous


def load_jobs(path):
    document = json.loads(Path(path).read_text())
    if not isinstance(document, dict) or set(document) != {"version", "jobs"} or document["version"] != 1:
        raise ValueError("Config must contain version1 and jobs")
    jobs = document["jobs"]
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= 1000:
        raise ValueError("Config requires1..1000 reviewed jobs")
    for job in jobs:
        if not isinstance(job, dict) or set(job) != {"dataset", "subject", "start", "end"} or job["dataset"] not in store.DATASETS:
            raise ValueError("Invalid collection job")
    if len({json.dumps(job, sort_keys=True) for job in jobs}) != len(jobs):
        raise ValueError("Duplicate collection jobs")
    return jobs


def run_jobs(jobs, *, call, force=False, sync_mirrors=False):
    report = []
    for job in jobs:
        try:
            if not force and store.DATASETS[job["dataset"]][2] not in {"realtime","industry_realtime"}:
                try:
                    rows = store.snapshot(job["dataset"], job["subject"], job["start"], job["end"])
                    report.append({**job, "status": "cached", "rows": len(rows)})
                    continue
                except store.ProductUnavailable:
                    pass
            identity = collect(**job, call=call, sync_mirrors=sync_mirrors)
            report.append({**job, "status": "collected", "snapshot_id": identity})
        except Exception as exc:
            report.append({**job, "status": "failed", "error_type": type(exc).__name__, **({"provider_code":exc.provider_code,"provider_reason":exc.provider_reason} if hasattr(exc,"provider_code") else {})})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--init-mirrors", action="store_true", help="Explicitly initialize existing mirror worker tables")
    parser.add_argument("--sync-mirrors", action="store_true")
    parser.add_argument("--metadata-only", action="store_true", help="Store only lightweight canonical watermark metadata without open_market_record JSON rows")
    parser.add_argument("--prune", action="store_true", help="Prune superseded snapshots and redundant canonical JSON rows")
    parser.add_argument("--max-age-hours", type=float, default=48.0)
    parser.add_argument("--keep-latest", type=int, default=1)
    parser.add_argument("--sqlite", help="Isolated local database; never selects configured remote DB")
    parser.add_argument("--token-file", help="Operator-managed token text/RTF; token stays in memory")
    parser.add_argument("--build-screenings",help="Offline full traded-universe daily calculation (YYYY-MM-DD)")
    parser.add_argument("--config", help="Version1 JSON fixed-dataset batch")
    parser.add_argument("--max-calls", type=int, default=200)
    parser.add_argument("--interval", type=float, default=0.25)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--report", help="Sanitized JSON report output path")
    parser.add_argument("--dataset", choices=sorted(store.DATASETS))
    parser.add_argument("--subject", default="*")
    parser.add_argument("--start", default="2020-01-01")
    parser.add_argument("--end", default=date.today().isoformat())
    args = parser.parse_args()
    if args.sqlite and (args.sync_mirrors or args.init_mirrors):
        parser.error("Isolated SQLite cannot run the configured mirror worker")
    if args.config and args.dataset:
        parser.error("Choose --config or --dataset")
    if not 1 <= args.max_calls <= 10000 or not 0.25 <= args.interval <= 60:
        parser.error("Invalid bounded call budget or interval")
    jobs = load_jobs(args.config) if args.config else ([{"dataset": args.dataset, "subject": args.subject, "start": args.start, "end": args.end}] if args.dataset else [])
    client = OfficialClient(token_from_file(args.token_file), max_calls=args.max_calls, interval_seconds=args.interval) if args.token_file and jobs else None
    try:
        with local_database(args.sqlite):
            if args.init:
                store.initialize()
            if args.init_mirrors:
                from data_mirror._cache import ensure_mirror_tables_inner
                ensure_mirror_tables_inner()
            if args.build_screenings:
                from core.open_market_screening import build
                print(json.dumps({"methodology":"platform-daily-screen-v1","snapshots":build(args.build_screenings)}))
            if args.prune:
                pruned = store.prune_snapshots(max_age_hours=args.max_age_hours, keep_latest=args.keep_latest, drop_canonical_records=True)
                print(json.dumps({"prune": pruned}, ensure_ascii=False))
            if jobs:
                call = client
                if call is None:
                    from clients.tushare_client_pool import call
                report = {"jobs": run_jobs(jobs, call=call, force=args.force, sync_mirrors=args.sync_mirrors), "provider_calls": client.calls if client else None, "database_scope": "local_sqlite" if args.sqlite else "local_configured"}
                if args.report:
                    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
                print(json.dumps(report, ensure_ascii=False))
                if any(job["status"] == "failed" for job in report["jobs"]):
                    raise SystemExit(1)
            elif not args.init and not args.init_mirrors and not args.build_screenings and not args.prune:
                parser.error("Specify --init, --prune, --dataset or --config")
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    main()
