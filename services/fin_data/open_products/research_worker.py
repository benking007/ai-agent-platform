"""Offline, finite research collectors; no external request in public API handlers."""
from __future__ import annotations
import argparse,json,re,os,time
from datetime import date,timedelta
from pathlib import Path
from urllib.parse import urlencode
from core.db_connection import get_connection
from . import research_native as native,research_archive as archive
from . import remaining_worker as official
from .supplementary_cache import _rows

official.HOSTS.update({'reportapi.eastmoney.com','pdf.dfcfw.com'})


def collect(conn,stock,start,end,client=None):
    matches=_rows(conn,"SELECT id,code,symbol,name,market FROM core_instruments WHERE code=%s AND asset_type='EQUITY' AND is_index=0 AND currency='CNY' AND governance_flag='active' AND market IN ('SH','SZ','BJ') LIMIT 2",(stock,))
    if len(matches)!=1:raise ValueError('Unverified equity identity')
    master=matches[0];reports=[];seen=set();evidence=[];expected=None
    for page in range(1,201):
        params={'industryCode':'*','pageSize':'100','industry':'*','rating':'*','ratingChange':'*','beginTime':start,'endTime':end,'pageNo':str(page),'qType':'0','orgCode':'','code':stock,'p':str(page),'pageNum':str(page),'pageNumber':str(page)}
        raw=json.loads(official.public_get('https://reportapi.eastmoney.com/report/list?'+urlencode(params),client))
        rows=raw.get('data');pages=raw.get('TotalPage');hits=raw.get('hits')
        if not isinstance(rows,list) or type(pages) is not int or type(hits) is not int or not 0<=hits<=20000:raise ValueError('Report completeness metadata changed')
        if expected is None:expected=hits
        if hits!=expected:raise ValueError('Source changed while paginating; retry complete snapshot')
        evidence.append(raw)
        for row in rows:
            if row.get('infoCode') in seen:raise ValueError('Report pagination repeated')
            seen.add(row.get('infoCode'));reports.append(native.normalize(row,master,raw.get('currentYear')))
        if page>=pages:break
    else:raise ValueError('Research pagination did not exhaust')
    if len(reports)!=expected:raise ValueError('Research upstream pagination incomplete')
    # Existing news facts are not claimed to be an exhaustive upstream feed.
    # Entity association is exact original-text mention, not generated relevance.
    news=[];news_complete=False
    try:
        news_start=max(start,(date.fromisoformat(end)-timedelta(days=31)).isoformat())
        pattern='%'+master['name'].replace('!','!!').replace('%','!%').replace('_','!_')+'%'
        rows=_rows(conn,"SELECT id,title,summary,create_time FROM text_news_flash WHERE create_time>=%s AND create_time<=%s AND (title LIKE %s ESCAPE '!' OR summary LIKE %s ESCAPE '!' OR title LIKE %s OR summary LIKE %s) ORDER BY create_time,id LIMIT 100001",(news_start+' 00:00:00',end+' 23:59:59',pattern,pattern,'%'+stock+'%','%'+stock+'%'))
    except Exception:rows=[];news_start=max(start,(date.fromisoformat(end)-timedelta(days=31)).isoformat())
    else:news_complete=True
    if len(rows)>100000:raise ValueError('News snapshot window too large')
    for row in rows:
        text=(row.get('title') or '')+' '+(row.get('summary') or '')
        if master['name'] not in text and not re.search(r'(?<!\d)'+re.escape(stock)+r'(?!\d)',text):continue
        stamp=str(row['create_time'])
        news.append(dict(date=stamp,newsId=str(row['id']),title=row['title'],summary=row.get('summary') or '',entityCode=stock,entityName=master['name'],relevance=5))
    try:
        previous_manifest,previous=native.snapshot(conn,stock);expected_version=previous_manifest['version_id'];old={row['guid']:row for row in previous['reports']}
    except LookupError:old={};expected_version=None
    for report in reports:
        prior=old.get(report['guid'],{})
        if prior.get('_forecastEvidence') and prior.get('_sourceForecasts')==report.get('_sourceForecasts') and prior.get('date')==report.get('date'):
            report.update({key:value for key,value in prior.items() if key=='tYear' or key=='_forecastEvidence' or key.startswith(('epsForecast','peForward'))})
    result=native.publish(conn,master,reports,news,start,end,evidence=evidence,ttl=604800,expected_version=expected_version,news_start=news_start,reports_complete=True,news_complete=news_complete)
    if result['row_count']==0:return {'quality':{'status':'ready','complete':True,'verified_empty':True,'row_count':0,'coverage_start':start,'coverage_end':end,'source':'EastMoney complete pagination + platform news exact-entity snapshot','method_version':native.METHOD,'observed_at':result['observed_at'],'valid_until':result['valid_until']}}
    return official.quality(result['row_count'],start,end,'EastMoney report list + persisted original news','publisher-original-rating-and-explicit-year-v1',observed_at=result['observed_at'],valid_until=result['valid_until'])


