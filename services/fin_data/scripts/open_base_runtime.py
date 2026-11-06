#!/usr/bin/env python3
"""Explicit governed base masters/calendar/classification collection."""
from __future__ import annotations
import argparse,json,os,sys
from pathlib import Path
from datetime import date
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from core import open_platform_bootstrap as base


def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--token-file',default=os.environ.get('FIN_DATA_TUSHARE_TOKEN_FILE'))
 sub=ap.add_subparsers(dest='command',required=True);sub.add_parser('migrate')
 for command in ('equity','etf','hk','indexes'):sub.add_parser(command)
 cal=sub.add_parser('calendar');cal.add_argument('--market',choices=['SH','SZ','BJ','HK'],required=True);cal.add_argument('--start',type=date.fromisoformat,required=True);cal.add_argument('--end',type=date.fromisoformat,required=True)
 members=sub.add_parser('industry-members');members.add_argument('--index-code',required=True)
 universe=sub.add_parser('industry-universe')
 ind=sub.add_parser('industry');ind.add_argument('--version',choices=['SW2014','SW2021'],required=True)
 args=ap.parse_args();conn=None;client=None
 try:
  conn=get_connection()
  if args.command=='migrate':result=base.migrate(conn)
  elif args.command=='industry-universe':
   rows=base.classification(conn,'SW2021');result={'complete':True,'members':[{'scope_id':row['index_code'],'index_code':row['index_code']} for row in rows if row['level']=='L3']}
  else:
   if not args.token_file:raise ValueError('Configure FIN_DATA_TUSHARE_TOKEN_FILE')
   from open_products.tushare_macro_cache import token_from_file
   from crawl.crawl_open_market_products import OfficialClient
   client=OfficialClient(token_from_file(args.token_file),max_calls=300,interval_seconds=1)
   client.allowed.update({'stock_basic','etf_basic','hk_basic','trade_cal','hk_tradecal','index_classify','index_basic','index_member_all'})
   if args.command=='calendar':
    start=max(args.start,date(2021,11,15)).isoformat() if args.market=='BJ' else args.start.isoformat();end=args.end.isoformat();proof=base.calendar(conn,client,args.market,start,end)
   elif args.command=='industry-members':proof=base.industry_members(conn,client,args.index_code);start=end=date.today().isoformat()
   elif args.command=='industry':proof=base.industry(conn,client,args.version);start=end=date.today().isoformat()
   else:proof=getattr(base,args.command)(conn,client);start=end=date.today().isoformat()
   result={'quality':{'status':'ready','complete':True,'row_count':proof['row_count'],'coverage_start':start,'coverage_end':end,'source':'tushare:'+args.command,'method_version':'governed-authoritative-base-v1','observed_at':proof['observed_at'],'valid_until':proof['valid_until'],**({'verified_empty':True} if proof.get('verified_empty') else {})}}
  print(json.dumps(result,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()
  if client is not None:client.close()

if __name__=='__main__':raise SystemExit(main())
