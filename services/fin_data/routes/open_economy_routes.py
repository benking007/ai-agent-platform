"""Strict local rate/curve and macro read products. No fallback or read-time DDL."""
from __future__ import annotations
from datetime import date
from calendar import monthrange
import math
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import tushare_macro_cache
from open_products import economy_runtime as native_cache

router=APIRouter(prefix="/api/open-data/v1/economy",tags=["open-data-source"])
SHIBOR={str(601280001+i):(term,label) for i,(term,label) in enumerate(zip(
    ('on','1w','2w','1m','3m','6m','9m','1y'),('隔夜','1周','2周','1个月','3个月','6个月','9个月','1年')))}
FRED={'150011060':('core_pce_yoy','美国核心PCE同比','%'),
      '150011061':('ig_spread','美国投资级信用利差','pp'),
      '150011062':('hy_spread','美国高收益信用利差','pp')}
PMI={'110166523':('pmi','制造业采购经理指数（PMI）'),
     '110166522':('pmi_production','生产指数'),'110166521':('pmi_new_orders','新订单指数')}
CREDIT={str(600120401+i):(term,label) for i,(term,label) in enumerate(zip(
    (7/365,14/365,1/12,2/12,.25,.5,.75,1,2,3,4,5,7),('7天','14天','1个月','2个月','3个月','6个月','9个月','1年','2年','3年','4年','5年','7年')))}
CDB={str(600070001+i):(term,label) for i,(term,label) in enumerate(zip(
    (2/12,.25,.5,.75,1,2,3,4,5,6,7,8,10,15,20,30,40,50),('2个月','3个月','6个月','9个月','1年','2年','3年','4年','5年','6年','7年','8年','10年','15年','20年','30年','40年','50年')))}
YIELDS={'m1':'yield1m','m3':'yield3m','m6':'yield6m','y1':'yield1y','y2':'yield2y',
        'y3':'yield3y','y5':'yield5y','y7':'yield7y','y10':'yield10y','y20':'yield20y','y30':'yield30y'}


def number(value):
    if isinstance(value,bool):raise ValueError('boolean is not rate')
    result=float(value)
    if not math.isfinite(result):raise ValueError('nonfinite rate')
    return result


def day(value):
    return date.fromisoformat(str(value)[:10]).isoformat()


