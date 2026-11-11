"""Indexed cold-start text catalogs backed by verified native generations."""
from __future__ import annotations
from datetime import date,datetime,timedelta,timezone
import hashlib,json,time,uuid
from .supplementary_cache import canonical,_rows
ZONE=timezone(timedelta(hours=8));TTL=604800


def migrate(conn):
 conn.execute('''CREATE TABLE IF NOT EXISTS open_text_research_index(
 version_id VARCHAR(32) NOT NULL,stock_code VARCHAR(16) NOT NULL,guid VARCHAR(64) NOT NULL,
 org_code VARCHAR(64) NOT NULL,publish_date VARCHAR(10) NOT NULL,payload_json LONGTEXT NOT NULL,
 checksum VARCHAR(64) NOT NULL,PRIMARY KEY(version_id,guid))''')
 conn.execute('''CREATE TABLE IF NOT EXISTS open_text_news_batch(
 batch_id VARCHAR(32) PRIMARY KEY,window_start VARCHAR(19) NOT NULL,window_end VARCHAR(19) NOT NULL,
 observed_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,row_count INTEGER NOT NULL,payload_json LONGTEXT NOT NULL,
 checksum VARCHAR(64) NOT NULL)''');_migrate_news_archive(conn);conn.commit()


NEWS_ARCHIVE_DDL='''CREATE TABLE IF NOT EXISTS open_text_news_archive(
 chunk_id VARCHAR(32) PRIMARY KEY,day VARCHAR(10) NOT NULL,window_start VARCHAR(19) NOT NULL,window_end VARCHAR(19) NOT NULL,
 archived_at DOUBLE NOT NULL,row_count INTEGER NOT NULL,payload_json LONGTEXT NOT NULL,checksum VARCHAR(64) NOT NULL)'''
MAX_NEWS_ARCHIVE_ROWS=200000


def _migrate_news_archive(conn):
 from core.db_config import is_mysql
 conn.execute(NEWS_ARCHIVE_DDL)
 if is_mysql():
  if not _rows(conn,"SHOW INDEX FROM open_text_news_archive WHERE Key_name=%s",('ix_text_news_archive_window',)):
   conn.execute('CREATE INDEX ix_text_news_archive_window ON open_text_news_archive(window_start,window_end)')
 else:conn.execute('CREATE INDEX IF NOT EXISTS ix_text_news_archive_window ON open_text_news_archive(window_start,window_end)')


def _ensure_news_archive(conn):
 # Databases migrated before the archive existed get the table on first use.
 _migrate_news_archive(conn);conn.commit()


def _shift(stamp,seconds):
 return (datetime.fromisoformat(stamp)+timedelta(seconds=seconds)).strftime('%Y-%m-%d %H:%M:%S')


def _chunk_rows(chunk):
 if hashlib.sha256((chunk['chunk_id']+'\n'+chunk['payload_json']).encode()).hexdigest()!=chunk['checksum']:raise LookupError('News archive chunk corrupt')
 rows=json.loads(chunk['payload_json'])
 if len(rows)!=chunk['row_count'] or any(not chunk['window_start']<=r['date']<=chunk['window_end'] for r in rows):raise LookupError('News archive chunk integrity')
 return rows


