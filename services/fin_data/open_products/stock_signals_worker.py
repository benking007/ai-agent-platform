"""Fixed public producers, offline batches and real source-tick freshness."""
from __future__ import annotations
import argparse,json,time
from urllib.parse import urlencode
import httpx
from core.db_connection import get_connection
from . import stock_signals_native as native
from .hk_margin_worker import fetch as checked_fetch,HOSTS
HOSTS.update({'push2.eastmoney.com','www.chindices.com'})


def collect_flow(conn,selected,client):
 masters=native.codes(conn,selected);secids=','.join(('1' if m['market']=='SH' else '0')+'.'+m['code'] for m in masters)
 url='https://push2.eastmoney.com/api/qt/ulist.np/get?'+urlencode({'secids':secids,'fields':'f12,f13,f14,f62,f66,f72,f124','fltt':2})
 body=json.loads(checked_fetch(url,client));return publish_flow_batch(conn,body,masters)


def publish_flow_batch(conn,body,masters,*,now=None):
 # Whole-batch count and governed roles must pass before any writes. Finance
 # field/tick problems are isolated afterwards; never replace a bad value by 0.
 rows=native.flow_selection(body,masters);now=time.time() if now is None else now
 proofs=[];issues=[]
 for row in rows:
  master=native._match_flow_master(row,masters)
  selected={'rc':0,'data':{'total':1,'diff':[row]}}
  try:
   native.flow_rows(selected,[master],now=now)
  except (ValueError,LookupError) as exc:
   issues.append({'code':row['f12'],'reason':'quote_tick_unavailable' if isinstance(exc,LookupError) else 'quote_amount_invalid',
                  'error_type':type(exc).__name__,'evidence':row})
   continue
  proofs.append(native.publish_flow(conn,selected,[master],now=now)['quality'])
 if issues:
  from datetime import datetime,timezone,timedelta
  from .tail_issue_store import record
  record(conn,'EastMoney-ulist-real-time',datetime.fromtimestamp(now,timezone(timedelta(hours=8))).date().isoformat(),issues)
 if not proofs:return {'quality':{'status':'failed','complete':False,'row_count':0,'issue_count':len(issues),'requested_count':len(masters)}}
 quality=dict(proofs[0]);quality.update(status='partial' if issues else 'ready',complete=not issues,row_count=len(proofs),issue_count=len(issues),requested_count=len(masters),
    observed_at=min(p['observed_at'] for p in proofs),valid_until=min(p['valid_until'] for p in proofs),
    coverage_start=min(p['coverage_start'] for p in proofs),coverage_end=max(p['coverage_end'] for p in proofs))
 return {'quality':quality}


def collect_esg(conn,stock_code,client):
 master=native.codes(conn,[stock_code])[0];payload={}
 for endpoint in ('total_score','scores_and_industry_rankings'):
  url='https://www.chindices.com/esg-carbon/api/esg/'+endpoint+'?'+urlencode({'stockCode':master['symbol'],'flag':'ESG_A'})
  payload[endpoint]=json.loads(checked_fetch(url,client))
 return native.publish_esg(conn,payload['total_score'],payload['scores_and_industry_rankings'],master)


def universe_members(rows, *, batched=False):
 keys=[]
 for row in rows:
  code=str(row.get('code') or '')
  market=str(row.get('market') or '').upper()
  sym=str(row.get('symbol') or (f'{code}.{market}' if code and market else code))
  keys.append((sym, code))
 if len({k[0] for k in keys})!=len(rows):raise ValueError('Ambiguous governed stock codes')
 bare_counts={}
 for _sym,code in keys:bare_counts[code]=bare_counts.get(code,0)+1
 ordered=sorted(sym if bare_counts[code]>1 else code for sym,code in keys)
 if not batched:return [{'scope_id':code,'stock_code':code} for code in ordered]
 import hashlib
 return [{'scope_id':hashlib.sha256(','.join(ordered[i:i+50]).encode()).hexdigest()[:32],
          'stock_codes':','.join(ordered[i:i+50])} for i in range(0,len(ordered),50)]


def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='kind',required=True)
 flow=sub.add_parser('flow');flow.add_argument('--stock-codes',required=True)
 esg=sub.add_parser('esg');esg.add_argument('--stock-code',required=True)
 sub.add_parser('universe');sub.add_parser('flow-universe');sub.add_parser('flow-market');args=parser.parse_args(argv);conn=None
 try:
  conn=get_connection()
  if args.kind in {'universe','flow-universe'}:
   members=universe_members(native.master_rows(conn),batched=args.kind=='flow-universe')
   output={'complete':True,'members':members}
  else:
   with httpx.Client(timeout=30) as client:
    if args.kind=='flow-market':
     from .stock_flow_market import collect
     output=collect(conn,client)
    else:output=collect_flow(conn,args.stock_codes.split(','),client) if args.kind=='flow' else collect_esg(conn,args.stock_code,client)
  print(json.dumps(output,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()
if __name__=='__main__':raise SystemExit(main())
