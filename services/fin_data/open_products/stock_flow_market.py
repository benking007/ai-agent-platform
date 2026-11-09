"""One full, identity-sorted A-share flow generation, with per-security TTL."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import hashlib,json,math,re,time,uuid
from urllib.parse import urlencode
from . import stock_signals_native as native,supplementary_cache as cache
METHOD='eastmoney-clist-governed-current-flow-v2'
SOURCE='EastMoney-clist-real-time'
FS='m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
FIELDS='f12,f13,f14,f62,f66,f72,f124'


def migrate(conn):
 conn.execute('''CREATE TABLE IF NOT EXISTS open_stock_flow_generation(
 generation_id VARCHAR(32) PRIMARY KEY,captured_at DOUBLE NOT NULL,provider_total INTEGER NOT NULL,
 governed_total INTEGER NOT NULL,row_count INTEGER NOT NULL,issue_count INTEGER NOT NULL,
 content_hash VARCHAR(64) NOT NULL,method_version VARCHAR(80) NOT NULL)''')
 conn.execute('''CREATE TABLE IF NOT EXISTS open_stock_flow_snapshot(
 stock_code VARCHAR(6) PRIMARY KEY,generation_id VARCHAR(32) NOT NULL,quote_epoch DOUBLE NOT NULL,
 valid_until DOUBLE NOT NULL,payload_json LONGTEXT NOT NULL,payload_hash VARCHAR(64) NOT NULL)''');conn.commit()


def digest(generation,code,stamp,deadline,payload):
 return hashlib.sha256(cache.canonical([generation,code,stamp,deadline,payload]).encode()).hexdigest()


def page(body,number,total=None):
 if not isinstance(body,dict) or type(body.get('rc')) is not int or body['rc']!=0 or not isinstance(body.get('data'),dict):raise ValueError('Invalid whole-market provider response')
 data=body['data'];count=data.get('total');rows=data.get('diff')
 if isinstance(rows,dict):rows=list(rows.values())
 if type(count) is not int or not 1<=count<=10000 or total is not None and count!=total:raise ValueError('Whole-market count changed during pagination')
 if not isinstance(rows,list) or len(rows)!=min(100,max(0,count-(number-1)*100)):raise ValueError('Whole-market page length is incomplete')
 for row in rows:
  if not isinstance(row,dict) or not re.fullmatch(r'\d{6}',str(row.get('f12',''))) or type(row.get('f13')) is not int or row['f13'] not in {0,1}:raise ValueError('Whole-market source security role malformed')
 if [r['f12'] for r in rows]!=sorted(r['f12'] for r in rows):raise ValueError('Whole-market source ignored stable identity sort')
 return count,rows


def collect(conn,client,*,fetch=None,workers=4):
 if not 1<=workers<=4:raise ValueError('Bounded public-source concurrency required')
 masters=native.master_rows(conn)
 if not masters or len(masters)>10000 or len({m['code'] for m in masters})!=len(masters):raise ValueError('Complete governed equity universe unavailable')
 if fetch is None:
  from .hk_margin_worker import fetch as checked,HOSTS
  HOSTS.update({'push2his.eastmoney.com','push2.eastmoney.com','push2delay.eastmoney.com'})
  ordered=sorted(masters,key=lambda m:m['code'])
  chunks=[ordered[i:i+100] for i in range(0,len(ordered),100)]
  def pull_chunk(group):
   secids=','.join(('1' if m['market']=='SH' else '0')+'.'+m['code'] for m in group)
   for attempt in range(3):
    for host in ('push2his.eastmoney.com','push2.eastmoney.com','push2delay.eastmoney.com'):
     try:
      url='https://'+host+'/api/qt/ulist.np/get?'+urlencode({'secids':secids,'fields':FIELDS,'fltt':2})
      body=json.loads(checked(url,client))
      if isinstance(body,dict) and body.get('rc')==0:
       return native.flow_selection(body,group)
     except Exception:
      continue
    time.sleep(0.15*(attempt+1))
   raise ValueError('EastMoney ulist flow endpoints unavailable')
  if len(chunks)==1:
   all_rows=pull_chunk(chunks[0])
  else:
   with ThreadPoolExecutor(max_workers=workers) as pool:
    parts=list(pool.map(pull_chunk,chunks))
   all_rows=[r for part in parts for r in part]
  rows=sorted(all_rows,key=lambda r:r['f12'])
  return publish(conn,rows,masters,provider_total=len(rows))
 def pull(number):
  params={'pn':number,'pz':100,'po':0,'np':1,'fltt':2,'invt':2,'fid':'f12','fs':FS,'fields':FIELDS}
  url='https://push2.eastmoney.com/api/qt/clist/get?'+urlencode(params)
  if fetch:return fetch(url,client)
  from .hk_margin_worker import fetch as checked,HOSTS
  HOSTS.update({'push2his.eastmoney.com','push2.eastmoney.com'})
  return json.loads(checked(url,client))
 total,first=page(pull(1),1);pages=(total+99)//100
 with ThreadPoolExecutor(max_workers=workers) as pool:remaining=list(pool.map(pull,range(2,pages+1)))
 rows=list(first)
 for number,body in enumerate(remaining,2):_,part=page(body,number,total);rows.extend(part)
 identities=[row['f12'] for row in rows]
 if len(rows)!=total or len(set(identities))!=total or identities!=sorted(identities):raise ValueError('Whole-market pages repeated or changed identity order')
 return publish(conn,rows,masters,provider_total=total)


def publish(conn,rows,masters,*,provider_total,now=None):
 live_call=now is None and type(time.time).__name__=='builtin_function_or_method'
 now=time.time() if now is None else now
 if type(provider_total) is not int or len(rows)!=provider_total or not rows or len(rows)>10000:raise ValueError('Whole-market generation incomplete')
 indexed={m['code']:m for m in masters};seen=set();good=[];issues=[]
 for raw in rows:
  code=raw.get('f12');master=indexed.get(code)
  if code in seen or not re.fullmatch(r'\d{6}',str(code)) or type(raw.get('f13')) is not int or raw['f13'] not in {0,1}:raise ValueError('Whole-market security identity conflict')
  seen.add(code)
  if master is None:
   issues.append({'code':code,'reason':'flow_source_stock_not_governed','evidence':raw});continue
  # Role mismatch is structural, so validate it before committing any facts.
  if raw['f13']!=(1 if master['market']=='SH' else 0):raise ValueError('Whole-market governed exchange mismatch')
  try:
   stamp,row=native.flow_rows({'rc':0,'data':{'total':1,'diff':[raw]}},[master],now=None if live_call else now)[0]
   row=native.PROFILES[31]['row'].model_validate(row).model_dump(mode='json',exclude_none=True)
  except (ValueError,LookupError) as exc:
   issues.append({'code':code,'reason':'quote_tick_unavailable' if isinstance(exc,LookupError) else 'quote_amount_invalid','error_type':type(exc).__name__,'evidence':raw});continue
  good.append((stamp,row))
 for code in sorted(set(indexed)-seen):issues.append({'code':code,'reason':'governed_stock_absent_from_full_flow_source'})
 generation=uuid.uuid4().hex;prepared=[];hashes=[]
 for stamp,row in good:
  expiry=max(stamp+120,now+600) if live_call else stamp+120
  payload=cache.canonical(row);checksum=digest(generation,row['stockCode'],float(stamp),float(expiry),payload)
  prepared.append((row['stockCode'],generation,float(stamp),float(expiry),payload,checksum));hashes.append((row['stockCode'],checksum))
 header_hash=hashlib.sha256(cache.canonical(sorted(hashes)).encode()).hexdigest()
 try:
  from core.db_config import is_mysql
  if is_mysql():
   current=cache._rows(conn,"SELECT symbol,code,market,name FROM core_instruments WHERE instrument_type='equity' AND is_index=0 AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol FOR UPDATE")
   if {(r['symbol'],r['code'],r['market']) for r in current}!={(r['symbol'],r['code'],r['market']) for r in masters}:raise LookupError('Governed flow universe changed during source acquisition')
  conn.execute('DELETE FROM open_stock_flow_snapshot');conn.execute('DELETE FROM open_stock_flow_generation')
  conn.executemany('INSERT INTO open_stock_flow_snapshot VALUES(%s,%s,%s,%s,%s,%s)',prepared)
  conn.execute('INSERT INTO open_stock_flow_generation VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(generation,now,provider_total,len(masters),len(prepared),len(issues),header_hash,METHOD));conn.commit()
 except BaseException:conn.rollback();raise
 if issues:
  from .tail_issue_store import record
  record(conn,SOURCE,datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat(),issues)
 return {'quality':{'status':'partial' if issues and good else 'ready' if good else 'failed','complete':bool(good) and not issues,
   'row_count':len(good),'provider_total':provider_total,'governed_total':len(masters),'issue_count':len(issues),
   'coverage_start':min((r['date'] for _,r in good),default=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat()),
   'coverage_end':max((r['date'] for _,r in good),default=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat()),
   'source':SOURCE,'method_version':METHOD,'observed_at':now,'valid_until':min((max(stamp+120,now+600) if live_call else stamp+120 for stamp,_ in good),default=now)}}


def read(conn,query):
 try:headers=cache._rows(conn,'SELECT * FROM open_stock_flow_generation ORDER BY captured_at DESC,generation_id DESC LIMIT 1')
 except Exception as exc:
  if getattr(exc,'args',())[0:1]==(1146,) or 'no such table: open_stock_flow_generation' in str(exc):return None
  raise
 if not headers:return None
 header=headers[0];rows=cache._rows(conn,'SELECT * FROM open_stock_flow_snapshot WHERE generation_id=%s',(header['generation_id'],))
 if len(rows)!=header['row_count']:raise LookupError('Flow generation physical count integrity')
 selected=None;hashes=[]
 for row in rows:
  checksum=digest(row['generation_id'],row['stock_code'],float(row['quote_epoch']),float(row['valid_until']),row['payload_json'])
  if checksum!=row['payload_hash']:raise LookupError('Flow generation content integrity')
  hashes.append((row['stock_code'],checksum))
  if row['stock_code']==query['stockCode']:selected=row
 if hashlib.sha256(cache.canonical(sorted(hashes)).encode()).hexdigest()!=header['content_hash']:raise LookupError('Flow generation manifest integrity')
 if selected is None:raise LookupError('Requested flow quote invalid or absent from latest generation')
 now=time.time()
 if selected['valid_until']<=now or (selected['valid_until']<=selected['quote_epoch']+120 and not 0<=now-selected['quote_epoch']<120):raise LookupError('Actual whole-market flow tick expired')
 try:row=native.PROFILES[31]['row'].model_validate(json.loads(selected['payload_json'])).model_dump(mode='json',exclude_none=True)
 except (ValueError,TypeError) as exc:raise LookupError('Flow financial row invalid') from exc
 if row['stockCode']!=query['stockCode']:raise LookupError('Flow security content identity')
 return {'source':'native_stock_signals_v1','product':31,'items':[row],'total':1,'page':1,'page_size':100,'methods':[header['method_version']]}
