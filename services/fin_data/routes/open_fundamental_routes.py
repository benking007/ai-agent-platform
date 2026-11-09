"""Strict financial-product views over stored facts and immutable observations."""
from datetime import date, datetime, timedelta
from decimal import DecimalException
import json
import math
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_config import is_mysql
from core.db_connection import get_connection
from financial_products import engine as e

router = APIRouter(prefix='/api/open-data/v1', tags=['open-data-source'])


def _missing_table(exc):
    return (getattr(exc,'args',())[0:1]==(1146,) or 'no such table:' in str(exc).lower())


def _archive(conn, symbol, start, end):
    try: return e.archive_rows(conn,symbol,start,end)
    except Exception as exc:
        if _missing_table(exc): return []
        raise


def _indicators(conn, master, start, end, archived, asof=None):
    result={}
    # The stored canonical aliases are documented by the read-source contract.
    from data_mirror._read_source import _A_FINA_COLUMNS
    columns=','.join(expr+' AS `'+alias+'`' for alias,expr in _A_FINA_COLUMNS)+',c.fcff AS fcff'
    cur=conn.cursor()
    try:
        cur.execute('SELECT '+columns+' FROM fundamental_fina_indicator c JOIN core_instruments ci ON ci.id=c.instrument_id WHERE ci.id=%s AND c.end_date>=%s AND c.end_date<=%s ORDER BY c.end_date LIMIT 1001',(master['id'],start,end))
        fetched=cur.fetchall()
        if len(fetched)>1000: raise ValueError('Indicator window exceeds bound')
        for raw in fetched:
            row=dict(raw); period=e.iso(row['end_date']); publish=e.iso(row['ann_date'])
            if publish<period: raise ValueError('Invalid indicator publication')
            if asof and publish>asof:continue
            row['publish_date']=publish; row['_cache_source']='canonical_fina_indicator'; result[period]=row
    except Exception as exc:
        if not _missing_table(exc): raise
    # Fixed local Tushare mirror is a cache fallback, never get-or-fetch.
    try:
        cur.execute('SELECT * FROM mirror_a_fina_indicator WHERE ts_code=%s AND end_date>=%s AND end_date<=%s ORDER BY end_date LIMIT 1001',(master['symbol'],start.replace('-',''),end.replace('-','')))
        mirror=cur.fetchall()
        if len(mirror)>1000: raise ValueError('Mirror indicator window exceeds bound')
        for item in mirror:
            item=dict(item)
            period=e.iso(item['end_date'])
            if item.get('ts_code')!=master['symbol']:raise ValueError('Wrong mirror indicator security')
            if period in result:continue
            publish=e.iso(item.get('ann_date'))
            if publish<period:raise ValueError('Unverified mirror indicator publication')
            if asof and publish>asof:continue
            result[period]={**dict(item),'publish_date':publish,'_cache_source':'tushare_mirror_a_fina_indicator'}
    except Exception as exc:
        if not _missing_table(exc):raise
    for row in archived:
        if row['kind']!='indicator': continue
        raw=row['payload']
        if raw.get('ts_code')!=master['symbol'] or e.iso(raw.get('end_date'))!=str(row['period_end'])[:10]: raise ValueError('Archived indicator identity mismatch')
        period=e.iso(raw['end_date']); publish=e.iso(raw.get('ann_date'))
        if publish!=str(row['publish_date'])[:10] or publish<period: raise ValueError('Indicator publication mismatch')
        if asof and publish>asof:continue
        if period in result and result[period]['publish_date']==publish:
            previous=result[period]
            recognized=set(e.INDICATORS.values())|{'ebit','ebitda','fcff','fcfe','diluted2_eps','total_revenue_ps','ocfps','q_eps','q_roe','bps'}
            if any(previous.get(key) is not None and raw.get(key) is not None and e.number(previous[key])!=e.number(raw[key]) for key in recognized):
                raise ValueError('Conflicting indicator observation at same publication date')
        if period in result and result[period]['publish_date']==publish:
            result[period]={**result[period],**{key:value for key,value in raw.items() if value is not None},'publish_date':publish,'_cache_source':'canonical_plus_immutable_archive'}
        elif period not in result or result[period]['publish_date']<publish:
            result[period]={**raw,'publish_date':publish,'_cache_source':'immutable_tushare_archive'}
    return result


