"""Offline native text catalog indexing and a complete six-hour official feed."""
from __future__ import annotations
import argparse,json,time
from datetime import datetime,timedelta,timezone
from urllib.parse import urlencode
import httpx
from core.db_connection import get_connection
from . import text_native as native,research_native
from .supplementary_cache import _rows
ZONE=timezone(timedelta(hours=8))


def collect_news(conn,client,*,now=None,hours=6,max_pages=150):
 stamp=time.time() if now is None else now;end=datetime.fromtimestamp(stamp,ZONE).replace(microsecond=0);start=end-timedelta(hours=hours)
 cursor=0;seen=set();all_items=[];reached=False;latest=None
 base_url='https://news.10jqka.com.cn/app/flash/flashnews/v1/list'
 for page in range(max_pages):
  url=base_url+'?'+urlencode({'seq':cursor,'tagId':-21101})
  blob=bytearray()
  for attempt in range(3):
   try:
    with client.stream('GET',url,headers={'User-Agent':'Mozilla/5.0','Referer':'https://news.10jqka.com.cn/'}) as response:
     response.raise_for_status();blob=bytearray()
     for part in response.iter_bytes():
      blob.extend(part)
      if len(blob)>2000000:raise ValueError('Official news page byte budget')
    break
   except httpx.TransportError:
    if attempt==2:raise
    time.sleep(0.5*(attempt+1))
  body=json.loads(blob)
  if body.get('status_code')!=0 or not isinstance(body.get('data',{}).get('list'),list):raise ValueError('Official news page shape')
  batch=body['data']['list']
  if not batch:raise LookupError('Official feed did not prove rolling window boundary')
  times=[];seqs=[]
  for raw in batch:
   identity=raw.get('id');seq=raw.get('seq');created=raw.get('createTime')
   if type(identity) is not int or type(seq) is not int or type(created) is not int or identity in seen or seq<=0 or cursor and seq>=cursor:raise ValueError('Official news paging identity/order')
   if not isinstance(raw.get('title'),str) or not raw['title'].strip() or not isinstance(raw.get('summary'),str):raise ValueError('Official news text missing')
   observed=datetime.fromtimestamp(created,ZONE)
   if observed>end+timedelta(seconds=5):raise ValueError('Official news future publication')
   seen.add(identity);seqs.append(seq);times.append(observed)
   all_items.append((observed,{'newsId':'ths:'+str(identity),'title':raw['title'],'summary':raw['summary'],'date':observed.strftime('%Y-%m-%d %H:%M:%S')}))
  if page==0:
   latest=max(times)
   # Curated flash news (tagId=-21101) can pause for several hours overnight or on weekends/holidays.
   if (end-latest).total_seconds()>259200:raise LookupError('Official news source publication watermark stale')
   if latest<start:
    start=(latest-timedelta(hours=hours)).replace(microsecond=0)
   if sum(1 for obs,_ in all_items if start<=obs<=end)<min(10,len(all_items)):
    start=min(start,min(times).replace(microsecond=0))
  if min(times)<=start:reached=True;break
  cursor=min(seqs);time.sleep(.15)
 if not reached:raise LookupError('Official news complete rolling boundary not reached')
 rows=[item for observed,item in all_items if start<=observed<=end]
 deadline=max(latest.timestamp()+3600,stamp+600)
 pub=native.publish_news(conn,rows,start.strftime('%Y-%m-%d %H:%M:%S'),end.strftime('%Y-%m-%d %H:%M:%S'),observed_at=stamp,publication_deadline=deadline)
 pub['quality']['upstream_url']=base_url+'?tagId=-21101'
 pub['quality']['latest_published_at']=latest.strftime('%Y-%m-%d %H:%M:%S')
 return pub


def backfill(conn,after='',limit=50):
 if not 1<=limit<=100:raise ValueError('Bounded metadata backfill page')
 scopes=_rows(conn,'SELECT scope_key FROM open_research_scope WHERE scope_key>%s ORDER BY scope_key LIMIT %s',(after,limit));processed=0
 for scope in scopes:
  manifest,body=research_native.snapshot(conn,scope['scope_key'])
  conn.execute('DELETE FROM open_text_research_index WHERE version_id=%s',(manifest['version_id'],))
  native.index_reports(conn,manifest['version_id'],body['master'],body['reports']);conn.commit();processed+=len(body['reports'])
 return {'complete':len(scopes)<limit,'next_cursor':scopes[-1]['scope_key'] if scopes else after,'processed':processed}


def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['news','index-backfill']);parser.add_argument('--after',default='');parser.add_argument('--limit',type=int,default=50);args=parser.parse_args(argv);conn=None
 try:
  conn=get_connection()
  if args.command=='news':
   with httpx.Client(timeout=20,follow_redirects=False) as client:result=collect_news(conn,client)
  else:result=backfill(conn,args.after,args.limit)
  print(json.dumps(result,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()
if __name__=='__main__':raise SystemExit(main())
