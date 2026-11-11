"""Offline native supplementary collection. Public requests never invoke this module."""
from __future__ import annotations
from clients.tushare_transport import post as tushare_post

import argparse
from datetime import date,datetime,timedelta
import hashlib
import json
from pathlib import Path
import re

import httpx

from core.db_connection import get_connection
from . import supplementary_cache as cache
from . import supplementary_mappings as m
from . import supplementary_eia as eia
from .tushare_macro_cache import token_from_file

APIS={'sf_month','repo_daily','irm_qa_sh','irm_qa_sz','index_classify','fut_basic','fut_trade_cal','ft_mins','fut_wsr','fx_obasic','fx_daily','index_dailybasic'}
CFETS='https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr.json'
FX={'XAUUSD':('XAUUSD.FXCM','黄金美元'),'SILVER':('XAGUSD.FXCM','白银美元')}


def post(api,params,token,fields='',client=None):
    if api not in APIS|{'fina_mainbz','cb_basic'}:
        raise ValueError('Unreviewed official operation')
    def invoke(http):
        response=tushare_post(http,json={'api_name':api,'token':token,'params':params,'fields':fields},timeout=30)
        response.raise_for_status()
        if len(response.content)>12000000:
            raise ValueError('Provider response budget exceeded')
        body=response.json()
        if body.get('code')!=0:
            raise RuntimeError('Official source permission/status rejected the request')
        data=body.get('data') or {};columns,items=data.get('fields'),data.get('items')
        if not isinstance(columns,list) or not isinstance(items,list) or any(len(row)!=len(columns) for row in items):
            raise ValueError('Provider columns changed')
        return [dict(zip(columns,row)) for row in items]
    if client is not None:
        return invoke(client)
    with httpx.Client(follow_redirects=False,timeout=30) as http:
        return invoke(http)


def fetch(api,params,token,fields='',*,limit=1000,client=None):
    output,seen,size=[],set(),0
    for page in range(100):
        rows=post(api,{**params,'limit':limit,'offset':page*limit},token,fields,client)
        raw=cache.canonical(rows).encode();digest=hashlib.sha256(raw).hexdigest()
        size+=len(raw)
        if size>12000000 or len(output)+len(rows)>100000:
            raise ValueError('Provider observation budget exceeded')
        if rows and digest in seen:
            raise ValueError('Provider ignored pagination')
        seen.add(digest);output.extend(rows)
        if len(rows)<limit:
            return output
    raise ValueError('Provider pagination did not exhaust')


def _master(conn,code):
    if not re.fullmatch(r'\d{6}',code):
        raise ValueError('Native A-share subset requires a six-digit code')
    cur=conn.cursor()
    cur.execute("SELECT symbol,code,name,name_en,market,list_date,delist_date FROM core_instruments "
                "WHERE code=%s AND asset_type='EQUITY' AND is_index=0 AND currency='CNY' "
                "AND governance_flag='active' AND market IN ('SH','SZ','BJ') ORDER BY symbol LIMIT 2",(code,))
    rows=cur.fetchall()
    if len(rows)!=1:
        raise ValueError('Code must resolve to one governed equity role')
    return dict(rows[0])


def _window(query):
    start=query.get('beginDate','2020-01-01');end=query.get('endDate',date.today().isoformat())
    if not 0<=(date.fromisoformat(end)-date.fromisoformat(start)).days<=3660:
        raise ValueError('Native window must be ordered and at most ten years')
    return start,end


def _json_evidence(value):
    """Copy a driver row so the evidence hash is canonical JSON.

    PyMySQL returns DATE as datetime.date and DATETIME as datetime.datetime.
    Only those two are stringified. Any other non-JSON value still fails the stock.
    """
    if isinstance(value, datetime):
        return value.isoformat(sep=' ')
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_evidence(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_json_evidence(item) for item in value)
    return value


def cfets_snapshot_day(query, observed):
    """Keep the CFETS publication day. A wider request may contain that day; other days are not invented."""
    start, end = query.get('beginDate'), query.get('endDate')
    if (start and start > observed) or (end and end < observed):
        raise ValueError('Current CFETS snapshot requires the actual publication day, not an invented history')
    return observed


def _scope_records(number,records,start,end):
    field=cache.DATES.get(number)
    return [row for row in records if field is None or start<=row['data'][field]<=end]


