"""Offline base-economy collection; immutable local reads with source expiry."""
from __future__ import annotations
import argparse
from calendar import monthrange
from datetime import date,datetime,timedelta,timezone
import json,os,sys
from pathlib import Path
import time
import io,re,math
import httpx
from core import open_market_products as market
from core.db_connection import get_connection
from . import tushare_macro_cache as monthly

KINDS={'government':'ChinaBond:gov','yield-curve':'ChinaBond:gov','shibor':'shibor',
       'credit-note':'ChinaBond:mtn_aaplus','cdb':'ChinaBond:cdb','us-yield-curve':'us_tycr/us_trycr','fred':'FRED:original-series'}
for kind,api in KINDS.items():
    market.DATASETS.setdefault('eco_'+kind,(api,None,'computed'))
    market.DATASET_UNITS.setdefault('eco_'+kind,{'rates':'percent','credit spreads':'percentage points','source_date':'actual observation date'})
TTL=604800
CHINA_CURVES={'gov':'2c9081e50a2f9606010a3068cae70001','cdb':'8a8b2ca037a7ca910137bfaa94fa5057',
              'mtn_aaplus':'2c90818811d3f4ae0111e8b341f560e0'}


CURVE_NAMES={'gov':'中债国债收益率曲线(到期)','cdb':'中债国开债收益率曲线(到期)',
             'mtn_aaplus':'中债中短期票据收益率曲线(AA＋)(到期)'}
METHOD='official-base-economy-v2'


def verified_china_curve(kind,when,dated_bytes,workbook_bytes):
    """Bind actual official worktime/curve identity to every XLS standard tenor.

    A workbook has no date column. A requested URL or echoed download link is
    not observation proof; searchYc supplies the actual response worktime.
    """
    import openpyxl
    response=json.loads(dated_bytes)
    if not isinstance(response,list) or len(response)!=1:raise LookupError('official_curve_date_not_published')
    row=response[0];expected=CURVE_NAMES[kind]
    if not isinstance(row,dict) or row.get('ycDefId')!=CHINA_CURVES[kind] or row.get('ycDefName')!=expected:raise ValueError('official_curve_identity_mismatch')
    if row.get('worktime')!=date.fromisoformat(when).isoformat():raise ValueError('official_curve_observation_date_unverified')
    series=row.get('seriesData')
    if not isinstance(series,list) or not 1<=len(series)<=10000:raise ValueError('official_curve_series_layout')
    points={}
    for point in series:
        if not isinstance(point,list) or len(point)!=2 or any(isinstance(value,bool) for value in point):raise ValueError('official_curve_series_layout')
        term,value=float(point[0]),float(point[1])
        if not math.isfinite(term) or term<0 or not math.isfinite(value) or term in points:raise ValueError('official_curve_series_value')
        points[term]=value
    workbook=openpyxl.load_workbook(io.BytesIO(workbook_bytes),data_only=True);result={}
    try:
        for row in workbook.active.iter_rows(values_only=True):
            if not row or all(value is None for value in row):continue
            if tuple(row[:3])==('曲线名称','标准期限(年)','收益率(%)'):continue
            if len(row)!=3 or row[0]!=expected:raise ValueError('official_workbook_curve_identity_mismatch')
            if isinstance(row[1],bool) or isinstance(row[2],bool):raise ValueError('official_curve_boolean_value')
            term,value=float(row[1]),float(row[2])
            if not math.isfinite(term) or term<0 or not math.isfinite(value) or term in result:raise ValueError('official_curve_workbook_value')
            matches=[actual for actual in points if round(actual,2)==term]
            if len(matches)!=1 or abs(points[matches[0]]-value)>1e-10:raise ValueError('official_curve_json_workbook_mismatch')
            # Preserve the actual tenor, not the workbook's rounded display.
            result[matches[0]]=value
    finally:workbook.close()
    if not result:raise LookupError('official_curve_standard_tenors_empty')
    return result


