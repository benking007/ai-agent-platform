"""Fixed 50-symbol realtime batches, atomic publication and shared local reads.

No provider calls are performed by readers. A failed/missing/duplicate member
cannot publish a partially refreshed batch or silently renew old observations.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import time

from core import open_market_products as store

BATCH_SIZE=50
MAX_READ_BYTES=4000000
VERSION='governed-shared-realtime-full-feed-v3'
KINDS={'a':('rt_stock','stock_realtime'),'index':('rt_index','index_realtime'),
       'industry':('rt_industry','industry_realtime')}


def governed(kind):
    if kind not in KINDS:raise ValueError('Unknown realtime universe')
    if kind=='industry':
        rows=store.latest_snapshot('industry_tree','*')
        result={r['index_code']:{'symbol':r['index_code'],'code':str(r['industry_code']),
                                'name':r['industry_name'],'market':'SI'} for r in rows}
        if len(result)!=len(rows):raise store.ProductUnavailable('Duplicate industry role')
    else:
        conn=store.get_connection()
        try:
            where=("instrument_type='equity' AND is_index=0 AND list_status='L' AND currency='CNY' AND market IN ('SH','SZ','BJ')" if kind=='a' else
                   "instrument_type='index' AND is_index=1 AND market IN ('SH','SZ')")
            cur=conn.cursor();cur.execute("SELECT symbol,code,name,market FROM core_instruments WHERE governance_flag='active' AND "+where+' ORDER BY symbol LIMIT 20001')
            rows=[dict(r) for r in cur.fetchall()];result={r['symbol']:r for r in rows}
            if len(result)!=len(rows):raise store.ProductUnavailable('Duplicate governed realtime role')
        finally:conn.close()
    if not result or len(result)>20000:raise store.ProductUnavailable('Realtime universe not complete and bounded')
    if any(not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ|BJ|SI)',s) for s in result):raise store.ProductUnavailable('Unsupported exact realtime role')
    return result


def universe(kind):
    symbols=sorted(governed(kind));members=[]
    for index in range(0,len(symbols),BATCH_SIZE):
        value=','.join(symbols[index:index+BATCH_SIZE])
        members.append({'scope_id':kind+':'+hashlib.sha256(value.encode()).hexdigest()[:24], 'symbols':value})
    return {'complete':True,'members':members}


def collect(kind,symbols,*,call=None,clock=None):
    dataset,product=KINDS[kind]
    requested=symbols.split(',') if isinstance(symbols,str) else list(symbols)
    if not 1<=len(requested)<=BATCH_SIZE or len(set(requested))!=len(requested):raise ValueError('Realtime batch needs 1..50 unique roles')
    roles=governed(kind)
    if not set(requested)<=set(roles):raise ValueError('Realtime batch outside governed provider universe')
    if call is None:
        from clients.tushare_client_pool import call
    from crawl.crawl_open_market_products import REALTIME_FIELDS,records
    raw=records(call(store.DATASETS[dataset][0],ts_code=','.join(requested),ttl=1,fields=REALTIME_FIELDS))
    current,session,intraday=clock or store.current_exchange_clock()
    by_symbol={r.get('ts_code'):r for r in raw}
    if len(raw)!=len(requested) or len(by_symbol)!=len(raw) or set(by_symbol)!=set(requested):
        raise store.ProductUnavailable('Realtime provider batch has missing, duplicated or foreign roles')
    captured=time.time()
    for symbol,row in by_symbol.items():
        store.realtime_value(product,roles[symbol],row,current,session,intraday)
    stamp=store.snapshot_timestamp(datetime.fromtimestamp(captured,timezone.utc).isoformat())
    captured=datetime.fromisoformat(stamp).timestamp()
    identities=store.save_snapshots([{'dataset':dataset,'subject':symbol,'start':session,'end':session,
                                     'rows':[by_symbol[symbol]]} for symbol in requested],captured_at=stamp)
    return {'quality':{'status':'ready','complete':True,'row_count':len(raw),'verified_empty':False,
            'coverage_start':session,'coverage_end':session,'source':'tushare:'+store.DATASETS[dataset][0],
            'method_version':VERSION,'observed_at':captured,
            'symbols':requested,'snapshot_ids':identities}}



FEED_DATASETS={'rt_stock':'rt_feed_stock','rt_index':'rt_feed_index','rt_industry':'rt_feed_industry'}


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,default=str).encode()).hexdigest()


def _closed_feed(dataset,session,valid,audit):
    """Reuse an unchanged closed-session generation without renewing its time.

    Read the ledger and every published quote in one read-only transaction. A
    missing/corrupt member is repaired by the next atomic publication, rather
    than trusting the aggregate fingerprint while leaving an unreadable feed.
    """
    conn=store.get_connection()
    try:
        store.begin_snapshot_read(conn)
        cur=conn.cursor()
        cur.execute('SELECT snapshot_id,captured_at,start_date,end_date FROM open_market_snapshot '
                    'WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',
                    (FEED_DATASETS[dataset],'*'))
        header=cur.fetchone()
        if not header or store.iso(header['start_date'])!=session or store.iso(header['end_date'])!=session:return None
        rows=store.snapshot(FEED_DATASETS[dataset],'*',session,session,connection=conn)
        if len(rows)!=1 or rows[0].get('content_sha256')!=audit['content_sha256'] or rows[0].get('methodVersion')!=VERSION:return None
        symbols=sorted(valid)
        for index in range(0,len(symbols),2000):
            current=latest_quotes(dataset,symbols[index:index+2000],connection=conn)
            if any(_fingerprint(current[symbol])!=_fingerprint(valid[symbol]) for symbol in current):return None
        observed=datetime.fromisoformat(str(header['captured_at']).replace('Z','+00:00'))
        if observed.tzinfo is None:observed=observed.replace(tzinfo=timezone.utc)
        return header['snapshot_id'],observed.timestamp()
    except store.ProductUnavailable:
        return None
    finally:conn.close()


def collect_feed(kind,*,call=None,clock=None):
    """One fixed official whole-market call; unknown/absent roles stay explicit.

    The entire generation (including missing-role ledger) commits atomically.
    No role is invented from a wildcard or from a matching display name.
    """
    dataset,product=KINDS[kind];roles=governed(kind)
    if call is None:
        from clients.tushare_client_pool import call
    from crawl.crawl_open_market_products import REALTIME_FIELDS,records
    params=({'ts_code':'0*.SZ,3*.SZ,6*.SH,9*.BJ'} if kind=='a' else {'ts_code':'0*.SH,3*.SZ'} if kind=='index' else {})
    rows=records(call(store.DATASETS[dataset][0],ttl=1,fields=REALTIME_FIELDS,**params))
    # Validate against time after the HTTP response, otherwise a slow full-feed
    # request makes genuinely current source ticks appear to be in the future.
    current,session,intraday=clock or store.current_exchange_clock()
    if not 1<=len(rows)<6000:raise store.ProductUnavailable('Whole realtime feed empty or reaches source cap')
    source={r.get('ts_code'):r for r in rows}
    if len(source)!=len(rows) or any(not isinstance(k,str) for k in source):raise store.ProductUnavailable('Whole realtime feed identity is duplicated or invalid')
    captured=time.time();valid={};issues={}
    for symbol in sorted(roles):
        raw=source.get(symbol)
        if raw is None:issues[symbol]='not_in_current_provider_feed';continue
        try:
            store.realtime_value(product,roles[symbol],raw,current,session,intraday,check_age=False)
            stamp=datetime.fromisoformat(str(raw['trade_time']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone(timedelta(hours=8)))
        except (ValueError,TypeError,OverflowError,store.ProductUnavailable):
            issues[symbol]='invalid_or_expired_source_tick';continue
        valid[symbol]=raw
    if not valid:raise store.ProductUnavailable('Whole feed has no governed quotes')
    observed=store.snapshot_timestamp(datetime.fromtimestamp(captured,timezone.utc).isoformat())
    captured=datetime.fromisoformat(observed).timestamp()
    audit={'methodVersion':VERSION,'providerRowCount':len(rows),'expectedScopes':len(roles),'coveredScopes':len(valid),
           'missingScopes':len(issues),'expectedSymbolsHash':hashlib.sha256(','.join(sorted(roles)).encode()).hexdigest(),
           'coveredSymbolsHash':hashlib.sha256(','.join(sorted(valid)).encode()).hexdigest(),
           'missingSymbolsHash':hashlib.sha256(','.join(sorted(issues)).encode()).hexdigest(),
           'issuesSample':dict(list(issues.items())[:50]),'providerUnmatchedCount':len(set(source)-set(roles)),
           'quotes_sha256':_fingerprint([[symbol,valid[symbol]] for symbol in sorted(valid)])}
    audit['content_sha256']=_fingerprint(audit)
    reused=_closed_feed(dataset,session,valid,audit) if not intraday else None
    if reused:
        generation,captured=reused
    else:
        audit['observed_at']=captured
        entries=[{'dataset':dataset,'subject':symbol,'start':session,'end':session,'rows':[raw]}
                 for symbol,raw in sorted(valid.items())]
        entries.append({'dataset':FEED_DATASETS[dataset],'subject':'*','start':session,'end':session,'rows':[audit]})
        generation=store.save_snapshots(entries,captured_at=observed)[-1]
    return {'quality':{'status':'partial' if issues else 'ready','complete':not issues,'row_count':len(valid),'verified_empty':False,
            'coverage_start':session,'coverage_end':session,'source':'tushare:'+store.DATASETS[dataset][0],
            'method_version':VERSION,'observed_at':captured,'snapshot_id':generation,
            'expected_scopes':len(roles),'covered_scopes':len(valid),'missing_scopes':len(issues),
            'provider_row_count':len(rows),'issues_sample':dict(list(issues.items())[:50]),'missing_symbols_sha256':audit['missingSymbolsHash']}}


def _feed_generation(conn,dataset,now):
    cur=conn.cursor();cur.execute('SELECT snapshot_id,captured_at,row_count FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',(FEED_DATASETS[dataset],'*'))
    header=cur.fetchone()
    if not header:return None  # Legacy explicit 1..50-scope producers remain readable.
    if header['row_count']!=1:raise store.ProductUnavailable('Realtime generation ledger damaged')
    cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s',(header['snapshot_id'],));rows=cur.fetchall()
    if len(rows)!=1:raise store.ProductUnavailable('Realtime generation ledger missing')
    audit=store.verified_payload(header['snapshot_id'],rows[0])
    if audit.get('methodVersion')!=VERSION:
        raise store.ProductUnavailable('Realtime generation ledger invalid')
    return header['captured_at']


def latest_quotes(dataset,symbols,*,connection=None):
    """Read every requested latest member and its checksum with bounded SQL."""
    if dataset not in {x[0] for x in KINDS.values()} or not 1<=len(symbols)<=2000 or len(set(symbols))!=len(symbols):raise ValueError('Invalid realtime reader scope')
    owned=connection is None
    conn=connection or store.get_connection();result={};now=time.time()
    try:
        if owned:store.begin_snapshot_read(conn)
        generation=_feed_generation(conn,dataset,now)
        for index in range(0,len(symbols),400):
            wanted=symbols[index:index+400];marks=','.join(['%s']*len(wanted));cur=conn.cursor()
            cur.execute('SELECT snapshot_id,subject,row_count,captured_at,provider FROM (SELECT snapshot_id,subject,row_count,captured_at,provider,ROW_NUMBER() OVER(PARTITION BY subject ORDER BY captured_at DESC,snapshot_id DESC) AS position FROM open_market_snapshot WHERE dataset=%s AND subject IN ('+marks+')) ranked WHERE position=1',(dataset,*wanted))
            headers=[dict(r) for r in cur.fetchall()]
            if len(headers)!=len(wanted):raise store.ProductUnavailable('Shared stock realtime coverage incomplete')
            for h in headers:
                if generation is not None and h['captured_at']!=generation:raise store.ProductUnavailable('Requested role absent from current realtime feed')
                observed=datetime.fromisoformat(str(h['captured_at']).replace('Z','+00:00'))
                if observed.tzinfo is None:observed=observed.replace(tzinfo=timezone.utc)
                if h['row_count']!=1 or h['provider']!='tushare' or now-observed.timestamp()<-5:raise store.ProductUnavailable('Shared realtime observation invalid')
            identities={h['snapshot_id']:h['subject'] for h in headers}
            from core.db_config import is_mysql
            byte_length='LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
            query_ids=','.join(['%s']*len(identities))
            cur.execute('SELECT COUNT(*) AS n,COALESCE(SUM('+byte_length+'),0) AS bytes FROM open_market_record WHERE snapshot_id IN ('+query_ids+')',tuple(identities))
            physical=cur.fetchone()
            if physical['n']!=len(identities) or physical['bytes']>MAX_READ_BYTES:raise store.ProductUnavailable('Shared realtime payload size or row count exceeds bounded scope')
            cur.execute('SELECT snapshot_id,record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id IN ('+query_ids+')',tuple(identities))
            seen=set()
            for r in cur.fetchall():
                if r['snapshot_id'] in seen:raise store.ProductUnavailable('Duplicated shared realtime payload')
                seen.add(r['snapshot_id']);payload=store.verified_payload(r['snapshot_id'],r);symbol=identities[r['snapshot_id']]
                if payload.get('ts_code')!=symbol:raise store.ProductUnavailable('Shared realtime exact role mismatch')
                result[symbol]=payload
            if seen!=set(identities):raise store.ProductUnavailable('Missing shared realtime payload')
        return result
    finally:
        if owned:conn.close()
