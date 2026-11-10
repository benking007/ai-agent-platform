#!/usr/bin/env python3
"""Fixed financial/market collection commands for the leased runtime controller.

Only explicit offline invocation writes. Universes are complete governed local
roles, not caller-provided symbols. The last stdout line is a quality attestation.
"""
from __future__ import annotations
import argparse
from datetime import date,datetime,timedelta,timezone
import json
import math
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.db_connection import get_connection
from core import open_market_products as market


def universe(kind):
    if kind=='industry':
        rows=market.latest_snapshot('industry_tree','*')
        members=[{'scope_id':str(row['industry_code']),'symbol':row['index_code'],
                  'stock_code':str(row['industry_code'])} for row in rows]
    else:
        with get_connection() as conn:
            if kind=='a':where="market IN ('SH','SZ','BJ') AND currency='CNY' AND instrument_type='equity' AND is_index=0"
            elif kind=='etf':where="asset_type IN ('ETF','LOF','REIT') AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ')"
            elif kind=='hk':where="market='HK' AND instrument_type='equity' AND is_index=0"
            elif kind=='index':where="instrument_type='index' AND is_index=1"
            else:raise ValueError('Unknown governed universe')
            cur=conn.cursor();cur.execute("SELECT symbol,code FROM core_instruments WHERE governance_flag='active' AND "+where+' ORDER BY symbol LIMIT 20001')
            rows=[dict(row) for row in cur.fetchall()]
        members=[{'scope_id':row['symbol'],'symbol':row['symbol'],'stock_code':row['code']} for row in rows]
    if not members or len(members)>20000 or len({x['scope_id'] for x in members})!=len(members):raise ValueError('No bounded complete governed universe')
    return {'complete':True,'members':members}


def quality(rows,start,end,source,method,*,observed_at,ttl_seconds=172800,**extra):
    if type(rows) is not int or rows<0:raise ValueError('Invalid physical row count')
    stamp=observed_at
    if isinstance(stamp,str):
        parsed=datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if parsed.tzinfo is None:parsed=parsed.replace(tzinfo=timezone.utc)
        stamp=parsed.timestamp()
    if not isinstance(stamp,(int,float)) or isinstance(stamp,bool) or not math.isfinite(stamp) or stamp<=0 or not 0<ttl_seconds<=172800:raise ValueError('Source observation epoch required')
    return {'quality':{'status':'ready','complete':True,'row_count':rows,'verified_empty':rows==0,
                       'coverage_start':start,'coverage_end':end,'source':source,'method_version':method,
                       'observed_at':stamp,'valid_until':stamp+ttl_seconds,**extra}}


def snapshot_observed(snapshot_id):
    with get_connection() as conn:
        cur=conn.cursor();cur.execute('SELECT captured_at FROM open_market_snapshot WHERE snapshot_id=%s',(snapshot_id,));row=cur.fetchone()
    if not row:raise ValueError('Snapshot observation unavailable')
    return row['captured_at']


def financial(kind,symbol,start,end):
    from scripts.collect_open_financial import collect,API_NAMES
    with get_connection() as conn:
        cur=conn.cursor();cur.execute("SELECT id FROM core_instruments WHERE symbol=%s AND governance_flag='active' AND instrument_type='equity' AND is_index=0 AND market IN ('SH','SZ','BJ') AND currency='CNY' LIMIT 2",(symbol,))
        if len(cur.fetchall())!=1:raise ValueError('Financial collection needs one governed A role')
        count=collect(conn,kind,symbol,start,end)
        cur=conn.cursor();cur.execute('SELECT status,row_count,observed_at FROM open_financial_coverage WHERE symbol=%s AND kind=%s AND window_start=%s AND window_end=%s',(symbol,kind,start,end))
        row=cur.fetchone()
        if not row or row['status']!='complete' or row['row_count']!=count:raise ValueError('Financial collection coverage not complete')
    return quality(count,start,end,'tushare:'+API_NAMES[kind],'tushare-archive-v1',observed_at=str(row['observed_at']))


