"""Explicit-year sell-side consensus rebuilt from original report_rc facts.

This is a transparent platform method, not a commercial vendor replica. One
latest report per exact institution label within 180 calendar days, equal
institution weights. Ambiguous same-day revisions are rejected. Source money
is 10k CNY, EPS CNY/share, and only explicit YYYYQ4 annual forecasts enter.
"""
from calendar import monthrange
from datetime import date,datetime,timedelta,timezone
import json,math,re
from statistics import mean,pstdev

VERSION='platform-explicit-fy-institution-consensus-v1'
RATINGS={
 '强烈买入':1,'强烈推荐':1,'买入':2,'推荐':2,'增持':2,'谨慎推荐':2,'优于大市':2,'跑赢大市':2,'跑赢行业':2,
 '持有':3,'中性':3,'同步大市':3,'同步行业':3,'弱于大市':4,'跑输大市':4,'跑输行业':4,'减持':4,'卖出':4,'强烈卖出':5,
 '强推':1,'买入-A':2,'买进':2,'Buy':2,'BUY':2,'Overweight':2,'Outperform':2,'Neutral':3,'Hold':3,'Underweight':4,'Sell':4}
SUBJECTS={51020:'np',51030:'op_rt',51310:'op_pr'}


def number(value):
    if value is None:return None
    if isinstance(value,bool):raise ValueError('Boolean forecast')
    value=float(value)
    if not math.isfinite(value):raise ValueError('Nonfinite forecast')
    return value


def reports(raw,symbol):
    grouped={}
    for row in raw:
        if row.get('ts_code')!=symbol:raise ValueError('Forecast source security mismatch')
        period=str(row.get('quarter') or '')
        if not re.fullmatch(r'20\d{2}Q4',period):continue
        day=str(row.get('report_date') or '')
        if not re.fullmatch(r'\d{8}',day):raise ValueError('Forecast publication date absent')
        day=date.fromisoformat(day).isoformat();org=row.get('org_name');title=row.get('report_title')
        if not isinstance(org,str) or not org.strip() or not isinstance(title,str) or not title.strip():raise ValueError('Forecast institution/title identity absent')
        key=(org.strip(),day,title,str(row.get('author_name') or ''));item=grouped.setdefault(key,{'org':org.strip(),'day':day,'title':title,'years':{},'ratings':set()})
        year=int(period[:4]);values={field:number(row[field]) for field in ('op_rt','op_pr','np','eps','pe','roe','max_price','min_price') if row.get(field) is not None}
        if year in item['years'] and item['years'][year]!=values:raise ValueError('Conflicting same-report annual forecasts')
        item['years'][year]=values
        if row.get('rating'):item['ratings'].add(str(row['rating']).strip())
    for item in grouped.values():
        if len(item['ratings'])>1:raise ValueError('Same report has inconsistent ratings')
        item['rating']=next(iter(item.pop('ratings')),None)
    return list(grouped.values())


def cohort(all_reports,day):
    lower=(date.fromisoformat(day)-timedelta(days=180)).isoformat();output={}
    for report in sorted(all_reports,key=lambda row:(row['day'],row['org'])):
        if not lower<=report['day']<=day:continue
        previous=output.get(report['org'])
        if previous and previous['day']==report['day']:
            if previous['years']!=report['years'] or previous['rating']!=report['rating']:raise ValueError('Institution has ambiguous same-day forecasts')
            continue
        output[report['org']]=report
    return output


def ratings(items):
    # The rating population is exactly the institutions with an explicitly
    # mapped ordinal recommendation, not all reports. Unrated/"区间操作" is
    # excluded rather than silently treated as neutral or assigned zero.
    values=[RATINGS[item['rating']] for item in items.values() if item['rating'] in RATINGS]
    if not values:raise LookupError('Explicit institution rating cohort unavailable')
    counts={value:values.count(value) for value in range(1,6)}
    return {'conGrdCoef':mean(values),'strongBuyNum':counts[1],'buyNum':counts[2],'holdNum':counts[3],
            'sellNum':counts[4],'strongSellNum':counts[5],'attAnaNum':len(values),'anaMoodIdx':(counts[1]+counts[2]-counts[4]-counts[5])/len(values)}


def full_values(items,year,field):
    values=[item['years'].get(year,{}).get(field) for item in items.values()]
    return values if values and all(value is not None for value in values) else None


def eligible_values(items,year,field):
    """Exact non-null reporting institution population for this fiscal metric."""
    return [item['years'][year][field] for item in items.values() if item['years'].get(year,{}).get(field) is not None]


def annual_year(conn,symbol,asof):
    cur=conn.cursor();cur.execute("SELECT symbol,period_end,publish_date,payload_json FROM open_financial_versions WHERE kind='income' AND symbol=%s AND period_end<=%s AND publish_date<=%s ORDER BY period_end DESC,publish_date DESC LIMIT 500",(symbol,asof,asof))
    for record in cur.fetchall():
        period=str(record['period_end'])[:10];raw=json.loads(record['payload_json'])
        if raw.get('ts_code')!=symbol or date.fromisoformat(str(raw['end_date'])).isoformat()!=period:raise ValueError('Annual anchor security/period mismatch')
        if period.endswith('-12-31') and str(raw.get('report_type')) in {'1','4','5'}:return int(period[:4])
    raise LookupError('Latest actually disclosed annual anchor unavailable')


def shift_month(day,count):
    item=date.fromisoformat(day);year,month=divmod(item.year*12+item.month-1-count,12)
    return date(year,month+1,min(item.day,monthrange(year,month+1)[1])).isoformat()


