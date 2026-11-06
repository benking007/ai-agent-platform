"""Bounded official collectors and explicit archive migration, never a request-path proxy."""
from __future__ import annotations
import argparse,hashlib,json,re,sys,os,time
from datetime import date,datetime
from pathlib import Path
from urllib.parse import urlsplit,urljoin
import httpx
from lxml import html
from core.db_connection import get_connection
from . import remaining_macro_profiles as profiles
from . import remaining_macro_parsers as parser
from . import supplementary_cache as cache
from . import announcement_archive as archive
from .supplementary_collectors import token_from_file,post,fetch

HOSTS={'www.stats.gov.cn','bgt.mof.gov.cn','gks.mof.gov.cn','www.mof.gov.cn','www.pbc.gov.cn','www.safe.gov.cn',
 'www.eia.gov','stats.bis.org','api.statistiken.bundesbank.de','www.bundesbank.de','statistiken.bundesbank.de',
 'www.semiconductors.org','ticdata.treasury.gov','www.mohrss.gov.cn','chinajob.mohrss.gov.cn','hrss.yn.gov.cn',
 'rst.hubei.gov.cn','static.cninfo.com.cn','disc.static.szse.cn','static.sse.com.cn','www.sse.com.cn',
 'push2his.eastmoney.com','fec.mofcom.gov.cn','www.bse.cn','disclosure.bse.cn'}


def public_get(url,client=None):
    """Source allowlist, size/deadline limits and individually checked redirects."""
    def invoke(http):
        target=url
        for _ in range(4):
            parsed=urlsplit(target)
            if parsed.scheme!='https' or parsed.hostname not in HOSTS or parsed.username or parsed.password or parsed.port not in (None,443):raise ValueError('Unreviewed official URL')
            with http.stream('GET',target,headers={'User-Agent':'MyFund-data-platform/1.0'},timeout=30,follow_redirects=False) as response:
                if response.status_code in {301,302,303,307,308}:
                    target=urljoin(target,response.headers['location']);continue
                response.raise_for_status();parts=[];size=0
                for chunk in response.iter_bytes():
                    size+=len(chunk)
                    if size>20000000:raise ValueError('Official download budget')
                    parts.append(chunk)
                return b''.join(parts)
        raise ValueError('Official redirect bound')
    if client is not None:return invoke(client)
    with httpx.Client(timeout=30,follow_redirects=False) as http:return invoke(http)


def parse_job(job,raw):
    n=job['number'];kind=job['source']
    functions={'fiscal':parser.fiscal,'credit':parser.pboc_credit,'safe-overview':parser.safe_bpm6,'sia':parser.sia,
               'bundesbank':parser.bundesbank,'eia-crude':parser.eia_monthly,'steo-tight':parser.steo_tight,'tic':parser.tic,'employment':parser.employment}
    if kind=='safe-full':return parser.safe_full(raw,job['published_date'])
    if kind=='nbs':return parser.nbs(n,raw)
    if kind=='national':return parser.national(n,raw)
    if kind=='bis':return parser.bis_sdmx(raw,job['country'])
    if kind in functions:return functions[kind](raw)
    if kind=='etf-flow':return parser.etf_flows(json.loads(raw),job['master'])
    raise ValueError('Unreviewed source parser')