def _write_chunk(conn,chunk_id,day,start,end,rows,now,*,insert):
 rows=sorted(rows,key=lambda r:(r['date'],r['newsId']));encoded=canonical(rows)
 digest=hashlib.sha256((chunk_id+'\n'+encoded).encode()).hexdigest()
 if insert:conn.execute('INSERT INTO open_text_news_archive VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(chunk_id,day,start,end,now,len(rows),encoded,digest))
 else:conn.execute('UPDATE open_text_news_archive SET window_start=%s,window_end=%s,archived_at=%s,row_count=%s,payload_json=%s,checksum=%s WHERE chunk_id=%s',(start,end,now,len(rows),encoded,digest,chunk_id))


def _archive_news(conn,rows,start,end,now):
 """Keep [start,end] of a superseded generation, one chunk per contiguous span of a day."""
 day=start[:10]
 while day<=end[:10]:
  left=max(start,day+' 00:00:00');right=min(end,day+' 23:59:59')
  chunk=[r for r in rows if left<=r['date']<=right]
  joined=_rows(conn,'SELECT * FROM open_text_news_archive WHERE day=%s AND window_start<=%s AND window_end>=%s ORDER BY window_start LIMIT 1',(day,_shift(right,1),_shift(left,-1)))
  if joined:
   old=joined[0];merged={r['newsId']:r for r in _chunk_rows(old)}
   merged.update({r['newsId']:r for r in chunk})
   _write_chunk(conn,old['chunk_id'],day,min(old['window_start'],left),max(old['window_end'],right),list(merged.values()),now,insert=False)
  else:_write_chunk(conn,uuid.uuid4().hex,day,left,right,chunk,now,insert=True)
  day=(date.fromisoformat(day)+timedelta(days=1)).isoformat()


def index_reports(conn,version,master,reports):
 for report in reports:
  row={'reportId':report['guid'],'title':report['reportTitle'],'institutionName':report['institutionName'],
       'date':report['date'],'stockCode':master['code'],'stockSymbol':master['symbol'],'institutionCode':str(report['_org'])}
  encoded=canonical(row);digest=hashlib.sha256((version+'\n'+encoded).encode()).hexdigest()
  conn.execute('INSERT INTO open_text_research_index VALUES(%s,%s,%s,%s,%s,%s,%s)',(version,master['code'],report['guid'],str(report['_org']),report['date'],encoded,digest))
 conn.execute('DELETE FROM open_text_research_index WHERE stock_code=%s AND version_id<>%s',(master['code'],version))


def bounds(start,end,first,last):
 start=start or first;end=end or last
 if start> end or start[:10]<first[:10] or end[:10]>last[:10]:raise LookupError('Text source window not collected')
 return start,end


def research(conn,kind,*,start,end,stock_code,institution,title,record_id,page,page_size):
 if record_id is not None:raise ValueError('Record selector only applies to announcements')
 where='';params=[]
 if stock_code:where=' WHERE p.scope_key=%s';params=[stock_code.split('.')[0]]
 chosen=_rows(conn,'SELECT s.version_id,s.scope_key,s.window_start,s.window_end,s.valid_until,s.report_count FROM open_research_scope p JOIN open_research_snapshot s ON s.version_id=p.version_id'+where,tuple(params))
 if not chosen:raise LookupError('Native research metadata not collected')
 versions={r['version_id']:r for r in chosen};ids=tuple(versions);ph=','.join('%s' for _ in ids)
 count=_rows(conn,'SELECT version_id,COUNT(*) n FROM open_text_research_index WHERE version_id IN ('+ph+') GROUP BY version_id',ids)
 counts={r['version_id']:r['n'] for r in count}
 if any(counts.get(r['version_id'],0)!=r['report_count'] for r in chosen):raise LookupError('Native research index incomplete; run explicit backfill')
 security=None
 if stock_code:
  field='symbol' if '.' in stock_code else 'code'
  master=_rows(conn,"SELECT code,symbol FROM core_instruments WHERE "+field+"=%s AND instrument_type='equity' AND governance_flag='active' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') LIMIT 2",(stock_code,))
  if len(master)!=1 or ('.' in stock_code and master[0]['symbol']!=stock_code):raise ValueError('Governed stock exchange differs')
  security=master[0]
 expression="JSON_EXTRACT(payload_json,'$.institutionName')"
 from core.db_config import is_mysql
 if is_mysql():expression='JSON_UNQUOTE('+expression+')'
 clause='version_id IN ('+ph+')';params=list(ids)
 if kind=='institutions':
  sub='SELECT r.*,ROW_NUMBER() OVER(PARTITION BY org_code ORDER BY publish_date DESC,guid DESC) row_rank FROM open_text_research_index r WHERE '+clause
  clause='row_rank=1';params=list(ids)
  if title:clause+=' AND '+expression+" LIKE %s ESCAPE '!'";params.append('%'+title.replace('!','!!').replace('%','!%').replace('_','!_')+'%')
  table='('+sub+') selected'
 else:
  first=max(r['window_start'] for r in chosen);last=min(r['window_end'] for r in chosen)
  start,end=bounds(start,end,first,last)
  table='open_text_research_index';clause+=' AND publish_date>=%s AND publish_date<=%s';params.extend((start[:10],end[:10]))
  if institution:clause+=' AND org_code=%s';params.append(institution)
  if title:
   expr="JSON_EXTRACT(payload_json,'$.title')";expr='JSON_UNQUOTE('+expr+')' if is_mysql() else expr
   clause+=' AND '+expr+" LIKE %s ESCAPE '!'";params.append('%'+title.replace('!','!!').replace('%','!%').replace('_','!_')+'%')
 total=_rows(conn,'SELECT COUNT(*) n FROM '+table+' WHERE '+clause,tuple(params))[0]['n']
 records=_rows(conn,'SELECT * FROM '+table+' WHERE '+clause+' ORDER BY publish_date DESC,guid LIMIT %s OFFSET %s',(*params,page_size,(page-1)*page_size))
 rows=[]
 for item in records:
  if hashlib.sha256((item['version_id']+'\n'+item['payload_json']).encode()).hexdigest()!=item['checksum']:raise LookupError('Research metadata content integrity')
  row=json.loads(item['payload_json'])
  if row['stockCode']!=item['stock_code'] or row['reportId']!=item['guid'] or row['institutionCode']!=item['org_code'] or row['date']!=item['publish_date']:raise LookupError('Research metadata index role integrity')
  header=versions[item['version_id']]
  if not header['window_start']<=row['date']<=header['window_end']:raise LookupError('Research metadata source window integrity')
  rows.append({'institutionCode':row['institutionCode'],'institutionName':row['institutionName']} if kind=='institutions' else row)
 body=result(kind,[],page,page_size,security=security,coverage={'observed_scopes':len(chosen),'global_publisher_inventory':False})
 body['items']=rows;body['total']=total;return body


def result(kind,rows,page,page_size,*,security=None,coverage=None):
 total=len(rows);body={'source':'native_text_v1','kind':kind,'items':rows[(page-1)*page_size:page*page_size],'total':total,'page':page,'page_size':page_size,
       'method_version':'verified-native-text-catalog-v2','coverage':coverage or {}}
 if security:body['security']=security
 return body


def news(conn,*,start,end,title,page,page_size,**kwargs):
 chosen=_rows(conn,'SELECT * FROM open_text_news_batch ORDER BY observed_at DESC,batch_id DESC LIMIT 1')
 if not chosen:raise LookupError('Official rolling news not collected')
 batch=chosen[0]
 if hashlib.sha256(batch['payload_json'].encode()).hexdigest()!=batch['checksum']:raise LookupError('Latest news generation corrupt')
 rows=json.loads(batch['payload_json'])
 if len(rows)!=batch['row_count'] or len({r['newsId'] for r in rows})!=len(rows):raise LookupError('News generation count/identity integrity')
 start=start or batch['window_start'];end=end or batch['window_end']
 if end>batch['window_end']:raise LookupError('Requested news period not collected')
 if start<batch['window_start']:rows=_archived_news(conn,start,end,batch,rows)
 rows=[row for row in rows if start<=row['date']<=end and (not title or title in row['title'])]
 rows.sort(key=lambda row:(row['date'],row['newsId']),reverse=True)
 return result('news',rows,page,page_size,coverage={'start':batch['window_start'],'end':batch['window_end'],'historical_archive':True})


def _archived_news(conn,start,end,batch,latest):
 _ensure_news_archive(conn)
 lower=start if len(start)>10 else start+' 00:00:00'
 chunks=_rows(conn,'SELECT * FROM open_text_news_archive WHERE window_end>=%s AND window_start<=%s ORDER BY window_start,chunk_id',(lower,end))
 if sum(c['row_count'] for c in chunks)>MAX_NEWS_ARCHIVE_ROWS:raise ValueError('Split news query window')
 covered=lower
 for left,right in [(c['window_start'],c['window_end']) for c in chunks]+[(batch['window_start'],batch['window_end'])]:
  if covered>end:break
  if left>covered:raise LookupError('Requested news period not archived')
  covered=max(covered,_shift(right,1))
 if covered<=end:raise LookupError('Requested news period not archived')
 merged={}
 for chunk in chunks:merged.update({r['newsId']:r for r in _chunk_rows(chunk)})
 merged.update({r['newsId']:r for r in latest})
 return list(merged.values())


def publish_news(conn,rows,start,end,*,observed_at=None,publication_deadline=None,ttl=600):
 observed_at=time.time() if observed_at is None else observed_at
 if not rows or len(rows)>100000 or start>end or any(not start<=r['date']<=end for r in rows) or len({r['newsId'] for r in rows})!=len(rows):raise ValueError('Invalid complete rolling news window')
 expiry=min(observed_at+ttl,publication_deadline) if publication_deadline is not None else observed_at+ttl
 if expiry<=observed_at:raise LookupError('News source publication watermark stale')
 encoded=canonical(sorted(rows,key=lambda r:(r['date'],r['newsId'])));version=uuid.uuid4().hex
 _ensure_news_archive(conn)
 try:
  for old in _rows(conn,'SELECT * FROM open_text_news_batch'):
   # The new generation supersedes the overlap; only the part it no longer covers moves to the archive.
   if old['window_start']<start and hashlib.sha256(old['payload_json'].encode()).hexdigest()==old['checksum']:
    _archive_news(conn,json.loads(old['payload_json']),old['window_start'],min(old['window_end'],_shift(start,-1)),observed_at)
  conn.execute('INSERT INTO open_text_news_batch VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(version,start,end,observed_at,expiry,len(rows),encoded,hashlib.sha256(encoded.encode()).hexdigest()))
  conn.execute('DELETE FROM open_text_news_batch WHERE batch_id<>%s',(version,));conn.commit()
 except BaseException:conn.rollback();raise
 return {'quality':{'status':'ready','complete':True,'row_count':len(rows),'coverage_start':start[:10],'coverage_end':end[:10],
 'source':'THS-official-flash-rolling','method_version':'publisher-seq-complete-window-v1','observed_at':observed_at,'valid_until':expiry}}


def announcements(conn,*,start,end,stock_code,title,record_id,page,page_size,**kwargs):
 from core.open_announcement_catalog import checksum
 latest=_rows(conn,'SELECT MIN(day) first_day,MAX(day) last_day FROM open_announcement_catalog_batch')
 if not latest or not latest[0]['first_day']:raise LookupError('Announcement catalog not collected')
 # Default is the newest actually archived day, not fictitious full history.
 first=latest[0]['last_day'];last=first
 if record_id is not None and start is None and end is None:
  identified=_rows(conn,'SELECT publish_date FROM text_announcement WHERE id=%s',(record_id,))
  if not identified:raise LookupError('Stable announcement ID not archived')
  first=last=str(identified[0]['publish_date'])[:10]
 start=start[:10] if start else first;end=end[:10] if end else last
 left,right=date.fromisoformat(start),date.fromisoformat(end)
 if left>right or (right-left).days>3660:raise ValueError('Announcement catalog window bound')
 batches=_rows(conn,'SELECT * FROM (SELECT b.*,ROW_NUMBER() OVER(PARTITION BY day ORDER BY captured_at DESC,batch_id DESC) rank_id FROM open_announcement_catalog_batch b WHERE day>=%s AND day<=%s) selected WHERE rank_id=1',(start,end))
 if len(batches)!=(right-left).days+1 or any(b['complete']!=1 or b['captured_at']+TTL<=time.time() for b in batches):raise LookupError('Announcement catalog window incomplete/stale')
 ids=tuple(b['batch_id'] for b in batches);ph=','.join('%s' for _ in ids)
 counts={r['batch_id']:r['n'] for r in _rows(conn,'SELECT batch_id,COUNT(*) n FROM open_announcement_catalog_fact WHERE batch_id IN ('+ph+') GROUP BY batch_id',ids)}
 if any(counts.get(b['batch_id'],0)!=b['row_count'] for b in batches):raise LookupError('Announcement catalog count integrity')
 where='';params=list(ids);security=None
 if stock_code:
  field='symbol' if '.' in stock_code else 'code'
  masters=_rows(conn,"SELECT symbol,code FROM core_instruments WHERE "+field+"=%s AND instrument_type='equity' AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY' AND is_index=0 LIMIT 2",(stock_code,))
  if len(masters)!=1:raise ValueError('Governed announcement issuer required')
  security=masters[0];where=' AND f.symbol=%s';params.append(security['symbol'])
 raw=_rows(conn,'SELECT f.*,t.id stable_id FROM open_announcement_catalog_fact f LEFT JOIN text_announcement t ON t.ann_id=f.ann_id WHERE f.batch_id IN ('+ph+')'+where+' ORDER BY f.publish_date DESC,f.record_key LIMIT 100001',tuple(params))
 if len(raw)>100000:raise ValueError('Split announcement query window')
 rows=[]
 for row in raw:
  values=tuple(row[k] for k in ('batch_id','record_key','ann_id','symbol','instrument_id','title','publish_date','url'))
  if checksum(values)!=row['checksum'] or row['stable_id'] is None:raise LookupError('Announcement catalog content/ID integrity')
  if title and title not in row['title'] or record_id and record_id!=row['stable_id']:continue
  rows.append({'announcementId':int(row['stable_id']),'guid':row['ann_id'],'stockCode':row['symbol'].split('.')[0],'title':row['title'],'date':row['publish_date'],'attachmentUrl':row['url']})
 return result('announcements',rows,page,page_size,security=security,coverage={'start':start,'end':end,'captured_at':min(b['captured_at'] for b in batches)})


def read(conn,kind,**params):
 if kind=='news':
  if any(params.get(key) is not None for key in ('stock_code','institution','record_id')):raise ValueError('Unsupported news filter')
  return news(conn,**params)
 if kind in {'research','institutions'}:return research(conn,kind,**params)
 if kind=='announcements':
  if params.get('institution') is not None:raise ValueError('Unsupported announcement institution filter')
  return announcements(conn,**params)
 raise ValueError('Unknown native text kind')


def entity_news(conn,query):
 import re
 code=query['stockCode'];field='symbol' if '.' in code else 'code'
 masters=_rows(conn,"SELECT id,symbol,code,name,market FROM core_instruments WHERE "+field+"=%s AND instrument_type='equity' AND governance_flag='active' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') LIMIT 2",(code,))
 if len(masters)!=1:raise ValueError('One governed news entity required')
 master=masters[0]
 source=news(conn,start=query.get('beginTime'),end=query.get('endTime'),title=query.get('title'),page=1,page_size=100000)
 rows=[]
 for row in source['items']:
  text=row['title']+' '+row['summary']
  if master['name'] not in text and not re.search(r'(?<!\d)'+re.escape(master['code'])+r'(?!\d)',text):continue
  if query.get('minRelevance',1)>5:continue
  rows.append({**row,'entityCode':master['code'],'entityName':master['name'],'relevance':5})
 total=len(rows);page,size=query.get('pageNum',1),query.get('pageSize',100)
 return {'source':'native_research_v1','product':161,'items':rows[(page-1)*size:page*size],'total':total,'page':page,'page_size':size,
         'security':master,'methods':['official-rolling-original-text-exact-entity-v2'],'coverage':source['coverage']}
