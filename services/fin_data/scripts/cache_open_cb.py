#!/usr/bin/env python3
"""Explicit offline convertible mirror; one symbol and bounded window per job."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import cb_cache
from open_products.tushare_macro_cache import token_from_file


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--migrate',action='store_true')
    parser.add_argument('--kind',choices=tuple(cb_cache.APIS));parser.add_argument('--symbol')
    parser.add_argument('--start-date');parser.add_argument('--end-date');parser.add_argument('--token-file',type=Path)
    args=parser.parse_args();conn=get_connection()
    try:
        if args.migrate:cb_cache.initialize(conn,is_mysql())
        if args.kind:
            if not args.symbol or not args.token_file:parser.error('symbol and token-file required')
            rows=cb_cache.fetch(args.kind,args.symbol,args.start_date,args.end_date,token_from_file(args.token_file))
            print(json.dumps(cb_cache.publish(conn,args.kind,args.symbol,args.start_date,args.end_date,rows),ensure_ascii=False))
        elif not args.migrate:parser.error('choose --migrate or a collection kind')
    finally:conn.close()


if __name__=='__main__':main()
