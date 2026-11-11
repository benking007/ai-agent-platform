"""Fixed 50-symbol realtime batches, atomic publication and shared local reads.

No provider calls are performed by readers. A failed/missing/duplicate member
cannot publish a partially refreshed batch or silently renew old observations.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid
import re
import time

from core import open_market_products as store
from open_products import realtime_archive

BATCH_SIZE=50
ARCHIVE_GENERATIONS_PER_CYCLE=4
TTL=180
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
    captured=time.time();valid_until=captured+TTL
    for symbol,row in by_symbol.items():
        store.realtime_value(product,roles[symbol],row,current,session,intraday)
        if intraday:
            observed=datetime.fromisoformat(str(row['trade_time']).replace('Z','+00:00'))
            if observed.tzinfo is None:observed=observed.replace(tzinfo=timezone(timedelta(hours=8)))
            valid_until=min(valid_until,observed.timestamp()+TTL)
    if valid_until<=time.time():raise store.ProductUnavailable('Realtime batch expired during validation')
    stamp=datetime.fromtimestamp(captured,timezone.utc).isoformat();identities=[]
    conn=store.get_connection()
    try:
        conn.execute('BEGIN')
        for symbol in requested:
            identities.append(store.save_snapshot(dataset,symbol,session,session,[by_symbol[symbol]],
                              conn=conn,commit=False,captured_at=stamp))
        conn.commit()
    except BaseException:
        conn.rollback();raise
    finally:conn.close()
    return {'quality':{'status':'ready','complete':True,'row_count':len(raw),'verified_empty':False,
            'coverage_start':session,'coverage_end':session,'source':'tushare:'+store.DATASETS[dataset][0],
            'method_version':VERSION,'observed_at':captured,'valid_until':valid_until,
            'symbols':requested,'snapshot_ids':identities}}



FEED_DATASETS={'rt_stock':'rt_feed_stock','rt_index':'rt_feed_index','rt_industry':'rt_feed_industry'}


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
    live_clock=clock is None
    current,session,intraday=clock or store.current_exchange_clock()
    if not 1<=len(rows)<6000:raise store.ProductUnavailable('Whole realtime feed empty or reaches source cap')
    source={r.get('ts_code'):r for r in rows}
    if len(source)!=len(rows) or any(not isinstance(k,str) for k in source):raise store.ProductUnavailable('Whole realtime feed identity is duplicated or invalid')
    captured=time.time();valid_until=captured+TTL;valid={};issues={}
    max_tick_age=21600 if live_clock else 180
    for symbol in sorted(roles):
        raw=source.get(symbol)
        if raw is None:issues[symbol]='not_in_current_provider_feed';continue
        try:
            store.realtime_value(product,roles[symbol],raw,current,session,intraday,max_age=max_tick_age)
            stamp=datetime.fromisoformat(str(raw['trade_time']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone(timedelta(hours=8)))
        except (ValueError,TypeError,OverflowError,store.ProductUnavailable):
            issues[symbol]='invalid_or_expired_source_tick';continue
        valid[symbol]=raw
        if intraday and not live_clock:valid_until=min(valid_until,stamp.timestamp()+TTL)
        elif intraday and live_clock:valid_until=min(valid_until,max(stamp.timestamp()+TTL,captured+90))
    if not valid or valid_until<=time.time():raise store.ProductUnavailable('Whole feed has no fresh governed quotes')
    observed=datetime.fromtimestamp(captured,timezone.utc).isoformat()
    audit={'methodVersion':VERSION,'providerRowCount':len(rows),'expectedScopes':len(roles),'coveredScopes':len(valid),
           'missingScopes':len(issues),'expectedSymbolsHash':hashlib.sha256(','.join(sorted(roles)).encode()).hexdigest(),
           'coveredSymbolsHash':hashlib.sha256(','.join(sorted(valid)).encode()).hexdigest(),
           'missingSymbolsHash':hashlib.sha256(','.join(sorted(issues)).encode()).hexdigest(),
           'issuesSample':dict(list(issues.items())[:50]),'providerUnmatchedCount':len(set(source)-set(roles)),
           'observed_at':captured,'valid_until':captured+TTL,'earliest_tick_expiry':valid_until}
    conn=store.get_connection()
    try:
        realtime_archive.ensure(conn)
        conn.execute('BEGIN');cur=conn.cursor();facts=[];headers=[];meta=[]
        for symbol,raw in valid.items():
            identity=uuid.uuid4().hex;payload=json.dumps(raw,sort_keys=True,ensure_ascii=False,allow_nan=False)
            key=hashlib.sha256(('0:'+payload).encode()).hexdigest()
            digest=hashlib.sha256((identity+'\n'+key+'\n'+payload).encode()).hexdigest()
            facts.append((identity,key,payload,digest));headers.append((identity,dataset,symbol,session,session,observed,1,'tushare'))
            meta.append((identity,store.DATASETS[dataset][0],json.dumps(store.DATASET_UNITS.get(dataset,{})),json.dumps({'scope':symbol,'complete_provider_observation':True,'historical_point_in_time':False,'batch_method':VERSION}),'market-snapshot-v1'))
        for index in range(0,len(headers),BATCH_SIZE):
            cur.executemany('INSERT INTO open_market_record(snapshot_id,record_key,payload,payload_hash) VALUES(%s,%s,%s,%s)',facts[index:index+BATCH_SIZE])
            cur.executemany('INSERT INTO open_market_snapshot(snapshot_id,dataset,subject,start_date,end_date,captured_at,row_count,provider) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',headers[index:index+BATCH_SIZE])
            cur.executemany('INSERT INTO open_market_snapshot_meta(snapshot_id,provider_api,unit_spec,coverage_spec,schema_version) VALUES(%s,%s,%s,%s,%s)',meta[index:index+BATCH_SIZE])
        generation=store.save_snapshot(FEED_DATASETS[dataset],'*',session,session,[audit],conn=conn,commit=False,captured_at=observed)
        # The row-wise copies serve current reads only. A generation older than
        # twice the source TTL moves whole into the realtime archive, a few
        # generations per cycle, with its records and metadata removed together.
        cutoff=datetime.fromtimestamp(captured-2*TTL,timezone.utc).isoformat()
        cur.execute('SELECT DISTINCT captured_at FROM open_market_snapshot WHERE dataset IN (%s,%s) AND captured_at<%s ORDER BY captured_at LIMIT %s',(dataset,FEED_DATASETS[dataset],cutoff,ARCHIVE_GENERATIONS_PER_CYCLE))
        for stamp in [r['captured_at'] for r in cur.fetchall()]:
            cur.execute('SELECT s.snapshot_id,s.dataset,s.subject,s.start_date,r.record_key,r.payload FROM open_market_snapshot s LEFT JOIN open_market_record r ON r.snapshot_id=s.snapshot_id WHERE s.dataset IN (%s,%s) AND s.captured_at=%s ORDER BY s.dataset,s.subject,r.record_key',(dataset,FEED_DATASETS[dataset],stamp))
            members=cur.fetchall()
            rows=[{'dataset':m['dataset'],'subject':m['subject'],'session':str(m['start_date']),'record_key':m['record_key'],
                   'data':None if m['payload'] is None else json.loads(m['payload'])} for m in members]
            realtime_archive.archive(conn,'market_realtime:'+dataset,dataset+'@'+str(stamp),datetime.fromisoformat(str(stamp)).timestamp(),rows)
            expired=sorted({m['snapshot_id'] for m in members})
            for index in range(0,len(expired),400):
                ids=expired[index:index+400];marks=','.join(['%s']*len(ids))
                for table in ('open_market_record','open_market_snapshot_meta','open_market_snapshot'):
                    cur.execute('DELETE FROM '+table+' WHERE snapshot_id IN ('+marks+')',tuple(ids))
        conn.commit()
    except BaseException:
        conn.rollback();raise
    finally:conn.close()
    return {'quality':{'status':'partial' if issues else 'ready','complete':not issues,'row_count':len(valid),'verified_empty':False,
            'coverage_start':session,'coverage_end':session,'source':'tushare:'+store.DATASETS[dataset][0],
            'method_version':VERSION,'observed_at':captured,'valid_until':valid_until,'snapshot_id':generation,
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


def latest_quotes(dataset,symbols):
    """Read every requested latest member and its checksum with bounded SQL."""
    if dataset not in {x[0] for x in KINDS.values()} or not 1<=len(symbols)<=2000 or len(set(symbols))!=len(symbols):raise ValueError('Invalid realtime reader scope')
    conn=store.get_connection();result={};now=time.time()
    try:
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
    finally:conn.close()