def read_rows(conn,kind,start,end,codes):
    native=native_cache.read(conn,kind,start,end,codes)
    if native is not None:return native
    cur=conn.cursor()
    if kind=='us-yield-curve':
        cur.execute('SELECT * FROM bond_curve_daily WHERE trade_date>=%s AND trade_date<=%s ORDER BY trade_date LIMIT 20001',(start,end))
        source=[dict(row) for row in cur.fetchall()]
        if len(source)>20000:raise LookupError('window_too_large')
        rows=[]
        for record in source:
            row=dict(tradeDate=day(record['trade_date']),curveCode='USDYC',curveName='美债到期收益率曲线')
            for term,public in YIELDS.items():
                key='us_'+term
                if record.get(key) is not None:row[public]=number(record[key])
            if record.get('us_tips_10y') is not None:row['tipsYield10y']=number(record['us_tips_10y'])
            if len(row)>3:rows.append(row)
        return rows
    if kind in {'credit-note','cdb'}:
        definitions=CREDIT if kind=='credit-note' else CDB
        selected=codes or list(definitions)
        if not set(selected)<=set(definitions):raise LookupError('unsupported_indicator')
        cur.execute('SELECT trade_date,term,yield_val,source FROM bond_curve_credit WHERE curve_type=%s AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date,term LIMIT 20001',('mtn_aaplus' if kind=='credit-note' else 'cdb',start,end))
        source=[dict(row) for row in cur.fetchall()]
        if len(source)>20000:raise LookupError('window_too_large')
        result=[]
        for row in source:
            if row['source']!='中债官网-到期':raise ValueError('unverified credit curve')
            for code in selected:
                term,label=definitions[code]
                # Stored terms have two decimal places. Match only the exact
                # rounded contract tenor, never the nearest unrelated tenor.
                if round(float(row['term']),2)!=round(term,2):continue
                result.append(dict(indicatorCode=int(code),indicatorName=('AA+中短期票据:' if kind=='credit-note' else '国开债:')+label,
                                   endDate=day(row['trade_date']),dataValue=number(row['yield_val'])))
        return result
    if kind in {'money','pmi','cpi','ppi'}:
        try:
            cached=tushare_macro_cache.read(conn,kind,start,end,codes)
        except LookupError:
            cached=None
        except Exception as exc:
            # Absence of the explicit new cache schema may fall back to proven
            # old fields. Integrity/permission/query errors must not be hidden.
            if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table: open_tushare' in str(exc):cached=None
            else:raise
        if cached is not None:return cached
        definitions={'money':{'m1_yoy':'m1YoyPct','m2_yoy':'m2YoyPct'},'cpi':{'cpi_yoy':'yoy'},'ppi':{'ppi_yoy':'yoy'}}
        names=[PMI[code][0] for code in (codes or PMI)] if kind=='pmi' else list(definitions[kind])
        if kind=='pmi' and codes and not set(codes)<=set(PMI):raise LookupError('unsupported_indicator')
        result={}
        month_start=start[:8]+'01'
        try:
            for name in names:
                cur.execute('SELECT obs_date,value,unit,source FROM cn_macro_monthly WHERE indicator=%s AND obs_date>=%s AND obs_date<=%s ORDER BY obs_date LIMIT 20001',(name,month_start,end))
                source=[dict(row) for row in cur.fetchall()]
                if len(source)>20000:raise LookupError('window_too_large')
                for row in source:
                    if row['unit']!='%' or row['source'] not in {'tushare','问财'}:raise ValueError('macro source/unit mismatch')
                    observed=date.fromisoformat(day(row['obs_date']))
                    period_end=date(observed.year,observed.month,monthrange(observed.year,observed.month)[1]).isoformat()
                    if not start<=period_end<=end:continue
                    if kind=='pmi':
                        code=next(code for code,(indicator,_) in PMI.items() if indicator==name)
                        result[(period_end,code)]=dict(indicatorCode=int(code),indicatorName=PMI[code][1],endDate=period_end,dataValue=number(row['value']))
                    else:
                        result.setdefault(period_end,{'date':period_end})[definitions[kind][name]]=number(row['value'])
        except Exception as exc:
            if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table: cn_macro_monthly' in str(exc):
                raise LookupError('window_not_ready') from exc
            raise
        if not result:raise LookupError('window_not_ready')
        return [result[key] for key in sorted(result)]
    if kind=='shibor':
        selected=codes or list(SHIBOR)
        if not set(selected)<=set(SHIBOR):raise LookupError('unsupported_indicator')
        cur.execute('SELECT * FROM rate_shibor WHERE `date`>=%s AND `date`<=%s ORDER BY `date` LIMIT 20001',(start,end))
        source=[dict(r) for r in cur.fetchall()]
        if len(source)>20000:raise LookupError('window_too_large')
        rows=[]
        for record in source:
            if str(record.get('source','')).lower()!='tushare':raise ValueError('unverified rate source')
            for code in selected:
                term,label=SHIBOR[code]
                if record.get(term) is None:raise LookupError('incomplete tenor')
                rows.append(dict(indicatorCode=int(code),indicatorName='SHIBOR:'+label,
                                 endDate=day(record['date']),dataValue=number(record[term])))
        return rows
    if kind in {'government','yield-curve'}:
        cur.execute('SELECT * FROM rate_yc WHERE ts_code=%s AND curve_type=%s AND `date`>=%s AND `date`<=%s ORDER BY `date` LIMIT 20001',('1001.CB','0',start,end))
        source=[dict(r) for r in cur.fetchall()]
        if len(source)>20000:raise LookupError('window_too_large')
        rows=[]
        for record in source:
            if str(record.get('source','')).lower() not in {'tushare','akshare'}:raise ValueError('unverified curve source')
            if kind=='government':
                mapping={'m3':'bnd3m','m6':'bnd6m','y2':'bnd2y','y10':'bnd10y','y30':'bnd30y'}
                row={'date':day(record['date'])}
            else:
                mapping=YIELDS
                row=dict(tradeDate=day(record['date']),curveCode='CNYYC',curveName='中债国债到期收益率曲线')
            for key,public in mapping.items():
                if record.get(key) is not None:row[public]=number(record[key])
            if not any(key in row for key in mapping.values()):raise LookupError('empty curve')
            rows.append(row)
        return rows
    if kind=='fred':
        selected=codes or list(FRED)
        if not set(selected)<=set(FRED):raise LookupError('unsupported_indicator')
        rows=[]
        for code in selected:
            indicator,label,unit=FRED[code]
            cur.execute('SELECT obs_date,value,unit,source FROM us_macro_monthly WHERE indicator=%s AND obs_date>=%s AND obs_date<=%s ORDER BY obs_date LIMIT 20001',(indicator,start,end))
            source=[dict(r) for r in cur.fetchall()]
            if not source or len(source)>20000:raise LookupError('series_not_ready')
            for record in source:
                if record['unit']!=unit or not str(record['source']).upper().startswith('FRED'):raise ValueError('unverified macro unit/source')
                rows.append(dict(indicatorCode=int(code),indicatorName=label,endDate=day(record['obs_date']),dataValue=number(record['value'])))
        return sorted(rows,key=lambda row:(row['endDate'],row['indicatorCode']))
    raise LookupError('unknown_product')


@router.get('/{kind}')
def economy(kind:str,start_date:date=date(2020,1,1),end_date:date|None=None,
            codes:str=Query('',max_length=500),curve_code:str='CNYYC',page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    end_date=end_date or date.today()
    if start_date>end_date or (end_date-start_date).days>3653:
        return JSONResponse(status_code=400,content={'error':'invalid_window'})
    if kind=='yield-curve' and curve_code not in {'CNYYC','USDYC'}:
        return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
    conn=None
    try:
        conn=get_connection()
        conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        effective_kind='us-yield-curve' if kind=='yield-curve' and curve_code=='USDYC' else kind
        rows=read_rows(conn,effective_kind,start_date.isoformat(),end_date.isoformat(),codes.split(',') if codes else [])
        if not rows:raise LookupError('window_not_ready')
        total=len(rows)
        return dict(source='local_economy_v1',kind=kind,total=total,page=page,page_size=page_size,
                    items=rows[(page-1)*page_size:page*page_size])
    except LookupError:
        return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
    except Exception as exc:
        if (getattr(exc,'args',()) and exc.args[0]==1146) or 'no such table' in str(exc).lower():
            return JSONResponse(status_code=503,content={'code':50301,'error':'product_window_incomplete'})
        return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
