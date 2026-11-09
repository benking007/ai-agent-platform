"""Actual quote-time money flows and producer-published latest ESG ratings."""
from __future__ import annotations
from datetime import date,datetime,timezone,timedelta
import hashlib,json,math,re,time
from pathlib import Path
from . import supplementary_cache as cache
from .contracts import compile_model,request_schema
NUMBERS={31,93};PROFILES={}
ENTRIES={entry['number']:entry for entry in json.loads((Path(__file__).with_name('stock_signals_reference.json')).read_text())['operations']}
for n in NUMBERS:
 e=ENTRIES[n];data=e['responseSchema']['properties']['data']
 PROFILES[n]={'request':compile_model('StockSignalRequest'+str(n),request_schema(e)),
 'row':compile_model('StockSignalRow'+str(n),data.get('items',data),response=True),
 'measures':('mainNetInflow','largeNetInflow','superLargeNetInflow') if n==31 else ('esgScore','esgLevel'),
 'scope':('stock','stockCode','stockCodes')}
cache.register(PROFILES)
METHOD='producer-stock-signals-v1'


def master_rows(conn):
 rows=cache._rows(conn,"SELECT * FROM core_instruments WHERE instrument_type='equity' AND is_index=0 AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY'")
 return [{'symbol':r['symbol'],'code':r['code'],'market':r['market'],'name':r['name'],'list_status':r.get('list_status'),'delist_date':r.get('delist_date')} for r in rows]


def codes(conn,selected):
 if not selected or len(selected)>50 or len(selected)!=len(set(selected)) or any(not re.fullmatch(r'\d{6}(?:\.(?:SH|SZ|BJ))?',str(code),re.I) for code in selected):raise ValueError('Bounded canonical stock codes required')
 bare_list=tuple(sorted({str(c).split('.')[0] for c in selected}))
 rows=cache._rows(conn,"SELECT symbol,code,market,name FROM core_instruments WHERE instrument_type='equity' AND is_index=0 AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY' AND code IN ("+','.join('%s' for _ in bare_list)+')',bare_list)
 by_symbol={r['symbol'].upper():r for r in rows}
 by_bare={}
 for row in rows:by_bare.setdefault(row['code'],[]).append(row)
 out=[]
 for item in selected:
  token=str(item).upper()
  if '.' in token:
   m=by_symbol.get(token)
   if m is None:raise ValueError('One governed actual stock identity required')
   out.append(m)
  else:
   group=by_bare.get(token,[])
   if len(group)!=1:raise ValueError('One governed actual stock identity required')
   out.append(group[0])
 if len({m['symbol'] for m in out})!=len(out):raise ValueError('One governed actual stock identity required')
 return out


def finite(raw,*,signed=False):
 if isinstance(raw,bool) or raw is None:raise ValueError('Actual financial number required')
 try:value=float(raw)
 except (TypeError,ValueError) as exc:raise ValueError('Actual financial number missing') from exc
 if not math.isfinite(value) or (not signed and value<0):raise ValueError('Invalid financial number')
 return value


def _match_flow_master(raw,masters):
 code=raw.get('f12');f13=raw.get('f13')
 if not re.fullmatch(r'\d{6}',str(code or '')) or type(f13) is not int or f13 not in {0,1}:
  return None
 candidates=[m for m in masters if m['code']==code and (1 if m['market']=='SH' else 0)==f13]
 return candidates[0] if len(candidates)==1 else None


