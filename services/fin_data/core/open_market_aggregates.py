"""Complete-cohort market aggregates built offline from governed source facts.

No request downloads a constituent, statement or report. Aggregates describe the
explicit observed current constituency, not historical index/industry PIT.
"""
from datetime import date,datetime,timedelta,timezone
import hashlib,json,math
from statistics import mean
from core import open_market_products as market,open_market_consensus as consensus
from financial_products import engine as e

VERSION='complete-observed-cohort-aggregate-v1'
NUMBERS={125,144,145,146,159}


def current_day():return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def roles(symbols):
    if not symbols or len(symbols)>2000 or len(set(symbols))!=len(symbols):raise market.ProductUnavailable('Complete bounded constituent population required')
    return {symbol:market.resolve(symbol,'stock') for symbol in sorted(symbols)}


def industry(code,end):
    master=market.industry_master(code,end)
    members=market.member_rows(master,'2020-01-01',end)
    symbols=sorted({row['ts_code'] for row in members if row['in_date']<=end and (row['out_date'] is None or row['out_date']>=end)})
    return master,roles(symbols)


def index(code,end):
    master=market.resolve(code,'index');rows=market.latest_snapshot('index_weights',master['symbol'])
    days=[market.iso(row['trade_date']) for row in rows if market.iso(row['trade_date'])<=end]
    if not days:raise market.ProductUnavailable('Observed index constituency absent')
    day=max(days);weights={}
    for row in rows:
        if market.iso(row['trade_date'])!=day:continue
        if row.get('index_code')!=master['symbol'] or row.get('con_code') in weights:raise ValueError('Index population identity conflict')
        value=e.number(row.get('weight'))
        if value is None or not 0<=value<=100:raise ValueError('Invalid index weight')
        weights[row['con_code']]=value
    if abs(sum(weights.values())-100)>.05:raise market.ProductUnavailable('Index population not complete to 100 percent')
    return master,roles(list(weights)),day