def _emit(conn,number,records,query,*,start,end,source,method,evidence,units,scope_key=None):
    kind,scopes=cache.scopes(number,query)
    if scope_key is None:
        if len(scopes)!=1:
            raise ValueError('Publish one verified source scope at a time')
        scope_key=scopes[0]
    selected=_scope_records(number,records,start,end)
    limit={190:75,191:10,193:10,196:75,200:10,218:21,219:21,220:10,286:10,287:10,299:10}.get(number)
    field=cache.DATES.get(number)
    if limit is not None and selected and field:
        newest=max(date.fromisoformat(row['data'][field]) for row in selected)
        if (date.today()-newest).days>limit:raise ValueError('Observed source period stale; preserve previous cache without refresh')
    return cache.publish(conn,number,selected,scope_kind=kind,scope_key=scope_key,
                         start=start,end=end,source=source,method=method,evidence=evidence,units=units)


def _forex(raw,code):
    symbol=FX[code][0];result=[];previous=None
    for row in sorted(raw,key=lambda r:r['trade_date']):
        if row.get('ts_code')!=symbol:
            raise ValueError('FXCM metal role mismatch')
        values=dict(spotCode=code,currencyCode='USD',tradeDate=m.day(row['trade_date']))
        for private,public in [('open','openPrice'),('high','highPrice'),('low','lowPrice'),('close','lastPrice')]:
            left,right=m.number(row['bid_'+private]),m.number(row['ask_'+private])
            if not 0<left<=right:
                raise ValueError('Invalid bid/ask spread')
            values[public]=float((left+right)/2)
        if previous is not None:
            values['prevClose']=previous
        previous=values['lastPrice'];result.append(m.record(symbol+':'+values['tradeDate'],values))
    return result


