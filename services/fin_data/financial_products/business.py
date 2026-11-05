"""Offline Tushare product-segment cache; publication date is not invented."""
from datetime import datetime,timezone
import hashlib
import json
from . import engine as e

VERSION='disclosed-main-business-v1'
DDL='''CREATE TABLE IF NOT EXISTS open_financial_business (
 payload_hash VARCHAR(64) PRIMARY KEY,symbol VARCHAR(32) NOT NULL,period_end DATE NOT NULL,
 observed_at DATETIME NOT NULL,currency VARCHAR(12) NOT NULL,payload_json TEXT NOT NULL)'''


def migrate(conn):
    conn.execute(DDL)
    from core.db_config import is_mysql
    if is_mysql():
        cur=conn.cursor();cur.execute('SHOW INDEX FROM open_financial_business WHERE Key_name=%s',('ix_open_financial_business',))
        if cur.fetchone() is None:conn.execute('CREATE INDEX ix_open_financial_business ON open_financial_business(symbol,period_end)')
    else:conn.execute('CREATE INDEX IF NOT EXISTS ix_open_financial_business ON open_financial_business(symbol,period_end)')
    conn.commit()


def append(conn,symbol,row):
    if row.get('ts_code')!=symbol or row.get('curr_type') not in {'CNY','RMB','人民币','人民币元'}:raise ValueError('Unverified business security/currency')
    period=e.iso(row.get('end_date'))
    if not isinstance(row.get('bz_item'),str) or not row['bz_item'].strip():raise ValueError('Missing business segment')
    clean={'ts_code':symbol,'end_date':period,'bz_item':row['bz_item'],'curr_type':'CNY'}
    for field in ['bz_sales','bz_profit','bz_cost']:
        if row.get(field) is not None:clean[field]=e.number(row[field])
    if not any(field in clean for field in ['bz_sales','bz_profit','bz_cost']):raise ValueError('No business facts')
    raw=json.dumps(clean,sort_keys=True,ensure_ascii=False,allow_nan=False);digest=hashlib.sha256(raw.encode()).hexdigest()
    observed=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ',timespec='seconds')
    conn.execute('INSERT OR IGNORE INTO open_financial_business VALUES(%s,%s,%s,%s,%s,%s)',(digest,symbol,period,observed,'CNY',raw))


def collect(conn,symbol,start,end,client):
    from .archive import coverage
    count=0
    try:
        for page in range(20):
            frame=client('fina_mainbz',ts_code=symbol,start_date=start.replace('-',''),end_date=end.replace('-',''),type='P',limit=1000,offset=page*1000,fields='ts_code,end_date,bz_item,bz_sales,bz_profit,bz_cost,curr_type',ttl=0)
            rows=frame.to_dict('records') if hasattr(frame,'to_dict') else frame
            if not isinstance(rows,list):raise ValueError('Invalid business source response')
            for row in rows:append(conn,symbol,row)
            conn.commit();count+=len(rows)
            if len(rows)<1000:
                coverage(conn,'business',symbol,start,end,'complete',count,window_basis='report_period_window',method_version=VERSION)
                return count
    except Exception:
        conn.rollback()
        coverage(conn,'business',symbol,start,end,'partial',count,window_basis='report_period_window',method_version=VERSION)
        raise
    coverage(conn,'business',symbol,start,end,'partial',count,window_basis='report_period_window',method_version=VERSION)
    raise ValueError('Business provider exceeded safe page bound')


def products(conn,master,asof):
    cur=conn.cursor();cur.execute('SELECT period_end,payload_hash,observed_at,payload_json FROM open_financial_business WHERE symbol=%s AND period_end<=%s ORDER BY period_end DESC,observed_at DESC LIMIT 1001',(master['symbol'],asof))
    records=cur.fetchall()
    if len(records)>1000:raise ValueError('Business cache exceeds bounded query')
    periods=sorted({e.iso(row['period_end']) for row in records},reverse=True)
    for period in periods:
        rows={};hashes=[];observed=[]
        for record in records:
            if e.iso(record['period_end'])!=period:continue
            raw=json.loads(record['payload_json'])
            if raw.get('ts_code')!=master['symbol'] or raw.get('curr_type')!='CNY' or e.iso(raw.get('end_date'))!=period:raise ValueError('Business cache identity changed')
            label=raw.get('bz_item')
            if not isinstance(label,str):raise ValueError('Business cache segment changed')
            if label in rows and rows[label]!=raw:raise ValueError('Ambiguous revised business segment')
            rows[label]=raw;hashes.append(record['payload_hash']);observed.append(str(record['observed_at']))
        if not rows:continue
        parts=[]
        for label,raw in sorted(rows.items()):
            facts=[f'{name}{e.number(raw[field])/100000000:.2f}亿元' for field,name in [('bz_sales','收入'),('bz_cost','成本'),('bz_profit','利润')] if raw.get(field) is not None]
            if facts:parts.append(label+'：'+'、'.join(facts))
        if not parts:continue
        citation=f'〔来源：Tushare fina_mainbz，type=P，CNY元，证券{master["symbol"]}，报告期{period}，本地观察{max(observed)} UTC；原始bz_item/bz_sales/bz_cost/bz_profit，版本'+','.join(h[:12] for h in sorted(set(hashes)))+'；源不提供公告日〕'
        text='；'.join(parts)+'。'+citation
        return [{'stockCode':master['code'],'stockName':master['name'],'operatingData':text,
                 'mainBusinessConclusion':f'{period}已存产品口径披露记录共{len(parts)}条（保留来源中的汇总、调整项）：'+text}],{
            'method':VERSION,'source':'tushare_fina_mainbz','period':period,'observed_at':max(observed),'version_hashes':sorted(set(hashes)),'publication_date':None}
    return [],None
