"""Stored SW populations and complete-denominator financial comparisons."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json
from . import engine as e

KEYS={'f2030':'grossprofit_margin','f2040':'op_of_gr','f2050':'netprofit_margin','f2060':'roe',
      'f2070':'npta','f2080':'roic','f2210':'ebit_to_interest'}
QUARTER_RANKS={'roeRank':'q_roe','roaRank':'q_npta','grossMarginRank':'q_gsprofit_margin',
               'netMarginRank':'q_netprofit_margin','netProfitParentYoyRank':'q_netprofit_yoy',
               'netProfitAdjRank':'q_dtprofit'}

def active(row,day):
    if row.get('current_population') is True:return True
    return str(row['effective_date'])[:10]<=day and (row['expire_date'] is None or str(row['expire_date'])[:10]>=day)


def load(conn,master,industry_code,start,end,level=None):
    cur=conn.cursor()
    if master:
        cur.execute("SELECT DISTINCT c.id,c.code,c.name,c.level FROM core_industry_classification c JOIN core_instrument_industry_map m ON m.industry_id=c.id WHERE m.instrument_id=%s AND m.standard='SW' AND c.standard='SW' AND m.level=c.level AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s)",(master['id'],end,start))
    else:
        cur.execute("SELECT id,code,name,level FROM core_industry_classification WHERE standard='SW' AND code=%s",(industry_code,))
    groups=[dict(row) for row in cur.fetchall() if level is None or int(row['level'])==level]
    current=False
    if not groups:
        from core.current_industry import CurrentIndustry
        groups,mappings=CurrentIndustry(conn).population(master,industry_code,level);current=True
    if not groups or len(groups)>12:raise ValueError('No bounded governed industry population')
    if not current:
        ids=sorted({row['id'] for row in groups});ph=','.join(['%s']*len(ids))
        cur.execute("SELECT m.industry_id,m.instrument_id,m.effective_date,m.expire_date,i.symbol,i.code,i.name FROM core_instrument_industry_map m JOIN core_instruments i ON i.id=m.instrument_id WHERE m.industry_id IN ("+ph+") AND m.standard='SW' AND i.instrument_type='equity' AND i.governance_flag='active' AND i.is_index=0 AND i.market IN ('SH','SZ','BJ') AND i.currency='CNY' AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s) ORDER BY m.industry_id,i.symbol LIMIT 10001",(*ids,end,start))
        mappings=[dict(row) for row in cur.fetchall()]
    if len(mappings)>10000:raise ValueError('Industry membership exceeds bound')
    member_ids=sorted({row['instrument_id'] for row in mappings})
    if not member_ids or len(member_ids)>2000:raise ValueError('Industry peer set exceeds bound')
    ph=','.join(['%s']*len(member_ids))
    # Older canonical schemas may lack newer optional official quarter fields.
    # Select only fixed, documented columns actually present in this deployment.
    try:
        cur.execute('SELECT * FROM fundamental_fina_indicator LIMIT 0')
        columns={item[0] for item in cur.description}
        selected=['instrument_id','end_date','ann_date','q_roe','grossprofit_margin','netprofit_margin','roe','npta','debt_to_assets']
        selected+=sorted((set(QUARTER_RANKS.values())|set(KEYS.values())|{'roa'})&columns-set(selected))
        cur.execute('SELECT '+','.join(selected)+' FROM fundamental_fina_indicator WHERE instrument_id IN ('+ph+') AND end_date>=%s AND end_date<=%s ORDER BY end_date LIMIT 100001',(*member_ids,start,end))
        raw=list(cur.fetchall())
        if len(raw)>100000:raise ValueError('Industry metric window exceeds bound')
        if raw and all(dict(r).get('npta') is None for r in raw):
            raw=[{**dict(r),'npta':dict(r).get('roa')} if dict(r).get('npta') is None and dict(r).get('roa') is not None else r for r in raw]
    except Exception as exc:
        from core.current_industry import missing
        if not missing(exc):raise
        raw=[]
    # New non-default official fields are retained in the immutable archive.
    # Project fixed scalars in SQL rather than loading every large raw payload.
    symbols={row['symbol']:row['instrument_id'] for row in mappings}
    projected=sorted(set(QUARTER_RANKS.values())|set(KEYS.values())|{'debt_to_assets','roic','bps','eps','fcfe','fcff','ocfps'})
    try:
        extraction=','.join("JSON_EXTRACT(payload_json,'$."+field+"') AS `"+field+'`' for field in projected)
        cur.execute("SELECT symbol,period_end,publish_date,JSON_EXTRACT(payload_json,'$.ts_code') AS raw_symbol,"+
                    "JSON_EXTRACT(payload_json,'$.end_date') AS raw_period,"+extraction+
                    " FROM open_financial_versions WHERE kind='indicator' AND symbol IN ("+
                    ','.join('%s' for _ in symbols)+') AND period_end>=%s AND period_end<=%s ORDER BY publish_date LIMIT 100001',
                    (*symbols,start,end))
        archived=cur.fetchall()
        if len(archived)>100000:raise ValueError('Industry archive window exceeds bound')
        def scalar(value):
            if isinstance(value,str) and (value.startswith('"') or value=='null'):return json.loads(value)
            return value
        for item in archived:
            row={key:scalar(value) for key,value in dict(item).items()}
            if row['raw_symbol']!=row['symbol'] or e.iso(row['raw_period'])!=e.iso(row['period_end']):raise ValueError('Industry archived indicator role mismatch')
            raw.append({**row,'instrument_id':symbols[row['symbol']],'end_date':row['period_end'],'ann_date':row['publish_date']})
    except Exception as exc:
        if getattr(exc,'args',())[0:1]!=(1146,) and 'no such table:' not in str(exc).lower():raise
    data={}
    for row in raw:
        row=dict(row)
        period=e.iso(row['end_date'])
        if period[5:] not in {'03-31','06-30','09-30','12-31'}:continue
        if row.get('ann_date') is None:continue
        publish=e.iso(row['ann_date'])
        if not period<=publish<=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat():continue
        identity=(row['instrument_id'],period);old=data.get(identity)
        if old and old['publish_date']>publish:continue
        if old and old['publish_date']==publish:
            for field in set(QUARTER_RANKS.values())|set(KEYS.values()):
                if old.get(field) is not None and row.get(field) is not None and e.number(old[field])!=e.number(row[field]):raise ValueError('Conflicting peer indicator publication')
            row={**old,**{key:value for key,value in row.items() if value is not None}}
        data[identity]={**dict(row),'publish_date':publish}
    return groups,mappings,data


def rank(conn,master,industry_code,start,end):
    groups,mappings,data=load(conn,master,industry_code,start,end)
    income=income_quarters(conn,mappings,start,end)
    out=[];coverage=[]
    periods=sorted({period for _,period in data}|{period for _,period in income})
    for group in groups:
        for period in periods:
            cohort={row['instrument_id']:row for row in mappings if row['industry_id']==group['id'] and active(row,period)}
            if not cohort:continue
            if master and master['id'] not in cohort:continue
            metrics={}
            for public,field in QUARTER_RANKS.items():
                values={identifier:e.number(data[(identifier,period)].get(field)) for identifier in cohort if (identifier,period) in data and data[(identifier,period)].get(field) is not None}
                if len(values)==len(cohort):metrics[public]=values
            for public,field in {'revenueRank':'revenue','netProfitParentRank':'n_income_attr_p',
                                 'rdExpenseRank':'rd_exp','rdExpenseYoyRank':'rd_yoy','rdExpenseRatioRank':'rd_ratio'}.items():
                values={identifier:e.number(income[(identifier,period)].get(field)) for identifier in cohort
                        if (identifier,period) in income and income[(identifier,period)].get(field) is not None}
                if len(values)==len(cohort):metrics[public]=values
            # Each rank has the full same-period population, independently.
            if not metrics:continue
            publish=max([data[(identifier,period)]['publish_date'] for identifier in cohort if (identifier,period) in data]+
                        [income[(identifier,period)]['publish_date'] for identifier in cohort if (identifier,period) in income])
            for identifier,member in cohort.items():
                if master and identifier!=master['id']:continue
                ranks={key:1+sum(value>values[identifier] for value in values.values()) for key,values in metrics.items()}
                quarter={'03-31':('Q1','3'),'06-30':('Q2','6'),'09-30':('Q3','9'),'12-31':('Q4','12')}[period[5:]]
                out.append({'stockCode':member['code'],'stockName':member['name'],'industryLevel':int(group['level']),
                            'industryCode':group['code'],'industryName':group['name'],'publishDate':publish,
                            'reportPeriodEnd':period,'reportType':quarter[0],'fiscalPeriod':quarter[1],
                            'industryConstituentCount':len(cohort),**ranks})
            coverage.append({'industryCode':group['code'],'period':period,'constituents':len(cohort),'valid_metric_count':len(cohort),
                             'complete_metrics':sorted(metrics),**({'population_as_of':group['population_as_of'],'membership_basis':'current-SW2021-observation','historical_point_in_time':False} if group.get('population_as_of') else {})})
    return sorted(out,key=lambda row:(row['reportPeriodEnd'],row['industryLevel'],row['stockCode'])),coverage,mappings


def income_quarters(conn,mappings,start,end):
    """Project four exact official flow fields, then difference cumulative data.

    Full peer groups are checked by rank(), so a missing quarterly filing never
    silently shrinks the rank denominator. R&D expense is income.rd_exp, not the
    different fina_indicator total R&D investment field with the same name.
    """
    symbols={row['symbol']:row['instrument_id'] for row in mappings}
    warm=str(int(start[:4])-1)+'-01-01';cur=conn.cursor()
    fields=('revenue','n_income_attr_p','rd_exp')
    projection=','.join("JSON_EXTRACT(payload_json,'$."+key+"') AS `"+key+'`' for key in ('ts_code','end_date','report_type',*fields))
    try:
        cur.execute('SELECT symbol,period_end,publish_date,'+projection+
                    " FROM open_financial_versions WHERE kind='income' AND symbol IN ("+
                    ','.join('%s' for _ in symbols)+') AND period_end>=%s AND period_end<=%s ORDER BY publish_date LIMIT 100001',
                    (*symbols,warm,end));rows=cur.fetchall()
    except Exception as exc:
        if getattr(exc,'args',())[0:1]==(1146,) or 'no such table:' in str(exc).lower():rows=[]
        else:raise
    if not rows:
        try:
            member_ids=sorted({row['instrument_id'] for row in mappings})
            id_to_symbol={row['instrument_id']:row['symbol'] for row in mappings}
            ph=','.join(['%s']*len(member_ids))
            cur.execute("SELECT instrument_id,end_date,ann_date,report_type,items_json FROM fundamental_financial_statement WHERE statement_type='income' AND instrument_id IN ("+ph+") AND end_date>=%s AND end_date<=%s ORDER BY ann_date LIMIT 100001",(*member_ids,warm,end))
            fallback_rows=[]
            for raw_stmt in cur.fetchall():
                stmt=dict(raw_stmt)
                payload=json.loads(stmt['items_json']) if isinstance(stmt.get('items_json'),str) else dict(stmt.get('items_json') or {})
                if not isinstance(payload,dict):continue
                sym=id_to_symbol.get(stmt['instrument_id'])
                per=e.iso(stmt.get('end_date') or payload.get('end_date'))
                pub=e.iso(stmt.get('ann_date') or payload.get('ann_date'))
                fallback_rows.append({'symbol':sym,'period_end':per,'publish_date':pub,'ts_code':payload.get('ts_code') or sym,'end_date':payload.get('end_date') or per,'report_type':stmt.get('report_type') or payload.get('report_type') or '1',**{k:payload.get(k) for k in fields}})
            rows=fallback_rows
        except Exception as exc:
            if getattr(exc,'args',())[0:1]==(1146,) or 'no such table:' in str(exc).lower():return {}
            raise
    if len(rows)>100000:raise ValueError('Quarterly industry income window exceeds bound')
    now=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat();stored={}
    def scalar(value):
        return json.loads(value) if isinstance(value,str) and (value.startswith('"') or value=='null') else value
    for item in rows:
        row={key:scalar(value) for key,value in dict(item).items()}
        if row['ts_code']!=row['symbol'] or e.iso(row['end_date'])!=e.iso(row['period_end']):raise ValueError('Quarterly income identity mismatch')
        if str(row['report_type']) not in {'1','4','5'}:continue
        period=e.iso(row['period_end']);publish=e.iso(row['publish_date'])
        if not period<=publish<=now:continue
        key=(symbols[row['symbol']],period);old=stored.get(key)
        if old and old['publish_date']>publish:continue
        if old and old['publish_date']==publish:
            if any(old.get(field) is not None and row.get(field) is not None and e.number(old[field])!=e.number(row[field]) for field in fields):raise ValueError('Conflicting quarterly peer income')
            row={**old,**{key:value for key,value in row.items() if value is not None}}
        stored[key]={**row,'publish_date':publish}
    output={}
    for (identifier,period),row in stored.items():
        if not start<=period<=end or period[5:] not in {'03-31','06-30','09-30','12-31'}:continue
        dependencies=[row] if period.endswith('03-31') else [row,stored.get((identifier,e.previous_quarter(period)))]
        if any(part is None for part in dependencies):continue
        values={field:sum(e.number(part[field])*(1 if index==0 else -1) for index,part in enumerate(dependencies))
                for field in fields if all(part.get(field) is not None for part in dependencies)}
        old_period=e.prior_year(period);oldrow=stored.get((identifier,old_period));oldprev=stored.get((identifier,e.previous_quarter(old_period)))
        oldparts=[oldrow] if period.endswith('03-31') else [oldrow,oldprev]
        if values.get('rd_exp') is not None and all(part and part.get('rd_exp') is not None for part in oldparts):
            baseline=sum(e.number(part['rd_exp'])*(1 if index==0 else -1) for index,part in enumerate(oldparts))
            if baseline!=0:values['rd_yoy']=(values['rd_exp']-baseline)/abs(baseline)*100
        if values.get('revenue') not in {None,0} and values.get('rd_exp') is not None:values['rd_ratio']=values['rd_exp']/values['revenue']*100
        output[(identifier,period)]={**values,'publish_date':max(part['publish_date'] for part in dependencies)}
    return output


def compare(conn,master,level,key,start,end):
    if key not in KEYS:raise ValueError('Financial comparison metric is unsupported')
    groups,mappings,data=load(conn,master,None,start,end,level)
    groups=[group for group in groups if any(row['industry_id']==group['id'] and row['instrument_id']==master['id'] and active(row,end) for row in mappings)]
    if len(groups)!=1:raise ValueError('Current SW classification is ambiguous')
    group=groups[0];cohort={row['instrument_id']:row for row in mappings if row['industry_id']==group['id'] and active(row,end)}
    # Annual statements are the explicit supported comparison period: cumulative
    # and TTM coincide, avoiding pretending cumulative margins are rolling ones.
    periods=sorted({period for _,period in data if period.endswith('12-31')},reverse=True)
    for period in periods:
        values={}
        for identifier in cohort:
            raw=data.get((identifier,period),{})
            value=e.number(raw.get(KEYS[key]))
            if value is not None:values[identifier]=value
        if len(values)!=len(cohort):continue
        out=[{'stockCode':cohort[identifier]['code'],'stockName':cohort[identifier]['name'],
              'industryCode':group['code'],'industryName':group['name'],'year':period[:4],'type':'0112','value':str(values[identifier])}
             for identifier in sorted(cohort,key=lambda identifier:cohort[identifier]['code'])]
        return out,[{'industryCode':group['code'],'period':period,'constituents':len(cohort),'valid_metric_count':len(values)}],mappings
    return [],[],mappings


def scores(conn,master,product,start,end):
    """Independent complete-population midrank profitability percentile."""
    from bisect import bisect_left,bisect_right
    groups,mappings,data=load(conn,master,None,start,end,3)
    groups=[g for g in groups if any(m['industry_id']==g['id'] and m['instrument_id']==master['id'] and active(m,end) for m in mappings)]
    if len(groups)!=1:raise ValueError('Current SW3 classification is ambiguous')
    group=groups[0];cohort={m['instrument_id']:m for m in mappings if m['industry_id']==group['id'] and active(m,end)}
    fields=['grossprofit_margin','netprofit_margin','roe','npta']
    for period in sorted({p for _,p in data if p.endswith('12-31')},reverse=True):
        values={identifier:[e.number(data.get((identifier,period),{}).get(f)) for f in fields] for identifier in cohort}
        if any(any(v is None for v in row) for row in values.values()):continue
        ordered=[sorted(row[i] for row in values.values()) for i in range(4)]
        points={identifier:sum(100*(bisect_left(ordered[i],row[i])+bisect_right(ordered[i],row[i]))/(2*len(cohort)) for i in range(4))/4 for identifier,row in values.items()}
        average=sum(points.values())/len(points);point=points[master['id']]
        if product==79:
            item={'stockCode':master['code'],'stockName':master['name'],'industryCode':group['code'],'industryName':group['name'],'profitabilityScore':point,'industryProfitabilityScore':average}
        else:
            item={'stockCode':master['code'],'stockName':master['name'],'financeScore':str(point),'financeScoreAvg':str(average)}
            from core.current_industry import CurrentIndustry,today
            classifications=CurrentIndustry(conn).levels(master['symbol'],today() if any(m.get('current_population') for m in mappings) else end)
            seen=set()
            for classification in classifications:
                level=int(classification['level'])
                if level in seen:raise ValueError('Ambiguous current industry metadata')
                seen.add(level);item['idu4Lv'+str(level)+'Id']=classification['code'];item['idu4Lv'+str(level)+'Name']=classification['name']
        return [item],[{'industryCode':group['code'],'period':period,'constituents':len(cohort),'valid_metric_count':len(cohort)}],mappings
    return [],[],mappings