def publish_records(conn,job,records,evidence):
    n=job['number'];profile=profiles.PROFILES[n];field=profile['date']
    query=job.get('query',{});begin,end=query.get('beginDate'),query.get('endDate')
    selected=[record for record in records if (not begin or record['data'][field]>=begin) and (not end or record['data'][field]<=end)]
    if not selected:raise ValueError('No real observations in requested window')
    if job.get('max_observation_lag_days') is not None:
        newest=max(date.fromisoformat(record['data'][field]) for record in selected)
        if (date.today()-newest).days>job['max_observation_lag_days']:raise ValueError('Observed source period is stale; source health must not advance')
    grouped={}
    for record in selected:
        row=record['data']
        key=str(row.get('indCode',row.get('indicatorCode',row.get('indexCode')))) if profile.get('indicator_selector') else row['fundCode'] if n==209 else row['marketName']
        grouped.setdefault(key,[]).append(record)
    batches=[]
    try:
        for key,rows in grouped.items():
            kind='indicator' if profile.get('indicator_selector') else 'fund' if n==209 else 'market'
            dates=sorted({row['data'][field] for row in rows});segments=[]
            for observed in dates:
                stamp=date.fromisoformat(observed)
                serial=stamp.year*12+stamp.month
                step=3 if n==201 else 1
                if n in {209,210} or not segments or serial-segments[-1][-1][0]<=step:
                    if not segments:segments.append([])
                else:segments.append([])
                segments[-1].append((serial,observed))
            for segment in segments:
                days={value[1] for value in segment}
                start=segment[0][1][:8]+'01' if n not in {209,210} else segment[0][1]
                finish=segment[-1][1]
                if n==201:
                    first=date.fromisoformat(start);start=date(first.year,((first.month-1)//3)*3+1,1).isoformat()
                batches.append(cache.publish(conn,n,[row for row in rows if row['data'][field] in days],scope_kind=kind,scope_key=key,start=start,end=finish,
                    source=job['source_ref'],method=job.get('method_version','official-remaining-v1'),evidence=evidence,
                    units=job['units'],ttl=job.get('ttl_seconds',86400),commit=False))
        conn.commit()
    except BaseException:conn.rollback();raise
    return quality(sum(len(rows) for rows in grouped.values()),min(row['data'][field] for row in selected),max(row['data'][field] for row in selected),job['source_ref'],job.get('method_version','official-remaining-v1'),observed_at=min(batch['observed_at'] for batch in batches),valid_until=min(batch['valid_until'] for batch in batches))


def quality(rows,start,end,source,method,*,observed_at=None,valid_until=None):
    if type(rows) is not int or rows<=0:raise ValueError('No verified facts')
    result={'quality':{'status':'ready','complete':True,'row_count':rows,'coverage_start':start,'coverage_end':end,'source':source,'method_version':method}}
    if observed_at is not None and valid_until is not None:result['quality'].update(observed_at=observed_at,valid_until=valid_until)
    return result



def discover(job,client=None):
    """Bounded official-list discovery. Reject incomplete newer documents;
    no observation date is inferred from a URL or publication timestamp."""
    job={key:(value.replace('{year}',str(date.today().year)) if isinstance(value,str) else value) for key,value in job.items()}
    if not job.get('discovery_url'):return job,None
    raw=public_get(job['discovery_url'],client);tree,_,_,_,_=parser.document(raw)
    if job.get('table_label'):
        rows=[node for node in tree.xpath('//tr') if ''.join(''.join(node.itertext()).split()).startswith(job['table_label'])]
        exact=[row for row in rows if job['table_label'] in ''.join(row.itertext()) and '存款类金融机构人民币' not in ''.join(row.itertext())]
        links=[urljoin(job['discovery_url'],href) for row in exact for href in row.xpath('.//a/@href') if href.lower().endswith('.pdf')]
        if len(links)!=1:raise ValueError('Official credit table link ambiguous')
        raw=public_get(links[0],client);return {**job,'url':links[0]},raw
    candidates=[]
    index_pages=[(job['discovery_url'],tree)]
    extras=job.get('discovery_pages',[])
    if len(extras)>3:raise ValueError('Official discovery page bound')
    for url in extras:
        more,_,_,_,_=parser.document(public_get(url,client));index_pages.append((url,more))
    for index_url,index_tree in index_pages:
        for node in index_tree.xpath('//a[@href]'):
            title=node.get('title') or ' '.join(' '.join(node.itertext()).split())
            if not all(word in title for word in job['title_keywords']):continue
            if job.get('title_regex') and not re.search(job['title_regex'].replace('{year}',str(date.today().year)),title):continue
            target=urljoin(index_url,node.get('href'))
            if target not in candidates and urlsplit(target).hostname in HOSTS:candidates.append(target)
    # Dated Chinese government paths sort by publication; the SIA publisher's
    # latest-news list is chronological, while its descriptive slugs are not.
    candidates=(candidates if job.get('discovery_order')=='document' else sorted(candidates,reverse=True))[:1]
    for target in candidates:
        try:
            raw=public_get(target,client);candidate={**job,'url':target}
            records=parse_job(candidate,raw)
            observed={str(next((row['data'][key] for key in ('indCode','indicatorCode','indexCode') if key in row['data']),'')) for row in records}
            if set(job.get('required_codes',[]))-observed:raise ValueError('Newest official release omits required indicator scopes')
            return candidate,raw
        except (ValueError,httpx.HTTPError) as exc:raise ValueError('Newest official release could not be verified; preserve old facts without refreshing health') from exc
    raise ValueError('No complete official release discovered')


def collect(conn,job,token='',client=None):
    n=job['number']
    if job.get('source')=='legacy-supplementary':
        from . import supplementary_collectors as legacy
        result=legacy.collect(conn,n,job.get('query',{}),token,client=client)
        rows=sum(value['rows'] for value in result)
        current=cache.read(conn,n,job.get('query',{}))
        windows=current['verified_windows']
        ids=[value['batch'] for value in result]
        dates=cache._rows(conn,'SELECT MIN(event_date) first,MAX(event_date) last FROM open_supplementary_fact WHERE batch_id IN ('+','.join('%s' for _ in ids)+')',tuple(ids))[0]
        return quality(rows,dates['first'] or min(value[1] for value in windows),dates['last'] or max(value[2] for value in windows),'native-supplementary-offline',';'.join(current['methods']),observed_at=min(batch['observed_at'] for batch in result),valid_until=min(batch['valid_until'] for batch in result))
    job,discovered=discover(job,client)
    if n in {169,170,222}:
        aid=job['announcement_id'];rows=cache._rows(conn,'SELECT t.id,t.ann_id,t.title,t.publish_date,t.url,i.code,i.name,i.symbol FROM text_announcement t LEFT JOIN core_instruments i ON i.id=t.instrument_id WHERE t.id=%s LIMIT 1',(aid,))
        if len(rows)!=1:raise ValueError('Announcement ID unavailable')
        row=rows[0]
        if job.get('require_catalog',True):
            from core import open_announcement_catalog as catalog
            verified=catalog.read(conn,row['symbol'],str(row['publish_date']),str(row['publish_date']))
            matches=[fact for fact in verified if fact['ann_id']==row['ann_id']]
            if len(matches)!=1:raise ValueError('Legacy announcement is not in latest verified issuer catalog')
            expected=matches[0];legacy_url=row['url']
            if legacy_url.startswith('finalpage/'):legacy_url='https://static.cninfo.com.cn/'+legacy_url
            if expected['title']!=row['title'] or expected['url']!=legacy_url:raise ValueError('Announcement catalog/legacy identity changed; re-index before download')
        url=row['url']
        if url.startswith('finalpage/'):url='https://static.cninfo.com.cn/'+url
        raw=public_get(url,client)
        metadata=dict(announcementId=int(row['id']),guid=row['ann_id'],title=row['title'],date=str(row['publish_date']),sourceUrl=url)
        if row.get('code'):metadata.update(stockCode=row['code'],stockName=row['name'],stockSymbol=row['symbol'])
        result=archive.publish(conn,metadata,raw,ttl=job.get('ttl_seconds',86400))
        return quality(result['row_count'],result['coverage_start'],result['coverage_end'],url,'pdf-native-char-ngram-tf-cosine-v1',observed_at=result['observed_at'],valid_until=result['valid_until'])
    if n==210:
        query=job.get('query',{})
        if query.get('marketName')!='China':raise ValueError('Only verified CSI300 representative valuation')
        rows=fetch('index_dailybasic',{'ts_code':'000300.SH','start_date':query.get('beginDate','2026-01-01').replace('-',''),'end_date':query.get('endDate',date.today().isoformat()).replace('-','')},token,limit=1000,client=client)
        records=[]
        for row in rows:
            if row.get('ts_code')!='000300.SH':raise ValueError('Index identity changed')
            if row.get('pe_ttm') is None:continue
            day=parser.day(row['trade_date']) if hasattr(parser,'day') else date.fromisoformat(str(row['trade_date'])).isoformat()
            records.append(parser.record(day,dict(endDate=day,marketName='China',indexCode='000300.SH',indexName='沪深300',peTtm=float(parser.number(row['pe_ttm'])))))
        return publish_records(conn,job,records,rows)
    if n==209:
        code=job['query']['fundCode']
        rows=cache._rows(conn,"SELECT id,symbol,code,name,market FROM core_instruments WHERE code=%s AND asset_type IN ('ETF','LOF','REIT') AND currency='CNY' AND is_index=0 AND governance_flag='active' AND market IN ('SH','SZ') LIMIT 2",(code,))
        if len(rows)!=1:raise ValueError('Exchange fund role unverified')
        job={**job,'master':rows[0]};market={'SH':1,'SZ':0}[rows[0]['market']]
        url='https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?lmt=10000&klt=101&secid='+str(market)+'.'+code+'&fields1=f1,f2,f3,f7&fields2='+','.join('f'+str(x) for x in range(51,66))
        raw=public_get(url,client)
    else:
        if job.get('landing_url'):
            landing=public_get(job['landing_url'],client)
            tree,_,_,_,published=parser.document(landing)
            if not published:raise ValueError('Official landing publication date absent')
            links=[urljoin(job['landing_url'],href) for href in tree.xpath('//a/@href') if href.lower().endswith('.xlsx')]
            if len(links)!=1:raise ValueError('Official workbook link ambiguous')
            job={**job,'url':links[0],'published_date':published}
        raw=discovered if discovered is not None else public_get(job['url'],client)
    records=parse_job(job,raw)
    codes={str(next((row['data'][key] for key in ('indCode','indicatorCode','indexCode') if key in row['data']),'')) for row in records}
    if set(job.get('required_codes',[]))-codes:raise ValueError('Required official indicator scopes absent')
    return publish_records(conn,job,records,{'raw_sha256':hashlib.sha256(raw).hexdigest(),'url':job.get('url',job['source_ref'])})


def universe(conn,stock_code=None,start='2026-01-01',end=None,reviews=False,kind='announcements',token=''):
    if kind in {'stock','fund'}:
        roles="asset_type='EQUITY'" if kind=='stock' else "asset_type IN ('ETF','LOF','REIT')"
        markets="('SH','SZ','BJ')" if kind=='stock' else "('SH','SZ')"
        rows=cache._rows(conn,"SELECT code,symbol FROM core_instruments WHERE "+roles+" AND is_index=0 AND currency='CNY' AND governance_flag='active' AND market IN "+markets+" ORDER BY symbol LIMIT 20001")
        if not rows or len(rows)>20000 or len({row['code'] for row in rows})!=len(rows):raise ValueError('Governed universe incomplete/ambiguous')
        field='stock_code' if kind=='stock' else 'fund_code'
        return {'complete':True,'members':[dict(scope_id=row['symbol'],**{field:row['code']}) for row in rows]}
    if kind in {'warehouse','spot'}:
        from .supplementary_collectors import FX
        from .supplementary_mappings import METALS
        codes=METALS if kind=='warehouse' else FX
        field='future_code' if kind=='warehouse' else 'spot_code'
        return {'complete':True,'members':[dict(scope_id=code,**{field:code}) for code in sorted(codes)]}
    if kind in {'bond','futures'}:
        if not token:raise ValueError('Official token file required for master discovery')
        rows=fetch('cb_basic',{},token) if kind=='bond' else [row for exchange in ('SHFE','DCE','CZCE','CFFEX','INE','GFEX') for row in fetch('fut_basic',{'exchange':exchange,'fut_type':'1'},token)]
        today=date.today().strftime('%Y%m%d');members=[]
        for row in rows:
            symbol=row.get('ts_code','')
            if row.get('list_date') and str(row['list_date'])>today:continue
            if row.get('delist_date') and str(row['delist_date'])<today:continue
            if kind=='bond':
                if not re.fullmatch(r'\d{6}\.(SH|SZ)',symbol):raise ValueError('Unexpected convertible identity')
                members.append(dict(scope_id=symbol,bond_code=symbol.split('.')[0]))
            else:
                if not re.fullmatch(r'[A-Z]{1,4}\d{3,4}\.(SHF|DCE|CZC|CFX|INE|GFE)',symbol):continue
                members.append(dict(scope_id=symbol,future_code=symbol))
        if not members or len({x['scope_id'] for x in members})!=len(members):raise ValueError('Official master universe incomplete')
        return {'complete':True,'members':members}
    sql="SELECT DISTINCT t.id,t.title,t.url,t.publish_date FROM text_announcement t JOIN core_instruments i ON i.id=t.instrument_id JOIN open_announcement_catalog_fact f ON f.ann_id=t.ann_id AND f.instrument_id=t.instrument_id JOIN open_announcement_catalog_batch b ON b.batch_id=f.batch_id WHERE b.complete=1 AND NOT EXISTS(SELECT 1 FROM open_announcement_catalog_batch newer WHERE newer.day=b.day AND (newer.captured_at>b.captured_at OR (newer.captured_at=b.captured_at AND newer.batch_id>b.batch_id))) AND i.currency='CNY' AND i.instrument_type='equity' AND i.governance_flag='active' AND t.url IS NOT NULL"
    sql+=' AND t.publish_date>=%s AND t.publish_date<=%s';params=[start,end or date.today().isoformat()]
    if reviews:sql+=" AND t.title LIKE '%年度报告%' AND t.title NOT LIKE '%摘要%' AND t.title NOT LIKE '%英文%'"
    if stock_code:sql+=' AND i.code=%s';params.append(stock_code)
    sql+=' ORDER BY t.publish_date DESC,t.id DESC LIMIT 100001';rows=cache._rows(conn,sql,tuple(params))
    if len(rows)>100000:raise ValueError('Restrict corpus universe with a stock selector/window')
    return {'complete':True,'members':[dict(scope_id='announcement-'+str(row['id']),announcement_id=str(row['id'])) for row in rows]}


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__);commands=ap.add_subparsers(dest='command',required=True)
    commands.add_parser('migrate');repair=commands.add_parser('index-backfill');repair.add_argument('--after',default='');repair.add_argument('--limit',type=int,default=50);cmd=commands.add_parser('collect');cmd.add_argument('--job-file',required=True);cmd.add_argument('--token-file',default=os.environ.get('FIN_DATA_TUSHARE_TOKEN_FILE'));cmd.add_argument('--announcement-id',type=int);cmd.add_argument('--begin-date');cmd.add_argument('--end-date');cmd.add_argument('--stock-code');cmd.add_argument('--fund-code');cmd.add_argument('--future-code');cmd.add_argument('--spot-code');cmd.add_argument('--bond-code')
    uni=commands.add_parser('universe');uni.add_argument('--stock-code');uni.add_argument('--begin-date',default='2026-01-01');uni.add_argument('--end-date');uni.add_argument('--reviews',action='store_true');uni.add_argument('--kind',choices=['announcements','stock','fund','warehouse','spot','bond','futures'],default='announcements');uni.add_argument('--token-file',default=os.environ.get('FIN_DATA_TUSHARE_TOKEN_FILE'));args=ap.parse_args(argv);conn=None
    try:
        conn=get_connection()
        if args.command=='migrate':cache.initialize(conn);archive.migrate(conn);result={'status':'migrated'}
        elif args.command=='index-backfill':result=archive.backfill(conn,after=args.after,limit=args.limit)
        elif args.command=='universe':result=universe(conn,args.stock_code,args.begin_date,args.end_date,args.reviews,args.kind,token_from_file(args.token_file) if args.token_file else '')
        else:
            job=json.loads(Path(args.job_file).read_text())
            if args.announcement_id:job['announcement_id']=args.announcement_id
            if args.begin_date or args.end_date:
                query=dict(job.get('query',{}))
                if args.begin_date:query['beginDate']=date.fromisoformat(args.begin_date).isoformat()
                if args.end_date:query['endDate']=date.fromisoformat(args.end_date).isoformat()
                job['query']=query
            for attr,key in [('stock_code','stockCode'),('fund_code','fundCode'),('future_code','futureCode'),('spot_code','spotCode'),('bond_code','bondCode')]:
                if getattr(args,attr,None):job.setdefault('query',{})[key]=getattr(args,attr)
            token=token_from_file(args.token_file) if args.token_file else ''
            result=collect(conn,job,token)
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as error:
        print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(error).__name__}));return 1
    finally:
        if conn is not None:conn.close()

if __name__=='__main__':raise SystemExit(main())