def collect(conn,number,query,token='',client=None):
    """Fetch complete fixed-source windows and atomically publish native facts."""
    query=cache.validate_query(number,query);start,end=_window(query)
    if number in eia.SERIES:
        records=[];evidence={};units={}
        with httpx.Client(timeout=30,follow_redirects=False) as http:
            for code,definition in eia.SERIES[number].items():
                response=http.get(eia.endpoint(definition));response.raise_for_status()
                if response.status_code!=200 or len(response.content)>4000000:
                    raise ValueError('EIA fixed source response is incomplete')
                document=response.content.decode('utf-8')
                records.extend(eia.parse(document,code,definition,start,end));evidence[code]=document;units[code]=definition[2]
        return [_emit(conn,number,records,query,start=start,end=end,source='EIA:official-static',
                      method='official-observation-grid-original-units-v1',evidence=evidence,units=units)]
    if number in {190,191,196,200}:
        if number in {190,196}:
            selected=query.get('indCodes') or ['150000075']
            if set(selected)!={'150000075'}:
                raise ValueError('Only the actual total social-financing flow is verified')
            raw=fetch('sf_month',{'start_m':start[:7].replace('-',''),'end_m':end[:7].replace('-','')},token,client=client)
            records=m.social_stock(raw) if number==190 else m.social_flow(raw)
            method='sf-stock-100m-cny-v1' if number==190 else 'sf-month-inc-month-100m-cny-v1'
            units={'value':'100m_CNY','date':'month_end_not_publication'}
        else:
            if number==200 and not set(query.get('indicatorCodes') or m.DR)<=set(m.DR):
                raise ValueError('Unknown DR tenor')
            params={'start_date':start.replace('-',''),'end_date':end.replace('-','')}
            if number==191:
                params['ts_code']='R001.IB'
            raw=fetch('repo_daily',params,token,client=client)
            records=m.repo(raw,dr=number==200);method='repo-weight-percent-v1';units={'rate':'percent','volume':'100m_CNY_string'}
        return [_emit(conn,number,records,query,start=start,end=end,source='tushare',method=method,evidence=raw,units=units)]
    if number==193:
        with httpx.Client(timeout=20,follow_redirects=False) as http:
            response=http.get(CFETS);response.raise_for_status();raw=response.json()
        records=m.cfets(raw);observed=cfets_snapshot_day(query, records[0]['data']['date'])
        allowed=set(cache.reviewed.ENTRIES['api-193']['requestSchema']['properties']['currencyCode']['items']['enum'])
        if not set(query.get('currencyCode') or [])<=allowed:
            raise ValueError('Unsupported currency selector')
        records=[row for row in records if row['data']['currencyCode'] in allowed]
        return [_emit(conn,number,records,query,start=observed,end=observed,source='CFETS',
            method='cfets-per-foreign-unit-v1',evidence=raw,units={'exchangeRate':'CNY_per_1_foreign_currency'})]
    if number==277:
        raw=[]
        for level in ('L1','L2','L3'):
            raw.extend(fetch('index_classify',{'src':'SW2014','level':level},token,client=client))
        records=m.industries(raw);today=date.today().isoformat()
        return [_emit(conn,number,records,query,start=today,end=today,source='tushare:index_classify:SW2014',
                      method='actual-swg2014-hierarchy-v1',evidence=raw,units={'industrySystem':'SYWG2014'})]
    if number in {221,276,281}:
        output=[]
        for code in cache.scopes(number,query)[1]:
            master=_master(conn,code);symbol=master['symbol']
            if number==221:
                if not symbol.endswith(('.SH','.SZ')):
                    raise ValueError('No verified question source for this exchange')
                api='irm_qa_sh' if symbol.endswith('.SH') else 'irm_qa_sz'
                raw=fetch(api,{'ts_code':symbol,'start_date':start.replace('-',''),'end_date':end.replace('-','')},token,client=client)
                records=m.consultations(raw,symbol);method='actual-question-and-reply-dates-v1'
            elif number==276:
                raw=_json_evidence(master);records=m.securities([raw]);start=end=date.today().isoformat();method='governed-equity-registration-v1'
            else:
                from financial_products import business
                def business_client(api,**kwargs):
                    kwargs.pop('ttl',None);fields=kwargs.pop('fields','')
                    return post(api,kwargs,token,fields,client)
                business.collect(conn,symbol,start,end,business_client)
                cur=conn.cursor();cur.execute('SELECT payload_json,payload_hash,observed_at FROM open_financial_business '
                    'WHERE symbol=%s AND period_end>=%s AND period_end<=%s ORDER BY period_end,observed_at DESC LIMIT 20001',(symbol,start,end))
                source=cur.fetchall()
                if len(source)>20000:
                    raise ValueError('Business observations exceed budget')
                unique={}
                for stored in source:
                    payload=stored['payload_json']
                    if hashlib.sha256(payload.encode()).hexdigest()!=stored['payload_hash']:
                        raise ValueError('Business checksum failed')
                    item=json.loads(payload);key=(item['end_date'],item['bz_item'])
                    unique.setdefault(key,item)
                raw=list(unique.values());records=m.main_products(raw,symbol);method='reported-product-sales-minus-cost-gross-v1'
            output.append(_emit(conn,number,records,query,start=start,end=end,scope_key=code,source='core' if number==276 else 'tushare',
                                method=method,evidence=raw,units={'productIncome':'CNY','productProfit':'CNY','date':'actual_reported_date'}))
        return output
    if number==286:
        symbol=query['futureCode'];period=query.get('klinePeriod',1)
        if not re.fullmatch(r'[A-Z]{1,4}[0-9]{3,4}\.(SHF|DCE|CZC|CFX|INE|GFE)',symbol):
            raise ValueError('An explicit canonical futures contract role is required')
        if (date.fromisoformat(end)-date.fromisoformat(start)).days>31:
            raise ValueError('Minute collection window is at most31 days')
        exchange={'SHF':'SHFE','DCE':'DCE','CZC':'CZCE','CFX':'CFFEX','INE':'INE','GFE':'GFEX'}[symbol.split('.')[1]]
        masters=fetch('fut_basic',{'exchange':exchange,'fut_type':'1'},token,client=client)
        if sum(row.get('ts_code')==symbol and row.get('exchange')==exchange for row in masters)!=1:
            raise ValueError('Futures master role is unverified')
        left=date.fromisoformat(start)-timedelta(days=7);right=date.fromisoformat(end)
        calendar=fetch('fut_trade_cal',{'exchange':exchange,'start_date':left.strftime('%Y%m%d'),
                        'end_date':(right+timedelta(days=14)).strftime('%Y%m%d')},token,client=client)
        raw=[]
        while left<=right:
            raw.extend(fetch('ft_mins',{'ts_code':symbol,'freq':'1min','start_date':(left-timedelta(days=1)).isoformat()+' 23:59:00',
                             'end_date':left.isoformat()+' 23:59:59'},token,limit=8000,client=client))
            left+=timedelta(days=1)
        unique={}
        for row in raw:
            key=(row['ts_code'],row['trade_time'])
            if key in unique and row!=unique[key]:
                raise ValueError('Conflicting minute observations')
            unique[key]=row
        raw=list(unique.values())
        records=m.minute_bars(raw,symbol,period,calendar)
        master=next(row for row in masters if row['ts_code']==symbol)
        for record in records:
            record['data']['futureName']=master['name']
        expected={m.day(row['cal_date']) for row in calendar if row.get('exchange')==exchange and row.get('is_open') in (1,'1') and start<=m.day(row['cal_date'])<=end}
        observed={row['data']['tradeDate'] for row in records if start<=row['data']['tradeDate']<=end}
        if not expected or expected!=observed:
            raise ValueError('Futures minute coverage misses an actual exchange business day')
        return [_emit(conn,number,records,query,start=start,end=end,source='tushare:ft_mins',
                      method='endstamp-minus-one-actual-futures-calendar-v1',evidence={'bars':raw,'calendar':calendar,'master':master},
                      units={'prices':master.get('quote_unit'),'volumeLot':'contracts','amount':'CNY','openInterest':'contracts'})]
    if number==287:
        code=query.get('futureCode')
        if code not in m.METALS:
            raise ValueError('A verified SHFE metal code is required for this collection batch')
        raw=fetch('fut_wsr',{'exchange':'SHFE','symbol':code,'start_date':start.replace('-',''),'end_date':end.replace('-','')},token,
            fields='trade_date,symbol,fut_name,warehouse,wh_id,vol,vol_chg,area,unit,exchange',client=client)
        records=m.warehouse_summary(raw,code)
        return [_emit(conn,number,records,query,start=start,end=end,source='tushare:fut_wsr:SHFE',
                      method='actual-shfe-metal-role-warehouse-sum-v1',evidence=raw,units={'quantity':'actual_source_unit'})]
    if number==291:
        from . import cb_cache
        output=[]
        for code in cache.scopes(number,query)[1]:
            data=cb_cache.read(conn,'basic',[code],page_size=500)
            if data['total']!=len(data['items']) or not data['items']:
                raise ValueError('Verified convertible basic cache is missing')
            records=[]
            for row in data['items']:
                record=dict(bondCode=row['cbCode'],bondName=row.get('cbName'),bondFullName=row.get('cbFullName'),
                            exchange={'S':'上海证券交易所','Z':'深圳证券交易所'}[row['exchange']],
                            listDate=row.get('listDate'),delistDate=row.get('delistDate'),maturityYears=row.get('maturityYears'),bondTypeName='可交换债' if row.get('cbType')==4 else '可转债')
                maturity=record.get('maturityYears')
                if maturity is not None:
                    value=m.number(maturity)
                    if value==int(value):
                        record['maturityYears']=int(value)
                    else:
                        record.pop('maturityYears')
                records.append(m.record(code,record))
            today=date.today().isoformat()
            output.append(_emit(conn,number,records,query,start=today,end=today,scope_key=code,source='tushare:cb_basic',
                          method='verified-convertible-bond-basic-subset-v1',evidence=data,units={'maturityYears':'year'}))
        return output
    if number==299:
        code=query['spotCode']
        if code not in FX:
            raise ValueError('Only independently verified FXCM gold/silver indicative quotes are supported')
        masters=fetch('fx_obasic',{'exchange':'FXCM'},token,client=client)
        symbol,label=FX[code]
        if sum(row.get('ts_code')==symbol and row.get('name')==label and row.get('classify')=='COMMODITY' for row in masters)!=1:
            raise ValueError('FXCM metal role is unverified')
        raw=fetch('fx_daily',{'ts_code':symbol,'start_date':(date.fromisoformat(start)-timedelta(days=7)).strftime('%Y%m%d'),
                            'end_date':end.replace('-','')},token,limit=1000,client=client)
        records=_scope_records(number,_forex(raw,code),start,end)
        if not records:
            raise ValueError('No actual spot quote observation')
        start=min(row['data']['tradeDate'] for row in records)
        end=max(row['data']['tradeDate'] for row in records)
        return [_emit(conn,number,records,query,start=start,end=end,source='tushare:FXCM',
                      method='actual-fxcm-metal-bid-ask-midpoint-v1',evidence={'quotes':raw,'master':masters},
                      units={'prices':'USD_per_troy_ounce','volume':'not_provided'})]
    raise ValueError('Unsupported native source')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('migrate')
    collect_parser=commands.add_parser('collect');collect_parser.add_argument('--number',type=int,required=True)
    collect_parser.add_argument('--query-file',required=True);collect_parser.add_argument('--token-file')
    args=parser.parse_args(argv);conn=None
    try:
        conn=get_connection()
        if args.command=='migrate':
            cache.initialize(conn)
            from financial_products.archive import migrate
            migrate(conn)
            result={'migration':'supplementary-native-v1','status':'applied'}
        else:
            query=json.loads(Path(args.query_file).read_text())
            token=token_from_file(args.token_file) if args.token_file else ''
            result=collect(conn,args.number,query,token)
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as exc:
        # Never expose a provider body, URL parameters, credential or traceback.
        print(json.dumps({'status':'failed','error_type':type(exc).__name__}));return 1
    finally:
        if conn is not None:conn.close()


if __name__=='__main__':
    raise SystemExit(main())