def company(conn,number,master,start,end,subject=None):
    from core import open_market_products as market
    warm=(date.fromisoformat(start)-timedelta(days=280 if number==283 else 180)).isoformat()
    original=market.snapshot('stock_forecasts',master['symbol'],warm,end);all_reports=reports(original,master['symbol'])
    days=sorted({row['day'] for row in all_reports if start<=row['day']<=end});output=[]
    for day in days:
        current=cohort(all_reports,day)
        if not current:continue
        base={'stockCode':master['code'],'stockName':master['name'],'publishDate':day}
        if number==285:
            output.append({**base,**ratings(current)});continue
        if number==284:
            for year in sorted({year for item in current.values() for year in item['years']}):
                values=eligible_values(current,year,SUBJECTS[subject])
                if not values:continue
                values=[value*10000 for value in values];average=mean(values);deviation=pstdev(values)
                row={**base,'subjectCode':subject,'forecastYear':year,'consensusEstMean':average,'consensusEstMeanRaw':average,
                     'estInstNum':len(values),'estHigh':max(values),'estLow':min(values),'estStd':deviation}
                if average!=0:row['estDispersion']=deviation/abs(average)
                output.append(row)
            continue
        if number==282:
            year=annual_year(conn,master['symbol'],day);row={**base,'reportYear':year}
            for offset in (1,2,3):
                for private,public,scale in [('eps','consensusEpsFy',1),('np','consensusNetProfitFy',10000),('op_rt','consensusRevenueFy',10000),('roe','consensusRoeFy',1),('pe','consensusPeFy',1)]:
                    values=eligible_values(current,year+offset,private)
                    if values:row[public+str(offset)]=mean(values)*scale
            try:row['consensusRatingScore']=ratings(current)['conGrdCoef']
            except LookupError:pass
            if len(row)>4:output.append(row)
            continue
        # Revisions compare matched institutions for the SAME explicit fiscal
        # year. No unmatched/new institution is silently filled with zero.
        year=annual_year(conn,master['symbol'],day)+1;row={**base,'reportScope':1}
        for label,days_ago in [('1w',7),('2w',14),('1m',None),('2m',None),('3m',None)]:
            earlier=(date.fromisoformat(day)-timedelta(days=days_ago)).isoformat() if days_ago else shift_month(day,int(label[0]))
            previous=cohort(all_reports,earlier);matched=sorted(set(current)&set(previous))
            if not matched:continue
            a={key:current[key] for key in matched};b={key:previous[key] for key in matched}
            for private,public in [('np','netProfitChgPct'),('op_rt','opRevenueChgPct')]:
                eligible=[key for key in matched if a[key]['years'].get(year,{}).get(private) is not None and b[key]['years'].get(year,{}).get(private) is not None]
                now,old=[a[key]['years'][year][private] for key in eligible],[b[key]['years'][year][private] for key in eligible]
                if eligible and mean(old)!=0:row[public+label]=(mean(now)-mean(old))/abs(mean(old))
            if days_ago is None:
                eligible={key for key in matched if a[key]['rating'] in RATINGS and b[key]['rating'] in RATINGS}
                try:row['ratingMomentum'+label]=(ratings({key:b[key] for key in eligible})['conGrdCoef']-ratings({key:a[key] for key in eligible})['conGrdCoef'])/4
                except LookupError:pass
        if len(row)>4:output.append(row)
    return output


def query(conn,number,values):
    from core import open_market_products as market
    if number not in {282,283,284,285}:raise ValueError('Unknown fixed consensus product')
    allowed={'stockCodes','beginDate','endDate','pageNum','pageSize'}|({'reportScope'} if number==283 else {'reportType','subjectCode'} if number==284 else {'reportType'} if number==285 else set())
    if set(values)-allowed:raise ValueError('Unsupported consensus selector')
    codes=values.get('stockCodes');start=values.get('beginDate','2020-01-01');end=values.get('endDate') or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    if not isinstance(codes,list) or not 1<=len(codes)<=20 or len({str(x).upper() for x in codes})!=len(codes) or any(str(v).split('.')[0] in {str(x) for x in codes if '.' not in str(x)} for v in codes if '.' in str(v)):raise ValueError('Bounded unique stockCodes required')
    if date.fromisoformat(start)>date.fromisoformat(end) or (date.fromisoformat(end)-date.fromisoformat(start)).days>3660:raise ValueError('Invalid consensus date window')
    if number==283 and values.get('reportScope',1)!=1:raise ValueError('Excluding later backfill is not attested')
    if number in {284,285} and values.get('reportType',2)!=2:raise ValueError('Only company reports including stored backfill are attested')
    subject=values.get('subjectCode')
    if number==284 and subject not in SUBJECTS:raise ValueError('Unsupported financial forecast subject')
    page,size=values.get('pageNum',1),values.get('pageSize',100)
    if type(page) is not int or type(size) is not int or not 1<=page<=100000 or not 1<=size<=500:raise ValueError('Invalid consensus pagination')
    rows=[];symbols=[]
    for code in codes:
        master=market.resolve(code,'stock');symbols.append(master['symbol'])
        try:rows.extend(company(conn,number,master,start,end,subject))
        except market.ProductUnavailable:raise
        except ValueError as exc:raise market.ProductContractError('Stored forecast violates its original source contract') from exc
        if len(rows)>20000:raise ValueError('Split consensus window, never truncate')
    rows.sort(key=lambda row:(row['publishDate'],row['stockCode'],row.get('forecastYear',0)));offset=(page-1)*size
    return {'source':'native_market_consensus','product':number,'methodology':VERSION,'symbols':symbols,'coverage_start':start,'coverage_end':end,
            'items':rows[offset:offset+size],'total':len(rows),'page':page,'page_size':size}
