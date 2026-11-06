"""Complete paginated daily announcement catalog with governed issuer roles.

This offline writer also updates the legacy text_announcement index. Native
products read immutable daily versions and per-issuer physical count proofs.
No request handler can create a table or call a provider.
"""
from datetime import date,datetime,timedelta,timezone
import hashlib,json,re,time,uuid
from urllib.parse import urlsplit,urlunsplit

VERSION='tushare-anns-d-governed-day-v1'
DDL=(
'''CREATE TABLE IF NOT EXISTS open_announcement_catalog_batch(
 batch_id VARCHAR(32) PRIMARY KEY,day VARCHAR(10) NOT NULL,captured_at DOUBLE NOT NULL,
 row_count INTEGER NOT NULL,provider_count INTEGER NOT NULL,complete INTEGER NOT NULL)''',
'''CREATE TABLE IF NOT EXISTS open_announcement_catalog_scope(
 batch_id VARCHAR(32) NOT NULL,symbol VARCHAR(32) NOT NULL,row_count INTEGER NOT NULL,
 PRIMARY KEY(batch_id,symbol))''',
'''CREATE TABLE IF NOT EXISTS open_announcement_catalog_fact(
 batch_id VARCHAR(32) NOT NULL,record_key VARCHAR(64) NOT NULL,ann_id VARCHAR(64) NOT NULL,
 symbol VARCHAR(32) NOT NULL,instrument_id BIGINT NOT NULL,title VARCHAR(256) NOT NULL,
 publish_date VARCHAR(10) NOT NULL,url VARCHAR(1000) NOT NULL,checksum VARCHAR(64) NOT NULL,
 PRIMARY KEY(batch_id,record_key))''',
'''CREATE TABLE IF NOT EXISTS text_announcement(
 id INTEGER PRIMARY KEY AUTOINCREMENT,ann_id VARCHAR(64) NOT NULL UNIQUE,title VARCHAR(256),
 publish_date DATE,instrument_id BIGINT,type VARCHAR(32),url VARCHAR(1000),content_summary TEXT)''')


def migrate(conn):
    from core.db_config import is_mysql
    for sql in DDL:
        if is_mysql() and 'AUTOINCREMENT' in sql:sql=sql.replace('id INTEGER PRIMARY KEY AUTOINCREMENT','id BIGINT PRIMARY KEY AUTO_INCREMENT')
        conn.execute(sql)
    for name,table,columns in [('ix_ann_catalog_day','open_announcement_catalog_batch','day,captured_at'),
                               ('ix_ann_catalog_scope','open_announcement_catalog_fact','batch_id,symbol')]:
        if is_mysql():
            cur=conn.cursor();cur.execute('SHOW INDEX FROM '+table+' WHERE Key_name=%s',(name,));exists=cur.fetchone()
            if not exists:conn.execute('CREATE INDEX '+name+' ON '+table+'('+columns+')')
        else:conn.execute('CREATE INDEX IF NOT EXISTS '+name+' ON '+table+'('+columns+')')
    conn.commit()


