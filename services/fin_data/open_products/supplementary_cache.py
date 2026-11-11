"""Indexed supplementary facts, proven windows and explicit offline migration."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math
import time
import uuid

from open_products import store as reviewed
from open_products.contracts import compile_model

NUMBERS = {190,191,193,196,200,218,219,220,221,276,277,281,286,287,291,299}
DATES = {190:'date',191:'date',193:'date',196:'endDt',200:'endDate',218:'endDate',219:'endDate',220:'endDate',221:'date',281:'reportDateEnd',286:'tradeDate',287:'tradeDate',299:'tradeDate'}
EXTENSIONS = {}
ROWS = {}
for _n in NUMBERS:
    _data = reviewed.ENTRIES['api-'+str(_n)]['responseSchema']['properties']['data']
    ROWS[_n] = compile_model('NativeSupplementary'+str(_n), _data.get('items',_data), response=True)

DDL = (
'''CREATE TABLE IF NOT EXISTS open_supplementary_batch(
 batch_id VARCHAR(32) PRIMARY KEY, product_id INTEGER NOT NULL,scope_kind VARCHAR(20) NOT NULL,
 scope_key VARCHAR(128) NOT NULL,window_start VARCHAR(10) NOT NULL,window_end VARCHAR(10) NOT NULL,
 source_name VARCHAR(128) NOT NULL,method_version VARCHAR(128) NOT NULL,evidence_hash VARCHAR(64) NOT NULL,
 units_json LONGTEXT NOT NULL,recorded_at DOUBLE NOT NULL,row_count INTEGER NOT NULL)''',
'''CREATE TABLE IF NOT EXISTS open_supplementary_fact(
 batch_id VARCHAR(32) NOT NULL,record_key VARCHAR(64) NOT NULL,event_date VARCHAR(10),security_code VARCHAR(128),
 indicator_code VARCHAR(64),currency_code VARCHAR(16),industry_code VARCHAR(64),match_text VARCHAR(500),
 payload_json LONGTEXT NOT NULL,payload_hash VARCHAR(64) NOT NULL,PRIMARY KEY(batch_id,record_key))''')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',',':'))


def initialize(conn):
    """Operator command only, never called in a query or startup hook."""
    for statement in DDL:
        conn.execute(statement)
    from core.db_config import is_mysql
    # Deliberately do not bless legacy unverified bytes by backfilling a hash.
    columns = (_rows(conn, 'SHOW COLUMNS FROM open_supplementary_fact') if is_mysql()
               else _rows(conn, 'PRAGMA table_info(open_supplementary_fact)'))
    if 'payload_hash' not in {row.get('Field', row.get('name')) for row in columns}:
        conn.execute('ALTER TABLE open_supplementary_fact ADD COLUMN payload_hash VARCHAR(64)')
    from core.schema_ddl import drop_column
    from core.db_config import is_mysql as _mysql
    if _mysql():
        cursor = conn.cursor()
        cursor.execute("SHOW INDEX FROM open_supplementary_batch WHERE Key_name=%s", ('ix_supplementary_scope',))
        if cursor.fetchone() is not None:
            conn.execute('DROP INDEX ix_supplementary_scope ON open_supplementary_batch')
        close = getattr(cursor, 'close', None)
        if close is not None:
            close()
    else:
        conn.execute('DROP INDEX IF EXISTS ix_supplementary_scope')
    drop_column(conn, 'open_supplementary_batch', 'valid_until')
    for name,table,columns in [('ix_supplementary_scope','open_supplementary_batch','product_id,scope_kind,scope_key'),
                               ('ix_supplementary_latest','open_supplementary_batch','product_id,scope_kind,scope_key,recorded_at'),
                               ('ix_supplementary_fact','open_supplementary_fact','batch_id,event_date,security_code')]:
        if is_mysql():
            cursor=conn.cursor();cursor.execute('SHOW INDEX FROM '+table+' WHERE Key_name=%s',(name,))
            if cursor.fetchone() is None:
                conn.execute('CREATE INDEX '+name+' ON '+table+'('+columns+')')
        else:
            conn.execute('CREATE INDEX IF NOT EXISTS '+name+' ON '+table+'('+columns+')')
    conn.commit()


def _rows(conn, sql, params=()):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return [dict(row) for row in cur.fetchall()]
    finally:
        close=getattr(cur,'close',None)
        if close is not None:
            close()


def scopes(number, query):
    profile=EXTENSIONS.get(number,{})
    if profile.get('indicator_selector'):
        selector=profile['indicator_selector'];values=query.get(selector) or sorted(profile['allowed'][selector])
        if not values or len(values)>50 or len(values)!=len(set(values)):
            raise ValueError('Invalid indicator scope')
        return 'indicator',[str(value) for value in values]
    kinds = {number: profile['scope'] for number,profile in EXTENSIONS.items() if profile.get('scope')}
    kinds.update({221:('stock','stockCode','stockCodes'),276:('stock','stockCode','stockCodes'),
             281:('stock','stockCode','stockCodes'),286:('future','futureCode','futureCodes'),
             287:('future','futureCode','futureCodes'),291:('bond','bondCode','bondCodes'),
             299:('spot','spotCode','spotCodes')})
    if number not in kinds:
        return 'global',['*']
    kind,single,multiple = kinds[number]
    values = query.get(multiple) or ([query[single]] if query.get(single) else [])
    if number == 287 and not values:
        from .supplementary_mappings import METALS
        return 'future', sorted(METALS)
    if not values or len(values)>20 or len(set(values))!=len(values) or any(not isinstance(x,str) or not x or len(x)>128 for x in values):
        raise ValueError('A bounded real product selector is required')
    return kind,values


def validate_query(number, query):
    if number not in NUMBERS:
        raise ValueError('Unsupported native product')
    request_model = EXTENSIONS[number]['request'] if number in EXTENSIONS else reviewed.MODELS['api-'+str(number)][0]
    parsed = request_model.model_validate(query).model_dump(mode='json',exclude_none=True)
    if any(isinstance(query.get(key),bool) for key in ('pageNum','pageSize','klinePeriod')):
        raise ValueError('Boolean query number')
    if number == 281 and parsed.get('productCodes'):
        raise ValueError('Unverified vendor product-code taxonomy')
    if number == 277 and not (parsed.get('industryCode') or parsed.get('industryName')):
        raise ValueError('Industry code or name is required')
    if number == 286 and parsed.get('klinePeriod',1) != 1:
        raise ValueError('Session aggregation is not a minute bar')
    if number == 196 and not set(parsed.get('indCodes') or ['150000075'])<={'150000075'}:
        raise ValueError('Unverified social financing components')
    if number == 200:
        from .supplementary_mappings import DR
        if not set(parsed.get('indicatorCodes') or DR)<=set(DR):
            raise ValueError('Unknown DR code')
    if number == 193:
        allowed=set(reviewed.ENTRIES['api-193']['requestSchema']['properties']['currencyCode']['items']['enum'])
        if not set(parsed.get('currencyCode') or [])<=allowed:
            raise ValueError('Unknown FX currency')
    for single,multiple in [('bondCode','bondCodes'),('futureCode','futureCodes')]:
        if parsed.get(single) is not None and parsed.get(multiple) is not None:
            raise ValueError('Conflicting single/list selectors')
    if number in {218,219,220}:
        from .supplementary_eia import SERIES
        if not set(parsed.get('indicatorCodes') or SERIES[number])<=set(SERIES[number]):
            raise ValueError('Unsupported official EIA indicator')
    if number in EXTENSIONS:
        profile=EXTENSIONS[number]
        for field, allowed in profile.get('allowed',{}).items():
            values=parsed.get(field)
            if values and not set(values if isinstance(values,list) else [values])<=set(allowed):
                raise ValueError('Unsupported source indicator/market')
        scope=profile.get('scope')
        if scope and parsed.get(scope[1]) is not None and parsed.get(scope[2]) is not None:
            raise ValueError('Conflicting product selectors')
    scopes(number,parsed)
    return parsed


def publish(conn, number, records, *, scope_kind,scope_key,start,end,source,method,evidence,units,commit=True):
    """Atomic validated publication of real observations; no arbitrary SQL."""
    if number not in NUMBERS:
        raise ValueError('Invalid product/freshness')
    start,end = date.fromisoformat(start).isoformat(),date.fromisoformat(end).isoformat()
    if start>end or not source or not method or not units or len(records)>100000:
        raise ValueError('Invalid source window')
    if scope_kind not in {'global','stock','future','bond','spot','fund','market','indicator'} or len(scope_key)>128:
        raise ValueError('Invalid source role')
    if not records:
        raise ValueError('An unobserved upstream empty result is not a ready dataset')
    prepared,seen,size = [],set(),0
    for record in records:
        row = ROWS[number].model_validate(record['data']).model_dump(mode='json',exclude_none=True)
        _business_fact(number, row)
        key = hashlib.sha256(canonical([scope_kind,scope_key,record['key']]).encode()).hexdigest()
        if key in seen:
            raise ValueError('Duplicate natural record identity')
        seen.add(key)
        when = row.get(DATES.get(number,''))
        if when is not None and not start<=date.fromisoformat(when).isoformat()<=end:
            raise ValueError('Observation outside verified window')
        code = next((row[key] for key in ('stockCode','stockOde','futureCode','bondCode','spotCode','fundCode','marketName') if key in row),None)
        if scope_kind=='indicator':
            code=str(row.get('indCode',row.get('indicatorCode',row.get('indexCode'))))
        if scope_kind!='global' and code!=scope_key:
            raise ValueError('Observation role mismatch')
        if any(isinstance(v,float) and not math.isfinite(v) for v in row.values()):
            raise ValueError('Nonfinite financial data')
        payload = canonical(row)
        size += len(payload.encode())
        if size>12000000 or len(payload.encode())>1000000:
            raise ValueError('Observation budget exceeded')
        prepared.append((key,when,code,str(row.get('indCode',row.get('indicatorCode',row.get('indexCode','')))) or None,
                         row.get('currencyCode'),row.get('industryCode'),row.get('industryName'),payload))
    stamp,batch = time.time(),uuid.uuid4().hex
    try:
        conn.execute('INSERT INTO open_supplementary_batch VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                     (batch,number,scope_kind,scope_key,start,end,source,method,
                      hashlib.sha256(canonical(evidence).encode()).hexdigest(),canonical(units),stamp,len(prepared)))
        for row in prepared:
            values = (batch, *row)
            conn.execute('INSERT INTO open_supplementary_fact VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                         (*values, _checksum(values)))
        if commit:conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {'batch':batch,'rows':len(records),'product':number,'observed_at':stamp}


MEASURES = {
    190: ('totalSocialFinStockBn',), 191: ('openRate','closeRate','weightedAvgRate','weightedAvgRateBond'),
    193: ('exchangeRate',), 196: ('dataVal',), 200: ('dataValue',),
    218: ('dataValue',), 219: ('dataValue',), 220: ('dataValue',), 221: ('question',),
    276: ('stockName',), 277: ('industryName',), 281: ('productIncome','productProfit'),
    286: ('closePrice',), 287: ('warehouseReceiptQuantity',), 291: ('bondName',), 299: ('lastPrice',),
}


def register(profiles):
    """Register finite source-owned profiles at import, never from HTTP input."""
    for number,profile in profiles.items():
        if number in NUMBERS and number not in EXTENSIONS:
            raise ValueError('Existing source profile cannot be replaced')
        NUMBERS.add(number)
        EXTENSIONS[number]=profile
        ROWS[number]=profile['row']
        MEASURES[number]=profile['measures']
        if profile.get('date'):
            DATES[number]=profile['date']


def _business_fact(number, row):
    if not any(value is not None and not isinstance(value, bool) and
               (not isinstance(value, str) or bool(value.strip()))
               for value in (row.get(key) for key in MEASURES[number])):
        raise ValueError('Identity-only supplementary fact')


def _checksum(values):
    # Bind the payload to its immutable batch, natural identity and indexed selectors.
    return hashlib.sha256(canonical(list(values)).encode()).hexdigest()


def _verify_batches(conn, chosen):
    ids = [job['batch_id'] for job in chosen]
    selection = 'batch_id IN (' + ','.join('%s' for _ in ids) + ')'
    from core.db_config import is_mysql
    byte_length = 'LENGTH(payload_json)' if is_mysql() else 'LENGTH(CAST(payload_json AS BLOB))'
    counts = _rows(conn, 'SELECT batch_id, COUNT(*) n, SUM(' + byte_length + ') bytes '
                   'FROM open_supplementary_fact WHERE ' + selection + ' GROUP BY batch_id', tuple(ids))
    actual = {item['batch_id']: item for item in counts}
    if any(type(job['row_count']) is not int or job['row_count'] <= 0 or
           actual.get(job['batch_id'], {}).get('n') != job['row_count'] for job in chosen):
        raise LookupError('Supplementary batch manifest is incomplete; recollect source')
    # A bounded full-window integrity pass also protects rows on other pages/scopes.
    if sum(item['n'] for item in counts) > 500000 or sum(item['bytes'] or 0 for item in counts) > 64000000:
        raise LookupError('Supplementary integrity window budget exceeded')
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT batch_id,record_key,event_date,security_code,indicator_code,currency_code,'
                       'industry_code,match_text,payload_json,payload_hash FROM open_supplementary_fact WHERE ' +
                       selection, tuple(ids))
        while True:
            record = cursor.fetchone()
            if record is None:
                break
            record = dict(record)
            columns = ('batch_id','record_key','event_date','security_code','indicator_code','currency_code',
                       'industry_code','match_text','payload_json')
            if record['payload_hash'] != _checksum(tuple(record[column] for column in columns)):
                raise LookupError('Supplementary fact integrity failed; recollect source')
    finally:
        close = getattr(cursor, 'close', None)
        if close is not None:
            close()


def _covers(jobs,start,end):
    cursor = date.fromisoformat(start).toordinal()
    for job in sorted(jobs,key=lambda x:x['window_start']):
        left,right = (date.fromisoformat(job[key]).toordinal() for key in ('window_start','window_end'))
        if left>cursor:
            return False
        cursor=max(cursor,right+1)
        if cursor>date.fromisoformat(end).toordinal():
            return True
    return False


def read(conn, number, query):
    query = validate_query(number,query)
    kind,selected = scopes(number,query)
    strict = bool(query.get('beginDate') or query.get('endDate'))
    start,end = query.get('beginDate','2020-01-01'),query.get('endDate',date.today().isoformat())
    if start>end:
        raise ValueError('Reversed dates')
    # The newest batch per scope wins; a later correction stays a tombstone for older data.
    window_sql = ' AND window_start<=%s AND window_end>=%s' if strict and number in DATES else ''
    window_params = (end,start) if window_sql else ()
    if number in DATES:
        jobs = _rows(conn,'SELECT * FROM open_supplementary_batch WHERE product_id=%s AND scope_kind=%s '
                     'AND scope_key IN ('+','.join('%s' for _ in selected)+')'+window_sql+
                     ' ORDER BY recorded_at DESC,batch_id DESC LIMIT 2001', (number,kind,*selected,*window_params))
    else:
        # Only the newest version is read; older ones are kept, not counted.
        jobs = [job for selection in selected for job in _rows(conn,
                'SELECT * FROM open_supplementary_batch WHERE product_id=%s AND scope_kind=%s AND scope_key=%s '
                'ORDER BY recorded_at DESC,batch_id DESC LIMIT 1', (number,kind,selection))]
    if len(jobs)>2000:
        raise LookupError('Supplementary version selection budget exceeded')
    chosen=[]
    for selection in selected:
        scoped=[job for job in jobs if job['scope_key']==selection]
        if not scoped:
            raise LookupError('Unverified product window')
        # The most recently published source/method is authoritative for this
        # scope. Never fall back to an older authority because it is fresh/full.
        authority=(scoped[0]['source_name'],scoped[0]['method_version'])
        group=[job for job in scoped if (job['source_name'],job['method_version'])==authority]
        # CFETS publishes one day at a time. A range returns the snapshot days
        # that actually fall inside it; missing days are not filled in.
        if strict and number in DATES and number != 193 and not _covers(group,start,end):
            raise LookupError('Unverified product window')
        if number in DATES:
            retained=[]
            for job in group:
                left=max(job['window_start'],start) if strict else job['window_start']
                right=min(job['window_end'],end) if strict else job['window_end']
                if left<=right and not _covers(retained,left,right):
                    retained.append(job)
            chosen.extend(retained)
        else:
            chosen.extend(group[:1])
    _verify_batches(conn, chosen)
    ids=[job['batch_id'] for job in chosen]
    base='batch_id IN ('+','.join('%s' for _ in ids)+')'
    params=list(ids)+list(ids)
    conditions=['revision_rank=1']
    if strict and number in DATES:
        conditions.extend(['event_date>=%s','event_date<=%s']);params.extend((start,end))
    for key,column in (('indCodes','indicator_code'),('indicatorCodes','indicator_code'),('indexCodes','indicator_code'),('currencyCode','currency_code')):
        values=query.get(key)
        if values:
            conditions.append(column+' IN ('+','.join('%s' for _ in values)+')');params.extend(values)
    if query.get('industryCode'):
        conditions.append('industry_code=%s');params.append(query['industryCode'])
    if query.get('industryName'):
        conditions.append("match_text LIKE %s ESCAPE '!'")
        params.append('%'+query['industryName'].replace('!','!!').replace('%','!%').replace('_','!_')+'%')
    for argument, field, mode in EXTENSIONS.get(number, {}).get('string_filters', ()):
        value = query.get(argument)
        if value is None:
            continue
        if not isinstance(value, str) or not 1 <= len(value) <= 200:
            raise ValueError('Invalid text selector')
        from core.db_config import is_mysql
        expression = "JSON_EXTRACT(payload_json,'$." + field + "')"
        if is_mysql():
            expression = 'JSON_UNQUOTE(' + expression + ')'
        if mode == 'contains':
            conditions.append(expression + " LIKE %s ESCAPE '!'")
            params.append('%' + value.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%')
        else:
            conditions.append(expression + '=%s')
            params.append(value)
    if number==286:
        conditions.append("JSON_EXTRACT(payload_json,'$.klinePeriod')=%s");params.append(query.get('klinePeriod',1))
    cte=('WITH ranked AS (SELECT f.*,ROW_NUMBER() OVER(PARTITION BY f.record_key ORDER BY b.recorded_at DESC,f.batch_id DESC) revision_rank '
         'FROM open_supplementary_fact f JOIN open_supplementary_batch b ON b.batch_id=f.batch_id WHERE f.'+base+
         ' AND NOT EXISTS (SELECT 1 FROM open_supplementary_batch newer WHERE newer.batch_id IN ('+','.join('%s' for _ in ids)+') '
         'AND newer.scope_kind=b.scope_kind AND newer.scope_key=b.scope_key '
         'AND (newer.recorded_at>b.recorded_at OR (newer.recorded_at=b.recorded_at AND newer.batch_id>b.batch_id)) '
         'AND (f.event_date IS NULL OR (f.event_date>=newer.window_start AND f.event_date<=newer.window_end)))) ')
    where=' WHERE '+' AND '.join(conditions)
    total=_rows(conn,cte+'SELECT COUNT(*) total FROM ranked'+where,tuple(params))[0]['total']
    page,size=query.get('pageNum',1),query.get('pageSize',100)
    data=_rows(conn,cte+'SELECT payload_json FROM ranked'+where+' ORDER BY event_date,security_code,record_key LIMIT %s OFFSET %s',
               (*params,size,(page-1)*size))
    rows=[ROWS[number].model_validate(json.loads(item['payload_json'])).model_dump(mode='json',exclude_none=True) for item in data]
    for row in rows:
        _business_fact(number, row)
    return dict(source='native_supplementary_v1',product=number,items=rows,total=total,page=page,page_size=size,
                methods=sorted({job['method_version'] for job in chosen}),
                verified_windows=sorted({(job['scope_key'],job['window_start'],job['window_end']) for job in chosen}))
