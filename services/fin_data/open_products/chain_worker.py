"""Issuer disclosure relationship projection and official LME collection."""
from __future__ import annotations
import argparse,json
from pathlib import Path
from core.db_connection import get_connection
from . import chain_native as chain,lme_native as lme,announcement_archive as archive,supplementary_cache as cache
from .remaining_worker import quality


def collect(conn,announcement_id):
 rows=cache._rows(conn,'SELECT a.* FROM open_announcement_archive a WHERE a.announcement_id=%s AND '+archive.LATEST+' LIMIT 2',(announcement_id,))
 if len(rows)!=1:raise LookupError('Issuer PDF must first be archived/verified')
 archive._verify(conn,rows);body=archive._body(rows[0]);result=chain.publish(conn,body,ttl=min(604800,max(1,rows[0]['valid_until']-archive.time.time())))
 return quality(result['row_count'],result['coverage_start'],result['coverage_end'],body.get('sourceUrl') or 'verified issuer PDF','issuer-explicit-product-material-channel-v1',observed_at=result['observed_at'],valid_until=result['valid_until'])


def universe(conn):
 rows=cache._rows(conn,'SELECT a.* FROM open_announcement_archive a WHERE '+archive.LATEST+' AND a.valid_until>%s',(archive.time.time(),))
 members=[]
 for row in rows:
  body=archive._body(row)
  if not body.get('stockCode') or not body.get('reportPeriodEnd'):continue
  try:chain.extract(body)
  except ValueError:continue
  members.append(dict(scope_id='announcement-'+str(body['announcementId']),announcement_id=str(body['announcementId'])))
 return {'complete':True,'members':members}


def main(argv=None):
 ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest='command',required=True);sub.add_parser('migrate');sub.add_parser('universe');sub.add_parser('lme');licensed=sub.add_parser('lme-licensed');licensed.add_argument('--xlsx-file',required=True);licensed.add_argument('--grant-file',required=True);c=sub.add_parser('issuer');c.add_argument('--announcement-id',type=int,required=True)
 args=ap.parse_args(argv);conn=None
 try:
  conn=get_connection()
  if args.command=='migrate':chain.migrate(conn);cache.initialize(conn);result={'status':'migrated'}
  elif args.command=='universe':result=universe(conn)
  elif args.command=='lme':result=lme.collect(conn)
  elif args.command=='lme-licensed':
   from .lme_licensed import ingest
   result=ingest(conn,Path(args.xlsx_file).read_bytes(),json.loads(Path(args.grant_file).read_text()))
  else:result=collect(conn,args.announcement_id)
  print(json.dumps(result,ensure_ascii=False));return 0
 except Exception as exc:
  print(json.dumps({'quality':{'status':'failed','complete':False,'row_count':0},'error_type':type(exc).__name__}));return 1
 finally:
  if conn is not None:conn.close()

if __name__=='__main__':raise SystemExit(main())