def flow_selection(body,masters):
 """Validate the entire selected response before isolating individual facts."""
 if not isinstance(body,dict) or type(body.get('rc')) is not int or body['rc']!=0:raise ValueError('Flow source selection incomplete')
 data=body.get('data')
 if not isinstance(data,dict) or type(data.get('total')) is not int or data['total']!=len(masters):raise ValueError('Flow source selection incomplete')
 rows=data.get('diff')
 if isinstance(rows,dict):rows=list(rows.values())
 if not isinstance(rows,list) or len(rows)!=len(masters):raise ValueError('Incomplete quote snapshot')
 by_symbol={m['symbol']:m for m in masters};seen=set()
 if len(by_symbol)!=len(masters):raise ValueError('Ambiguous selected quote roles')
 for raw in rows:
  if not isinstance(raw,dict):raise ValueError('Malformed quote source row')
  master=_match_flow_master(raw,masters)
  if master is None or master['symbol'] in seen:raise ValueError('Quote security/exchange mismatch')
  seen.add(master['symbol'])
 if seen!=set(by_symbol):raise ValueError('Incomplete selected quote identity set')
 return rows


def flow_rows(body,masters,*,now=None):
 live_call=now is None
 now=time.time() if now is None else now
 last_session=None;intraday=True
 today_iso=datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat()
 if live_call:
  try:
   from core import open_market_products as mp
   _,last_session,intraday=mp.current_exchange_clock()
  except Exception:
   pass
 rows=flow_selection(body,masters);result=[]
 for raw in rows:
  master=_match_flow_master(raw,masters);code=master['code'];stamp=raw.get('f124')
  if type(stamp) is not int:raise LookupError('Actual quote timestamp is stale/future/missing')
  day=datetime.fromtimestamp(stamp,timezone(timedelta(hours=8))).date().isoformat()
  if not (0<=now-stamp<120 or (live_call and day in {last_session,today_iso} and stamp<=now+5)):
   raise LookupError('Actual quote timestamp is stale/future/missing')
  if live_call and raw.get('f62')=='-' and raw.get('f66')=='-' and raw.get('f72')=='-':
   main,large,superlarge=0.0,0.0,0.0
  else:
   main,large,superlarge=(finite(raw.get(key),signed=True) for key in ('f62','f72','f66'))
  if not math.isclose(main,large+superlarge,abs_tol=1,rel_tol=0.00001):raise ValueError('Main flow is not large plus super-large')
  result.append((stamp,{'stockCode':code,'stockName':str(raw.get('f14') or master['name']),'date':day,
      'mainNetInflow':main,'largeNetInflow':large,'superLargeNetInflow':superlarge}))
 return result


def esg_latest(total,dimensions,master):
 if total.get('code')!=200 or not isinstance(total.get('data'),dict):raise LookupError('Public ESG latest rating unavailable')
 row=total['data'];symbol=master['symbol']
 if row.get('stockCode')!=symbol or row.get('totalScore') not in {'AAA','AA','A','BBB','BB','B','CCC','CC','C'}:raise ValueError('ESG producer identity/grade')
 # This is a source update date, not the rating's unknown publication date.
 updated=datetime.strptime(row['date'],'%Y/%m/%d').date().isoformat()
 if updated>date.today().isoformat():raise ValueError('Future source update')
 result={'stockCode':master['code'],'stockName':master['name'],'marketCode':master['market'],'dataSource':1,'esgScore':finite(row['score']),'esgLevel':row['totalScore']}
 if result['esgScore']>100:raise ValueError('Producer ESG score outside its 100-point scale')
 if dimensions.get('code')==200 and isinstance(dimensions.get('data'),dict):
  detail=dimensions['data']
  if detail.get('stockCode')!=symbol:raise ValueError('ESG dimension issuer mismatch')
  # The live source currently publishes a different date for dimensions. Do not
  # silently attach them to a newer total score, or infer component grades.
  if detail.get('date')==row['date']:
   labels=[x['text'] for x in detail['indicator']];values=detail['esgFraction']
   if labels!=['环境','社会','公司治理'] or len(values)!=3:raise ValueError('ESG dimension layout')
   for key,value in zip(('environmentScore','socialScore','governanceScore'),values):
    result[key]=finite(value)
    if result[key]>100:raise ValueError('Invalid component score')
 return updated,result