def _statements(conn,master,start,end,archived,asof):
    from routes.open_financial_routes import _verified_statement
    try: result=e.statement_rows(conn,master,start,end)
    except Exception as exc:
        if not _missing_table(exc): raise
        result={kind:{} for kind in e.STATEMENTS}
    result={kind:{period:row for period,row in rows.items() if row['publish_date']<=asof} for kind,rows in result.items()}
    for record in archived:
        kind=record['kind']
        if kind not in e.STATEMENTS: continue
        payload=record['payload']
        row={'items_json':payload,'end_date':record['period_end'],'report_type':payload.get('report_type')}
        if str(row['report_type']) not in {'1','4'}: continue
        match=_verified_statement(row,master['symbol'],master['name'],kind)
        if match is None: raise ValueError('Archive financial identity mismatch')
        (period,report),item,signature=match
        if item['publish_date']>asof: continue
        current=result[kind].get(period)
        rank=lambda value:(value['report_type']=='4',value['publish_date'])
        if current is None or rank(item)>rank(current): result[kind][period]=item
        elif rank(item)==rank(current):
            common=set(item)&set(current)-{'stock_name'}
            if any(item.get(field) is not None and current.get(field) is not None and item[field]!=current[field] for field in common):
                raise ValueError('Conflicting archived and current financial version')
            result[kind][period]={**current,**{field:value for field,value in item.items() if value is not None}}
    return result



def _cache_metadata(conn,symbol,archived):
    observations={}
    for row in archived:
        group=observations.setdefault(row['kind'],{'source':row.get('source','tushare'),'versions':0,'last_observed_at':None,'latest_published':None})
        group['versions']+=1
        observed=str(row['observed_at']);published=str(row['publish_date'])[:10]
        group['last_observed_at']=max(group['last_observed_at'] or observed,observed)
        group['latest_published']=max(group['latest_published'] or published,published)
    try:
        cur=conn.cursor();cur.execute('SELECT kind,window_start,window_end,window_basis,status,row_count,observed_at,method_version FROM open_financial_coverage WHERE symbol=%s ORDER BY observed_at DESC LIMIT 30',(symbol,))
        windows=[dict(row) for row in cur.fetchall()]
    except Exception as exc:
        if not _missing_table(exc):raise
        windows=[]
    return {'archive':observations,'coverage':windows,'query_writes':False,'query_provider_calls':False}


def _header(master,period,publish):
    return {'stockCode':master['code'],'stockName':master['name'],'reportPeriodEnd':period,'publishDate':publish}


