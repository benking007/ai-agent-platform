"""Immutable research/news snapshots with explicit native methodologies."""
from __future__ import annotations
from datetime import date,datetime
import hashlib,json,re,time,uuid
from .supplementary_cache import canonical,_rows

DDL='''CREATE TABLE IF NOT EXISTS open_research_snapshot(version_id VARCHAR(32) PRIMARY KEY,
 scope_key VARCHAR(20) NOT NULL,window_start VARCHAR(10) NOT NULL,window_end VARCHAR(10) NOT NULL,
 recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,body_json LONGTEXT NOT NULL,
 body_hash VARCHAR(64) NOT NULL,report_count INTEGER NOT NULL,news_count INTEGER NOT NULL)'''
METHOD='publisher-original-rating-and-explicit-year-v1'


def migrate(conn):
    conn.execute(DDL)
    from . import text_native
    text_native.migrate(conn)
    conn.execute('CREATE TABLE IF NOT EXISTS open_research_scope(scope_key VARCHAR(20) PRIMARY KEY,version_id VARCHAR(32))')
    from core.db_config import is_mysql
    if is_mysql():
        if not _rows(conn,"SHOW INDEX FROM open_research_snapshot WHERE Key_name=%s",('ix_research_native_scope',)):
            conn.execute('CREATE INDEX ix_research_native_scope ON open_research_snapshot(scope_key,recorded_at)')
    else:conn.execute('CREATE INDEX IF NOT EXISTS ix_research_native_scope ON open_research_snapshot(scope_key,recorded_at)')
    conn.commit()


def normalize(raw,master,current_year):
    """Preserve original publisher labels, distinct from EM standardized labels."""
    if raw.get('stockCode')!=master['code'] or not re.fullmatch(r'AP\d{15,30}',str(raw.get('infoCode',''))):raise ValueError('Report identity mismatch')
    published=datetime.fromisoformat(raw['publishDate']).date().isoformat()
    result={'guid':raw['infoCode'],'date':published,'stockCode':master['code'],'stockName':master['name'],
            'reportTitle':raw['title'],'institutionName':raw['orgSName'],'_org':str(raw['orgCode']),
            '_rating':raw.get('sRatingName') or raw.get('emRatingName'),'_standardizedRating':raw.get('emRatingName')}
    if result['_rating']:result['ratingDescription']=result['_rating']
    if re.fullmatch(r'\d{1,9}',result['_org']):result['institutionCode']=int(result['_org'])
    # A response-level currentYear is not a per-report fiscal anchor. January
    # reports frequently still forecast the previous year. Store raw values for
    # later PDF header/value verification; never publish an assumed T year.
    result['_sourceForecasts']={key:raw[key] for key in ('predictThisYearEps','predictNextYearEps','predictNextTwoYearEps','predictThisYearPe','predictNextYearPe','predictNextTwoYearPe') if raw.get(key) not in (None,'')}
    return result