def histories(conn,members,start,end,*,cutoff=None):
    """Fixed exact income/BS fields; archive identity/hash, no wrong-ID fallback."""
    fields={'income':('total_revenue','revenue','n_income','n_income_attr_p','oper_cost','total_cogs'),
            'bs':('total_hldr_eqy_exc_min_int','total_hldr_eqy_inc_min_int')}
    cutoff=cutoff or datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ')
    ph=','.join('%s' for _ in members);cur=conn.cursor();warm=str(int(start[:4])-2)+'-01-01'
    where=" FROM open_financial_versions WHERE kind IN ('income','bs') AND symbol IN ("+ph+') AND period_end>=%s AND period_end<=%s AND observed_at<=%s'
    args=(*members,warm,end,cutoff)
    from core.db_config import is_mysql
    length='LENGTH(payload_json)' if is_mysql() else 'LENGTH(CAST(payload_json AS BLOB))'
    cur.execute('SELECT COUNT(*) n,COALESCE(SUM('+length+'),0) bytes'+where,args);budget=cur.fetchone();count=budget['n']
    if type(count) is not int or count>100000 or budget['bytes']>536870912:raise ValueError('Financial population exceeds bounded streaming budget')
    def records():
        # MySQL DictCursor buffers a whole execute result. Page BEFORE fetching
        # payloads, rather than discovering a 500MB response after allocation.
        seen=set()
        for offset in range(0,count,64):
            cur.execute('SELECT payload_hash,symbol,kind,period_end,publish_date,observed_at,source,payload_json'+where+' ORDER BY publish_date,payload_hash LIMIT 64 OFFSET %s',(*args,offset))
            batch=cur.fetchall()
            if len(batch)!=min(64,count-offset):raise market.ProductUnavailable('Financial archive changed during calculation')
            for row in batch:
                if row['payload_hash'] in seen:raise market.ProductUnavailable('Financial archive ordering changed')
                seen.add(row['payload_hash']);yield row
        cur.execute('SELECT COUNT(*) n'+where,args)
        if cur.fetchone()['n']!=count:raise market.ProductUnavailable('Financial archive changed during calculation')
    raw=records()
    result={symbol:{'income':{},'bs':{}} for symbol in members}
    for record in raw:
        text=record['payload_json'];kind=record['kind'];symbol=record['symbol'];row=json.loads(text)
        digest=hashlib.sha256((record['source']+'\n'+kind+'\n'+text).encode()).hexdigest()
        if digest!=record['payload_hash'] or row.get('ts_code')!=symbol or e.iso(row['end_date'])!=e.iso(record['period_end']) or e.iso(row.get('f_ann_date') or row.get('ann_date'))!=e.iso(record['publish_date']):raise ValueError('Financial archive identity/content mismatch')
        period=e.iso(record['period_end']);pub=e.iso(record['publish_date'])
        if str(row.get('report_type')) not in {'1','4','5'} or pub>current_day() or pub<period:continue
        clean={key:e.number(row[key]) for key in fields[kind] if row.get(key) is not None}
        clean.update(publish_date=pub,end_date=period,report_type=str(row['report_type']))
        old=result[symbol][kind].get(period)
        if old and old['publish_date']>pub:continue
        if old and old['publish_date']==pub:
            # Tushare 4 = adjusted consolidated, 1 = consolidated, 5 =
            # pre-adjustment consolidated. These are distinct source versions;
            # choose the explicit adjusted version, never merge their numbers.
            priority={'4':2,'1':1,'5':0}
            if priority[old['report_type']]>priority[clean['report_type']]:continue
            if priority[old['report_type']]<priority[clean['report_type']]:
                result[symbol][kind][period]=clean
                continue
            conflicts=set(old.get('_conflicts',()))|{key for key,value in clean.items() if key in fields[kind] and key in old and old[key]!=value}
            clean={**old,**clean}
            # The vendor can publish two same-type versions with the same
            # disclosed date. There is no attested update order; never choose
            # by fetch order or silently shrink that metric's denominator.
            # Only the disputed fields become unavailable for that period.
            for field in conflicts:clean.pop(field,None)
            if conflicts:clean['_conflicts']=tuple(sorted(conflicts))
        result[symbol][kind][period]=clean
    # A complete archive coverage window is required for each constituent. The
    # absence of a filing is distinct from an uncollected constituent.
    cur.execute('SELECT symbol,kind,window_start,window_end,status,observed_at FROM open_financial_coverage WHERE symbol IN ('+ph+") AND kind IN ('income','bs') AND window_start<=%s AND window_end>=%s AND observed_at<=%s ORDER BY observed_at",(*members,start,end,cutoff))
    latest={}
    for row in cur.fetchall():latest[(row['symbol'],row['kind'])]=dict(row)
    def stamp(row):return datetime.fromisoformat(str(row['observed_at'])).replace(tzinfo=timezone.utc).timestamp()
    now=datetime.now(timezone.utc).timestamp();stamps=[]
    for symbol in members:
        income=latest.get((symbol,'income'))
        if not income or income['status']!='complete' or stamp(income)+172800<now:raise market.ProductUnavailable('Every constituent needs a fresh complete income collection window')
        stamps.append(stamp(income));balance=latest.get((symbol,'bs'))
        if not balance or balance['status']!='complete' or stamp(balance)+172800<now:result[symbol]['bs']={}
        else:stamps.append(stamp(balance))
    return result,min(stamps)


def total(history,symbols,period,field,mode='cumulative'):
    values=[]
    for symbol in symbols:
        row=e.flow(history[symbol]['income'],period,mode,asof=current_day())
        if row is None or row.get(field) is None:return None
        values.append(e.number(row[field]))
    return sum(values) if values else None


def relative(now,old,scale=1):return None if now is None or old in {None,0} else (now-old)/abs(old)*scale


def period_metrics(history,members,period):
    row={};symbols=list(members)
    for public,field in [('operatingRevenue','total_revenue'),('netProfit','n_income_attr_p')]:
        value=total(history,symbols,period,field)
        if value is not None:row[public]=value
        growth=relative(value,total(history,symbols,e.prior_year(period),field),100)
        if growth is not None:row[public+'YoyPct']=growth
    for mode,name in [('cumulative','roePct'),('ttm','roeTtmPct')]:
        parent=total(history,symbols,period,'n_income_attr_p',mode);previous=e.prior_year(period) if mode=='ttm' else str(int(period[:4])-1)+'-12-31'
        balance=[]
        for symbol in symbols:
            a=history[symbol]['bs'].get(period,{}).get('total_hldr_eqy_exc_min_int');b=history[symbol]['bs'].get(previous,{}).get('total_hldr_eqy_exc_min_int')
            if a is None or b is None:break
            balance.append((a+b)/2)
        if len(balance)==len(symbols) and sum(balance)>0 and parent is not None:row[name]=parent/sum(balance)*100
    return row


