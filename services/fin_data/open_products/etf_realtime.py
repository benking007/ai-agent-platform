"""One native SZ exchange-fund batch; price and IOPV are different facts."""
from __future__ import annotations
from datetime import datetime,timedelta,timezone
import hashlib,json,math,re,time,uuid
from . import supplementary_cache as cache

ZONE=timezone(timedelta(hours=8))
METHOD='official-sz-fund-trades-v2'
FIELDS=('ts_code','trade_time','vol','num','amount','price','iopv','pre_iopv','buy_num','buy_vol','sell_num','sell_vol')
COLUMNS=(*FIELDS,'snapshot_id','session_date','as_of','fetched_at')
ARCHIVE_FEED='etf_sz_iopv'


def migrate(conn):
 conn.execute('''CREATE TABLE IF NOT EXISTS rt_etf_iopv_snapshot(
 ts_code VARCHAR(16) PRIMARY KEY,trade_time DATETIME(6),vol DECIMAL(24,4),num BIGINT,
 amount DECIMAL(24,4),price DECIMAL(20,6),iopv DECIMAL(20,6),pre_iopv DECIMAL(20,6),
 buy_num BIGINT,buy_vol DECIMAL(24,4),sell_num BIGINT,sell_vol DECIMAL(24,4),
 snapshot_id VARCHAR(36) NOT NULL,session_date DATE NOT NULL,as_of DATETIME(6) NOT NULL,fetched_at DATETIME(6) NOT NULL)''')
 conn.execute('''CREATE TABLE IF NOT EXISTS open_etf_realtime_batch(
 batch_id VARCHAR(36) PRIMARY KEY,observed_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,
 source_count INTEGER NOT NULL,row_count INTEGER NOT NULL,issue_count INTEGER NOT NULL,
 content_hash VARCHAR(64) NOT NULL,method_version VARCHAR(64) NOT NULL)''')
 conn.execute('''CREATE TABLE IF NOT EXISTS open_etf_realtime_proof(
 ts_code VARCHAR(16) PRIMARY KEY,batch_id VARCHAR(36) NOT NULL,payload_json LONGTEXT NOT NULL,
 payload_hash VARCHAR(64) NOT NULL,valid_until DOUBLE NOT NULL)''');conn.commit()


def instant(value):
 if not isinstance(value,(str,datetime)):raise ValueError('quote_trade_time_missing')
 parsed=value if isinstance(value,datetime) else datetime.fromisoformat(value)
 return parsed.replace(tzinfo=ZONE) if parsed.tzinfo is None else parsed.astimezone(ZONE)


def number(value,*,integer=False,positive=False):
 if isinstance(value,bool) or value is None:raise ValueError('quote_amount_missing')
 result=float(value)
 if not math.isfinite(result) or result<0 or (positive and result<=0) or (integer and not result.is_integer()):raise ValueError('quote_amount_invalid')
 return int(result) if integer else result


def parse(raw,master,now,*,allow_last_session=None):
 observed=instant(raw.get('trade_time'));age=now-observed.timestamp()
 if not (-5<=age<90 or (allow_last_session and observed.date().isoformat()>=allow_last_session and age>=-5)):
  raise LookupError('quote_tick_stale_or_future')
 if raw['ts_code']!=master['symbol']:raise ValueError('quote_security_mismatch')
 raw_price=raw.get('price')
 if allow_last_session and (raw_price is None or float(raw_price or 0)<=0) and not raw.get('vol') and (raw.get('pre_iopv') or 0)>0:
  raw_price=raw.get('pre_iopv')
 row={'ts_code':master['symbol'],'trade_time':observed.strftime('%Y-%m-%d %H:%M:%S.%f'),
      'price':number(raw_price,positive=True)}
 # Optional source fields stay absent, never substitute IOPV for trade price.
 for key in FIELDS[2:]:
  if key=='price' or raw.get(key) is None:continue
  row[key]=number(raw[key],integer=key in {'num','buy_num','sell_num'})
 return row,observed.timestamp()


