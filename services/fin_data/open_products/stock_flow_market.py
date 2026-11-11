"""One full, identity-sorted A-share flow generation, with per-security TTL."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import hashlib,json,math,re,time,uuid
from urllib.parse import urlencode
import logging
from . import stock_signals_native as native,supplementary_cache as cache
logger=logging.getLogger(__name__)
METHOD='eastmoney-clist-governed-current-flow-v2'
SOURCE='EastMoney-clist-real-time'
ARCHIVE_FEED='stock_flow_market'
FS='m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048'
FIELDS='f12,f13,f14,f62,f66,f72,f124'


def _raw_market(code,f13):
 if f13==1:return 'SH'
 if str(code).startswith(('4','8','92')):return 'BJ'
 return 'SZ'


def _raw_symbol(raw):
 code=str(raw.get('f12',''))
 return code+'.'+_raw_market(code,raw.get('f13'))


def _sanitize_masters(conn,masters):
 from core.a_share_master import is_delisted_equity_record,is_valid_a_equity_code_for_market
 try:
  from core.open_platform_bootstrap import ensure_core_instruments_integrity
  ensure_core_instruments_integrity(conn)
 except Exception:
  pass
 clean=[];seen_symbols=set();by_code={}
 for m in masters:
  code=str(m.get('code') or '').strip()
  market=str(m.get('market') or '').strip().upper()
  symbol=str(m.get('symbol') or (f'{code}.{market}' if code and market else '')).strip().upper()
  if not code or not market or not symbol:continue
  if not is_valid_a_equity_code_for_market(code,market):
   logger.warning('Skipping invalid exchange-prefix instrument in flow universe: %s (%s)',symbol,m.get('name'))
   continue
  if is_delisted_equity_record(m.get('list_status'),m.get('name'),m.get('delist_date')):
   logger.warning('Skipping delisted instrument in flow universe: %s (%s)',symbol,m.get('name'))
   continue
  if symbol in seen_symbols:
   logger.warning('Skipping duplicate symbol in flow universe: %s',symbol)
   continue
  seen_symbols.add(symbol)
  normalized={**m,'code':code,'market':market,'symbol':symbol}
  clean.append(normalized)
  by_code.setdefault(code,[]).append(normalized)
 for code,group in by_code.items():
  if len(group)>1:
   logger.warning('Multiple active markets share bare code %s: %s',code,[g['symbol'] for g in group])
 return clean


def migrate(conn):
 conn.execute('''CREATE TABLE IF NOT EXISTS open_stock_flow_generation(
 generation_id VARCHAR(32) PRIMARY KEY,captured_at DOUBLE NOT NULL,provider_total INTEGER NOT NULL,
 governed_total INTEGER NOT NULL,row_count INTEGER NOT NULL,issue_count INTEGER NOT NULL,
 content_hash VARCHAR(64) NOT NULL,method_version VARCHAR(80) NOT NULL)''')
 conn.execute('''CREATE TABLE IF NOT EXISTS open_stock_flow_snapshot(
 stock_code VARCHAR(16) PRIMARY KEY,generation_id VARCHAR(32) NOT NULL,quote_epoch DOUBLE NOT NULL,
 payload_json LONGTEXT NOT NULL,payload_hash VARCHAR(64) NOT NULL)''')
 _rehash_without_expiry(conn)
 from core.schema_ddl import drop_column
 drop_column(conn, 'open_stock_flow_snapshot', 'valid_until')
 conn.commit()


def digest(generation,code,stamp,payload):
 return hashlib.sha256(cache.canonical([generation,code,stamp,payload]).encode()).hexdigest()


def _rehash_without_expiry(conn):
 from core.schema_ddl import table_columns
 if 'valid_until' not in table_columns(conn, 'open_stock_flow_snapshot'):
  return
 rows=cache._rows(conn,'SELECT generation_id,stock_code,quote_epoch,payload_json FROM open_stock_flow_snapshot')
 by_generation={}
 for row in rows:
  checksum=digest(row['generation_id'],row['stock_code'],float(row['quote_epoch']),row['payload_json'])
  conn.execute('UPDATE open_stock_flow_snapshot SET payload_hash=%s WHERE generation_id=%s AND stock_code=%s',
               (checksum,row['generation_id'],row['stock_code']))
  by_generation.setdefault(row['generation_id'], []).append((row['stock_code'], checksum))
 for generation, hashes in by_generation.items():
  header_hash=hashlib.sha256(cache.canonical(sorted(hashes)).encode()).hexdigest()
  conn.execute('UPDATE open_stock_flow_generation SET content_hash=%s WHERE generation_id=%s', (header_hash, generation))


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
 raw_masters=native.master_rows(conn)
 masters=_sanitize_masters(conn,raw_masters)
 if not masters or len(masters)>10000 or len({(m['code'],m['market']) for m in masters})!=len(masters):raise ValueError('Complete governed equity universe unavailable')
 if fetch is None:
  from .hk_margin_worker import fetch as checked,HOSTS
  HOSTS.update({'push2his.eastmoney.com','push2.eastmoney.com','push2delay.eastmoney.com'})
  ordered=sorted(masters,key=lambda m:(m['code'],m['market']))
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
  rows=sorted(all_rows,key=lambda r:(r['f12'],r.get('f13',0)))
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
 identities=[(row['f12'],row.get('f13')) for row in rows]
 if len(rows)!=total or len(set(identities))!=total or [row['f12'] for row in rows]!=sorted(row['f12'] for row in rows):raise ValueError('Whole-market pages repeated or changed identity order')
 return publish(conn,rows,masters,provider_total=total)


def publish(conn,rows,masters,*,provider_total,now=None):
 live_call=now is None and type(time.time).__name__=='builtin_function_or_method'
 now=time.time() if now is None else now
 if type(provider_total) is not int or len(rows)!=provider_total or not rows or len(rows)>10000:raise ValueError('Whole-market generation incomplete')
 indexed_by_symbol={m['symbol']:m for m in masters}
 by_bare={}
 for m in masters:
  by_bare.setdefault(m['code'],[]).append(m)
 seen=set();good=[];issues=[]
 for raw in rows:
  code=raw.get('f12')
  if not re.fullmatch(r'\d{6}',str(code)) or type(raw.get('f13')) is not int or raw['f13'] not in {0,1}:raise ValueError('Whole-market security identity conflict')
  sym=_raw_symbol(raw)
  master=indexed_by_symbol.get(sym)
  if master is None and len(by_bare.get(code,()))==1:
   master=by_bare[code][0]
   sym=master['symbol']
  identity_key=sym if len(by_bare.get(code,()))>1 else code
  if identity_key in seen:raise ValueError('Whole-market security identity conflict')
  seen.add(identity_key)
  if master is None:
   issues.append({'code':code,'reason':'flow_source_stock_not_governed','evidence':raw});continue
  # Role mismatch is structural, so validate it before committing any facts.
  if raw['f13']!=(1 if master['market']=='SH' else 0):raise ValueError('Whole-market governed exchange mismatch')
  try:
   stamp,row=native.flow_rows({'rc':0,'data':{'total':1,'diff':[raw]}},[master],now=None if live_call else now)[0]
   row=native.PROFILES[31]['row'].model_validate(row).model_dump(mode='json',exclude_none=True)
  except (ValueError,LookupError) as exc:
   issues.append({'code':code,'reason':'quote_tick_unavailable' if isinstance(exc,LookupError) else 'quote_amount_invalid','error_type':type(exc).__name__,'evidence':raw});continue
  snap_key=master['symbol'] if len(by_bare.get(code,()))>1 else row['stockCode']
  good.append((stamp,row,snap_key))
 seen_symbols={m['symbol'] for m in masters if (m['symbol'] in seen or m['code'] in seen)}
 for sym in sorted(set(indexed_by_symbol)-seen_symbols):
  m=indexed_by_symbol[sym]
  issues.append({'code':m['code'],'symbol':sym,'reason':'governed_stock_absent_from_full_flow_source'})
 generation=uuid.uuid4().hex;prepared=[];hashes=[]
 for stamp,row,snap_key in good:
  payload=cache.canonical(row);checksum=digest(generation,snap_key,float(stamp),payload)
  prepared.append((snap_key,generation,float(stamp),payload,checksum));hashes.append((snap_key,checksum))
 header_hash=hashlib.sha256(cache.canonical(sorted(hashes)).encode()).hexdigest()
 from . import realtime_archive
 realtime_archive.ensure(conn)
 try:
  from core.db_config import is_mysql
  if is_mysql():
   current=_sanitize_masters(conn,cache._rows(conn,"SELECT symbol,code,market,name,list_status,delist_date FROM core_instruments WHERE instrument_type='equity' AND is_index=0 AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol FOR UPDATE"))
   if {(r['symbol'],r['code'],r['market']) for r in current}!={(r['symbol'],r['code'],r['market']) for r in masters}:raise LookupError('Governed flow universe changed during source acquisition')
  for header in cache._rows(conn,'SELECT * FROM open_stock_flow_generation'):
   rows=[{'stockCode':r['stock_code'],'quoteEpoch':r['quote_epoch'],'data':json.loads(r['payload_json'])} for r in cache._rows(conn,'SELECT stock_code,quote_epoch,payload_json FROM open_stock_flow_snapshot WHERE generation_id=%s ORDER BY stock_code',(header['generation_id'],))]
   realtime_archive.archive(conn,ARCHIVE_FEED,header['generation_id'],header['captured_at'],rows,header)
  conn.execute('DELETE FROM open_stock_flow_snapshot');conn.execute('DELETE FROM open_stock_flow_generation')
  conn.executemany('INSERT INTO open_stock_flow_snapshot VALUES(%s,%s,%s,%s,%s)',prepared)
  conn.execute('INSERT INTO open_stock_flow_generation VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(generation,now,provider_total,len(masters),len(prepared),len(issues),header_hash,METHOD));conn.commit()
 except BaseException:conn.rollback();raise
 if issues:
  from .tail_issue_store import record
  record(conn,SOURCE,datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat(),issues)
 return {'quality':{'status':'partial' if issues and good else 'ready' if good else 'failed','complete':bool(good) and not issues,
   'row_count':len(good),'provider_total':provider_total,'governed_total':len(masters),'issue_count':len(issues),
   'coverage_start':min((r['date'] for _,r,_ in good),default=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat()),
   'coverage_end':max((r['date'] for _,r,_ in good),default=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat()),
   'source':SOURCE,'method_version':METHOD,'observed_at':now}}


def read(conn,query):
 try:headers=cache._rows(conn,'SELECT * FROM open_stock_flow_generation ORDER BY captured_at DESC,generation_id DESC LIMIT 1')
 except Exception as exc:
  if getattr(exc,'args',())[0:1]==(1146,) or 'no such table: open_stock_flow_generation' in str(exc):return None
  raise
 if not headers:return None
 header=headers[0];rows=cache._rows(conn,'SELECT * FROM open_stock_flow_snapshot WHERE generation_id=%s',(header['generation_id'],))
 if len(rows)!=header['row_count']:raise LookupError('Flow generation physical count integrity')
 selected=None;hashes=[];q_code=str(query['stockCode']);q_bare=q_code.split('.')[0]
 matches=[]
 for row in rows:
  checksum=digest(row['generation_id'],row['stock_code'],float(row['quote_epoch']),row['payload_json'])
  if checksum!=row['payload_hash']:raise LookupError('Flow generation content integrity')
  hashes.append((row['stock_code'],checksum))
  if row['stock_code']==q_code or ('.' not in q_code and row['stock_code'].split('.')[0]==q_bare) or ('.' in q_code and row['stock_code']==q_bare):
   matches.append(row)
 if hashlib.sha256(cache.canonical(sorted(hashes)).encode()).hexdigest()!=header['content_hash']:raise LookupError('Flow generation manifest integrity')
 if len(matches)>1:raise ValueError('Ambiguous bare stockCode across markets; specify suffixed ts_code')
 if len(matches)==1:selected=matches[0]
 if selected is None:raise LookupError('Requested flow quote invalid or absent from latest generation')
 try:row=native.PROFILES[31]['row'].model_validate(json.loads(selected['payload_json'])).model_dump(mode='json',exclude_none=True)
 except (ValueError,TypeError) as exc:raise LookupError('Flow financial row invalid') from exc
 if row['stockCode']!=q_bare:raise LookupError('Flow security content identity')
 return {'source':'native_stock_signals_v1','product':31,'items':[row],'total':1,'page':1,'page_size':100,'methods':[header['method_version']]}