def publish(conn,master,reports,news,start,end,*,evidence,ttl=86400,expected_version=None,news_start=None,reports_complete=False,news_complete=False):
    if not reports and not news and not (reports_complete or news_complete):raise ValueError('Unverified empty research/news source')
    if not 0<ttl<=604800:raise ValueError('TTL bound')
    if len(reports)>20000 or len(news)>100000:raise ValueError('Source snapshot budget')
    start=date.fromisoformat(start).isoformat();end=date.fromisoformat(end).isoformat()
    if start>end:raise ValueError('Snapshot window')
    reports=sorted(reports,key=lambda row:(row['date'],row['guid']))
    if len({row['guid'] for row in reports})!=len(reports):raise ValueError('Duplicate report identity')
    if any(row['stockCode']!=master['code'] or not start<=row['date']<=end for row in reports):raise ValueError('Report scope/window mismatch')
    body=dict(master=master,reports=reports,news=news,reportsComplete=bool(reports_complete),newsComplete=bool(news_complete),newsWindowStart=news_start or start,newsWindowEnd=end,evidenceHash=hashlib.sha256(canonical(evidence).encode()).hexdigest(),method=METHOD)
    encoded=canonical(body)
    if len(encoded.encode())>12000000:raise ValueError('Snapshot byte budget')
    now=time.time();version=uuid.uuid4().hex
    try:
        from core.db_config import is_mysql
        conn.execute(('INSERT IGNORE' if is_mysql() else 'INSERT OR IGNORE')+' INTO open_research_scope(scope_key,version_id) VALUES(%s,NULL)',(master['code'],))
        lock=_rows(conn,'SELECT version_id FROM open_research_scope WHERE scope_key=%s'+(' FOR UPDATE' if is_mysql() else ''),(master['code'],))[0]
        if expected_version is not None and lock['version_id']!=expected_version:raise LookupError('Research snapshot changed; retry enrichment')
        conn.execute('INSERT INTO open_research_snapshot VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(version,master['code'],start,end,now,now+ttl,encoded,hashlib.sha256(encoded.encode()).hexdigest(),len(reports),len(news)))
        from .text_native import index_reports
        index_reports(conn,version,master,reports)
        conn.execute('UPDATE open_research_scope SET version_id=%s WHERE scope_key=%s',(version,master['code']))
        conn.commit()
    except BaseException:conn.rollback();raise
    return dict(version=version,row_count=len(reports)+len(news),coverage_start=start,coverage_end=end,observed_at=now,valid_until=now+ttl)


def attach_forecasts(conn,code,guid,text):
    """Publish forecasts only after a real PDF table proves years AND values."""
    from .remaining_macro_parsers import number
    old,body=snapshot(conn,code);report=next((row for row in body['reports'] if row['guid']==guid),None)
    if report is None:raise ValueError('Unknown report')
    lines=text.splitlines();header=None
    for index,line in enumerate(lines):
        if re.search(r'盈利预测.*财务指标|主要财务.*指标',line):
            years=[int(value) for value in re.findall(r'(20\d{2})[Ee]',line)]
            if len(years)==3 and years[1]==years[0]+1 and years[2]==years[1]+1:header=(index,years);break
    if header is None:return False
    index,years=header;raw=report.get('_sourceForecasts',{});eps=None;pe=None
    for line in lines[index+1:index+25]:
        if re.match(r'\s*每股收益',line):eps=re.findall(r'-?\d+(?:\.\d+)?',line)[-3:]
        if re.match(r'\s*市盈率[（(]PE',line):pe=re.findall(r'-?\d+(?:\.\d+)?',line)[-3:]
    source=[raw.get(key) for key in ('predictThisYearEps','predictNextYearEps','predictNextTwoYearEps')]
    if not eps or len(eps)!=3 or any(value is None for value in source) or any(abs(number(a)-number(b))>number('0.00001') for a,b in zip(eps,source)):return False
    report['tYear']=str(years[0]-1)
    for offset,value in enumerate(eps,1):report['epsForecastT'+str(offset)]=float(number(value))
    if pe and len(pe)==3:
        source=[raw.get(key) for key in ('predictThisYearPe','predictNextYearPe','predictNextTwoYearPe')]
        if all(value is not None for value in source) and all(abs(number(a)-number(b))<=number('0.00001') for a,b in zip(pe,source)):
            for offset,value in enumerate(pe,1):report['peForwardT'+str(offset)]=float(number(value))
    report['_forecastEvidence']=hashlib.sha256(text.encode()).hexdigest()
    publish(conn,body['master'],body['reports'],body['news'],old['window_start'],old['window_end'],evidence={'previousVersion':old['version_id'],'verifiedPdf':report['_forecastEvidence']},ttl=min(604800,max(1,old['valid_until']-time.time())),expected_version=old['version_id'],news_start=body.get('newsWindowStart'),reports_complete=body.get('reportsComplete',False),news_complete=body.get('newsComplete',False))
    return True


def snapshot(conn,code):
    key=code.split('.')[0]
    rows=_rows(conn,'SELECT * FROM open_research_snapshot WHERE scope_key=%s ORDER BY recorded_at DESC,version_id DESC LIMIT 1',(key,))
    if not rows:raise LookupError('Research snapshot unavailable')
    row=rows[0]
    if row['valid_until']<=time.time() or hashlib.sha256(row['body_json'].encode()).hexdigest()!=row['body_hash']:raise LookupError('Latest research snapshot expired/corrupt')
    body=json.loads(row['body_json'])
    if len(body['reports'])!=row['report_count'] or len(body['news'])!=row['news_count'] or body['master']['code']!=key:raise LookupError('Snapshot manifest invalid')
    if '.' in code and body['master']['symbol']!=code:raise LookupError('Stock exchange mismatch')
    return row,body


TONE={'买入':(5,4.0),'强烈推荐':(5,4.0),'推荐':(5,3.5),'优于大市':(4,3.0),'跑赢行业':(4,3.0),'跑赢大市':(4,3.0),'增持':(4,3.0),'持有':(3,0.0),'中性':(3,0.0),'同步大市':(3,0.0),'弱于大市':(2,-3.0),'跑输大市':(2,-3.0),'减持':(2,-3.0),'卖出':(1,-4.0)}


def rows_for(number,body):
    if number==161:
        if not body['news'] and not body.get('newsComplete'):raise LookupError('No verified entity-news observations')
        return body['news']
    reports=body['reports']
    if not reports:
        if body.get('reportsComplete'):return []
        raise LookupError('No real report observations')
    from collections import Counter
    counts=Counter((row['_org'],row['date']) for row in reports)
    previous={};result=[]
    for row in reports:
        original=row.get('_rating');prior=previous.get(row['_org']);previous[row['_org']]=row
        public={key:value for key,value in row.items() if not key.startswith('_')}
        if prior and (prior['date']>=row['date'] or counts[(prior['_org'],prior['date'])]!=1 or counts[(row['_org'],row['date'])]!=1):prior=None
        if prior:
            public.update(reportDatePrev=prior['date'],ratingDescriptionPrev=prior.get('ratingDescription',''))
            if prior.get('tYear')==row.get('tYear'):
                for key in ('epsForecastT1','epsForecastT2','epsForecastT3','peForwardT1','peForwardT2','peForwardT3'):
                    if key in prior:public[key+'Prev']=prior[key]
        if number==166:result.append(public)
        elif number==164:
            if original not in TONE:continue
            sentiment,score=TONE[original]
            result.append(dict(date=row['date'],guid=row['guid'],title=row['reportTitle'],stockCode=row['stockCode'],stockName=row['stockName'],comScore=score,sentiment=sentiment,keyReason='原报告评级：'+original,sentimentAnalysis='依据原报告评级措辞作规则分类；不代表全文结论或投资回报预测。',analysisFramework='publisher-rating-tone-v1',_org=row['_org']))
        elif number==167:
            # Only genuine same-institution predecessors support a change. A
            # first local row is never called a first-ever analyst rating.
            if not prior or not original or not prior.get('_rating'):continue
            before=prior['_rating']
            if original==before:change=3
            elif original in TONE and before in TONE and TONE[original][0]!=TONE[before][0]:change=1 if TONE[original][0]>TONE[before][0] else 2
            else:continue
            result.append(dict(stockCode=row['stockCode'],stockName=row['stockName'],guid=row['guid'],reportId=row['guid'],securityType='股票',marketType={'SH':'上交所','SZ':'深交所','BJ':'北交所'}[body['master']['market']],investRatingChg=change,_date=row['date']))
    if not result and not (number==167 and len(reports)<=1 and body.get('reportsComplete')):raise LookupError('Requested native research measure not evidenced')
    return result


def read(conn,number,query):
    if query.get('industryCode') or query.get('conceptCode'):raise ValueError('Unverified entity taxonomy')
    if number==161 and any(query.get(key) is not None for key in ('newsType','newsLevel','sentiment')):raise ValueError('Unverified native news classifier')
    if number==161:
        # New independent rolling feed is authoritative once present. Expired
        # or corrupted new generations cannot fall back to old per-stock news.
        from . import text_native
        if _rows(conn,'SELECT batch_id FROM open_text_news_batch LIMIT 1'):return text_native.entity_news(conn,query)
    if query.get('categoryCode') not in (None,'000200'):raise ValueError('Only verified company research reports')
    code=query.get('stockCode')
    if not code:raise ValueError('A governed stockCode is required for this native subset')
    manifest,body=snapshot(conn,code)
    window_start=body.get('newsWindowStart',manifest['window_start']) if number==161 else manifest['window_start']
    window_end=body.get('newsWindowEnd',manifest['window_end']) if number==161 else manifest['window_end']
    begin=query.get('beginDate',query.get('beginTime',window_start))
    end=query.get('endDate',query.get('endTime',window_end))
    if begin[:10]<window_start or end[:10]>window_end:raise LookupError('Uncollected research date window')
    if number==164:
        if (len(begin)>10 and begin[11:]!='00:00:00') or (len(end)>10 and end[11:] not in ('00:00:00','23:59:59')):raise ValueError('Source research publication dates do not support intraday cutoff')
    rows=rows_for(number,body)
    if number==167:begin,end=manifest['window_start'],manifest['window_end']
    def wanted(row):
        when=row.get('date',row.get('_date',''))
        if when and not begin[:10]<=when[:10]<=end[:10]:return False
        if number==161 and len(begin)>10 and when<begin:return False
        if number==161 and len(end)>10 and when>end:return False
        if query.get('title') and query['title'] not in row.get('title',row.get('reportTitle','')):return False
        for key in ('guid','sentiment','newsType','newsLevel'):
            if query.get(key) is not None and row.get(key)!=query[key]:return False
        if query.get('institutionCode') is not None and str(query['institutionCode'])!=row.get('_org',str(row.get('institutionCode',''))):return False
        if query.get('minRelevance') is not None and number==164:raise ValueError('No proprietary relevance scale')
        if query.get('minRelevance',1)>5:return False
        return True
    rows=[{key:value for key,value in row.items() if not key.startswith('_')} for row in rows if wanted(row)]
    total=len(rows);page,size=query.get('pageNum',1),query.get('pageSize',100)
    rows=rows[(page-1)*size:page*size]
    return dict(source='native_research_v1',product=number,items=rows,total=total,page=page,page_size=size,methods=[METHOD],security=body['master'])
