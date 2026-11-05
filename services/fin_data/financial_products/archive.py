"""Explicit migration and append-only financial observations (never called by GET)."""
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from .engine import iso, number

KINDS={'income','bs','cf','indicator','express','audit'}
DDL='''CREATE TABLE IF NOT EXISTS open_financial_versions (
    payload_hash VARCHAR(64) PRIMARY KEY,
    symbol VARCHAR(32) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    period_end DATE NOT NULL,
    publish_date DATE NOT NULL,
    observed_at DATETIME NOT NULL,
    source VARCHAR(32) NOT NULL,
    payload_json TEXT NOT NULL
)'''


def migrate(conn):
    conn.execute(DDL)
    conn.execute('''CREATE TABLE IF NOT EXISTS open_financial_coverage (
      symbol VARCHAR(32) NOT NULL,kind VARCHAR(20) NOT NULL,window_start DATE NOT NULL,window_end DATE NOT NULL,
      window_basis VARCHAR(32) NOT NULL,status VARCHAR(20) NOT NULL,row_count INTEGER NOT NULL,
      observed_at DATETIME NOT NULL,method_version VARCHAR(40) NOT NULL,
      PRIMARY KEY(symbol,kind,window_start,window_end))''')
    from core.db_config import is_mysql
    if is_mysql():
        cur=conn.cursor();cur.execute('SHOW INDEX FROM open_financial_versions WHERE Key_name=%s',('ix_open_financial_symbol_period',))
        if cur.fetchone() is None:conn.execute('CREATE INDEX ix_open_financial_symbol_period ON open_financial_versions(symbol,period_end,kind,publish_date)')
    else:conn.execute('CREATE INDEX IF NOT EXISTS ix_open_financial_symbol_period ON open_financial_versions(symbol,period_end,kind,publish_date)')
    from .business import migrate as migrate_business
    migrate_business(conn)
    conn.commit()


def append(conn,kind,payload,*,source='tushare',observed_at=None):
    if kind not in KINDS or source not in {'tushare','legacy_snapshot'}: raise ValueError('Unknown financial source/kind')
    if not isinstance(payload,dict) or not re.fullmatch(r'[0-9]{6}\.(?:SH|SZ|BJ)',str(payload.get('ts_code',''))): raise ValueError('Invalid statement security')
    period=iso(payload.get('end_date')); published=iso(payload.get('f_ann_date') or payload.get('ann_date'))
    if published<period: raise ValueError('Publication precedes period')
    # Normalize non-native JSON numbers and reject nonfinite values before storage.
    clean={}
    for key,value in payload.items():
        if hasattr(value,'item'): value=value.item()
        if isinstance(value,float) and math.isnan(value): value=None
        if isinstance(value,float): number(value)
        if value is not None and not isinstance(value,(str,int,float,bool,list,dict)): value=str(value)
        clean[key]=value
    text=json.dumps(clean,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
    if len(text.encode())>1000000:raise ValueError('Financial payload exceeds safe bound')
    digest=hashlib.sha256((source+'\n'+kind+'\n'+text).encode()).hexdigest()
    observed=observed_at or datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ',timespec='seconds')
    conn.execute('INSERT OR IGNORE INTO open_financial_versions(payload_hash,symbol,kind,period_end,publish_date,observed_at,source,payload_json) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                                                        (digest,payload['ts_code'],kind,period,published,observed,source,text))
    return digest


def coverage(conn,kind,symbol,start,end,status,row_count,*,window_basis='announcement_window',method_version='tushare-archive-v1'):
    if window_basis not in {'announcement_window','report_period_window','announcement_and_period'}:raise ValueError('Invalid coverage basis')
    if status not in {'complete','partial'}:raise ValueError('Invalid coverage status')
    stamp=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ',timespec='seconds')
    conn.execute('INSERT INTO open_financial_coverage(symbol,kind,window_start,window_end,window_basis,status,row_count,observed_at,method_version) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(symbol,kind,window_start,window_end) DO UPDATE SET status=excluded.status,row_count=excluded.row_count,observed_at=excluded.observed_at,window_basis=excluded.window_basis,method_version=excluded.method_version',
                 (symbol,kind,start,end,window_basis,status,row_count,stamp,method_version))
    conn.commit()
