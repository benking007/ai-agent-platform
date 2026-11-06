"""Fetch the official complete SZ exchange-fund realtime view once per job."""
from __future__ import annotations
import argparse,json,os
import httpx
from core.db_connection import get_connection
from clients.tushare_transport import post
from .tushare_macro_cache import token_from_file
from . import etf_realtime as native


def collect(conn,token,client):
 response=post(client,json={'api_name':'rt_etf_sz_iopv','token':token,'params':{},'fields':','.join(native.FIELDS)})
 response.raise_for_status()
 if len(response.content)>16000000:raise ValueError('official_fund_snapshot_byte_limit')
 body=response.json()
 if body.get('code')!=0:raise RuntimeError('official_fund_permission_or_provider_failure')
 data=body['data'];fields=data['fields'];raw=data['items']
 if not isinstance(fields,list) or len(fields)!=len(set(fields)) or not set(native.FIELDS)<=set(fields) or not isinstance(raw,list):raise ValueError('official_fund_snapshot_schema')
 if any(not isinstance(row,list) or len(row)!=len(fields) for row in raw):raise ValueError('official_fund_snapshot_alignment')
 return native.publish(conn,[dict(zip(fields,row)) for row in raw])


def main(argv=None):
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--token-file',default=os.getenv('FIN_DATA_TUSHARE_TOKEN_FILE'));args=parser.parse_args(argv);conn=None
 try:
  conn=get_connection()
  with httpx.Client(timeout=30,follow_redirects=False) as client:output=collect(conn,token_from_file(args.token_file),client)
  print(json.dumps(output,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()
if __name__=='__main__':raise SystemExit(main())