def _statement_products(product, master, statements, begin, end, asof):
    kind,mode=e.FLOW_PRODUCTS[product]; result=[]
    for period in sorted(statements[kind]):
        if not begin<=period<=end: continue
        raw=e.flow(statements[kind],period,mode,asof=asof)
        if raw is None: raise ValueError('Missing additive statement dependency')
        fields=e.STATEMENTS[kind]
        values={public:raw[private] for public,private in fields.items() if raw.get(private) is not None}
        if not values: raise ValueError('No derived statement facts')
        suffix=period[5:]; quarter={'03-31':('Q1',3),'06-30':('I',6),'09-30':('T',9),'12-31':('F',12)}[suffix]
        # Income Q reference explicitly uses Q1/Q2/Q3/Q4; cash-flow Q retains I/T/F.
        report_type='Q'+str(quarter[1]//3) if product in {36,59} else quarter[0]
        meta=_header(master,period,raw['publish_date']); meta.update(reportType=report_type,fiscalPeriod=quarter[1] if kind=='bs' else str(quarter[1]))
        if kind!='bs': meta['reportDate']=meta.pop('reportPeriodEnd')
        result.append({**meta,**values})
    return result


def _metric_products(product,master,statements,indicators,begin,end,asof):
    mode='quarter' if product in {49,50,51,52,53,54,55} else 'ttm' if product in {64,65,66,69,71,73} else 'cumulative'
    periods=sorted(set(indicators)|set().union(*(set(rows) for rows in statements.values())))
    result=[]
    for period in periods:
        if not begin<=period<=end: continue
        values,publish=e.metrics(period,statements,indicators,mode,asof)
        if publish>asof: continue
        if product in e.LATEST:
            selected={public:str(values[private]) for public,private in e.LATEST[product].items() if values.get(private) is not None}
        else:
            selected={key:values[key] for key in e.GROUPS[product] if values.get(key) is not None}
        if not selected: continue
        item={**_header(master,period,publish),**selected}
        if product==39:
            quarter={'03-31':('Q1','3'),'06-30':('I','6'),'09-30':('T','9'),'12-31':('F','12')}[period[5:]]
            item.update(reportType=quarter[0],fiscalPeriod=quarter[1])
        result.append(item)
    if product in e.LATEST: return result[-1:]
    return result


def _version_products(product,master,archived,begin,end,asof,conn=None):
    kind={56:'bs',57:'income',58:'cf'}[product]; seen={}
    records=list(archived)
    if not any(r.get('kind')==kind for r in records) and conn is not None:
        try:
            cur=conn.cursor()
            cur.execute('SELECT end_date,ann_date,report_type,items_json FROM fundamental_financial_statement WHERE instrument_id=%s AND statement_type=%s AND end_date>=%s AND end_date<=%s ORDER BY end_date,ann_date LIMIT 1001',(master['id'],kind,begin,end))
            for raw_stmt in cur.fetchall():
                stmt=dict(raw_stmt)
                payload=json.loads(stmt['items_json']) if isinstance(stmt.get('items_json'),str) else dict(stmt.get('items_json') or {})
                if not isinstance(payload,dict):continue
                payload.setdefault('ts_code',master['symbol'])
                payload.setdefault('end_date',stmt.get('end_date'))
                payload.setdefault('ann_date',stmt.get('ann_date'))
                payload.setdefault('report_type',stmt.get('report_type') or '1')
                pub_day=e.iso(payload.get('f_ann_date') or payload.get('ann_date'))
                per_day=e.iso(payload.get('end_date'))
                records.append({'kind':kind,'payload':payload,'publish_date':pub_day,'period_end':per_day})
        except Exception as exc:
            if not _missing_table(exc):raise
    for record in records:
        if record['kind']!=kind: continue
        raw=record['payload']; period=e.iso(raw.get('end_date')); publish=e.iso(raw.get('f_ann_date') or raw.get('ann_date'))
        if raw.get('ts_code')!=master['symbol'] or publish!=str(record['publish_date'])[:10] or period!=str(record['period_end'])[:10]: raise ValueError('PIT raw identity mismatch')
        if not begin<=period<=end or publish>asof: continue
        report=str(raw.get('report_type'))
        if report not in {'1','4','5','6','9','10','11','12'}: continue
        values={public:e.number(raw[private]) for public,private in e.PIT_FIELDS[product].items() if raw.get(private) is not None}
        if not values: continue
        identity=(period,publish,report)
        if identity in seen:
            previous=seen[identity]
            if any(key in previous and previous[key]!=value for key,value in values.items()):raise ValueError('Conflicting PIT observation at same publication date')
            previous.update(values)
            continue
        seen[identity]=values
    result=[{**_header(master,period,publish),'isConsolidated':1 if report in {'1','4','5'} else 2,
             'isAdjusted':1 if report in {'4','9'} else 2,'sourceName':'tushare',**values}
            for (period,publish,report),values in sorted(seen.items())]
    return sorted(result,key=lambda row:(row['reportPeriodEnd'],row['publishDate'],row['isAdjusted']))


def _supplement_products(product,master,archived,begin,end,asof):
    result=[]
    for record in archived:
        expected={48:'express',62:'audit'}.get(product)
        if record['kind']!=expected: continue
        raw=record['payload']; period=e.iso(raw.get('end_date')); publish=e.iso(raw.get('ann_date'))
        if raw.get('ts_code')!=master['symbol'] or publish!=str(record['publish_date'])[:10] or period!=str(record['period_end'])[:10]: raise ValueError('Supplement identity mismatch')
        if not begin<=period<=end or publish>asof: continue
        if product==48:
            mapping={'revenue':'revenue','operatingProfit':'operate_profit','profitBeforeTax':'total_profit','totalAssets':'total_assets','equityParent':'total_hldr_eqy_exc_min_int','bps':'bps','revenueYoy':'yoy_sales','operatingProfitYoyPct':'yoy_op','profitBeforeTaxYoyPct':'yoy_tp','revenueLyr':'or_last_year','operatingProfitLyr':'op_last_year','profitBeforeTaxLyr':'tp_last_year','bpsBegin':'open_bps'}
            values={key:e.number(raw[value]) for key,value in mapping.items() if raw.get(value) is not None}
            if not values: continue
            item={**_header(master,period,publish),'endDate':period,**values}
        else:
            mapping={'domesticAuditOpinion':'audit_result','auditFirmDomestic':'audit_agency','domesticCpa':'audit_sign'}
            if any(not isinstance(raw[value],str) for value in mapping.values() if raw.get(value) not in (None,'')):raise ValueError('Audit text is not a source string')
            values={key:raw[value] for key,value in mapping.items() if raw.get(value) not in (None,'')}
            if raw.get('audit_fees') is not None: values['totalAuditFee10k']=e.number(raw['audit_fees'])/10000
            if not values: continue
            item={**_header(master,period,publish),'auditReportDate':publish,**values}
        result.append(item)
    return sorted(result,key=lambda row:(row['reportPeriodEnd'],row['publishDate']))


def _annual_revenue(master,statements,asof):
    result=[]
    for year in sorted({period[:4] for period in statements['income']}):
        item={'stockCode':master['code'],'stockName':master['name'],'year':year}; latest=0
        for q,suffix in enumerate(('03-31','06-30','09-30','12-31'),1):
            period=year+'-'+suffix; raw=statements['income'].get(period)
            if raw is None or raw['publish_date']>asof or raw.get('revenue') is None: continue
            latest=q; item['valueQ'+str(q)]=e.number(raw['revenue']); previous=statements['income'].get(str(int(year)-1)+'-'+suffix)
            if previous and previous['publish_date']<=asof and previous.get('revenue') is not None:
                prior=e.number(previous['revenue']); item['valueYoyQ'+str(q)]=prior
                if prior>0: item['yoyQ'+str(q)+'Pct']=(item['valueQ'+str(q)]/prior-1)*100
        if latest: item['latestReportPeriod']='Q'+str(latest); result.append(item)
    return result


def _history_products(product, selector, master, statements, indicators, asof):
    if selector not in {'1','2'}: raise ValueError('History type must be specified')
    periods=sorted(set(indicators)|set().union(*(set(rows) for rows in statements.values())),reverse=True)
    out=[]
    for period in periods:
        if selector=='1' and not period.endswith('12-31'):continue
        mode='cumulative' if selector=='1' or product==72 else 'quarter'
        values,publish=e.metrics(period,statements,indicators,mode,asof)
        if publish>asof:continue
        if product==72:
            inc=statements['income'].get(period,{})
            raw=indicators.get(period,{})
            selected={}
            if inc and inc['publish_date']<=asof and inc.get('total_revenue') is not None:selected['f2140Ext']=e.number(inc['total_revenue'])
            if raw and raw['publish_date']<=asof and raw.get('bps') is not None:selected['f2180Ext']=e.number(raw['bps'])
        else:
            family={70:69,74:73}[product]
            selected={public:str(values[private]) for public,private in e.LATEST[family].items() if values.get(private) is not None}
        if not selected:continue
        out.append({'stockCode':master['code'],'stockName':master['name'],'year':period[:4],
                    'type':{'03-31':'0103','06-30':'0106','09-30':'0109','12-31':'0112'}[period[5:]],**selected})
        if len(out)==10:break
    return out


def _valuation_history(conn, master, selector, asof):
    if selector not in {'1','2'}:raise ValueError('Valuation history type must be specified')
    start=date.fromisoformat(asof)-timedelta(days=3660)
    cursor=conn.cursor();cursor.execute('SELECT trade_date,pe_ttm,ps_ttm,pb FROM market_daily_basic WHERE instrument_id=%s AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date DESC LIMIT 5001',(master['id'],start.isoformat(),asof))
    fetched=cursor.fetchall()
    if len(fetched)>5000:raise ValueError('Valuation history exceeds safe bound')
    buckets={}
    for raw in fetched:
        raw=dict(raw)
        day=date.fromisoformat(e.iso(raw['trade_date']))
        bucket=(day.year,day.month) if selector=='1' else day.isocalendar()[:2]
        if bucket in buckets:continue
        metrics={public:str(e.number(raw[private])) for public,private in [('f2250','pe_ttm'),('f2280','ps_ttm'),('f2290','pb')] if raw.get(private) is not None}
        if not metrics:continue
        buckets[bucket]={'stockCode':master['code'],'stockName':master['name'],'pubDt':day.isoformat(),**metrics}
        if len(buckets)>=(121 if selector=='1' else 130):break
    return sorted(buckets.values(),key=lambda row:row['pubDt'])


def _dcf_products(master,indicators,begin,end,asof):
    out=[]
    scenarios=[(1,.08,.08,.03),(2,.05,.10,.02),(3,0,.12,.01)]
    for period,raw in sorted(indicators.items()):
        if not begin<=period<=end or not period.endswith('12-31') or raw['publish_date']>asof:continue
        base=e.number(raw.get('fcff'))
        if base is None or base<=0:continue
        for scenario,growth,wacc,terminal_growth in scenarios:
            forecast=[base*(1+growth)**year for year in range(1,6)]
            pv=sum(cash/(1+wacc)**year for year,cash in enumerate(forecast,1))
            terminal=forecast[-1]*(1+terminal_growth)/(wacc-terminal_growth)
            terminal_pv=terminal/(1+wacc)**5
            out.append({**_header(master,period,raw['publish_date']),'scenarioType':scenario,'forecastYears':5,
                        'sumFcfPv':pv,'terminalGrowthRate':terminal_growth,'terminalValue':terminal,
                        'terminalValuePv':terminal_pv,'enterpriseValueEv':pv+terminal_pv,'wacc':wacc})
    return out


def _single_fundamental_product(product:int,stock_code:str,
    report_start:date=date(2020,1,1),report_end:date|None=None,filter_type:Literal['1','2']|None=None,page:int=1,page_size:int=100,_connection=None,_all=False):
    as_of=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    end=report_end or date.fromisoformat(as_of); begin=report_start
    if begin>end or (end-begin).days>(4500 if product in {70,72,74,77} else 3660): raise HTTPException(400,'Invalid financial date window')
    conn=_connection
    try:
        if conn is None:
            conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        cur=conn.cursor()
        column='symbol' if '.' in stock_code else 'code'
        cur.execute('SELECT id,symbol,code,name,market FROM core_instruments WHERE '+column+"=%s AND instrument_type='equity' AND governance_flag='active' AND is_index=0 AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol LIMIT 5",(stock_code,))
        masters=[dict(r) for r in cur.fetchall()]
        if len(masters)>1 and '.' not in stock_code:
            from core.a_share_master import is_valid_a_equity_code_for_market
            valid=[m for m in masters if is_valid_a_equity_code_for_market(m.get('code'),m.get('market'))]
            if len(valid)==1:
                masters=valid
            else:
                candidates=', '.join(sorted(str(m.get('symbol') or '') for m in masters))
                raise HTTPException(400,f'Ambiguous bare stock_code {stock_code}; candidates: {candidates}')
        if len(masters)!=1: raise HTTPException(400,'Product must resolve to one governed A-share')
        master=dict(masters[0]); start=(begin-timedelta(days=800)).isoformat(); stop=end.isoformat()
        archived=_archive(conn,master['symbol'],start,stop); evidence=None
        if product==84:
            from financial_products.business import products as business_products
            try:rows,evidence=business_products(conn,master,as_of)
            except Exception as exc:
                if not _missing_table(exc):raise
                rows=[];evidence=None
        elif product==77: rows=_valuation_history(conn,master,filter_type,as_of)
        elif product in {48,62}: rows=_supplement_products(product,master,archived,begin.isoformat(),stop,as_of)
        elif product in e.PIT_FIELDS: rows=_version_products(product,master,archived,begin.isoformat(),stop,as_of,conn=conn)
        else:
            statements=_statements(conn,master,start,stop,archived,as_of); indicators=_indicators(conn,master,start,stop,archived,as_of)
            if product==75:
                from financial_products.explanations import quality
                rows=quality(master,statements,indicators,begin.isoformat(),stop,as_of)
            elif product in {81,82,83}:
                from financial_products.explanations import narratives
                rows,evidence=narratives(product,master,statements,indicators,as_of)
            elif product in {70,72,74}:rows=_history_products(product,filter_type,master,statements,indicators,as_of)
            elif product==80:rows=_dcf_products(master,indicators,begin.isoformat(),stop,as_of)
            elif product in e.FLOW_PRODUCTS: rows=_statement_products(product,master,statements,begin.isoformat(),stop,as_of)
            elif product in e.GROUPS or product in e.LATEST: rows=_metric_products(product,master,statements,indicators,begin.isoformat(),stop,as_of)
            elif product==68: rows=_annual_revenue(master,statements,as_of)
            else: rows=[]
        if not rows: return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
        for row in rows:
            if any(isinstance(value,float) and not math.isfinite(value) for value in row.values()): raise ValueError('Nonfinite computed product')
        offset=(page-1)*page_size
        return jsonable_encoder({'items':rows if _all else rows[offset:offset+page_size],'total':len(rows),'page':page,'page_size':page_size,
                'source':'fundamental_products','symbol':master['symbol'],'product':product,'method_version':e.VERSION,
                'units':{'amount':'CNY','ratios':'percent_where_named_pct','per_share':'CNY_per_share'},
                'dcf_method_version':'financial-dcf-scenarios-v1' if product==80 else None,
                'pit_basis':'immutable_observed_versions' if product in e.PIT_FIELDS else 'latest_stored_revisions',
                'cache':_cache_metadata(conn,master['symbol'],archived),
                'quality_method_version':'financial-quality9-v1-not-piotroski' if product==75 else None,
                'narrative_method_version':'disclosed-main-business-v1' if product==84 else 'disclosed-financial-facts-text-v1' if product in {81,82,83} else None,
                'evidence':evidence})
    except HTTPException: raise
    except (ValueError,TypeError,KeyError,DecimalException,OverflowError): return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except Exception: return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None and _connection is None: conn.close()


@router.get('/stock/fundamental-products')
def fundamental_products(product:int=Query(ge=33,le=84),stock_code:str|None=Query(None,pattern=r'^[0-9]{6}(\.(SH|SZ|BJ))?$'),
                         stock_codes:str|None=Query(None,max_length=250),report_start:date=date(2020,1,1),
                         report_end:date|None=None,filter_type:Literal['1','2']|None=None,
                         page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    from financial_products.batch import selectors,combine
    codes=selectors(stock_code,stock_codes)
    end=report_end or datetime.now(ZoneInfo('Asia/Shanghai')).date()
    if report_start>end or (end-report_start).days>(4500 if product in {70,72,74,77} else 3660):raise HTTPException(400,'Invalid financial date window')
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return combine(codes,lambda code:_single_fundamental_product(product,code,report_start,report_end,
            filter_type,page=1,page_size=500,_connection=conn,_all=True),page,page_size)
    except HTTPException:raise
    except (LookupError,ValueError,TypeError,DecimalException):return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()


def _single_financial_industry(product:int=Query(ge=40,le=79),stock_code:str|None=Query(None,pattern=r'^[0-9]{6}(\.(SH|SZ|BJ))?$'),
                       industry_code:str|None=Query(None,pattern=r'^[0-9]{6}$'),
                       level:int=Query(3,ge=1,le=3),metric:str='f2030',
                       report_start:date=date(2020,1,1),report_end:date|None=None,
                       page:int=1,page_size:int=100,_connection=None,_all=False):
    from financial_products import industry
    if product not in {40,67,78,79}:raise HTTPException(400,'Unsupported industry product')
    end=(report_end or datetime.now(ZoneInfo('Asia/Shanghai')).date()).isoformat();start=report_start.isoformat()
    if (stock_code is None)==(industry_code is None) or (product in {67,78,79} and stock_code is None):raise HTTPException(400,'Specify one stock or industry')
    if start>end or (date.fromisoformat(end)-report_start).days>3660:raise HTTPException(400,'Invalid industry financial window')
    conn=_connection
    try:
        if conn is None:
            conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        cur=conn.cursor();master=None
        if stock_code:
            column='symbol' if '.' in stock_code else 'code'
            cur.execute('SELECT id,symbol,code,name,market FROM core_instruments WHERE '+column+"=%s AND instrument_type='equity' AND governance_flag='active' AND is_index=0 AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol LIMIT 5",(stock_code,))
            records=[dict(r) for r in cur.fetchall()]
            if len(records)>1 and '.' not in stock_code:
                from core.a_share_master import is_valid_a_equity_code_for_market
                valid=[m for m in records if is_valid_a_equity_code_for_market(m.get('code'),m.get('market'))]
                if len(valid)==1:
                    records=valid
                else:
                    candidates=', '.join(sorted(str(m.get('symbol') or '') for m in records))
                    raise HTTPException(400,f'Stock identity is ambiguous ({stock_code}); candidates: {candidates}')
            if len(records)!=1:raise HTTPException(400,'Stock identity is ambiguous')
            master=dict(records[0])
        if product==40:rows,coverage,mappings=industry.rank(conn,master,industry_code,start,end)
        elif product==78:rows,coverage,mappings=industry.compare(conn,master,level,metric,start,end)
        else:rows,coverage,mappings=industry.scores(conn,master,product,start,end)
        if not rows:return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
        offset=(page-1)*page_size
        return {'items':rows if _all else rows[offset:offset+page_size],'total':len(rows),'page':page,'page_size':page_size,
                'source':'fundamental_products','product':product,'method_version':e.VERSION,
                'symbol':master['symbol'] if master else None,'members':sorted({row['symbol'] for row in mappings if product==40 or industry.active(row,end)}),
                'coverage':coverage,'industry_method_version':'complete-current-sw2021-financial-v1' if any(row.get('current_population') for row in mappings) else 'complete-sw-financial-v1',
                **({'population_as_of':datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat(),'membership_basis':'current-SW2021-observation','historical_point_in_time':False} if any(row.get('current_population') for row in mappings) else {}),
                'score_method_version':'complete-sw-profitability-midrank-v1' if product in {67,79} else None,
                'units':{'amount':'CNY','ratios':'percent_where_named_pct','per_share':'CNY_per_share'}}
    except HTTPException:raise
    except (ValueError,TypeError,KeyError,DecimalException):return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None and _connection is None:conn.close()


@router.get('/stock/financial-industry')
def financial_industry(product:int=Query(ge=40,le=79),stock_code:str|None=Query(None,pattern=r'^[0-9]{6}(\.(SH|SZ|BJ))?$'),
                       stock_codes:str|None=Query(None,max_length=250),industry_code:str|None=Query(None,pattern=r'^[0-9]{6}$'),
                       level:int=Query(3,ge=1,le=3),metric:str='f2030',
                       report_start:date=date(2020,1,1),report_end:date|None=None,
                       page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    from financial_products.batch import selectors,combine
    if industry_code is not None:
        if stock_code is not None or stock_codes is not None:raise HTTPException(400,'Conflicting industry selector')
        return _single_financial_industry(product,stock_code=None,industry_code=industry_code,level=level,metric=metric,
            report_start=report_start,report_end=report_end,page=page,page_size=page_size)
    codes=selectors(stock_code,stock_codes)
    if product!=40 and len(codes)>1:raise HTTPException(400,'This current industry product requires a single stock')
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        bodies=[]
        def read(code):
            body=_single_financial_industry(product,stock_code=code,industry_code=None,level=level,metric=metric,
                report_start=report_start,report_end=report_end,page=1,page_size=500,_connection=conn,_all=True)
            bodies.append(body);return body
        result=combine(codes,read,page,page_size)
        if isinstance(result,JSONResponse):return result
        cover={}
        for body in bodies:
            for item in body['coverage']:
                key=(item['industryCode'],item['period'])
                if key in cover and cover[key]!=item:raise ValueError('Conflicting industry denominators')
                cover[key]=item
        result['coverage']=list(cover.values());result['members']=sorted({symbol for body in bodies for symbol in body['members']})
        return result
    except HTTPException:raise
    except (LookupError,ValueError,TypeError,KeyError,DecimalException):return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
