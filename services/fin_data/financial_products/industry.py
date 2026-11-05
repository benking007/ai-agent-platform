"""Stored SW populations and complete-denominator financial comparisons."""
from datetime import datetime
from zoneinfo import ZoneInfo
import json
from . import engine as e

KEYS={'f2030':'grossprofit_margin','f2050':'netprofit_margin','f2060':'roe','f2070':'npta'}

def active(row,day):
    return str(row['effective_date'])[:10]<=day and (row['expire_date'] is None or str(row['expire_date'])[:10]>=day)


def load(conn,master,industry_code,start,end,level=None):
    cur=conn.cursor()
    if master:
        cur.execute("SELECT DISTINCT c.id,c.code,c.name,c.level FROM core_industry_classification c JOIN core_instrument_industry_map m ON m.industry_id=c.id WHERE m.instrument_id=%s AND m.standard='SW' AND c.standard='SW' AND m.level=c.level AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s)",(master['id'],end,start))
    else:
        cur.execute("SELECT id,code,name,level FROM core_industry_classification WHERE standard='SW' AND code=%s",(industry_code,))
    groups=[dict(row) for row in cur.fetchall() if level is None or int(row['level'])==level]
    if not groups or len(groups)>12:raise ValueError('No bounded governed industry population')
    ids=sorted({row['id'] for row in groups});ph=','.join(['%s']*len(ids))
    cur.execute("SELECT m.industry_id,m.instrument_id,m.effective_date,m.expire_date,i.symbol,i.code,i.name FROM core_instrument_industry_map m JOIN core_instruments i ON i.id=m.instrument_id WHERE m.industry_id IN ("+ph+") AND m.standard='SW' AND i.instrument_type='equity' AND i.governance_flag='active' AND i.is_index=0 AND i.market IN ('SH','SZ','BJ') AND i.currency='CNY' AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s) ORDER BY m.industry_id,i.symbol LIMIT 10001",(*ids,end,start))
    mappings=[dict(row) for row in cur.fetchall()]
    if len(mappings)>10000:raise ValueError('Industry membership exceeds bound')
    member_ids=sorted({row['instrument_id'] for row in mappings})
    if not member_ids or len(member_ids)>2000:raise ValueError('Industry peer set exceeds bound')
    ph=','.join(['%s']*len(member_ids))
    cur.execute('SELECT instrument_id,end_date,ann_date,q_roe,grossprofit_margin,netprofit_margin,roe,npta,debt_to_assets FROM fundamental_fina_indicator WHERE instrument_id IN ('+ph+') AND end_date>=%s AND end_date<=%s ORDER BY end_date LIMIT 100001',(*member_ids,start,end))
    raw=cur.fetchall()
    if len(raw)>100000:raise ValueError('Industry metric window exceeds bound')
    data={}
    for row in raw:
        row=dict(row)
        period=e.iso(row['end_date'])
        if period[5:] not in {'03-31','06-30','09-30','12-31'}:continue
        if row.get('ann_date') is None:continue
        publish=e.iso(row['ann_date'])
        if not period<=publish<=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat():continue
        data[(row['instrument_id'],period)]={**dict(row),'publish_date':publish}
    return groups,mappings,data


def rank(conn,master,industry_code,start,end):
    groups,mappings,data=load(conn,master,industry_code,start,end)
    out=[];coverage=[]
    periods=sorted({period for _,period in data})
    for group in groups:
        for period in periods:
            cohort={row['instrument_id']:row for row in mappings if row['industry_id']==group['id'] and active(row,period)}
            if not cohort:continue
            if master and master['id'] not in cohort:continue
            values={identifier:e.number(data[(identifier,period)].get('q_roe')) for identifier in cohort if (identifier,period) in data and data[(identifier,period)].get('q_roe') is not None}
            # A rank is not published with an undisclosed smaller denominator.
            if len(values)!=len(cohort):continue
            publish=max(data[(identifier,period)]['publish_date'] for identifier in cohort)
            for identifier,member in cohort.items():
                if master and identifier!=master['id']:continue
                rank_value=1+sum(value>values[identifier] for value in values.values())
                quarter={'03-31':('Q1','3'),'06-30':('Q2','6'),'09-30':('Q3','9'),'12-31':('Q4','12')}[period[5:]]
                out.append({'stockCode':member['code'],'stockName':member['name'],'industryLevel':int(group['level']),
                            'industryCode':group['code'],'industryName':group['name'],'publishDate':publish,
                            'reportPeriodEnd':period,'reportType':quarter[0],'fiscalPeriod':quarter[1],
                            'industryConstituentCount':len(cohort),'roeRank':rank_value})
            coverage.append({'industryCode':group['code'],'period':period,'constituents':len(cohort),'valid_metric_count':len(values)})
    return sorted(out,key=lambda row:(row['reportPeriodEnd'],row['industryLevel'],row['stockCode'])),coverage,mappings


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
            cur=conn.cursor();cur.execute("SELECT c.level,c.code,c.name FROM core_industry_classification c JOIN core_instrument_industry_map m ON m.industry_id=c.id WHERE m.instrument_id=%s AND m.standard='SW' AND c.standard='SW' AND m.level=c.level AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s)",(master['id'],end,end))
            seen=set()
            for classification in cur.fetchall():
                level=int(classification['level'])
                if level in seen:raise ValueError('Ambiguous current industry metadata')
                seen.add(level);item['idu4Lv'+str(level)+'Id']=classification['code'];item['idu4Lv'+str(level)+'Name']=classification['name']
        return [item],[{'industryCode':group['code'],'period':period,'constituents':len(cohort),'valid_metric_count':len(cohort)}],mappings
    return [],[],mappings
