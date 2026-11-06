#!/usr/bin/env python3
"""Explicit append-only financial ingestion; no web request invokes this CLI."""
from argparse import ArgumentParser
from datetime import date
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from financial_products.archive import append,migrate,coverage

API_NAMES={'income':'income','bs':'balancesheet','cf':'cashflow','indicator':'fina_indicator','express':'express','audit':'fina_audit','business':'fina_mainbz'}


def collect(conn,kind,symbol,start,end,*,client=None,max_pages=20):
    if kind not in API_NAMES or max_pages<1 or max_pages>100:
        raise ValueError('Unsupported bounded financial collection')
    if date.fromisoformat(start)>date.fromisoformat(end):
        raise ValueError('Financial collection window is reversed')
    if client is None:
        from clients.tushare_client_pool import call
        client=call
    if kind=='business':
        from financial_products.business import collect as collect_business
        return collect_business(conn,symbol,start,end,client)
    from financial_products.engine import STATEMENTS,INDICATORS,STATEMENT_CONTRACT
    fields={'ts_code','end_date','ann_date','f_ann_date','report_type'}
    if kind in STATEMENTS:
        fields.update(STATEMENTS[kind].values())
        fields.update(STATEMENT_CONTRACT['pit'][kind].values())
    if kind=='income':fields.update({'ebit','ebitda','fin_exp_int_exp','rd_exp'})
    if kind=='bs':fields.add('total_share')
    if kind=='indicator':
        from financial_products.industry import QUARTER_RANKS,KEYS
        fields.update(set(INDICATORS.values())-{'apturnover_days'});fields.update({'diluted2_eps','q_eps','q_roe','bps','total_revenue_ps','revenue_ps','ocfps','ebit','ebitda','fcff','fcfe','profit_dedt'})
        fields.update(QUARTER_RANKS.values())
        fields.update(KEYS.values())
    if kind=='audit':fields={'ts_code','end_date','ann_date','audit_result','audit_fees','audit_agency','audit_sign'}
    if kind=='express':fields={'ts_code','end_date','ann_date','revenue','operate_profit','total_profit','total_assets','total_hldr_eqy_exc_min_int','bps','yoy_sales','yoy_op','yoy_tp','or_last_year','op_last_year','tp_last_year','open_bps'}
    # Indicator and supplemental APIs have no f_ann_date/report_type fields.
    if kind=='indicator':fields-= {'f_ann_date','report_type'}
    total=0
    try:
        for page in range(max_pages):
            frame=client(API_NAMES[kind],ts_code=symbol,start_date=start.replace('-',''),end_date=end.replace('-',''),limit=1000,offset=page*1000,fields=','.join(sorted(fields)),ttl=0)
            rows=frame.to_dict('records') if hasattr(frame,'to_dict') else frame
            if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows): raise ValueError('Unexpected financial provider response')
            for row in rows:
                if row.get('ts_code')!=symbol: raise ValueError('Provider returned different security')
                append(conn,kind,row)
            conn.commit()
            total+=len(rows)
            if len(rows)<1000:
                coverage(conn,kind,symbol,start,end,'complete',total)
                return total
    except Exception:
        conn.rollback()
        # A failed refresh must invalidate an older complete marker for this
        # exact window. Already committed immutable observations remain usable.
        coverage(conn,kind,symbol,start,end,'partial',total)
        raise
    coverage(conn,kind,symbol,start,end,'partial',total)
    raise RuntimeError('Provider pagination exceeds configured safe bound; coverage not declared complete')


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('--migrate',action='store_true',help='Explicitly install version table; no provider calls')
    parser.add_argument('--kind',choices=API_NAMES)
    parser.add_argument('--stock-code',help='Exact governed six-digit .SH/.SZ/.BJ symbol')
    parser.add_argument('--start-date',type=date.fromisoformat)
    parser.add_argument('--end-date',type=date.fromisoformat)
    args=parser.parse_args(); conn=get_connection()
    try:
        if args.migrate:
            migrate(conn); print('financial archive schema installed'); return
        if not all((args.kind,args.stock_code,args.start_date,args.end_date)): parser.error('kind, stock-code and date window required')
        if args.start_date>args.end_date: parser.error('Date window is reversed')
        cur=conn.cursor(); cur.execute("SELECT symbol FROM core_instruments WHERE symbol=%s AND instrument_type='equity' AND governance_flag='active' AND market IN ('SH','SZ','BJ') AND currency='CNY'",(args.stock_code,))
        if cur.fetchone() is None: parser.error('Stock must exist in governed A-share master')
        count=collect(conn,args.kind,args.stock_code,args.start_date.isoformat(),args.end_date.isoformat())
        print('archived',count,'observations')
    finally: conn.close()

if __name__=='__main__': main()