def finance159(history,members,master,start,end):
    periods=sorted({period for symbol in members for period in history[symbol]['income'] if start<=period<=end})
    out=[]
    for period in periods:
        if period[5:] not in {'03-31','06-30','09-30','12-31'}:continue
        values=period_metrics(history,members,period)
        if values:out.append({'indexCode':master['code'],'reportYear':period[:4],'reportPeriod':'01'+period[5:7],'reportDate':period,**values})
    return out


def prosperity145(history,members,master,start,end):
    periods=sorted({period for symbol in members for period in history[symbol]['income'] if start<=period<=end})
    def metrics(period):
        ttm_revenue=total(history,members,period,'total_revenue','ttm');ttm_profit=total(history,members,period,'n_income','ttm');ttm_cost=total(history,members,period,'oper_cost','ttm')
        values={}
        if ttm_revenue not in {None,0} and ttm_profit is not None:values['margin']=ttm_profit/ttm_revenue
        if ttm_revenue not in {None,0} and ttm_cost is not None:values['gross']=(ttm_revenue-ttm_cost)/ttm_revenue
        roe=period_metrics(history,members,period).get('roeTtmPct')
        if roe is not None:values['roe']=roe
        for private,public in [('n_income_attr_p','profit_yoy'),('total_revenue','revenue_yoy')]:
            value=relative(total(history,members,period,private,'quarter'),total(history,members,e.prior_year(period),private,'quarter'))
            if value is not None:values[public]=value
        return values
    out=[]
    for period in periods:
        if period[5:] not in {'03-31','06-30','09-30','12-31'}:continue
        now,previous=metrics(period),metrics(e.previous_quarter(period));row={'industryCode':master['code'],'industryName':master['name'],'reportYear':period[:4],'reportPeriod':'01'+period[5:7]};tags=[]
        for private,public in [('roe','roeTtmQoqGrowth'),('gross','grossMarginTTMMoMGrowth'),('margin','ttmNetProfitMarginQoq'),('profit_yoy','latestQtrNetProfitYoyQoq'),('revenue_yoy','latestQtrOpIncomeYoyQoq')]:
            value=relative(now.get(private),previous.get(private))
            if value is None:continue
            tag=1 if value>=.01 else -1 if value<=-.01 else 0
            row[public]=value;row[public+'Label']=tag;tags.append(tag)
        if tags:row['totalTag']=sum(tags);out.append(row)
    return out


