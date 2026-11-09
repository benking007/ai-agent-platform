"""Offline Tushare convertible-bond mirror with atomic complete batches."""
from __future__ import annotations
from datetime import date,datetime,timezone,timedelta
from decimal import Decimal
import hashlib,json,math,re,uuid
import httpx

APIS={'basic':'cb_basic','coupons':'cb_rate','ratings':'cb_rating','daily':'cb_daily','valuation':'cb_daily'}


def initialize(conn,mysql=False):
    suffix=' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4' if mysql else ''
    cur=conn.cursor()
    cur.execute('''CREATE TABLE IF NOT EXISTS open_cb_batch(
      batch_id VARCHAR(40) PRIMARY KEY,source_api VARCHAR(24) NOT NULL,symbol VARCHAR(16) NOT NULL,
      short_code VARCHAR(6) NOT NULL,window_start VARCHAR(10) NOT NULL,window_end VARCHAR(10) NOT NULL,
      observed_at VARCHAR(32) NOT NULL,row_count INTEGER NOT NULL)'''+suffix)
    cur.execute('''CREATE TABLE IF NOT EXISTS open_cb_row(
      batch_id VARCHAR(40) NOT NULL,row_key VARCHAR(64) NOT NULL,observed_date VARCHAR(10) NOT NULL,
      payload_json LONGTEXT NOT NULL,checksum VARCHAR(64) NOT NULL,
      PRIMARY KEY(batch_id,observed_date,row_key))'''+suffix)
    conn.commit()


def fetch(kind,symbol,start,end,token,client=None):
    from clients.tushare_transport import post as tushare_post
    if kind not in APIS or not re.fullmatch(r'\d{6}\.(SH|SZ)',symbol):raise ValueError('explicit convertible symbol required')
    params={'ts_code':symbol}
    if start and end:
        first=date.fromisoformat(start);last=date.fromisoformat(end)
        if not 0<=(last-first).days<=366:raise ValueError('history batch must be <=366 calendar days')
        if kind in {'daily','valuation','ratings','plans'}:params.update(start_date=first.strftime('%Y%m%d'),end_date=last.strftime('%Y%m%d'))
    elif kind in {'daily','valuation','plans'}:raise ValueError('explicit bounded history required')
    fields='ts_code,trade_date,pre_close,open,high,low,close,pct_chg,amount,bond_value,bond_over_rate,cb_value,cb_over_rate' if APIS[kind]=='cb_daily' else ''
    if kind=='coupons':fields='ts_code,rate_freq,rate_start_date,rate_end_date,coupon_rate'
    payload={'api_name':APIS[kind],'token':token,'params':params,'fields':fields}
    if client is None:
        with httpx.Client(timeout=30,follow_redirects=False) as client:
            response=tushare_post(client,json=payload);response.raise_for_status();body=response.json()
    else:
        response=tushare_post(client,json=payload,timeout=30);response.raise_for_status();body=response.json()
    if body.get('code')!=0:raise RuntimeError('Tushare rejected bond request; inspect source permission/status')
    data=body.get('data') or {};fields=data.get('fields');items=data.get('items')
    if not isinstance(fields,list) or not isinstance(items,list) or len(items)>=2000:raise ValueError('source page incomplete')
    rows=[]
    for values in items:
        if len(values)!=len(fields):raise ValueError('provider columns differ')
        row=dict(zip(fields,values))
        if row.get('ts_code')!=symbol:raise ValueError('provider returned a different security')
        rows.append(row)
    return rows


def iso(value):
    if value is None or value=='':return None
    raw=str(value)
    return date.fromisoformat(raw if '-' in raw else raw[:4]+'-'+raw[4:6]+'-'+raw[6:8]).isoformat()


def stamp_field(api):return {'cb_daily':'trade_date','cb_rate':'rate_start_date','cb_rating':'rating_date','cb_issue':'ann_date'}.get(api)