def canonical(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'),sort_keys=True,allow_nan=False)


def checksum(values):return hashlib.sha256(canonical(list(values)).encode()).hexdigest()


def collect(conn,day,*,call=None,max_pages=100):
    day=date.fromisoformat(day).isoformat()
    if day>datetime.now(timezone(timedelta(hours=8))).date().isoformat() or not 1<=max_pages<=100:raise ValueError('Invalid catalog day/page bound')
    if call is None:
        from clients.tushare_client_pool import call
    cur=conn.cursor();cur.execute('SELECT id,symbol,instrument_type,is_index,market,currency,governance_flag FROM core_instruments WHERE symbol IS NOT NULL LIMIT 100001')
    masters={row['symbol']:dict(row) for row in cur.fetchall()}
    if not masters or len(masters)>100000:raise ValueError('Governed source universe unavailable')
    output={};seen_pages=set();raw_count=0;size=0;limit=1000;closed_roles=None;excluded=0;duplicates=0
    def known_closed():
        """Historical closed listings need no active issuer role, but cannot be
        identified by code prefix or by guessing an unknown role is delisted."""
        output=set();seen=set()
        for offset in range(0,10000,1000):
            value=call('stock_basic',list_status='D',fields='ts_code,list_status',limit=1000,offset=offset,ttl=0)
            entries=value.to_dict('records') if hasattr(value,'to_dict') else value
            if not isinstance(entries,list) or any(not isinstance(row,dict) or row.get('list_status')!='D' or not isinstance(row.get('ts_code'),str) for row in entries):raise ValueError('Announcement role needs governed master refresh')
            digest=hashlib.sha256(canonical(entries).encode()).hexdigest()
            if entries and digest in seen:raise ValueError('Historical role source ignored pagination')
            seen.add(digest);output.update(row['ts_code'] for row in entries if re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',row['ts_code']))
            if len(entries)<1000:return output
        raise ValueError('Historical role list incomplete')
    for page in range(max_pages):
        value=call('anns_d',start_date=day.replace('-',''),end_date=day.replace('-',''),fields='ts_code,ann_date,title,url',limit=limit,offset=page*limit,ttl=0)
        rows=value.to_dict('records') if hasattr(value,'to_dict') else value
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):raise ValueError('Catalog provider did not return rows')
        digest=hashlib.sha256(canonical(rows).encode()).hexdigest()
        if rows and digest in seen_pages:raise ValueError('Catalog provider ignored pagination')
        seen_pages.add(digest);raw_count+=len(rows)
        for row in rows:
            symbol=row.get('ts_code');master=masters.get(symbol)
            if master is None:
                # A new unknown A-share-like role must trigger master refresh,
                # never silently disappear from a claimed complete A universe.
                if isinstance(symbol,str) and re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol):
                    if closed_roles is None:closed_roles=known_closed()
                    if symbol not in closed_roles:
                        from core.non_a_source_roles import proven_non_a
                        if not proven_non_a(conn,symbol):raise ValueError('Announcement role needs governed master refresh')
                excluded+=1;continue
            if not (master['instrument_type']=='equity' and master['is_index']==0 and master['market'] in {'SH','SZ','BJ'} and master['currency']=='CNY' and master['governance_flag']=='active'):
                excluded+=1;continue
            if row.get('ann_date')!=day.replace('-','') or not isinstance(row.get('title'),str) or not 1<=len(row['title'])<=256:raise ValueError('Catalog date/title invalid')
            url=str(row.get('url') or '');parsed=urlsplit(url)
            if parsed.scheme not in {'http','https'} or parsed.username or parsed.password or parsed.port not in (None,80,443) or not parsed.hostname or not any(parsed.hostname==h or parsed.hostname.endswith('.'+h) for h in ('cninfo.com.cn','sse.com.cn','szse.cn','bse.cn')):raise ValueError('Catalog publisher not approved')
            url=urlunsplit(('https',parsed.hostname,parsed.path,parsed.query,''))
            match=re.fullmatch(r'([A-Za-z0-9_-]{1,64})\.pdf',parsed.path.rsplit('/',1)[-1],re.I)
            if not match:raise ValueError('Provider announcement ID absent')
            ann_id=match[1];key=(ann_id,symbol);entry={'ann_id':ann_id,'symbol':symbol,'instrument_id':master['id'],'title':row['title'],'publish_date':day,'url':url}
            if key in output and output[key]!=entry:raise ValueError('Conflicting announcement identity')
            if key in output:duplicates+=1;continue
            output[key]=entry;size+=len(canonical(entry).encode())
            if size>24000000:raise ValueError('Catalog day exceeds bounded publication size')
        if len(rows)<limit:break
    else:raise ValueError('Catalog pagination is incomplete')
    batch=uuid.uuid4().hex;counts={};captured=time.time()
    try:
        for (ann_id,symbol),entry in sorted(output.items()):
            key=hashlib.sha256(canonical([ann_id,symbol]).encode()).hexdigest()
            values=(batch,key,ann_id,symbol,entry['instrument_id'],entry['title'],day,entry['url'])
            conn.execute('INSERT INTO open_announcement_catalog_fact VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)',(*values,checksum(values)))
            counts[symbol]=counts.get(symbol,0)+1
            conn.execute('INSERT OR IGNORE INTO text_announcement(ann_id,title,publish_date,instrument_id,url) VALUES(%s,%s,%s,%s,%s)',(ann_id,entry['title'],day,entry['instrument_id'],entry['url']))
            # A shared multi-issuer PDF retains every exact role in the new
            # immutable catalog; the legacy single-role index keeps its first.
            conn.execute('UPDATE text_announcement SET title=%s,publish_date=%s,url=%s WHERE ann_id=%s',(entry['title'],day,entry['url'],ann_id))
        for symbol,count in counts.items():conn.execute('INSERT INTO open_announcement_catalog_scope VALUES(%s,%s,%s)',(batch,symbol,count))
        conn.execute('INSERT INTO open_announcement_catalog_batch VALUES(%s,%s,%s,%s,%s,1)',(batch,day,captured,len(output),raw_count))
        conn.commit()
    except BaseException:conn.rollback();raise
    return {'batch_id':batch,'rows':len(output),'provider_rows':raw_count,'excluded_non_target_rows':excluded,
            'duplicate_natural_rows':duplicates,'day':day,'observed_at':captured,'method_version':VERSION}