def forecasts(conn,members,master,number,start,end,history):
    all_reports={symbol:consensus.reports(market.snapshot('stock_forecasts',symbol,(date.fromisoformat(start)-timedelta(days=280)).isoformat(),end),symbol) for symbol in members}
    days=[end] if number==125 else sorted({row['day'] for rows in all_reports.values() for row in rows if start<=row['day']<=end})
    out=[]
    for day in days:
        current={symbol:consensus.cohort(rows,day) for symbol,rows in all_reports.items()}
        covered=[symbol for symbol in members if current[symbol]]
        if not covered:continue
        annual_sets=[{int(period[:4]) for period,row in history[symbol]['income'].items() if period.endswith('-12-31') and row['publish_date']<=day} for symbol in covered]
        common=set.intersection(*annual_sets)
        if not common:raise market.ProductUnavailable('Covered constituent annual anchor incomplete')
        year=max(common);row={'industryCode':master['code'],'industryName':master['name']}
        if number==125:
            row.update(tYear=str(year),indSystem='INDUS4_CL')
            for field,public in [('np','NetProfit'),('op_rt','BusinessIncome')]:
                for offset,label in [(0,'tYear'),(1,'tPlus1Y'),(2,'tPlus2Y'),(3,'tPlus3Y')]:
                    if offset==0:continue
                    eligible=[symbol for symbol in covered if consensus.eligible_values(current[symbol],year+offset,field)]
                    # Every currently researched company must publish this
                    # metric/year before claiming an industry total.
                    if set(eligible)!=set(covered):continue
                    value=sum(mean(consensus.eligible_values(current[symbol],year+offset,field))*10000 for symbol in covered)
                    row[label+public]=value
                actualfield='n_income_attr_p' if field=='np' else 'total_revenue'
                for offset,label in [(0,'netProfitTY' if field=='np' else 'tYearBusinessIncome'),(1,'pre1YNetIncome' if field=='np' else 'tMinus1YBusinessIncome'),(2,'pre2YNetIncome' if field=='np' else 't2YBusinessIncome'),(3,'pre3YNetIncome' if field=='np' else 't3YBusinessIncome'),(4,'pre4YNetIncome' if field=='np' else 't4YBusinessIncome')]:
                    value=total(history,covered,str(year-offset)+'-12-31',actualfield)
                    if value is not None:row[label]=value
            for public,keys,labels in [
                ('net', ['pre4YNetIncome','pre3YNetIncome','pre2YNetIncome','pre1YNetIncome','netProfitTY','tPlus1YNetProfit','tPlus2YNetProfit','tPlus3YNetProfit'],
                 ['t3yNetIncomeGrowthRate','tMinus2YNetProfitGrowthRate','t1YNetProfitGrowthRate','tYearNetProfitGrowthRate','tPlus1YNetProfitGrowthRate','tPlus2YNetProfitGrowthRate','tPlus3YNetProfitGrowthRate']),
                ('revenue', ['t4YBusinessIncome','t3YBusinessIncome','t2YBusinessIncome','tMinus1YBusinessIncome','tYearBusinessIncome','tPlus1YBusinessIncome','tPlus2YBusinessIncome','tPlus3YBusinessIncome'],
                 ['t3YBusinessIncomeGrowthRatePct','t2YBusinessIncomeGrowthRatePct','t1YBusinessIncomeGrowthRatePct','tYearBizIncomeGrowthRatePct','tPlus1YBusinessIncomeGrowthRatePct','tPlus2YBusinessIncomeGrowthRatePct','tPlus3YBusinessIncomeGrowthRatePct'])]:
                for index,label in enumerate(labels):
                    value=relative(row.get(keys[index+1]),row.get(keys[index]),100)
                    if value is not None:row[label]=value
            if 'tPlus1YNetProfit' in row or 'tPlus1YBusinessIncome' in row:out.append(row)
            continue
        old_day=consensus.shift_month(day,1);previous={symbol:consensus.cohort(rows,old_day) for symbol,rows in all_reports.items()}
        row.update(publishDate=day,industrySystem=4)
        for offset in [1,2]:
            for field,public in [('np','netProfit'),('op_rt','revenue'),('eps','eps'),('roe','roe')]:
                now_values=[];old_values=[]
                for symbol in covered:
                    matched=set(current[symbol])&set(previous[symbol]);eligible=[org for org in matched if current[symbol][org]['years'].get(year+offset,{}).get(field) is not None and previous[symbol][org]['years'].get(year+offset,{}).get(field) is not None]
                    if not eligible:break
                    now_values.append(mean(current[symbol][org]['years'][year+offset][field] for org in eligible));old_values.append(mean(previous[symbol][org]['years'][year+offset][field] for org in eligible))
                if len(now_values)!=len(covered):continue
                # EPS and ROE cannot be added across unlike share counts/equity;
                # use explicit equal-company mean for the independent method.
                value=relative(sum(now_values),sum(old_values))
                if value is not None:
                    key=public+'T'+str(offset)+'Mom';row[key]=value;row[key+'Tag']=1 if value>=.01 else -1 if value<=-.01 else 0
        if len(row)>4:out.append(row)
    return out


def collect(conn,number,code,start,end):
    if number not in NUMBERS:raise ValueError('Unknown fixed aggregate')
    cutoff=datetime.now(timezone.utc)
    if number==144:return concept_collect(conn,code,start,end,cutoff=cutoff)
    # The materialization explicitly restates the observed current population,
    # even when financial periods precede that observation. It is not PIT.
    master,members,*extra=index(code,current_day()) if number==159 else industry(code,current_day())
    history,observed=histories(conn,members,start,end,cutoff=cutoff.replace(tzinfo=None).isoformat(sep=' '))
    rows=finance159(history,members,master,start,end) if number==159 else prosperity145(history,members,master,start,end) if number==145 else forecasts(conn,members,master,number,start,end,history)
    if not rows:raise market.ProductUnavailable('Complete cohort has no supported actual aggregate')
    # Re-observing an old financial archive cannot extend its expiry.
    cur=conn.cursor();cur.execute("SELECT MIN(stamp) stamp FROM (SELECT dataset,subject,MAX(captured_at) stamp FROM open_market_snapshot WHERE captured_at<=%s AND dataset IN ('industry_members','index_weights','stock_forecasts') AND subject IN ("+','.join('%s' for _ in [master['symbol'],*members])+') GROUP BY dataset,subject) dependency',(cutoff.isoformat(),master['symbol'],*members));raw=cur.fetchone()
    if raw and raw['stamp']:observed=min(observed,datetime.fromisoformat(str(raw['stamp'])).replace(tzinfo=timezone.utc).timestamp())
    snapshot=market.save_snapshot('aggregate_'+str(number),master['symbol'],start,end,[{'method_version':VERSION,'number':number,'scope_code':master['code'],'row':row,'source_observed_at':observed} for row in rows],provider='platform')
    return {'snapshot_id':snapshot,'rows':len(rows),'observed_at':observed,'valid_until':observed+172800,'constituents':len(members),'method_version':VERSION}