def official_china_curve(kind,when):
    when=date.fromisoformat(when).isoformat()
    download={'ycDefIds':CHINA_CURVES[kind],'zblx':'txy','workTime':when,
              'dxbj':'','qxlx':'','yqqxN':'','yqqxK':'','wrjxCBFlag':'0','locale':'zh_CN'}
    selected={'xyzSelect':'txy','workTimes':when,'dxbj':'0','qxll':'0,','yqqxN':'N','yqqxK':'K',
              'ycDefIds':CHINA_CURVES[kind],'wrjxCBFlag':'0','locale':'zh_CN'}
    fetched={}
    with httpx.Client(timeout=30,follow_redirects=False) as client:
        for endpoint,params in (('searchYc',selected),('downBzqxDetail',download)):
            with client.stream('POST','https://yield.chinabond.com.cn/cbweb-mn/yc/'+endpoint,params=params,
                               headers={'User-Agent':'Mozilla/5.0','Referer':'https://yield.chinabond.com.cn/'}) as response:
                response.raise_for_status();raw=bytearray()
                for part in response.iter_bytes():
                    raw.extend(part)
                    if len(raw)>8000000:raise ValueError('official_curve_byte_budget')
                fetched[endpoint]=bytes(raw)
    return verified_china_curve(kind,when,fetched['searchYc'],fetched['downBzqxDetail'])


def observation_bounds(kind,rows,start,end):
    """Actual period watermarks, per-series publication lag; no request-as-data."""
    grouped={}
    for row in rows:
        if kind in monthly.APIS:
            month=str(row['month']);year,number=int(month[:4]),int(month[4:]);when=date(year,number,monthrange(year,number)[1]).isoformat();identity=kind
        else:
            when=row.get('date',row.get('tradeDate',row.get('endDate')));when=date.fromisoformat(when).isoformat();identity=str(row.get('indicatorCode',kind))
        if not start<=when<=end:raise ValueError('economy_observation_outside_window')
        grouped.setdefault(identity,[]).append(when)
    if not grouped:raise LookupError('economy_no_observed_periods')
    if kind=='fred' and (date.fromisoformat(end)-date.fromisoformat(start)).days>=75 and set(grouped)!={'150011060','150011061','150011062'}:raise ValueError('fred_series_coverage_incomplete')
    lags={'money':60,'cpi':45,'ppi':45,'pmi':40}
    for identity,dates in grouped.items():
        lag=75 if kind=='fred' and identity=='150011060' else lags.get(kind,10)
        if (date.fromisoformat(end)-date.fromisoformat(max(dates))).days>lag:raise LookupError('economy_source_publication_watermark_stale')
    values=[when for dates in grouped.values() for when in dates]
    return min(values),max(values),{key:max(dates) for key,dates in grouped.items()}


def publish(conn,kind,start,end,rows):
    first,last,watermarks=observation_bounds(kind,rows,start,end)
    sid=market.save_snapshot('eco_'+kind,'*',start,end,rows,provider='official',conn=conn)
    conn.execute('UPDATE open_market_snapshot_meta SET schema_version=%s,coverage_spec=%s WHERE snapshot_id=%s',
                 (METHOD,json.dumps({'requested_start':start,'requested_end':end,'actual_start':first,'actual_end':last,'observation_watermarks':watermarks},sort_keys=True),sid));conn.commit()
    cur=conn.cursor();cur.execute('SELECT captured_at FROM open_market_snapshot WHERE snapshot_id=%s',(sid,));observed=datetime.fromisoformat(cur.fetchone()['captured_at']).timestamp()
    return {'snapshot_id':sid,'observed_at':observed,'coverage_start':first,'coverage_end':last,'observation_watermarks':watermarks}


def read(conn,kind,start,end,codes):
    if kind not in KINDS:return None
    from routes.open_economy_routes import SHIBOR,CREDIT,CDB,FRED
    selected={'shibor':SHIBOR,'credit-note':CREDIT,'cdb':CDB,'fred':FRED}.get(kind)
    if codes and (selected is None or not set(codes)<=set(selected)):
        raise LookupError('unsupported economy indicator')
    cur=conn.cursor()
    try:
        cur.execute('SELECT * FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',('eco_'+kind,'*'))
        header=cur.fetchone()
    except Exception as exc:
        # A legacy database may predate this explicit cache schema. Only that
        # missing table permits old proven fields; corruption/denial never does.
        if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table: open_market_snapshot' in str(exc):return None
        raise
    if not header:
        if kind=='government':
            curve=read(conn,'yield-curve',start,end,[])
            if curve is not None:
                fields={'yield3m':'bnd3m','yield6m':'bnd6m','yield2y':'bnd2y','yield10y':'bnd10y','yield30y':'bnd30y'}
                return [dict(date=r['tradeDate'],**{public:r[field] for field,public in fields.items() if field in r}) for r in curve]
        return None
    if kind in {'government','yield-curve','credit-note','cdb'}:
        cur.execute('SELECT schema_version FROM open_market_snapshot_meta WHERE snapshot_id=%s',(header['snapshot_id'],));meta=cur.fetchone()
        if not meta or meta['schema_version']!=METHOD:raise LookupError('unchecked_curve_snapshot_requires_recollection')
    stamp=datetime.fromisoformat(str(header['captured_at'])).timestamp()
    if not 0<=time.time()-stamp<TTL or header['start_date']>start or header['end_date']<end:
        raise LookupError('economy_window_expired_or_unverified')
    rows=market.snapshot('eco_'+kind,'*',start,end)
    output=[]
    for row in rows:
        observed=row.get('date',row.get('tradeDate',row.get('endDate')))
        if observed is None:raise ValueError('economy observation date missing')
        if not start<=observed<=end:continue
        if codes and str(row.get('indicatorCode')) not in codes:continue
        output.append(row)
    return sorted(output,key=lambda r:(r.get('date',r.get('tradeDate',r.get('endDate'))),r.get('indicatorCode',0)))