# Datasets whose main table has a scheduled writer of its own (ops_incremental_daily
# for the A-share trio, data_mirror_daily_refresh for HK and SW). The collector only
# publishes a watermark over them. etf_daily / etf_factor keep the upstream path:
# nothing else schedules fund_adj.
_MAIN_TABLE_OWNED = {'a_daily','a_daily_basic','a_factor','hk_daily','industry_daily'}
_SESSION_DATASETS = {'a_daily','a_daily_basic','a_factor','hk_daily','hk_factor','index_daily','industry_daily','market_daily','market_limits'}


def _require_closed_session(dataset, start, end):
    # HK holidays differ from Shanghai. A mainland closed day cannot attest
    # an empty HK result, and a wide missing history is never a closed day.
    market_code='HK' if dataset.startswith('hk_') else 'SH'
    if start!=end:raise ValueError('Empty multi-session market history is not attested')
    with get_connection() as conn:
        cur=conn.cursor();cur.execute('SELECT is_trade_day FROM core_trade_calendar WHERE market=%s AND trade_date=%s',(market_code,end));day=cur.fetchone()
    if not day or day['is_trade_day']!=0:raise ValueError('Empty market observation is not a verified closed session')


def _require_main_table_reached(dataset, local_rows, end):
    # The subject may have no row on the last session (suspended, delisted);
    # that only counts once the writer has written that session at all.
    market_code='HK' if dataset.startswith('hk_') else 'SH'
    with get_connection() as conn:
        cur=conn.cursor();cur.execute('SELECT MAX(trade_date) AS d FROM core_trade_calendar WHERE market=%s AND is_trade_day=1 AND trade_date<=%s',(market_code,market.iso(end)));row=cur.fetchone()
    if not row or not row['d']:raise ValueError('Trade calendar has no session to attest the main table against')
    last=market.iso(row['d'])
    if any(market.iso(r['trade_date'])>=last for r in local_rows if r.get('trade_date')):return
    if not market.canonical_session_written(dataset,last):raise ValueError(f'Main table has not reached {last}')