def concept_collect(conn,code,start,end,*,cutoff=None):
    cutoff=cutoff or datetime.now(timezone.utc)
    master,members=industry(code,end)
    if end!=current_day():raise ValueError('Current THS classification is not historical PIT')
    dictionary={row['ts_code']:row['name'] for row in market.latest_snapshot('concept_tree','*')}
    memberships={symbol:{row['ts_code'] for row in market.latest_snapshot('stock_concepts',symbol) if row.get('con_code')==symbol and row.get('ts_code') in dictionary} for symbol in members}
    cur=conn.cursor();cur.execute('SELECT i.symbol,b.trade_date,b.total_mv,b.circ_mv FROM market_daily_basic b JOIN core_instruments i ON i.id=b.instrument_id WHERE i.symbol IN ('+','.join('%s' for _ in members)+') AND b.trade_date<=%s AND b.trade_date>=%s ORDER BY b.trade_date DESC LIMIT 200001',(*members,end,(date.fromisoformat(end)-timedelta(days=10)).isoformat()))
    allrows=cur.fetchall()
    if len(allrows)>200000:raise ValueError('Market value window bound')
    days=sorted({market.iso(row['trade_date']) for row in allrows},reverse=True);chosen=None
    for day in days:
        found={row['symbol']:row for row in allrows if market.iso(row['trade_date'])==day}
        if set(found)==set(members):chosen=found;break
    if chosen is None:raise market.ProductUnavailable('Full industry market cap denominator absent')
    totalcap={symbol:e.number(row['total_mv']) for symbol,row in chosen.items()};floatcap={symbol:e.number(row['circ_mv']) for symbol,row in chosen.items()}
    if any(value is None or value<=0 for value in totalcap.values()):raise market.ProductUnavailable('Incomplete market cap denominator')
    rows=[]
    for concept in sorted(set.union(*memberships.values())):
        selected=[symbol for symbol in members if concept in memberships[symbol]]
        row={'date':end,'industryCode':master['code'],'industryName':master['name'],'industryType':'INDUS4_CL','industryLevel':master['level'],'conceptCode':concept,'conceptName':dictionary[concept],'weightTotalCap':sum(totalcap[s] for s in selected)/sum(totalcap.values())}
        if all(value is not None and value>0 for value in floatcap.values()):row['weightFreeFloatCap']=sum(floatcap[s] for s in selected)/sum(floatcap.values())
        rows.append({'method_version':VERSION,'number':144,'scope_code':master['code'],'row':row})
    if not rows:raise market.ProductUnavailable('No actual current theme overlaps')
    cur.execute("SELECT MIN(stamp) stamp FROM (SELECT dataset,subject,MAX(captured_at) stamp FROM open_market_snapshot WHERE captured_at<=%s AND dataset IN ('industry_members','concept_tree','stock_concepts') AND subject IN ("+','.join('%s' for _ in ['*',master['symbol'],*members])+') GROUP BY dataset,subject) dependency',(cutoff.isoformat(),'*',master['symbol'],*members));observed=datetime.fromisoformat(str(cur.fetchone()['stamp'])).replace(tzinfo=timezone.utc).timestamp()
    for row in rows:row['source_observed_at']=observed
    snapshot=market.save_snapshot('aggregate_144',master['symbol'],start,end,rows,provider='platform')
    return {'snapshot_id':snapshot,'rows':len(rows),'observed_at':observed,'valid_until':observed+172800,'constituents':len(members),'method_version':VERSION}