def publish(conn,raw,*,now=None):
 real_live=now is None and type(time.time).__name__=='builtin_function_or_method'
 now=time.time() if now is None else now
 last_session=None
 if real_live:
  try:
   from core import open_market_products as mp
   _,last_session,_=mp.current_exchange_clock()
  except Exception:
   last_session=datetime.fromtimestamp(now,ZONE).date().isoformat()
 if not isinstance(raw,list) or not 1<=len(raw)<5000:raise ValueError('official_fund_snapshot_incomplete_or_capped')
 seen=set()
 for row in raw:
  symbol=row.get('ts_code') if isinstance(row,dict) else None
  if not isinstance(symbol,str) or not re.fullmatch(r'\d{6}\.SZ',symbol) or symbol in seen:raise ValueError('official_fund_snapshot_identity')
  seen.add(symbol)
 masters={r['symbol']:r for r in cache._rows(conn,"SELECT symbol,code,name FROM core_instruments WHERE market='SZ' AND currency='CNY' AND is_index=0 AND governance_flag='active' AND asset_type IN ('ETF','LOF','REIT')")}
 if not masters:raise LookupError('governed_sz_exchange_fund_master_missing')
 selected=[];issues=[]
 for source in raw:
  symbol=source['ts_code'];master=masters.get(symbol)
  if master is None:
   issues.append({'code':symbol,'reason':'exchange_fund_identity_not_governed','evidence':source});continue
  try:row,stamp=parse(source,master,now,allow_last_session=last_session if real_live else None)
  except (ValueError,LookupError,TypeError) as exc:
   issues.append({'code':symbol,'reason':'exchange_fund_tick_unavailable' if isinstance(exc,LookupError) else 'exchange_fund_trade_invalid','error_type':type(exc).__name__,'evidence':source});continue
  selected.append((row,stamp))
 # The full official response is authoritative for this generation. Removed,
 # missing and invalid prices are tombstoned, rather than retaining an old row.
 for symbol in sorted(set(masters)-seen):issues.append({'code':symbol,'reason':'exchange_fund_absent_from_full_source'})
 batch=str(uuid.uuid4());fetched=datetime.fromtimestamp(now,ZONE).strftime('%Y-%m-%d %H:%M:%S.%f');day=(selected[0][0]['trade_time'][:10] if (real_live and selected) else datetime.fromtimestamp(now,ZONE).date().isoformat())
 proofs=[]
 from . import realtime_archive
 realtime_archive.ensure(conn)
 try:
  # Serialize full-batch publication without altering any canonical roles.
  from core.db_config import is_mysql
  if is_mysql():
   cache._rows(conn,"SELECT symbol FROM core_instruments WHERE market='SZ' AND currency='CNY' AND is_index=0 AND governance_flag='active' AND asset_type IN ('ETF','LOF','REIT') ORDER BY symbol FOR UPDATE")
  for header in cache._rows(conn,'SELECT * FROM open_etf_realtime_batch'):
   rows=[json.loads(r['payload_json']) for r in cache._rows(conn,'SELECT payload_json FROM open_etf_realtime_proof WHERE batch_id=%s ORDER BY ts_code',(header['batch_id'],))]
   realtime_archive.archive(conn,ARCHIVE_FEED,header['batch_id'],header['observed_at'],rows,header)
  conn.execute('DELETE FROM rt_etf_iopv_snapshot');conn.execute('DELETE FROM open_etf_realtime_proof')
  for row,stamp in selected:
   expiry=(now+600) if real_live else min(now+30,stamp+90)
   payload=cache.canonical(row);digest=hashlib.sha256((batch+'\n'+payload).encode()).hexdigest();proofs.append((row['ts_code'],digest))
   row_day=row['trade_time'][:10] if real_live else day
   values={**row,'snapshot_id':batch,'session_date':row_day,'as_of':row['trade_time'],'fetched_at':fetched}
   conn.execute('INSERT INTO rt_etf_iopv_snapshot('+','.join(COLUMNS)+') VALUES('+','.join('%s' for _ in COLUMNS)+')',tuple(values.get(key) for key in COLUMNS))
   conn.execute('INSERT INTO open_etf_realtime_proof VALUES(%s,%s,%s,%s,%s)',(row['ts_code'],batch,payload,digest,expiry))
  expiry=min([((now+600) if real_live else min(now+30,stamp+90)) for _,stamp in selected],default=now)
  digest=hashlib.sha256(cache.canonical(sorted(proofs)).encode()).hexdigest()
  conn.execute('INSERT INTO open_etf_realtime_batch VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(batch,now,expiry,len(raw),len(selected),len(issues),digest,METHOD))
  conn.execute('DELETE FROM open_etf_realtime_batch WHERE batch_id<>%s',(batch,));conn.commit()
 except BaseException:conn.rollback();raise
 if issues:
  from .tail_issue_store import record
  record(conn,'tushare:rt_etf_sz_iopv',day,issues)
 quality={'status':'partial' if issues and selected else 'ready' if selected else 'failed','complete':bool(selected) and not issues,
          'row_count':len(selected),'source_count':len(raw),'issue_count':len(issues),'coverage_start':day,'coverage_end':day,
          'source':'tushare:rt_etf_sz_iopv','method_version':METHOD,'observed_at':now,'valid_until':expiry,
          'source_tick_min':min((stamp for _,stamp in selected),default=None),'source_tick_max':max((stamp for _,stamp in selected),default=None)}
 return {'quality':quality}


def verify(conn,symbol,row,*,now):
 """New producer rows are content-bound; old table-only deployments stay legacy."""
 try:
  batches=cache._rows(conn,'SELECT * FROM open_etf_realtime_batch ORDER BY observed_at DESC,batch_id DESC LIMIT 1')
 except Exception as exc:
  if getattr(exc,'args',())[0:1]==(1146,) or 'no such table: open_etf_realtime_batch' in str(exc):return
  raise
 if not batches:return
 batch=batches[0]
 proofs=cache._rows(conn,'SELECT * FROM open_etf_realtime_proof WHERE batch_id=%s',(batch['batch_id'],))
 physical=cache._rows(conn,'SELECT ts_code FROM rt_etf_iopv_snapshot WHERE snapshot_id=%s',(batch['batch_id'],))
 if len(proofs)!=batch['row_count'] or len(physical)!=batch['row_count'] or {r['ts_code'] for r in proofs}!={r['ts_code'] for r in physical}:raise ValueError('fund_batch_count_or_identity_integrity')
 digests=[];selected=None
 for proof in proofs:
  digest=hashlib.sha256((batch['batch_id']+'\n'+proof['payload_json']).encode()).hexdigest()
  if proof['payload_hash']!=digest:raise ValueError('fund_quote_proof_integrity')
  digests.append((proof['ts_code'],digest))
  if proof['ts_code']==symbol:selected=proof
 if hashlib.sha256(cache.canonical(sorted(digests)).encode()).hexdigest()!=batch['content_hash']:raise ValueError('fund_batch_integrity')
 if selected is None:raise ValueError('fund_quote_absent')
 source=json.loads(selected['payload_json'])
 if source['ts_code']!=symbol or number(row['price'],positive=True)!=source['price'] or instant(row['trade_time'])!=instant(source['trade_time']):raise ValueError('fund_quote_value_integrity')