def collect_market(dataset,subject,start,end):
    from crawl.crawl_open_market_products import collect
    if dataset in {'etf_daily','etf_factor'}:start='1990-01-01'
    is_canonical = dataset in market.CANONICAL_BACKED_DATASETS
    watermark_count = None
    snapshot_id = None
    if dataset in _MAIN_TABLE_OWNED:
        local_rows = market.canonical_dataset_rows(dataset, subject, start, end)
        if not local_rows:
            _require_closed_session(dataset, start, end)
        else:
            _require_main_table_reached(dataset, local_rows, end)
        snapshot_id = market.save_snapshot(dataset, subject, start, end, local_rows, metadata_only=True)
        watermark_count = len(local_rows)
    elif is_canonical:
        local_rows = market.canonical_dataset_rows(dataset, subject, start, end)
        if local_rows and max(market.iso(r['trade_date']) for r in local_rows if r.get('trade_date')) >= market.iso(end):
            snapshot_id = market.save_snapshot(dataset, subject, start, end, local_rows, metadata_only=True)
            watermark_count = len(local_rows)
        else:
            snapshot_id = collect(dataset, subject, start, end, metadata_only=bool(local_rows))
    else:
        snapshot_id = collect(dataset, subject, start, end)
    with get_connection() as conn:
        cur=conn.cursor();cur.execute('SELECT * FROM open_market_snapshot WHERE snapshot_id=%s',(snapshot_id,));batch=dict(cur.fetchone())
    rows=None
    if watermark_count is not None:
        count=watermark_count
    elif dataset.startswith('rt_') or is_canonical:
        # Realtime checks need the quotes; canonical watermarks resolve to the authority tables.
        rows=market.snapshot(dataset,subject,batch['start_date'],batch['end_date']);count=len(rows)
    else:
        count=market.verify_written_snapshot(snapshot_id)
    if not count and dataset in _SESSION_DATASETS:
        _require_closed_session(dataset, start, end)
    result=quality(count,batch['start_date'],batch['end_date'],('ths:' if dataset=='hk_dividends' else 'tushare:')+market.DATASETS[dataset][0],
                   'audited-provider-facts-v1',observed_at=batch['captured_at'],ttl_seconds=180 if dataset.startswith('rt_') else 172800,snapshot_id=snapshot_id)
    if dataset.startswith('rt_'):
        current,session,intraday=market.current_exchange_clock();stamps=[]
        for row in rows:
            stamp=datetime.fromisoformat(str(row.get('trade_time') or '').replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone(timedelta(hours=8)))
            if stamp.date().isoformat()!=session or stamp>current+timedelta(seconds=5):raise ValueError('Realtime source session invalid')
            if intraday and (current-stamp).total_seconds()>180:raise ValueError('Provider realtime quote already expired')
            stamps.append(stamp.timestamp())
        if not stamps:raise ValueError('Empty realtime source')
        if intraday:result['quality']['valid_until']=min(result['quality']['valid_until'],min(stamps)+180)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('migrate')
    pr=sub.add_parser('prune');pr.add_argument('--max-age-hours',type=float,default=48.0);pr.add_argument('--keep-latest',type=int,default=1);pr.add_argument('--keep-canonical-records',action='store_true')
    cls=sub.add_parser('cls');cls.add_argument('--kind',choices=['membership','plate'],required=True);cls.add_argument('--scope',required=True)
    sub.add_parser('cls-universe')
    rf=sub.add_parser('rt-feed');rf.add_argument('--kind',choices=['a','index','industry'],required=True)
    ru=sub.add_parser('rt-universe');ru.add_argument('--kind',choices=['a','index','industry'],required=True)
    rb=sub.add_parser('rt-batch');rb.add_argument('--kind',choices=['a','index','industry'],required=True);rb.add_argument('--symbols',required=True)
    cu=sub.add_parser('catalog-universe');cu.add_argument('--start',type=date.fromisoformat,required=True);cu.add_argument('--end',type=date.fromisoformat,required=True)
    cc=sub.add_parser('catalog');cc.add_argument('--day',type=date.fromisoformat,required=True)
    u=sub.add_parser('universe');u.add_argument('--kind',choices=['a','etf','hk','index','industry'],required=True)
    f=sub.add_parser('financial');f.add_argument('--kind',choices=['income','bs','cf','indicator','express','audit','business'],required=True);f.add_argument('--stock-code',required=True);f.add_argument('--start',type=date.fromisoformat,required=True);f.add_argument('--end',type=date.fromisoformat,required=True)
    m=sub.add_parser('market');m.add_argument('--dataset',choices=sorted(market.DATASETS),required=True);m.add_argument('--subject',required=True);m.add_argument('--start',type=date.fromisoformat,required=True);m.add_argument('--end',type=date.fromisoformat,required=True)
    a=sub.add_parser('aggregate');a.add_argument('--product',type=int,choices=[125,144,145,146,159],required=True);a.add_argument('--code',required=True);a.add_argument('--start',type=date.fromisoformat,required=True);a.add_argument('--end',type=date.fromisoformat,required=True)
    s=sub.add_parser('screen');s.add_argument('--date',type=date.fromisoformat,required=True)
    from core.open_market_disclosures import PROFILES
    e=sub.add_parser('events');e.add_argument('--product',type=int,choices=sorted(PROFILES),required=True);e.add_argument('--stock-code',required=True);e.add_argument('--start',type=date.fromisoformat,required=True);e.add_argument('--end',type=date.fromisoformat,required=True)
    args=parser.parse_args()
    if args.command=='migrate':
        from financial_products.archive import migrate as financial_migrate
        from core.open_announcement_catalog import migrate as catalog_migrate
        with get_connection() as conn:market.initialize(conn);financial_migrate(conn);catalog_migrate(conn)
        print(json.dumps({'schemas_installed':['market-snapshot-v1','financial-archive-v1','announcement-catalog-v1']}));return
    elif args.command=='prune':
        pruned=market.prune_snapshots(max_age_hours=args.max_age_hours,keep_latest=args.keep_latest,drop_canonical_records=not args.keep_canonical_records)
        print(json.dumps({'prune':pruned},ensure_ascii=False,separators=(',',':')));return
    elif args.command=='rt-feed':
        from core.open_market_realtime import collect_feed
        result=collect_feed(args.kind)
    elif args.command=='rt-universe':
        from core.open_market_realtime import universe as rt_universe
        result=rt_universe(args.kind)
    elif args.command=='rt-batch':
        from core.open_market_realtime import collect as collect_rt
        result=collect_rt(args.kind,args.symbols)
    elif args.command=='cls':
        from core import open_cls_market as cls_source
        dataset='cls_memberships' if args.kind=='membership' else 'cls_plate'
        identity,rows=cls_source.collect_membership(args.scope) if args.kind=='membership' else cls_source.collect_plate(args.scope)
        stamp=snapshot_observed(identity)
        day=datetime.now(timezone.utc).date().isoformat()
        result=quality(rows,day,day,'CLS-public-website',cls_source.VERSION,observed_at=stamp,ttl_seconds=cls_source.MEMBER_TTL if args.kind=='membership' else cls_source.QUOTE_TTL,snapshot_id=identity)
    elif args.command=='cls-universe':
        from core import open_cls_market as cls_source
        result=cls_source.collection_universe()
    elif args.command=='catalog-universe':
        start=max(args.start,date(2020,1,1));end=args.end
        if start>end or (end-start).days>3660:raise ValueError('Invalid catalog date universe')
        result={'complete':True,'members':[{'scope_id':(start+timedelta(days=n)).isoformat(),'day':(start+timedelta(days=n)).isoformat()} for n in range((end-start).days+1)]}
    elif args.command=='catalog':
        from core.open_announcement_catalog import collect as collect_catalog,VERSION
        with get_connection() as conn:count=collect_catalog(conn,args.day.isoformat())
        result=quality(count['rows'],args.day.isoformat(),args.day.isoformat(),'tushare:anns_d',VERSION,observed_at=count['observed_at'],provider_row_count=count['provider_rows'],
                       excluded_non_target_rows=count['excluded_non_target_rows'],duplicate_natural_rows=count['duplicate_natural_rows'])
    elif args.command=='universe':result=universe(args.kind)
    elif args.command=='financial':result=financial(args.kind,args.stock_code,args.start.isoformat(),args.end.isoformat())
    elif args.command=='market':result=collect_market(args.dataset,args.subject,args.start.isoformat(),args.end.isoformat())
    elif args.command=='aggregate':
        from core.open_market_aggregates import collect as aggregate_collect
        start=args.end.isoformat() if args.product in {125,144} else args.start.isoformat()
        with get_connection() as conn:result=aggregate_collect(conn,args.product,args.code,start,args.end.isoformat())
        result=quality(result['rows'],start,args.end.isoformat(),'complete-governed-source-cohort',result['method_version'],observed_at=result['observed_at'],snapshot_id=result['snapshot_id'],constituents=result['constituents'])
    elif args.command=='events':
        from core.open_market_disclosures import collect as collect_events,VERSION
        start=max(args.start,date(2020,1,1)).isoformat()
        with get_connection() as conn:count=collect_events(conn,args.product,args.stock_code,start,args.end.isoformat())
        result=quality(count['rows'],start,args.end.isoformat(),'local-governed-announcement-catalog+official-PDF',VERSION,observed_at=count['observed_at'],catalog_rows=count['catalog_rows'])
    else:
        from core.open_market_screening import build
        snapshots=build(args.date.isoformat());counts=[]
        for product in snapshots:counts.append(len(market.snapshot(product,'*',args.date.isoformat(),args.date.isoformat())))
        if not counts or len(set(counts))!=1 or counts[0]<1:raise ValueError('Screening population not complete')
        observed=min(snapshot_observed(identity) for identity in snapshots.values())
        result=quality(counts[0],args.date.isoformat(),args.date.isoformat(),'governed_complete_a_daily','platform-daily-screen-v1',observed_at=observed)
    print(json.dumps(result,ensure_ascii=False,separators=(',',':')))


if __name__=='__main__':
    try:main()
    except Exception:
        # Provider exceptions can contain credentials. Diagnostics stay local to
        # source audits; process output only emits a stable failure category.
        print(json.dumps({'quality':{'status':'failed','complete':False,'error':'market_financial_collection_failed'}}))
        raise SystemExit(1)