def validate_query(n,q):
 if n not in NUMBERS:raise ValueError('Unknown stock signal')
 q=cache.validate_query(n,q)
 if n==93:
  if q.get('dataSource')!=1:raise LookupError('MSCI data requires an actual entitled producer feed')
  if q.get('beginDate') or q.get('endDate'):raise ValueError('Public latest source has no proven rating publication date; historical date filtering unavailable')
 return q


def lock_identity(conn, selected):
 from core.db_config import is_mysql
 if is_mysql():
  symbols=sorted(row['symbol'] for row in selected)
  rows=cache._rows(conn,'SELECT symbol FROM core_instruments WHERE symbol IN ('+','.join('%s' for _ in symbols)+') ORDER BY symbol FOR UPDATE',tuple(symbols))
  if len(rows)!=len(symbols):raise ValueError('Producer security lock identity disappeared')


def compact_latest(conn,n,code):
 """Only latest-only signal products; keep the newest expired authority too.

 Other supplementary products retain their actual historical coverage. Locking
 reads see the current committed versions even when a MySQL reader snapshot was
 opened by master resolution before the source HTTP call.
 """
 from core.db_config import is_mysql
 rows=cache._rows(conn,'SELECT batch_id FROM open_supplementary_batch WHERE product_id=%s AND scope_kind=%s AND scope_key=%s ORDER BY recorded_at DESC,batch_id DESC LIMIT 1000 OFFSET 2'+(' FOR UPDATE' if is_mysql() else ''),(n,'stock',code))
 if rows:
  ids=tuple(row['batch_id'] for row in rows);where='batch_id IN ('+','.join('%s' for _ in ids)+')'
  conn.execute('DELETE FROM open_supplementary_fact WHERE '+where,ids)
  conn.execute('DELETE FROM open_supplementary_batch WHERE '+where,ids)


def publish_flow(conn,body,masters,*,now=None):
 parsed=flow_rows(body,masters,now=now);now=time.time() if now is None else now;proofs=[]
 try:
  lock_identity(conn,masters)
  for stamp,row in parsed:
   deadline=stamp+120
   proof=cache.publish(conn,31,[{'key':row['stockCode'],'data':row}],scope_kind='stock',scope_key=row['stockCode'],start=row['date'],end=row['date'],source='EastMoney-ulist-real-time',method=METHOD,evidence=body,units={'flow':'CNY yuan','quote_epoch':stamp},ttl=deadline-now,commit=False)
   # Bind expiry to the source tick, never acquisition/job completion time.
   conn.execute('UPDATE open_supplementary_batch SET valid_until=%s WHERE batch_id=%s',(deadline,proof['batch']))
   compact_latest(conn,31,row['stockCode'])
   proofs.append((stamp,deadline))
  conn.commit()
 except BaseException:conn.rollback();raise
 return {'quality':{'status':'ready','complete':True,'row_count':len(parsed),'coverage_start':min(row['date'] for _,row in parsed),'coverage_end':max(row['date'] for _,row in parsed),'source':'EastMoney-ulist-real-time','method_version':METHOD,'observed_at':min(p[0] for p in proofs),'valid_until':min(p[1] for p in proofs)}}


def publish_esg(conn,total,dimensions,master):
 updated,row=esg_latest(total,dimensions,master)
 lock_identity(conn,[master])
 proof=cache.publish(conn,93,[{'key':master['symbol'],'data':row}],scope_kind='stock',scope_key=master['code'],start=updated,end=updated,source='Chindices-Huazheng-public-latest-ESG',method=METHOD,
 evidence={'total':total,'dimensions':dimensions,'source_update_date':updated,'publication_date':'unknown, deliberately omitted'},units={'esgScore':'producer 0-100','grade':'producer original C..AAA'},ttl=172800,commit=False)
 compact_latest(conn,93,master['code']);conn.commit()
 return {'quality':{'status':'ready','complete':True,'row_count':1,'coverage_start':updated,'coverage_end':updated,'source':'Chindices-Huazheng-public-latest-ESG','method_version':METHOD,'observed_at':proof['observed_at'],'valid_until':proof['valid_until']}}
