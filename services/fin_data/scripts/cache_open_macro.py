#!/usr/bin/env python3
"""Bounded explicit Tushare mirror refresh. Credentials only from operator files."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.db_connection import get_connection
from core.db_config import is_mysql
from open_products import tushare_macro_cache as cache


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--migrate',action='store_true')
    parser.add_argument('--kind',choices=tuple(cache.APIS))
    parser.add_argument('--start-month');parser.add_argument('--end-month')
    parser.add_argument('--token-file',type=Path)
    args=parser.parse_args()
    conn=get_connection()
    try:
        if args.migrate:cache.initialize(conn,mysql=is_mysql())
        if args.kind:
            if not args.start_month or not args.end_month or not args.token_file:parser.error('refresh requires month window and token file')
            rows=cache.fetch(args.kind,args.start_month,args.end_month,cache.token_from_file(args.token_file))
            print(json.dumps(cache.publish(conn,args.kind,args.start_month,args.end_month,rows),ensure_ascii=False))
        elif not args.migrate:parser.error('choose --migrate or a refresh window')
    finally:conn.close()


if __name__=='__main__':main()