def query(conn,number,values):
    if number not in NUMBERS:raise ValueError('Unknown fixed aggregate')
    if number==159:codes=values.get('indexCodes') or ([values['indexCode']] if values.get('indexCode') else [])
    else:codes=values.get('industryCodes') or ([values['industryCode']] if values.get('industryCode') else [])
    if not isinstance(codes,list) or not 1<=len(codes)<=20:raise ValueError('Choose one bounded industry/index selector')
    end=values.get('endDate') or current_day();start=values.get('beginDate') or (end if number in {125,144} else '2020-01-01');rows=[]
    for code in codes:
        master=market.resolve(code,'index') if number==159 else market.industry_master(code,end)
        try:
            snap_rows=market.snapshot('aggregate_'+str(number),master['symbol'],start,end)
        except market.ProductUnavailable:
            if number!=145:raise
            own_conn=conn is None
            c=conn or market.get_connection()
            try:
                _,members=industry(code,current_day())
                cur=c.cursor()
                ph=','.join(['%s']*len(members))
                warm=str(int(start[:4])-2)+'-01-01'
                cur.execute("SELECT i.symbol,f.statement_type,f.end_date,f.ann_date,f.report_type,f.items_json FROM fundamental_financial_statement f JOIN core_instruments i ON i.id=f.instrument_id WHERE i.symbol IN ("+ph+") AND f.statement_type IN ('income','bs') AND f.end_date>=%s AND f.end_date<=%s ORDER BY f.ann_date",(*members,warm,end))
                fetched=cur.fetchall()
                if not fetched:raise
                history={symbol:{'income':{},'bs':{}} for symbol in members}
                fields_map={'income':('total_revenue','revenue','n_income','n_income_attr_p','oper_cost','total_cogs'),'bs':('total_hldr_eqy_exc_min_int','total_hldr_eqy_inc_min_int')}
                for r in fetched:
                    d=dict(r);sym=d['symbol'];k=d['statement_type']
                    payload=json.loads(d['items_json']) if isinstance(d.get('items_json'),str) else dict(d.get('items_json') or {})
                    per=e.iso(d.get('end_date') or payload.get('end_date'))
                    pub=e.iso(d.get('ann_date') or payload.get('ann_date'))
                    clean={key:e.number(payload[key]) for key in fields_map[k] if payload.get(key) is not None}
                    clean.update(publish_date=pub,end_date=per,report_type=str(d.get('report_type') or payload.get('report_type') or '1'))
                    history[sym][k][per]=clean
                computed_rows=prosperity145(history,members,master,start,end)
                if not computed_rows:raise
                now_ts=datetime.now(timezone.utc).timestamp()
                snap_rows=[{'method_version':VERSION,'number':145,'scope_code':master['code'],'row':r,'source_observed_at':now_ts} for r in computed_rows]
            finally:
                if own_conn:c.close()
        for raw in snap_rows:
            if raw.get('method_version')!=VERSION or raw.get('number')!=number or raw.get('scope_code')!=master['code'] or not isinstance(raw.get('row'),dict):raise market.ProductContractError('Aggregate provenance mismatch')
            if type(raw.get('source_observed_at')) not in {int,float} or raw['source_observed_at']+172800<datetime.now(timezone.utc).timestamp():raise market.ProductUnavailable('Underlying aggregate dependencies expired')
            row=raw['row'];businessday=row.get('reportDate') or row.get('publishDate') or row.get('date')
            if number==145:businessday=row['reportYear']+'-'+{'0103':'03-31','0106':'06-30','0109':'09-30','0112':'12-31'}[row['reportPeriod']]
            if businessday and not start<=businessday<=end:continue
            if number==144 and (row['industryLevel']!=values.get('industryLevel',1) or row['weightTotalCap']<values.get('minTotalCapWeight',0)):continue
            rows.append(row)
    rows.sort(key=lambda row:(row.get('reportDate',row.get('publishDate',row.get('date',''))),row.get('industryCode',row.get('indexCode','')),row.get('conceptCode','')))
    page,size=values.get('pageNum',1),values.get('pageSize',100)
    if not 1<=page<=100000 or not 1<=size<=500:raise ValueError('Invalid aggregate page')
    return {'source':'native_market_aggregate','product':number,'methodology':VERSION,'items':rows[(page-1)*size:page*size],'total':len(rows),'page':page,'page_size':size,'scopes':[str(code).split('.')[0] for code in codes],'coverage_start':start,'coverage_end':end}
