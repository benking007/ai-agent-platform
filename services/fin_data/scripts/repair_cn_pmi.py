#!/usr/bin/env python3
"""Repair misidentified manufacturing PMI. Dry-run by default; explicit apply only."""
from __future__ import annotations
import argparse,json,sys
from datetime import date,datetime,timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from core.db_config import is_mysql
from core.macro_store import _pmi_rows_to_batch
from open_products import tushare_macro_cache as cache


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--token-file',type=Path,required=True)
    parser.add_argument('--months',type=int,default=36)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--migrate-cache',action='store_true')
    args=parser.parse_args()
    if not 1<=args.months<=120:parser.error('months must be 1..120')
    end=date.today();index=end.year*12+end.month-args.months
    begin=date(index//12,index%12+1,1)
    start_month,end_month=begin.strftime('%Y%m'),end.strftime('%Y%m')
    rows=cache.fetch('pmi',start_month,end_month,cache.token_from_file(args.token_file))
    facts=_pmi_rows_to_batch(rows)
    if not facts:raise RuntimeError('no verified manufacturing observations; no changes applied')
    result=dict(mode='apply' if args.apply else 'dry-run',months=args.months,provider_rows=len(rows),correct_facts=len(facts),
                source='tushare/cn_pmi-v2',unit='指数',fields='pmi010000,pmi010400,pmi010500')
    if not args.apply:
        print(json.dumps(result,ensure_ascii=False));return
    conn=get_connection()
    try:
        if args.migrate_cache:cache.initialize(conn,is_mysql())
        cur=conn.cursor();stamp=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ',timespec='seconds')
        sql='''INSERT INTO cn_macro_monthly(indicator,obs_date,value,unit,source,revision,reported_at,collected_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)'''
        if is_mysql():sql+=' ON DUPLICATE KEY UPDATE value=VALUES(value),unit=VALUES(unit),source=VALUES(source),revision=VALUES(revision),reported_at=VALUES(reported_at),collected_at=VALUES(collected_at)'
        else:sql+=' ON CONFLICT(indicator,obs_date) DO UPDATE SET value=excluded.value,unit=excluded.unit,source=excluded.source,revision=excluded.revision,reported_at=excluded.reported_at,collected_at=excluded.collected_at'
        for indicator,observed,value,unit,source in facts:
            cur.execute(sql,(indicator,observed.isoformat(),value,unit,source,'字段修正',stamp,stamp))
        cache.publish(conn,'pmi',start_month,end_month,rows,commit=False)
        conn.commit();print(json.dumps(result,ensure_ascii=False))
    except BaseException:conn.rollback();raise
    finally:conn.close()


if __name__=='__main__':main()