def read(conn,symbol,start,end,*,return_observed=False):
    left,right=date.fromisoformat(start),date.fromisoformat(end);cur=conn.cursor()
    if left>right or (right-left).days>3660:raise ValueError('Invalid catalog read window')
    cur.execute('SELECT * FROM (SELECT b.*,ROW_NUMBER() OVER(PARTITION BY day ORDER BY captured_at DESC,batch_id DESC) version_rank FROM open_announcement_catalog_batch b WHERE day>=%s AND day<=%s) chosen WHERE version_rank=1 ORDER BY day',(start,end))
    batches=[dict(row) for row in cur.fetchall()]
    if len(batches)!=(right-left).days+1 or any(row['complete']!=1 for row in batches):raise LookupError('Announcement catalog window not completely collected')
    identities=[row['batch_id'] for row in batches];ph=','.join('%s' for _ in identities);days={row['batch_id']:row['day'] for row in batches}
    # Narrow per-scope counts also prove a whole issuer scope was not removed
    # together with its facts. This is one grouped SQL, not thousands of
    # per-day network round trips per company on a multi-year backfill.
    cur.execute('SELECT batch_id,SUM(row_count) total FROM open_announcement_catalog_scope WHERE batch_id IN ('+ph+') GROUP BY batch_id',tuple(identities))
    totals={row['batch_id']:row['total'] for row in cur.fetchall()}
    if any(totals.get(row['batch_id'],0)!=row['row_count'] for row in batches):raise LookupError('Catalog complete scope inventory differs from original manifest')
    cur.execute('SELECT batch_id,row_count FROM open_announcement_catalog_scope WHERE batch_id IN ('+ph+') AND symbol=%s',(*identities,symbol))
    expected={row['batch_id']:row['row_count'] for row in cur.fetchall()}
    cur.execute('SELECT batch_id,record_key,ann_id,symbol,instrument_id,title,publish_date,url,checksum FROM open_announcement_catalog_fact WHERE batch_id IN ('+ph+') AND symbol=%s ORDER BY publish_date,record_key LIMIT 5001',(*identities,symbol));rows=cur.fetchall()
    if len(rows)>5000:raise ValueError('Split catalog issuer window, never truncate')
    output=[];counts={}
    for item in rows:
        row=dict(item);values=tuple(row[key] for key in ('batch_id','record_key','ann_id','symbol','instrument_id','title','publish_date','url'))
        if row['checksum']!=checksum(values) or row['symbol']!=symbol or row['publish_date']!=days[row['batch_id']]:raise LookupError('Issuer catalog content/role integrity failed')
        counts[row['batch_id']]=counts.get(row['batch_id'],0)+1;output.append(row)
    if any(type(expected.get(identity,0)) is not int or counts.get(identity,0)!=expected.get(identity,0) for identity in identities):raise LookupError('Issuer catalog physical count differs from complete manifest')
    observed=min(float(batch['captured_at']) for batch in batches)
    return (output,observed) if return_observed else output