def chunks(start,end,days=31):
    left=date.fromisoformat(start);last=date.fromisoformat(end)
    while left<=last:
        right=min(last,left+timedelta(days=days-1));yield left.isoformat(),right.isoformat();left=right+timedelta(days=1)


def ts_rows(client,api,start,end):
    rows=[]
    for first,last in chunks(start,end):
        page=client(api,start_date=first.replace('-',''),end_date=last.replace('-',''),limit=5000)
        if len(page)>=5000:raise ValueError('economy provider page incomplete')
        rows.extend(page)
    return rows


def collect(kind,start,end,client):
    from routes.open_economy_routes import SHIBOR,CREDIT,CDB,YIELDS,FRED,number
    rows=[]
    if kind=='shibor':
        for raw in ts_rows(client,'shibor',start,end):
            when=market.iso(raw['date'])
            for code,(term,label) in SHIBOR.items():
                if raw.get(term) is None:raise ValueError('official SHIBOR tenor absent')
                rows.append(dict(indicatorCode=int(code),indicatorName='SHIBOR:'+label,endDate=when,dataValue=number(raw[term])))
    elif kind in {'government','yield-curve','credit-note','cdb'}:
        # Every response must prove its actual worktime, curve identity and
        # all XLS values; no request-date echo or current-curve fallback.
        conn=get_connection()
        existing_by_day={}
        try:
            cur=conn.cursor();cur.execute("SELECT trade_date FROM core_trade_calendar WHERE market='SH' AND is_trade_day=1 AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date",(start,end));days=[str(r['trade_date'])[:10] for r in cur.fetchall()]
            try:
                cur.execute('SELECT snapshot_id,start_date,end_date FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',('eco_'+kind,'*'))
                hdr=cur.fetchone()
                if hdr:
                    for ex in market.snapshot('eco_'+kind,'*',hdr['start_date'],hdr['end_date'],connection=conn):
                        d=ex.get('date',ex.get('tradeDate',ex.get('endDate')))
                        if d and start<=d<=end:
                            existing_by_day.setdefault(d,[]).append(ex)
            except Exception:
                existing_by_day={}
        finally:conn.close()
        if not days:raise LookupError('official trading calendar not collected')
        key='gov' if kind in {'government','yield-curve'} else 'mtn_aaplus' if kind=='credit-note' else 'cdb'
        fetch_from=max(max(existing_by_day),(date.fromisoformat(end)-timedelta(days=10)).isoformat()) if existing_by_day else start
        for when in days:
            if existing_by_day and when<fetch_from:
                if when in existing_by_day:
                    rows.extend(existing_by_day[when])
                continue
            try:
                points=official_china_curve(key,when)
            except (LookupError,ValueError):
                if when in existing_by_day:
                    rows.extend(existing_by_day[when]);continue
                if when>=date.today().isoformat() or (date.fromisoformat(end)-date.fromisoformat(when)).days>10:
                    continue
                raise
            if kind in {'government','yield-curve'}:
                row={'date':when} if kind=='government' else dict(tradeDate=when,curveCode='CNYYC',curveName='中债国债到期收益率曲线')
                terms={'m1':1/12,'m3':.25,'m6':.5,'y1':1,'y2':2,'y3':3,'y5':5,'y7':7,'y10':10,'y20':20,'y30':30}
                mapping={'m3':'bnd3m','m6':'bnd6m','y2':'bnd2y','y10':'bnd10y','y30':'bnd30y'} if kind=='government' else YIELDS
                for term,field in mapping.items():
                    found=[value for tenor,value in points.items() if abs(tenor-terms[term])<.0001]
                    if found:row[field]=number(found[0])
                if len(row)==(1 if kind=='government' else 3):raise ValueError('no official contract tenors')
                rows.append(row)
            else:
                definitions=CREDIT if kind=='credit-note' else CDB
                for code,(term,label) in definitions.items():
                    found=[value for tenor,value in points.items() if round(tenor,2)==round(term,2)]
                    if found:rows.append(dict(indicatorCode=int(code),indicatorName=('AA+中短期票据:' if kind=='credit-note' else '国开债:')+label,endDate=when,dataValue=number(found[0])))
            time.sleep(.2)
    elif kind=='us-yield-curve':
        data={}
        for raw in ts_rows(client,'us_tycr',start,end):
            when=market.iso(raw['date']);row=dict(tradeDate=when,curveCode='USDYC',curveName='美债到期收益率曲线')
            for term,field in YIELDS.items():
                if raw.get(term) is not None:row[field]=number(raw[term])
            if len(row)>3:data[when]=row
        for raw in ts_rows(client,'us_trycr',start,end):
            when=market.iso(raw['date'])
            if when in data and raw.get('y10') is not None:data[when]['tipsYield10y']=number(raw['y10'])
        rows=list(data.values())
    elif kind=='fred':
        from core.macro_store import fetch_fred_raw
        definitions={'core_pce_yoy':'PCEPILFE','ig_spread':'BAMLC0A0CM','hy_spread':'BAMLH0A0HYM2'}
        for code,(name,label,unit) in FRED.items():
            warmup=(date.fromisoformat(start)-timedelta(days=400)).isoformat() if name=='core_pce_yoy' else start
            points,_=fetch_fred_raw(definitions[name],warmup)
            index={when:value for when,value in points}
            for when,value in points:
                if not start<=when.isoformat()<=end:continue
                if name=='core_pce_yoy':
                    prior=date(when.year-1,when.month,min(when.day,monthrange(when.year-1,when.month)[1]))
                    denominator=index.get(prior)
                    if denominator is None:continue
                    if denominator==0:raise ValueError('zero PCE base')
                    value=(value/denominator-1)*100
                ending=date(when.year,when.month,monthrange(when.year,when.month)[1]) if name=='core_pce_yoy' else when
                if start<=ending.isoformat()<=end:
                    rows.append(dict(indicatorCode=int(code),indicatorName=label,endDate=ending.isoformat(),dataValue=number(value)))
    else:raise ValueError('unsupported economy collector')
    if not rows:raise LookupError('official economy source empty')
    natural=[(r.get('date',r.get('tradeDate',r.get('endDate'))),r.get('indicatorCode')) for r in rows]
    if len(natural)!=len(set(natural)):raise ValueError('duplicate official economy observation')
    if any(not start<=key[0]<=end for key in natural):raise ValueError('economy source outside requested window')
    return rows


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--kind',choices=(*KINDS,*monthly.APIS),required=True)
    ap.add_argument('--start',required=True);ap.add_argument('--end',required=True);ap.add_argument('--token-file',default=os.getenv('FIN_DATA_TUSHARE_TOKEN_FILE'));args=ap.parse_args()
    start,end=date.fromisoformat(args.start).isoformat(),date.fromisoformat(args.end).isoformat()
    if not 0<=(date.fromisoformat(end)-date.fromisoformat(start)).days<=3660:raise ValueError('bounded economy window required')
    conn=get_connection();client=None
    try:
        if args.kind in monthly.APIS:
            raw=monthly.fetch(args.kind,start[:7].replace('-',''),end[:7].replace('-',''),monthly.token_from_file(args.token_file))
            first,last,watermarks=observation_bounds(args.kind,raw,start,end)
            result=monthly.publish(conn,args.kind,start[:7].replace('-',''),end[:7].replace('-',''),raw)
            observed=datetime.fromisoformat(result['collectedAt']).timestamp();count=result['rows']
        else:
            from crawl.crawl_open_market_products import OfficialClient
            tok=monthly.token_from_file(args.token_file) if args.kind in {'shibor','us-yield-curve'} or args.token_file else ''
            client=OfficialClient(tok,max_calls=500,interval_seconds=1)
            client.allowed.update({'shibor','us_tycr','us_trycr'})
            rows=collect(args.kind,start,end,client)
            result=publish(conn,args.kind,start,end,rows);observed=result['observed_at'];first,last,watermarks=result['coverage_start'],result['coverage_end'],result['observation_watermarks'];count=len(rows)
        print(json.dumps({'quality':dict(status='ready',complete=True,row_count=count,coverage_start=first,coverage_end=last,observation_watermarks=watermarks,
            source=KINDS.get(args.kind,'tushare:'+args.kind),method_version=METHOD,observed_at=observed,valid_until=observed+TTL)}))
    finally:
        conn.close()
        if client is not None:client.close()


if __name__=='__main__':main()