def publish(conn,kind,symbol,start,end,rows):
    api=APIS[kind];batch=uuid.uuid4().hex;stamp=datetime.now(timezone.utc).isoformat();cur=conn.cursor();seen=set()
    try:
        for row in rows:
            if row.get('ts_code')!=symbol:raise ValueError('security mismatch')
            observed=iso(row.get(stamp_field(api))) if stamp_field(api) else ''
            if api=='cb_daily' and (not observed or not start<=observed<=end):raise ValueError('invalid daily window')
            payload=json.dumps(row,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
            key=hashlib.sha256(payload.encode()).hexdigest()
            if key in seen:raise ValueError('duplicate provider record')
            seen.add(key)
            cur.execute('INSERT INTO open_cb_row(batch_id,row_key,observed_date,payload_json,checksum) VALUES(%s,%s,%s,%s,%s)',(batch,key,observed or '',payload,key))
        cur.execute('INSERT INTO open_cb_batch(batch_id,source_api,symbol,short_code,window_start,window_end,observed_at,row_count) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                    (batch,api,symbol,symbol[:6],start or '0001-01-01',end or '9999-12-31',stamp,len(rows)))
        conn.commit()
    except BaseException:conn.rollback();raise
    return dict(batch=batch,source=api,rows=len(rows),observedAt=stamp,
                observed_at=datetime.fromisoformat(stamp).timestamp(),
                valid_until=(datetime.fromisoformat(stamp)+timedelta(days=2)).timestamp())


def project(kind,raw):
    def num(key,factor=1):
        value=raw.get(key)
        if value is None or value=='':return None
        if isinstance(value,bool):raise ValueError('invalid numeric bond fact')
        result=Decimal(str(value))*Decimal(str(factor))
        if not result.is_finite():raise ValueError('nonfinite bond fact')
        return float(result)
    symbol=raw['ts_code'];code=symbol[:6]
    if kind=='basic':
        row=dict(cbCode=code,cbName=raw.get('bond_short_name'),cbFullName=raw.get('bond_full_name'),stockCode=str(raw.get('stk_code') or '').split('.')[0] or None,
                 stockName=raw.get('stk_short_name'),exchange='S' if symbol.endswith('.SH') else 'Z',maturityYears=num('maturity'),parValue=num('par'),issueSize=num('issue_size',.000001),
                 valueDate=iso(raw.get('value_date')),maturityDate=iso(raw.get('maturity_date')),listDate=iso(raw.get('list_date')),delistDate=iso(raw.get('delist_date')))
    elif kind=='coupons':
        frequency=num('rate_freq')
        if frequency is not None and not frequency.is_integer():raise ValueError('invalid coupon frequency')
        row=dict(bondCode=code,paymentFrequency=int(frequency) if frequency is not None else None,
                 periodStartDate=iso(raw.get('rate_start_date')),periodEndDate=iso(raw.get('rate_end_date')),couponRate=num('coupon_rate'))
    elif kind=='ratings':
        row=dict(bondCode=code,ratingDate=iso(raw.get('rating_date')),publishDate=iso(raw.get('ann_date')),
                 agencyName=raw.get('rating_com_name'),rating=raw.get('rating'))
    elif kind=='daily':
        row=dict(cbCode=code,tradeDate=iso(raw.get('trade_date')),preClose=num('pre_close'),openPrice=num('open'),highPrice=num('high'),lowPrice=num('low'),closePrice=num('close'),pctChange=num('pct_chg'),amount=num('amount',10000),conversionValue=num('cb_value'),conversionPremiumRate=num('cb_over_rate'))
    else:
        row=dict(cbCode=code,tradeDate=iso(raw.get('trade_date')),conversionValue=num('cb_value'),conversionPremiumRate=num('cb_over_rate'),pureBondValue=num('bond_value'),pureBondPremiumRate=num('bond_over_rate'))
        if all(row.get(key) is None for key in ('conversionValue','conversionPremiumRate','pureBondValue','pureBondPremiumRate')):
            raise LookupError('valuation_not_ready')
    if raw.get('cb_type')=='EB':row['cbType']=4
    return {key:value for key,value in row.items() if value is not None}


def read(conn,kind,codes,start=None,end=None,page=1,page_size=100):
    if kind not in APIS or not codes or len(codes)>20:raise ValueError('bounded convertible selector required')
    cur=conn.cursor();batches=[]
    for code in codes:
        bare=code.split('.')[0]
        if '.' in code:
            cur.execute('SELECT batch_id,symbol,row_count,observed_at FROM open_cb_batch WHERE source_api=%s AND symbol=%s AND window_start<=%s AND window_end>=%s ORDER BY observed_at DESC LIMIT 2',
                        (APIS[kind],code.upper(),start or '0001-01-01',end or '9999-12-31'))
        else:
            cur.execute('SELECT batch_id,symbol,row_count,observed_at FROM open_cb_batch WHERE source_api=%s AND short_code=%s AND window_start<=%s AND window_end>=%s ORDER BY observed_at DESC LIMIT 2',
                        (APIS[kind],bare,start or '0001-01-01',end or '9999-12-31'))
        found=[dict(row) for row in cur.fetchall()]
        if not found:raise LookupError('product_window_incomplete')
        if len({row['symbol'] for row in found})>1 and '.' not in code:raise LookupError('ambiguous_security')
        selected=next((row for row in found if '.' not in code or row['symbol']==code),None)
        if selected is None:raise LookupError('security_not_cached')
        observed=datetime.fromisoformat(str(selected['observed_at']))
        if observed.tzinfo is None:observed=observed.replace(tzinfo=timezone.utc)
        if not timedelta(0)<=datetime.now(timezone.utc)-observed<timedelta(days=2):raise LookupError('convertible_cache_expired')
        cur.execute('SELECT COUNT(*) AS n FROM open_cb_row WHERE batch_id=%s',(selected['batch_id'],))
        if cur.fetchone()['n']!=selected['row_count']:raise ValueError('incomplete immutable CB batch')
        batches.append(selected['batch_id'])
    marks=','.join('%s' for _ in batches);where=f'batch_id IN ({marks})';params=list(batches)
    if start:where+=' AND observed_date>=%s';params.append(start)
    if end:where+=' AND observed_date<=%s';params.append(end)
    cur.execute('SELECT COUNT(*) AS n FROM open_cb_row WHERE '+where,tuple(params));total=int(cur.fetchone()['n'])
    cur.execute('SELECT payload_json,checksum FROM open_cb_row WHERE '+where+' ORDER BY observed_date,batch_id,row_key LIMIT %s OFFSET %s',(*params,page_size,(page-1)*page_size))
    rows=[]
    for stored in cur.fetchall():
        if hashlib.sha256(stored['payload_json'].encode()).hexdigest()!=stored['checksum']:raise ValueError('cache checksum mismatch')
        rows.append(project(kind,json.loads(stored['payload_json'])))
    return dict(source='tushare_cb_mirror_v1',kind=kind,items=rows,total=total,page=page,page_size=page_size)