def collect_pdf(conn,stock,guid,client=None):
    _,body=native.snapshot(conn,stock);rows=[row for row in body['reports'] if row['guid']==guid]
    if len(rows)!=1:raise ValueError('Report is outside verified stock snapshot')
    row=rows[0];url='https://pdf.dfcfw.com/pdf/H3_'+guid+'_1.pdf'
    raw=official.public_get(url,client)
    text=archive.extract(raw);compact=re.sub(r'\s+','',text[:20000])
    if not re.search(r'(?<!\d)'+re.escape(stock)+r'(?!\d)',compact) or body['master']['name'] not in compact or re.sub(r'\s+','',row['reportTitle'])[:12] not in compact:raise ValueError('PDF security/title identity mismatch')
    native.attach_forecasts(conn,stock,guid,text)
    result=archive.publish(conn,dict(reportId=guid,guid=guid,title=row['reportTitle'],date=row['date'],stockCode=stock,stockSymbol=body['master']['symbol'],stockName=body['master']['name'],sourceUrl=url),raw,ttl=604800)
    return official.quality(result['row_count'],row['date'],row['date'],url,'pdf-native-char-ngram-tf-cosine-v1',observed_at=result['observed_at'],valid_until=result['valid_until'])


def universe(conn,kind):
    if kind=='stock':return official.universe(conn,kind='stock')
    rows=_rows(conn,'SELECT s.* FROM open_research_snapshot s WHERE NOT EXISTS(SELECT 1 FROM open_research_snapshot n WHERE n.scope_key=s.scope_key AND (n.recorded_at>s.recorded_at OR (n.recorded_at=s.recorded_at AND n.version_id>s.version_id))) AND s.valid_until>%s',(time.time(),))
    members=[]
    for row in rows:
        _,body=native.snapshot(conn,row['scope_key'])
        for report in body['reports']:members.append(dict(scope_id=report['guid'],guid=report['guid'],stock_code=row['scope_key']))
    if len(members)>100000 or len({row['scope_id'] for row in members})!=len(members):raise ValueError('Research universe bound/identity')
    return {'complete':True,'members':members}


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__);cmd=ap.add_subparsers(dest='command',required=True)
    cmd.add_parser('migrate');u=cmd.add_parser('universe');u.add_argument('--kind',choices=['stock','reports'],required=True)
    c=cmd.add_parser('collect');c.add_argument('--stock-code',required=True);c.add_argument('--begin-date',default='2020-01-01');c.add_argument('--end-date',default=date.today().isoformat())
    p=cmd.add_parser('collect-pdf');p.add_argument('--stock-code',required=True);p.add_argument('--guid',required=True)
    b=cmd.add_parser('index-backfill');b.add_argument('--after',default='');b.add_argument('--limit',type=int,default=50)
    args=ap.parse_args(argv);conn=None
    try:
        conn=get_connection()
        if args.command=='migrate':native.migrate(conn);archive.migrate(conn);result={'status':'migrated'}
        elif args.command=='universe':result=universe(conn,args.kind)
        elif args.command=='collect':result=collect(conn,args.stock_code,date.fromisoformat(args.begin_date).isoformat(),date.fromisoformat(args.end_date).isoformat())
        elif args.command=='collect-pdf':result=collect_pdf(conn,args.stock_code,args.guid)
        else:result=archive.backfill(conn,after=args.after,limit=args.limit)
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as exc:
        print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
    finally:
        if conn is not None:conn.close()

if __name__=='__main__':raise SystemExit(main())
