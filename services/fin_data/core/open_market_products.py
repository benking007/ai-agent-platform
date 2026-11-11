"""Strict market products: fixed local reads, causal calculations, audited datasets.

Collectors own network access. Request handlers never initialise tables, fetch a
provider, invent weekday calendars or silently accept an incomplete snapshot.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from calendar import monthrange
from decimal import Decimal
import hashlib
import json
import re
import uuid

from core.db_connection import get_connection
from core.open_market_technical import calculate, number, VERSION as TECH_VERSION

MAX_SNAPSHOT_BYTES=16_000_000
# PyMySQL rewrites executemany into multi-row INSERTs and splits them at
# Cursor.max_stmt_length (~1 MB), so a batch stays under max_allowed_packet.
RECORD_INSERT_BATCH=1000
RECORD_INSERT_SQL='INSERT INTO open_market_record (snapshot_id,record_key,payload,payload_hash) VALUES (%s,%s,%s,%s)'
VERIFY_SAMPLE_RECORDS=64

SCHEMA = '''
CREATE TABLE IF NOT EXISTS open_market_snapshot (
 snapshot_id VARCHAR(64) PRIMARY KEY, dataset VARCHAR(64) NOT NULL,
 subject VARCHAR(64) NOT NULL, start_date VARCHAR(10) NOT NULL,
 end_date VARCHAR(10) NOT NULL, captured_at VARCHAR(32) NOT NULL,
 row_count INTEGER NOT NULL, provider VARCHAR(64) NOT NULL
);
CREATE TABLE IF NOT EXISTS open_market_record (
 snapshot_id VARCHAR(64) NOT NULL, record_key VARCHAR(64) NOT NULL,
 payload LONGTEXT NOT NULL, payload_hash VARCHAR(64), PRIMARY KEY(snapshot_id,record_key)
);
CREATE TABLE IF NOT EXISTS open_market_snapshot_meta (
 snapshot_id VARCHAR(64) PRIMARY KEY, provider_api VARCHAR(64) NOT NULL,
 unit_spec LONGTEXT NOT NULL, coverage_spec LONGTEXT NOT NULL,
 schema_version VARCHAR(32) NOT NULL
);
'''

# api, date field, dated query. All names and arguments are operator-reviewed.
DATASETS = {
 'hk_dividends': ('ths_hk_implemented_cash_dividend','ann_date',False),
 'screen_trend': ('platform_daily_screen_v1','trade_date','computed'),
 'screen_pattern': ('platform_daily_screen_v1','trade_date','computed'),
 'screen_volume': ('platform_daily_screen_v1','trade_date','computed'),
 'market_moneyflow': ('moneyflow','trade_date','daily'),
 'a_daily': ('daily','trade_date',True),
 'market_daily': ('daily','trade_date','daily'),
 'market_limits': ('stk_limit','trade_date','daily'),
 'a_daily_basic': ('daily_basic','trade_date',True),
 'a_factor': ('adj_factor','trade_date',True),
 'stock_names': ('namechange','start_date',False),
 'stock_company': ('stock_company',None,False),
 'stock_moneyflow': ('moneyflow','trade_date',True),
 'stock_top': ('top_list','trade_date','daily'),
 'stock_brokers': ('top_inst','trade_date','daily'),
 'stock_limits': ('stk_limit','trade_date',True),
 'hk_metrics': ('hk_daily_adj','trade_date',True),
 'hk_income': ('hk_income','end_date',True),
 'hk_balance': ('hk_balancesheet','end_date',True),
 'hk_cashflow': ('hk_cashflow','end_date',True),
 'stock_executive_changes': ('stk_holdertrade','ann_date',False),
 'stock_offerings': ('stk_seasoned','ann_date',True),
 'stock_margin_target': ('margin_target',None,False),
 'stock_disclosure': ('disclosure_date','actual_date',False),
 'stock_holders': ('stk_holdernumber','end_date',False),
 'stock_block': ('block_trade','trade_date',True),
 'stock_margin': ('margin_detail','trade_date',True),
 'market_margin': ('margin','trade_date','daily'),
 'stock_managers': ('stk_managers','begin_date',False),
 'stock_dividend': ('dividend','ann_date',False),
 'stock_float_holders': ('top10_floatholders','end_date',False),
 'stock_major_holders': ('top10_holders','end_date',False),
 'stock_forecasts': ('report_rc','report_date',True),
 'etf_daily': ('fund_daily','trade_date',True),
 'etf_factor': ('fund_adj','trade_date',True),
 'stock_pledges': ('pledge_detail','ann_date',True),
 'stock_repurchase': ('repurchase','ann_date',True),
 'stock_research': ('stk_surv','ann_date',True),
 'stock_industry': ('index_member_all',None,False),
 'industry_tree': ('index_classify',None,'classification'),
 'concept_tree': ('ths_index',None,False),
 'concept_members': ('ths_member',None,False),
 'stock_concepts': ('ths_member',None,False),
 'industry_daily': ('sw_daily','trade_date',True),
 'industry_members': ('index_member_all',None,'members'),
 'index_master': ('index_basic',None,False),
 'index_daily': ('index_daily','trade_date',True),
 'index_valuation': ('index_dailybasic','trade_date',True),
 'index_weights': ('index_weight','trade_date',True),
 'hk_daily': ('hk_daily','trade_date',True),
 'hk_factor': ('hk_adjfactor','trade_date',True),
 'rt_industry_stocks': ('rt_k',None,'industry_realtime'),
 'rt_stock': ('rt_k',None,'realtime'),
 'rt_index': ('rt_idx_k',None,'realtime'),
 'rt_industry': ('rt_sw_k',None,'realtime'),
}
DATASETS.update({'cls_memberships':('cls_public_stock_detail',None,'computed'),'cls_plate':('cls_public_plate_complete',None,'computed')})
for _aggregate_number in (125,144,145,146,159):
    DATASETS['aggregate_'+str(_aggregate_number)]=('platform_complete_observed_cohort',None,'computed')
for _event_number in (63,95,96,98,108,109,112,114,117,120,121):
    DATASETS['issuer_event_'+str(_event_number)]=('issuer_official_disclosure_excerpt','observed_date','computed')


def expected_provider(dataset):
    return 'cls' if dataset.startswith('cls_') else 'official' if dataset.startswith('eco_') else 'platform' if dataset.startswith('aggregate_') else 'ths' if dataset=='hk_dividends' else 'issuer' if dataset.startswith('issuer_event_') else 'tushare'


# Original provider units retained in the raw mirror. Public conversions occur
# only in a reviewed field mapping; unspecified columns are not inferred.
DATASETS.update({'rt_feed_stock':('rt_k',None,'computed'),'rt_feed_index':('rt_idx_k',None,'computed'),'rt_feed_industry':('rt_sw_k',None,'computed')})

DATASET_UNITS={
 'etf_daily':{'ohlc':'人民币元/份','vol':'Tushare手，公开接口乘100份','amount':'Tushare千元，公开接口乘1000元','history_anchor':'固定1990查询起点的完整已存上市基金历史，不随请求开始日改变'},
 'etf_factor':{'adj_factor':'fund_adj官方累计复权因子，不以A股adj_factor替代'},
 'stock_forecasts':{'np/op_rt/op_pr/tp':'Tushare原始万元，公开预测统计转CNY元','eps':'元/股','quarter':'原始明确预测报告期YYYYQ4，不从发布日期猜财年','create_time':'供应商更新时间，非首次录入证明'},
 'hk_dividends':{'cash_original':'原币/股，currency明确币种','date':'公告/除净/派息/过户原文日期','coverage':'仅实施完成的简单每股现金方案，不含实物/供股/复杂多币种分配'},
 'hk_income':{'monetary_ind_value':'人民币元','eps':'人民币元/股'},
 'hk_balance':{'monetary_ind_value':'人民币元'},
 'hk_cashflow':{'monetary_ind_value':'人民币元'},
 'hk_metrics':{'total_share':'股','free_share':'股','total_mv':'港币元','free_mv':'港币元','turnover_ratio':'百分数'},
 'stock_offerings':{'share':'股','amount':'人民币元','price':'人民币元'},
 'screen_trend':{'score':'platform-daily-screen-v1 0..100','price':'前复权人民币元'},
 'screen_pattern':{'price':'前复权人民币元','methodology':'platform-daily-screen-v1'},
 'screen_volume':{'volume':'股','amount':'人民币元','score':'platform-daily-screen-v1 0..100'},
 'a_daily':{'vol':'手','amount':'千元','price':'人民币元'},
 'a_daily_basic':{'turnover_rate':'百分数','share':'万股','market_value':'万元'},
 'a_factor':{'adj_factor':'累计复权因子'},
 'hk_daily':{'vol':'股','amount':'港币元','price':'港币元'},
 'hk_factor':{'cum_adjfactor':'累计复权因子'},
 'index_daily':{'vol':'手','amount':'千元'},
 'index_valuation':{'total_mv':'人民币元','turnover_rate':'百分数'},
 'stock_block':{'vol':'万股','amount':'万元','price':'人民币元'},
 'stock_moneyflow':{'amount':'万元','vol':'手'},
 'stock_pledges':{'pledge_amount':'万股','holding_amount':'万股','pledged_amount':'万股'},
 'stock_executive_changes':{'change_vol':'股，IN增持/DE减持','avg_price':'人民币元','date':'仅begin_date=close_date且cur_stage=实施的真实变动日'},
 'rt_industry_stocks':{'vol':'股','amount':'人民币元','scope':'完整有效行业成员RT'},
 'rt_stock':{'vol':'股','amount':'人民币元'},
 'rt_industry':{'vol':'股','amount':'人民币元'},
 'rt_index':{'vol':'待核验，不发布股数','amount':'人民币元'},
}

CANONICAL_BACKED_DATASETS = {
 'a_daily': 'a_daily',
 'a_daily_basic': 'a_daily_basic',
 'a_factor': 'adj_factor',
 'hk_daily': 'hk_daily',
 'industry_daily': 'sw_sector_daily',
 'etf_daily': 'etf_daily',
 'etf_factor': 'adj_factor',
}


def canonical_dataset_rows(dataset, subject, start, end):
    """Read authoritative canonical/mirror rows for a canonical-backed dataset."""
    source = CANONICAL_BACKED_DATASETS.get(dataset)
    if source is None:
        return []
    from data_mirror._read_source import query_canonical_rows, query_mirror_rows
    s_date, e_date = iso(start), iso(end)
    rows = []
    try:
        rows = query_canonical_rows(source, ts_code=subject, start_date=s_date, end_date=e_date, limit=None, descending=False)
    except Exception as exc:
        if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
            raise
    if not rows:
        try:
            rows = query_mirror_rows(source, ts_code=subject, start_date=s_date, end_date=e_date, limit=None, descending=False)
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
                raise
    return rows

def canonical_session_written(dataset, day):
    """Whether the main-table writer has written ``day`` for this dataset's market."""
    source = CANONICAL_BACKED_DATASETS.get(dataset)
    if source is None:
        return False
    from data_mirror._read_source import query_canonical_rows, query_mirror_rows
    # mirror_adj_factor holds A, HK and US rows with no market filter.
    queries = (query_canonical_rows,) if source == 'adj_factor' else (query_canonical_rows, query_mirror_rows)
    for query in queries:
        try:
            if query(source, dates=[iso(day)], limit=1):
                return True
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
                raise
    return False

class ProductUnavailable(ValueError):
    """Data coverage is not attested by a completed collection snapshot."""


class ProductContractError(RuntimeError):
    """Stored/provider fields violate the reviewed product contract."""


def iso(value):
    raw = str(value)
    if len(raw) == 8 and raw.isascii() and raw.isdigit():raw = raw[:4]+'-'+raw[4:6]+'-'+raw[6:]
    return date.fromisoformat(raw[:10]).isoformat()


def initialize(conn=None):
    owned = conn is None
    conn = conn or get_connection()
    try:
        for sql in SCHEMA.split(';'):
            if sql.strip():conn.execute(sql)
        from core.db_config import is_mysql
        cur=conn.cursor();cur.execute('SHOW COLUMNS FROM open_market_record' if is_mysql() else 'PRAGMA table_info(open_market_record)')
        columns={dict(row).get('Field',dict(row).get('name')) for row in cur.fetchall()}
        if 'payload_hash' not in columns:conn.execute('ALTER TABLE open_market_record ADD COLUMN payload_hash VARCHAR(64)')
        conn.commit()
    finally:
        if owned:conn.close()


def save_snapshot(dataset, subject, start, end, rows, *, provider='tushare', conn=None, commit=True, captured_at=None, metadata_only=False):
    """Atomically publish a complete, independently collected source result.

    When ``metadata_only=True`` (used for datasets backed by canonical ``market_*``
    / ``mirror_*`` tables), only the lightweight watermark header and metadata are
    persisted in ``open_market_snapshot`` / ``open_market_snapshot_meta``, and any
    redundant JSON rows for ``(dataset, subject)`` in ``open_market_record`` are
    purged.
    """
    if dataset not in DATASETS or len(rows)>200000 or iso(start)>iso(end):raise ValueError('Invalid snapshot')
    if provider!=expected_provider(dataset):raise ValueError('Only reviewed provider facts are accepted')
    encoded={};encoded_bytes=0
    for row in rows:
        if not isinstance(row,dict):raise ValueError('Expected provider objects')
        raw=json.dumps(row,sort_keys=True,ensure_ascii=False,allow_nan=False,default=str)
        encoded_bytes+=len(raw.encode())
        if len(raw)>200000 or encoded_bytes>MAX_SNAPSHOT_BYTES:raise ValueError('Source snapshot exceeds bounded size')
        encoded[hashlib.sha256((str(len(encoded))+':'+raw).encode()).hexdigest()]=raw
    identity=uuid.uuid4().hex
    if not commit and conn is None:raise ValueError('External transaction requires a connection')
    owned=conn is None;conn=conn or get_connection()
    try:
        if commit:conn.execute('BEGIN')
        cur=conn.cursor()
        if metadata_only:
            cur.execute(
                'DELETE FROM open_market_record WHERE snapshot_id IN '
                '(SELECT snapshot_id FROM open_market_snapshot WHERE dataset=%s AND subject=%s)',
                (dataset, subject),
            )
        else:
            batch=[]
            for key,payload in encoded.items():
                batch.append((identity,key,payload,hashlib.sha256((identity+'\n'+key+'\n'+payload).encode()).hexdigest()))
                if len(batch)>=RECORD_INSERT_BATCH:
                    cur.executemany(RECORD_INSERT_SQL,batch);batch=[]
            if batch:cur.executemany(RECORD_INSERT_SQL,batch)
        cur.execute('INSERT INTO open_market_snapshot (snapshot_id,dataset,subject,start_date,end_date,captured_at,row_count,provider) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                    (identity,dataset,subject,iso(start),iso(end),captured_at or datetime.now(timezone.utc).isoformat(),len(encoded),provider))
        coverage_meta = {
            'start': iso(start),
            'end': iso(end),
            'scope': subject,
            'complete_provider_window': not dataset.startswith('issuer_event_'),
            **({'complete_local_governed_announcement_catalog_window': True} if dataset.startswith('issuer_event_') else {}),
            **({'storage_mode': 'canonical_watermark'} if metadata_only else {}),
            'historical_point_in_time': False,
        }
        schema_ver = 'market-watermark-v1' if metadata_only else 'market-snapshot-v1'
        cur.execute('INSERT INTO open_market_snapshot_meta (snapshot_id,provider_api,unit_spec,coverage_spec,schema_version) VALUES (%s,%s,%s,%s,%s)',
                    (identity,DATASETS[dataset][0],json.dumps(DATASET_UNITS.get(dataset,{}),ensure_ascii=False),json.dumps(coverage_meta,ensure_ascii=False),schema_ver))
        if commit:conn.commit()
    except BaseException:
        if commit:conn.rollback()
        raise
    finally:
        if owned:conn.close()
    return identity


# A snapshot that covers the whole request wins; otherwise the newest snapshot
# overlapping the request is served as-is, so a batch never ages out.
LATEST_WINDOW=('start_date<=%s AND end_date>=%s '
               'ORDER BY CASE WHEN end_date>=%s THEN 1 ELSE 0 END DESC,captured_at DESC,snapshot_id DESC LIMIT 1')


def latest_window_params(start,end):
    return (iso(start),iso(start),iso(end))


HISTORY_ARCHIVE_SCHEMA='market-archive-v1'
MAX_ASSEMBLED_SNAPSHOTS=400
MAX_ASSEMBLED_ROWS=200000


def history_field(dataset):
    """Date field of a dataset whose snapshots hold dated history, else None.

    Snapshots of the other datasets are versions of a current state (lists,
    memberships, realtime): the newest one replaces the older ones.
    """
    spec=DATASETS.get(dataset)
    if not spec or spec[1] is None or spec[2] not in (True,'daily'):return None
    return spec[1]


def _day(value):
    return date.fromisoformat(iso(value))


def _merge_windows(windows):
    merged=[]
    for left,right in sorted((_day(a),_day(b)) for a,b in windows):
        if merged and left<=merged[-1][1]+timedelta(days=1):
            merged[-1]=(merged[-1][0],max(merged[-1][1],right))
        else:
            merged.append((left,right))
    return [(a.isoformat(),b.isoformat()) for a,b in merged]


def _uncovered(window, covered):
    """Parts of ``window`` (inclusive ISO dates) that no window in ``covered`` contains."""
    left,right=_day(window[0]),_day(window[1]);gaps=[]
    for a,b in _merge_windows(covered):
        a,b=_day(a),_day(b)
        if b<left or a>right:continue
        if a>left:gaps.append((left,min(right,a-timedelta(days=1))))
        left=max(left,b+timedelta(days=1))
        if left>right:break
    if left<=right:gaps.append((left,right))
    return [(a.isoformat(),b.isoformat()) for a,b in gaps]


def _in_windows(value, windows):
    try:day=iso(value)
    except (TypeError,ValueError):return False
    return any(a<=day<=b for a,b in windows)


def _is_watermark(cur, snapshot_id):
    cur.execute('SELECT schema_version,coverage_spec FROM open_market_snapshot_meta WHERE snapshot_id=%s',(snapshot_id,))
    meta=cur.fetchone()
    if not meta:return False
    meta=dict(meta)
    if meta.get('schema_version')=='market-watermark-v1':return True
    try:return json.loads(meta.get('coverage_spec') or '{}').get('storage_mode')=='canonical_watermark'
    except Exception:return False


def _assembled_history(cur, dataset, subject, start, end, field):
    """Newest-first union of the snapshots that intersect the requested window.

    A date is answered by the newest snapshot whose window contains it; older
    snapshots only contribute dates no newer snapshot covers.
    """
    cur.execute('SELECT snapshot_id,row_count,provider,start_date,end_date FROM open_market_snapshot '
                'WHERE dataset=%s AND subject=%s AND start_date<=%s AND end_date>=%s '
                'ORDER BY captured_at DESC,snapshot_id DESC LIMIT '+str(MAX_ASSEMBLED_SNAPSHOTS+1),
                (dataset,subject,iso(end),iso(start)))
    headers=[dict(row) for row in cur.fetchall()]
    if len(headers)>MAX_ASSEMBLED_SNAPSHOTS:raise ProductUnavailable('Requested history spans too many snapshots')
    covered=[];rows=[]
    for header in headers:
        if header['provider']!=expected_provider(dataset):continue
        window=(iso(header['start_date']),iso(header['end_date']))
        gaps=_uncovered(window,covered)
        if not gaps:continue
        rows.extend(row for row in _snapshot_rows(cur,dataset,subject,header) if _in_windows(row.get(field),gaps))
        if len(rows)>MAX_ASSEMBLED_ROWS:raise ProductUnavailable('Requested history exceeds bounded size')
        covered.append(window)
    # The answer must run from the requested start without holes; only the tail
    # may stop before the requested end (the newest data collected so far).
    inside=_merge_windows([(max(a,iso(start)),min(b,iso(end))) for a,b in covered if a<=iso(end) and b>=iso(start)])
    if not inside or inside[0][0]!=iso(start) or len(inside)>1:raise ProductUnavailable('No complete source snapshot')
    return rows


def snapshot(dataset, subject, start, end, *, connection=None):
    owned=connection is None
    conn=connection or get_connection()
    try:
        cur=conn.cursor()
        cur.execute('SELECT snapshot_id,row_count,provider,start_date,end_date FROM open_market_snapshot WHERE dataset=%s AND subject=%s AND '+LATEST_WINDOW,
                    (dataset,subject,*latest_window_params(start,end)))
        header=cur.fetchone()
        field=history_field(dataset)
        if field and (not header or iso(header['end_date'])<iso(end)):
            return _assembled_history(cur,dataset,subject,start,end,field)
        if not header or header['provider']!=expected_provider(dataset):raise ProductUnavailable('No complete source snapshot')
        return _snapshot_rows(cur,dataset,subject,dict(header))
    finally:
        if owned:conn.close()


def _snapshot_rows(cur, dataset, subject, header):
    if type(header['row_count']) is not int or not 0<=header['row_count']<=200000:raise ProductUnavailable('Invalid snapshot manifest size')
    if dataset in CANONICAL_BACKED_DATASETS and _is_watermark(cur,header['snapshot_id']):
        rows=canonical_dataset_rows(dataset,subject,header['start_date'],header['end_date'])
        if header['row_count']>0 and not rows:
            raise ProductUnavailable('Canonical authority missing attested watermark rows')
        return rows
    from core.db_config import is_mysql
    byte_length='LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
    cur.execute('SELECT COUNT(*) AS n,COALESCE(SUM('+byte_length+'),0) AS bytes FROM open_market_record WHERE snapshot_id=%s',(header['snapshot_id'],))
    measured=cur.fetchone()
    if measured['n']!=header['row_count'] or measured['bytes']>MAX_SNAPSHOT_BYTES:raise ProductUnavailable('Snapshot exceeds bounded size')
    cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key',(header['snapshot_id'],))
    records=[verified_payload(header['snapshot_id'],row) for row in cur.fetchall()]
    if len(records)!=header['row_count']:raise ProductUnavailable('Snapshot row count mismatch')
    return records


def verify_written_snapshot(snapshot_id, *, sample=VERIFY_SAMPLE_RECORDS, connection=None):
    """Collector-side check of a snapshot this process just wrote; returns its row count.

    Readers still verify every payload through ``snapshot()``. Here the manifest
    count and byte bound are checked in SQL and only ``sample`` payload hashes are
    recomputed, so a collector does not read back the whole window it wrote.
    """
    owned=connection is None
    conn=connection or get_connection()
    try:
        cur=conn.cursor()
        cur.execute('SELECT row_count FROM open_market_snapshot WHERE snapshot_id=%s',(snapshot_id,))
        header=cur.fetchone()
        if not header or type(header['row_count']) is not int or not 0<=header['row_count']<=200000:raise ProductUnavailable('Invalid snapshot manifest size')
        from core.db_config import is_mysql
        byte_length='LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
        cur.execute('SELECT COUNT(*) AS n,COALESCE(SUM('+byte_length+'),0) AS bytes FROM open_market_record WHERE snapshot_id=%s',(snapshot_id,))
        measured=cur.fetchone()
        if measured['n']!=header['row_count'] or measured['bytes']>MAX_SNAPSHOT_BYTES:raise ProductUnavailable('Snapshot exceeds bounded size')
        if sample>0 and header['row_count']:
            cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key LIMIT '+str(int(sample)),(snapshot_id,))
            for row in cur.fetchall():verified_payload(snapshot_id,row)
        return header['row_count']
    finally:
        if owned:conn.close()


def _archive_meta(dataset, subject, start, end, watermark):
    coverage={'start':start,'end':end,'scope':subject,'complete_provider_window':True,'history_archive':True,
              'historical_point_in_time':False,**({'storage_mode':'canonical_watermark'} if watermark else {})}
    return (DATASETS[dataset][0],json.dumps(DATASET_UNITS.get(dataset,{}),ensure_ascii=False),json.dumps(coverage,ensure_ascii=False),
            'market-watermark-v1' if watermark else HISTORY_ARCHIVE_SCHEMA)


def _archive_rows(cur, dataset, subject, snap, gap, archive, field):
    """Move the rows of ``snap`` dated inside ``gap`` into the per-subject archive.

    Returns the archive header, or None when the archive would exceed the
    snapshot bounds (the caller then keeps ``snap`` as it is).
    """
    watermark=dataset in CANONICAL_BACKED_DATASETS
    moved={}
    if not watermark:
        cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s',(snap['snapshot_id'],))
        for row in cur.fetchall():
            payload=verified_payload(snap['snapshot_id'],row)
            if _in_windows(payload.get(field),[gap]):
                raw=row['payload'];moved[hashlib.sha256(('archive\n'+raw).encode()).hexdigest()]=raw
    start=min(gap[0],iso(archive['start_date'])) if archive else gap[0]
    end=max(gap[1],iso(archive['end_date'])) if archive else gap[1]
    if archive is None:
        archive={'snapshot_id':uuid.uuid4().hex,'dataset':dataset,'subject':subject,'start_date':start,'end_date':end,
                 'row_count':0,'captured_at':snap['captured_at'],'provider':snap['provider'],'archive':True}
        cur.execute('INSERT INTO open_market_snapshot (snapshot_id,dataset,subject,start_date,end_date,captured_at,row_count,provider) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                    (archive['snapshot_id'],dataset,subject,start,end,snap['captured_at'],0,snap['provider']))
        cur.execute('INSERT INTO open_market_snapshot_meta (snapshot_id,provider_api,unit_spec,coverage_spec,schema_version) VALUES (%s,%s,%s,%s,%s)',
                    (archive['snapshot_id'],*_archive_meta(dataset,subject,start,end,watermark)))
    if moved:
        marks=','.join('%s' for _ in moved)
        cur.execute('SELECT record_key FROM open_market_record WHERE snapshot_id=%s AND record_key IN ('+marks+')',(archive['snapshot_id'],*moved))
        for row in cur.fetchall():moved.pop(row['record_key'],None)
    if archive['row_count']+len(moved)>200000:return None
    from core.db_config import is_mysql
    byte_length='LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
    cur.execute('SELECT COALESCE(SUM('+byte_length+'),0) AS bytes FROM open_market_record WHERE snapshot_id=%s',(archive['snapshot_id'],))
    if int(dict(cur.fetchone())['bytes'])+sum(len(raw.encode()) for raw in moved.values())>MAX_SNAPSHOT_BYTES:return None
    identity=archive['snapshot_id']
    rows=[(identity,key,raw,hashlib.sha256((identity+'\n'+key+'\n'+raw).encode()).hexdigest()) for key,raw in moved.items()]
    for index in range(0,len(rows),RECORD_INSERT_BATCH):cur.executemany(RECORD_INSERT_SQL,rows[index:index+RECORD_INSERT_BATCH])
    captured=max(str(archive['captured_at']),str(snap['captured_at']))
    archive.update(start_date=start,end_date=end,row_count=archive['row_count']+len(moved),captured_at=captured)
    cur.execute('UPDATE open_market_snapshot SET start_date=%s,end_date=%s,row_count=%s,captured_at=%s WHERE snapshot_id=%s',
                (start,end,archive['row_count'],captured,identity))
    _,_,coverage,schema=_archive_meta(dataset,subject,start,end,watermark)
    cur.execute('UPDATE open_market_snapshot_meta SET coverage_spec=%s,schema_version=%s WHERE snapshot_id=%s',(coverage,schema,identity))
    return archive


def prune_snapshots(*, max_age_hours=48, keep_latest=1, drop_canonical_records=True, conn=None, commit=True):
    """Delete snapshots that newer ones fully supersede; never the only copy of a date.

    Datasets without dated history (lists, memberships, realtime) keep only the
    newest versions. For dated datasets an older snapshot is deleted when newer
    snapshots cover its whole window. When they cover only part of it (a rolling
    window that moved forward), the uncovered dates move into one archive
    snapshot per (dataset, subject) first. Retention is a business decision: this
    function never drops a date that no newer snapshot holds.
    """
    if keep_latest < 1:
        raise ValueError('keep_latest must be at least 1')
    owned = conn is None
    conn = conn or get_connection()
    deleted_snapshots = 0
    deleted_records = 0
    converted_watermarks = 0
    archived_snapshots = 0
    try:
        if commit:
            conn.execute('BEGIN')
        cur = conn.cursor()
        cur.execute('SELECT s.snapshot_id, s.dataset, s.subject, s.start_date, s.end_date, s.row_count, s.captured_at, s.provider, m.coverage_spec '
                    'FROM open_market_snapshot s LEFT JOIN open_market_snapshot_meta m ON m.snapshot_id=s.snapshot_id '
                    'ORDER BY s.dataset, s.subject, s.captured_at DESC, s.snapshot_id DESC')
        all_snaps = []
        for row in cur.fetchall():
            snap = dict(row)
            try:
                snap['archive'] = bool(json.loads(snap.pop('coverage_spec') or '{}').get('history_archive'))
            except Exception:
                snap['archive'] = False
            all_snaps.append(snap)
        by_scope: dict[tuple[str, str], list[dict]] = {}
        for snap in all_snaps:
            by_scope.setdefault((snap['dataset'], snap['subject']), []).append(snap)

        now = datetime.now(timezone.utc)
        stale_ids: list[str] = []
        retained_snaps: list[dict] = []

        def recent(snap):
            if max_age_hours is None or max_age_hours <= 0:
                return False
            try:
                stamp = datetime.fromisoformat(str(snap['captured_at']).replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                return (now - stamp).total_seconds() < max_age_hours * 3600
            except Exception:
                return False

        for (ds, subj), group in by_scope.items():
            field = history_field(ds)
            archive = next((snap for snap in group if snap['archive']), None) if field else None
            covered = [(iso(archive['start_date']), iso(archive['end_date']))] if archive else []
            versions = [snap for snap in group if not (field and snap['archive'])]
            for idx, snap in enumerate(versions):
                window = (iso(snap['start_date']), iso(snap['end_date']))
                if idx < keep_latest or recent(snap):
                    retained_snaps.append(snap)
                    covered.append(window)
                    continue
                if field is None:
                    stale_ids.append(snap['snapshot_id'])
                    continue
                gaps = _uncovered(window, covered)
                if not gaps:
                    stale_ids.append(snap['snapshot_id'])
                    continue
                if gaps != [window] and len(gaps) == 1 and (archive is None or not _uncovered(
                        (min(gaps[0][0], iso(archive['start_date'])), max(gaps[0][1], iso(archive['end_date']))),
                        [gaps[0], (iso(archive['start_date']), iso(archive['end_date']))])):
                    updated = _archive_rows(cur, ds, subj, snap, gaps[0], archive, field)
                    if updated is not None:
                        if archive is None:
                            archived_snapshots += 1
                        archive = updated
                        covered.append(gaps[0])
                        stale_ids.append(snap['snapshot_id'])
                        continue
                retained_snaps.append(snap)
                covered.append(window)

        for sid in stale_ids:
            cur.execute('SELECT COUNT(*) AS n FROM open_market_record WHERE snapshot_id=%s', (sid,))
            deleted_records += int((dict(cur.fetchone() or {})).get('n') or 0)
            cur.execute('DELETE FROM open_market_record WHERE snapshot_id=%s', (sid,))
            cur.execute('DELETE FROM open_market_snapshot_meta WHERE snapshot_id=%s', (sid,))
            cur.execute('DELETE FROM open_market_snapshot WHERE snapshot_id=%s', (sid,))
            deleted_snapshots += 1

        if drop_canonical_records:
            for snap in retained_snaps:
                ds = snap['dataset']
                if ds not in CANONICAL_BACKED_DATASETS:
                    continue
                sid = snap['snapshot_id']
                cur.execute('SELECT COUNT(*) AS n FROM open_market_record WHERE snapshot_id=%s', (sid,))
                rec_count = int((dict(cur.fetchone() or {})).get('n') or 0)
                if rec_count == 0:
                    continue
                c_rows = canonical_dataset_rows(ds, snap['subject'], snap['start_date'], snap['end_date'])
                if snap['row_count'] > 0 and not c_rows:
                    continue
                cur.execute('DELETE FROM open_market_record WHERE snapshot_id=%s', (sid,))
                deleted_records += rec_count
                cur.execute('SELECT coverage_spec FROM open_market_snapshot_meta WHERE snapshot_id=%s', (sid,))
                meta_row = cur.fetchone()
                cov = {}
                if meta_row:
                    try:
                        cov = json.loads(dict(meta_row).get('coverage_spec') or '{}')
                    except Exception:
                        cov = {}
                cov['storage_mode'] = 'canonical_watermark'
                cur.execute(
                    'UPDATE open_market_snapshot_meta SET schema_version=%s, coverage_spec=%s WHERE snapshot_id=%s',
                    ('market-watermark-v1', json.dumps(cov, ensure_ascii=False), sid),
                )
                converted_watermarks += 1

        if commit:
            conn.commit()
        return {
            'deleted_snapshots': deleted_snapshots,
            'deleted_records': deleted_records,
            'converted_canonical_watermarks': converted_watermarks,
            'created_history_archives': archived_snapshots,
        }
    except BaseException:
        if commit:
            conn.rollback()
        raise
    finally:
        if owned:
            conn.close()


def verified_payload(snapshot_id,row):
    digest=hashlib.sha256((snapshot_id+'\n'+row['record_key']+'\n'+row['payload']).encode()).hexdigest()
    if not row['payload_hash'] or row['payload_hash']!=digest:raise ProductUnavailable('Snapshot content integrity failed; recollect source')
    return json.loads(row['payload'])


def resolve(code, domain='stock'):
    patterns={'stock':r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?', 'hk':r'[0-9]{5}(?:\.HK)?',
              'index':r'[0-9]{6}(?:\.(?:SH|SZ|BJ|CSI|SI))?'}
    if domain not in patterns or not re.fullmatch(patterns[domain],code):raise ValueError('Invalid security code')
    conn=get_connection()
    try:
        cur=conn.cursor();col='symbol' if '.' in code else 'code'
        where={'stock':"instrument_type='equity' AND is_index=0 AND market IN ('SH','SZ','BJ') AND currency='CNY'",
               'hk':"instrument_type='equity' AND is_index=0 AND market='HK'",
               'index':"instrument_type='index' AND is_index=1"}[domain]
        cur.execute('SELECT symbol,code,name,market FROM core_instruments WHERE governance_flag=%s AND '+where+' AND '+col+'=%s ORDER BY symbol LIMIT 5',('active',code))
        rows=[dict(r) for r in cur.fetchall()]
    finally:conn.close()
    if len(rows)>1 and domain=='stock':
        from core.a_share_master import is_valid_a_equity_code_for_market
        valid=[r for r in rows if is_valid_a_equity_code_for_market(r.get('code'),r.get('market'))]
        if len(valid)==1:
            rows=valid
        else:
            candidates=', '.join(sorted(str(r.get('symbol') or '') for r in rows))
            raise ValueError(f'Ambiguous bare stockCode {code}; candidates: {candidates}')
    if not rows and domain=='index':
        candidates=[(symbol,label,market) for symbol,(label,market) in KNOWN_INDEX_ROLES.items() if code in {symbol,symbol.split('.')[0]}]
        if len(candidates)==1:
            symbol,label,market=candidates[0];rows=[{'symbol':symbol,'code':symbol.split('.')[0],'name':label,'market':market}]
    if len(rows)!=1:raise ValueError('Security must resolve to exactly one governed role')
    return rows[0]


def cleaned(value):
    if value is None or value=='':return None
    if isinstance(value,(float,Decimal,int)):
        result=number(value)
        return result
    if isinstance(value,(str,date,datetime)):return str(value)
    raise ValueError('Unsupported source value')


def mapped(raw, mapping):
    out={}
    for public,spec in mapping.items():
        key,multiplier=spec if isinstance(spec,tuple) else (spec,None)
        value=raw.get(key)
        if value is None or value=='':continue
        if multiplier is not None:out[public]=number(value)*multiplier
        elif public.endswith('Date') or public in {'date','reportDate','endDate','announceDate'}:out[public]=iso(value)
        else:out[public]=cleaned(value)
    return out


# Explicit facts only. Unknown classifications and inferred event dates stay absent.
RAW_PRODUCTS = {
 'hk_dividends':('hk_dividends',{'announceDate':'ann_date','cashDividendPerShareOrig':('cash_original',1),'currencyCode':'currency','reportType':'report_type','exDate':'ex_date','payDate':'pay_date','transferStartDate':'transfer_start','transferEndDate':'transfer_end'}),
 'stock_names':('stock_names',{'changeDate':'start_date','changeReason':'change_reason','stockName':'name'}),
 'stock_company':('stock_company',{'companyCode':'com_id','companyName':'com_name','establishDate':'setup_date','mainBusiness':'main_business','otherBusiness':'business_scope','officeAddress':'office','email':'email','website':'website','businessSummary':'introduction'}),
 'stock_public_placements':('stock_offerings',{'announceDate':'offer_intent_pub_dt','originalHolderShares':('old_sh_pre_plac_qty',1),'onlineIssueShares':('pub_plac_qty',1),'onlineSubscribeShares':('onl_pch_vol',1),'onlineSubscribeCount':('onl_pch_num',1),'onlineSuccessRate':('onl_winning_rate',1),'onlineOversubscription':('onl_pch_excess',1),'backShares':('clw_between_inst_pub',1)}),
 'stock_offerings':('stock_offerings',{'announceDate':'first_ann_date','publishDate':'ann_date','shareholderMeetingDate':'sh_approval_dt','seoPriceUpper':('fo_price_high',1),'seoPriceLower':('fo_price_low',1),'planValidStartDate':'valid_st_dt','planValidEndDate':'valid_end_dt','changeType':'plan_chg_type','seoType':'fo_type','issueStockType':'fo_stock_type','recordDate':'right_reg_dt','exRightsDate':'ex_right_dt','seoListDate':'new_share_list_dt','issuePrice':('fo_price_act',1),'issueShares':('fo_vol_act',1),'issueAmount':('fo_raise_total_act',1),'issueCost':('fo_exp_total',1),'issueAmountNet':('fo_raise_net_act',1),'listShares':('list_circ_qty',1),'allotmentRatio':('old_sh_pre_plac_ratio',1),'sasacApproveDate':'sasac_approval_dt','csrcApproveDate':'csrc_approval_dt','priceBaseDate':'pricing_base_dt','issueSharesUpper':('fo_vol_high',1),'issueSharesLower':('fo_vol_low',1),'pricingMode':'pricing_method','seoPurpose':'fo_purpose','issueTarget':'fo_investor'}),
 'stock_brokers':('stock_brokers',{'date':'trade_date','salesDepartmentName':'exalter','buyAmount':('buy',1),'sellAmount':('sell',1),'abnormalType':'reason'}),
 'stock_top':('stock_top',{'date':'trade_date','stockName':'name','abnormalType':'reason','amount':('amount',1)}),
 'stock_disclosure':('stock_disclosure',{'reportDate':'end_date','actualPublishDate':'actual_date'}),
 'stock_holders':('stock_holders',{'publishDate':'ann_date','endDate':'end_date','holderCount':('holder_num',1)}),
 'stock_block':('stock_block',{'date':'trade_date','tradePrice':('price',1),'marginShortBalance':('amount',1),'tradeVolume':('vol',1),'buyerBroker':'buyer','sellerBroker':'seller'}),
 'stock_margin':('stock_margin',{'date':'trade_date','marginBalance':('rzye',1),'marginBuyAmount':('rzmre',1),'marginRepayAmount':('rzche',1),'shortBalanceVolume':('rqyl',1),'shortSellVolume':('rqmcl',1),'shortBalanceAmount':('rqye',1),'marginShortBalance':('rzrqye',1)}),
 'market_margin':('market_margin',{'date':'trade_date','exchangeCode':'exchange_id','marginBalance':('rzye',1),'shortSellingBalance':('rqye',1),'marginShortBalance':('rzrqye',1),'marginBuyAmount':('rzmre',1)}),
 'stock_managers':('stock_managers',{'managerName':'name','positionTitle':'title','startDate':'begin_date','endDate':'end_date'}),
 'stock_dividend':('stock_dividend',{'latestAnnounceDate':'ann_date','fiscalYearEnd':'end_date','cashDividendPerShare':('cash_div_tax',1),'cashDividendPerShareAfterTax':('cash_div',1),'stockDividendRatio':('stk_bo_rate',1),'stockTransferRatio':('stk_co_rate',1),'recordDate':'record_date','exDate':'ex_date','cashPayDate':'pay_date','bonusShareListDate':'div_listdate','baseShares':('base_share',10000)}),
 'stock_float_holders':('stock_float_holders',{'announceDate':'ann_date','endDate':'end_date','shareholderName':'holder_name','holdingShares':('hold_amount',1),'holdingRatio':('hold_ratio',1)}),
 'stock_pledges':('stock_pledges',{'announceDate':'ann_date','shareholderName':'holder_name','pledgeShares':('pledge_amount',1),'holdingShares':('holding_amount',1),'cumPledgeShares':('pledged_amount',1),'holdingRatio':('h_total_ratio',1),'pledgeStartDate':'start_date','pledgeEndDate':'end_date','unpledgeDate':'release_date'}),
 'stock_repurchase':('stock_repurchase',{'planAnnounceDate':'ann_date','buybackProgress':'proc','buybackPriceUpper':('high_limit',1),'buybackPriceLower':('low_limit',1),'buybackEndDate':'end_date'}),
 'stock_research':('stock_research',{'publishDate':'ann_date','researchStartDate':'surv_date','title':'rece_mode','companyReceptionPerson':'recep','researchLocation':'place','researchInstitutionName':'org','irActivityContent':'content'}),
 'index_valuation':('index_valuation',{'date':'trade_date','indexMarketValue':('total_mv',1),'pe':('pe_ttm',1),'pb':('pb',1),'turnoverRate':('turnover_rate',1)}),
}


def executive_changes(masters,start,end):
    """Disclosed implemented single-day G trades; announcement is not trade day.

    The complete per-security history is cached by announcement date. Query
    dates apply only to equal begin/close execution dates. Interval trades and
    plans stay outside this published subset and are never silently re-dated.
    """
    result=[]
    today=datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    for master in masters:
        rows=snapshot('stock_executive_changes',master['symbol'],'1900-01-01',end)
        for raw in rows:
            if raw.get('ts_code')!=master['symbol'] or raw.get('holder_type')!='G':
                raise ValueError('Executive source identity is not verified')
            if raw.get('cur_stage')!='实施' or not raw.get('begin_date') or not raw.get('close_date'):
                continue
            begin,close=iso(raw['begin_date']),iso(raw['close_date'])
            if begin>close:raise ValueError('Reversed execution interval')
            if begin!=close or not start<=begin<=end:continue
            announcement=iso(raw['ann_date'])
            if not begin<=announcement<=today:raise ValueError('Invalid disclosed execution date')
            name=raw.get('holder_name')
            if not isinstance(name,str) or not name.strip() or len(name)>200:
                raise ValueError('Executive holder identity missing')
            direction={'IN':1,'DE':-1}.get(raw.get('in_de'))
            shares=number(raw.get('change_vol'))
            if direction is None or shares<=0:raise ValueError('Invalid implemented trade quantity')
            item={'stockCode':master['code'],'stockName':master['name'],'managerName':name,
                  'holderName':name,'changeDate':begin,'sharesChange':direction*shares}
            if raw.get('avg_price') is not None:
                price=number(raw['avg_price'])
                if price<0:raise ValueError('Invalid trade average price')
                item['avgPrice']=price
            result.append(item)
    return result


def raw_product(product, symbols, start, end):
    dataset,fields=RAW_PRODUCTS[product]
    native=native_index_valuation(symbols,start,end) if product=='index_valuation' else native_product(product,symbols,start,end)
    if native is not None:return native
    global_product=product=='market_margin'
    masters=[{'symbol':'*'}] if global_product else symbols
    result=[]
    for master in masters:
        records=snapshot(dataset,master['symbol'],start,end)
        date_field=DATASETS[dataset][1]
        for raw in records:
            if not global_product:
                raw_symbol=raw.get('ts_code')
                if raw_symbol!=master['symbol']:raise ProductUnavailable('Different source security')
            if product=='stock_public_placements':
                if raw.get('fo_type') not in {'公开','非公开'}:raise ProductUnavailable('Offering type not verified')
                if raw['fo_type']!='公开':continue
            observation=raw.get(date_field) if date_field else None
            if date_field and observation and not start<=iso(observation)<=end:continue
            # A missing actual publication is not silently replaced by planned date.
            if date_field and not observation and product not in {'stock_disclosure','stock_managers'}:continue
            row=mapped(raw,fields)
            if not row:raise ProductUnavailable('No mapped product facts')
            if not global_product:
                field='indexCode' if product.startswith('index_') else 'stockCode'
                name='indexName' if product.startswith('index_') else 'stockName'
                row.update({field:master['code'],name:row.get(name) or master['name']})
            if product=='stock_brokers':
                if str(raw.get('side')) in {'0','1'}:row['tradeSide']='买入' if str(raw['side'])=='0' else '卖出'
                if raw.get('buy') is not None and raw.get('sell') is not None:row['totalAmount']=number(raw['buy'])+number(raw['sell'])
            if product=='stock_block':row['currencyCode']='CNY'
            if product=='stock_moneyflow':raise ValueError('Use moneyflow product')
            result.append(row)
    return result


def local_series(master, domain, start, end):
    """Read the established authoritative path, without read-through or audit writes."""
    if domain=='index':
        rows=[]
        conn=get_connection()
        try:
            cur=conn.cursor()
            cur.execute(
                "SELECT ci.symbol AS ts_code, k.trade_date, k.`open`, k.`high`, k.`low`, k.`close`, "
                "k.pre_close, k.`change`, k.pct_chg, k.vol, k.amount "
                "FROM market_daily_kline k JOIN core_instruments ci ON ci.id=k.instrument_id "
                "WHERE ci.symbol=%s AND ci.is_index=1 AND k.trade_date>=%s AND k.trade_date<=%s "
                "ORDER BY k.trade_date ASC",
                (master['symbol'],start,end),
            )
            rows=[dict(r) for r in cur.fetchall()]
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
        finally:conn.close()
        if not rows:
            rows=snapshot('index_daily',master['symbol'],start,end)
    else:
        from data_mirror._read_source import query_canonical_rows,query_mirror_rows,compare_rows
        dataset='hk_daily' if domain=='hk' else 'a_daily'
        kwargs=dict(ts_code=master['symbol'],start_date=start,end_date=end,limit=None,descending=False)
        try:
            rows=query_canonical_rows(dataset,**kwargs)
            try:mirror=query_mirror_rows(dataset,**kwargs)
            except Exception as exc:
                if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
                mirror=[]
            check=compare_rows(dataset,mirror,rows,limit=None) if mirror else {}
            if not rows or any(check.get(k) for k in ('missing_in_canonical','value_diff','historical_missing','historical_value_diff')):
                try:rows=snapshot(dataset,master['symbol'],start,end)
                except ProductUnavailable:
                    if rows:pass
                    elif mirror:rows=mirror
                    else:raise
        except Exception as exc:
            if 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():rows=snapshot(dataset,master['symbol'],start,end)
            else:raise
    out={}
    for raw in rows:
        if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Unexpected bar role')
        day=iso(raw['trade_date'])
        if not start<=day<=end:continue
        if day in out:raise ProductUnavailable('Duplicate bar date')
        row={key:number(raw.get(key)) for key in ('open','high','low','close','pre_close','vol','amount')}
        if min(row[k] or 0 for k in ('open','high','low','close'))<=0:raise ProductUnavailable('Invalid price')
        row.update(trade_date=day,ts_code=master['symbol'])
        out[day]=row
    if not out:raise ProductUnavailable('No verified bars')
    return [out[day] for day in sorted(out)]


def adjusted_bars(master,domain,start,end,required_start=None):
    rows=local_series(master,domain,start,end)
    if domain=='index':return rows
    from data_mirror._read_source import query_canonical_rows
    try:factors=query_canonical_rows('adj_factor',ts_code=master['symbol'],start_date=start,end_date=end,limit=None,descending=False)
    except Exception as exc:
        if 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():factors=[]
        else:raise
    def factor_index(values,field='adj_factor'):
        output={}
        for raw in values:
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Unexpected adjustment role')
            day=iso(raw['trade_date'])
            if day in output:raise ProductUnavailable('Duplicate adjustment observation')
            output[day]=number(raw.get(field))
        return output
    by_date=factor_index(factors)
    missing=lambda row:by_date.get(row['trade_date']) is None or by_date[row['trade_date']]<=0
    if any(missing(r) for r in rows if r['trade_date']>=(required_start or start)):
        try:by_date=factor_index(snapshot('hk_factor' if domain=='hk' else 'a_factor',master['symbol'],required_start or start,end),'cum_adjfactor' if domain=='hk' else 'adj_factor')
        except Exception as exc:
            if isinstance(exc,ProductUnavailable) or 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():raise ProductUnavailable('Adjustment collection is incomplete') from exc
            raise
    if required_start:
        # Missing pre-window history shortens warm-up; it never creates a
        # forward-filled factor or an invented indicator. Required bars remain
        # strict. Start after the final missing pre-window observation.
        invalid=[j for j,r in enumerate(rows) if missing(r)]
        if any(rows[j]['trade_date']>=required_start for j in invalid):raise ProductUnavailable('Adjustment factor window is incomplete')
        if invalid:rows=rows[max(invalid)+1:]
    elif any(missing(r) for r in rows):raise ProductUnavailable('Adjustment factor window is incomplete')
    if not rows:raise ProductUnavailable('No adjusted observations')
    anchor=by_date[rows[-1]['trade_date']]
    out=[]
    for raw in rows:
        row={**raw,**{key:raw[key]*by_date[raw['trade_date']]/anchor for key in ('open','high','low','close')}}
        row.pop('pre_close',None)
        if out:row['pre_close']=out[-1]['close']
        out.append(row)
    return out


def identity_row(master,domain):
    return {'indexCode' if domain=='index' else 'stockCode':master['code'],
            'indexName' if domain=='index' else 'stockName':master['name']}


def technical_product(product,masters,domain,start,end):
    warm=(date.fromisoformat(start)-timedelta(days=800)).isoformat()
    result=[]
    for master in masters:
        bars=adjusted_bars(master,domain,warm,end,required_start=start)
        for row in calculate(bars):
            relevant=({'rateOfChange','atr','atrTr','adtm','adtmMa','dkx','kdjK','kdjD','kdjJ','rsi5d','rsi14d','bias','bias6d','bias24d'} if product=='hk_oscillator' else
                      {'rateOfChange','atr','adtm','kdjK','kdjD','kdjJ','rsi5d','rsi14d','bias','bias6d','bias24d'} if product.endswith('oscillator') else
                      {'bollMid','bollUpper','bollLower','bbibollBbi','bbi','obv','pvt','mfi','ar','br','psy','wad'} if product.endswith('pressure') else
                      {'volumeRatio'} if product.endswith('volume') else
                      {key for key in row if key.startswith('ma') or key in {'expma12','dma','dmaDma','dmaAma','mtm','mtmMtm','trix','trixTrix','trixTrma','priceOscillator','bbi','dmiPdi','dmiMdi','dmiAdx','dmiAdxr'}})
            if start<=row['date']<=end and relevant.intersection(row):
                result.append({**identity_row(master,domain),**row})
    if not result:raise ProductUnavailable('No technical field has sufficient verified warm-up')
    return result


def daily_product(masters,domain,start,end,adjusted=False):
    result=[]
    for master in masters:
        rows=adjusted_bars(master,domain,start,end) if adjusted else local_series(master,domain,start,end)
        for raw in rows:
            out={**identity_row(master,domain),'date':raw['trade_date']}
            fields={'previousClosePrice':'pre_close','prevClosePrice':'pre_close','openPrice':'open','highPrice':'high','lowPrice':'low','closePrice':'close'}
            out.update({key:raw[col] for key,col in fields.items() if raw.get(col) is not None})
            # index/A volume is hands, HK daily volume is shares (provider contract).
            if raw.get('vol') is not None:out['volume']=raw['vol']*(1 if domain=='hk' else 100)
            if raw.get('amount') is not None:out['tradingAmountCny']=raw['amount']*1000
            result.append(out)
    return result


def return_product(masters,domain,end):
    start=(date.fromisoformat(end)-timedelta(days=500)).isoformat()
    result=[]
    for master in masters:
        rows=adjusted_bars(master,domain,start,end)
        last=rows[-1];base=date.fromisoformat(last['trade_date']);row=identity_row(master,domain)
        periods=[('1w',0),('1m',1),('3m',3),('6m',6),('1y',12)] if domain=='hk' else [('1d',0),('1w',0),('1m',1),('3m',3),('6m',6),('1y',12)]
        for label,months in periods:
            year,month=divmod(base.year*12+base.month-1-months,12)
            target=base-timedelta(days=7) if label=='1w' else date(year,month+1,min(base.day,monthrange(year,month+1)[1]))
            candidates=rows[:-1] if label=='1d' else [r for r in rows if r['trade_date']<=target.isoformat()]
            if candidates:
                key=('changePct'+label) if domain=='hk' else ('return'+label+'Pct')
                row[key]=(last['close']/candidates[-1]['close']-1)*100
        prior=[r for r in rows if r['trade_date']<base.replace(month=1,day=1).isoformat()]
        if prior and domain!='hk':row['returnYtdPct']=(last['close']/prior[-1]['close']-1)*100
        if len(row)<=2:raise ProductUnavailable('Return baseline unavailable')
        result.append(row)
    return result


def moneyflow(masters,start,end):
    results=[]
    for master in masters:
        for raw in snapshot('stock_moneyflow',master['symbol'],start,end):
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Unexpected moneyflow security')
            day=iso(raw['trade_date'])
            if not start<=day<=end:continue
            row={**identity_row(master,'stock'),'date':day}
            for size,label in [('sm','Small'),('md','Medium'),('lg','Large'),('elg','Xlarge')]:
                for direction,public in [('buy','inflow'),('sell','outflow')]:
                    val=raw.get(f'{direction}_{size}_amount')
                    if val is not None:row[public+label]=number(val)
            if len(row)<=3:raise ProductUnavailable('No verified flow amounts')
            results.append(row)
    return results


def dictionaries(product,start,end,filters):
    if product=='industries':
        native=native_industries(filters)
        if native is not None:return native
    dataset='industry_tree' if product=='industries' else 'concept_tree'
    rows=snapshot(dataset,'*',start,end)
    out=[]
    for raw in rows:
        if product=='industries':
            row=mapped(raw,{'industryCode':'industry_code','industryName':'industry_name','indexCode':'index_code','industryLevel':'level'})
            if row.get('industryLevel','').startswith('L'):row['industryLevel']=row['industryLevel'][1:]
            row['industryType']='INDUS4_CL-申万行业体系'
            if filters.get('industryCode') and row.get('industryCode')!=filters['industryCode']:continue
            if filters.get('industryName') and filters['industryName'] not in row.get('industryName',''):continue
        else:
            row=mapped(raw,{'conceptCode':'ts_code','conceptName':'name'})
            if filters.get('conceptName') and filters['conceptName'] not in row.get('conceptName',''):continue
        if len(row)<2:raise ProductUnavailable('Malformed classification')
        out.append(row)
    return out


def stock_industry(masters,start,end):
    # Resolve each security independently. One missing native role must not
    # invalidate verified native roles belonging to the other batch members.
    out=[];tree=None
    for master in masters:
        native=native_stock_industry([master],end)
        if native is not None:out.extend(native);continue
        from core.current_industry import today
        if end!=today():raise ProductUnavailable('Current producer membership cannot establish historical parent membership')
        rows=snapshot('stock_industry',master['symbol'],start,end)
        eligible=[r for r in rows if r.get('ts_code')==master['symbol'] and not r.get('out_date') and r.get('is_new') in (None,'Y')]
        if len(eligible)!=1:raise ProductUnavailable('Ambiguous/missing current industry membership')
        if tree is None:tree=snapshot('industry_tree','*','2020-01-01',end)
        raw=eligible[0];row=identity_row(master,'stock')
        for n in (1,2,3):
            key=raw.get('l'+str(n)+'_code')
            if key is None:continue
            matches=[node for node in tree if node.get('index_code')==key and node.get('level')=='L'+str(n)]
            if len(matches)!=1:raise ProductUnavailable('Industry index identity must resolve to one exact taxonomy code and level')
            node=matches[0]
            if raw.get('l'+str(n)+'_name') not in (None,node['industry_name']):raise ProductUnavailable('Taxonomy name conflict')
            row['industryCodeSwL'+str(n)]=node['industry_code'];row['industryNameSwL'+str(n)]=node['industry_name']
        if len(row)<=2:raise ProductUnavailable('No verified current classification')
        out.append(row)
    return out


def turnover(masters,start,end):
    from data_mirror._read_source import query_canonical_rows
    out=[];warm=(date.fromisoformat(start)-timedelta(days=800)).isoformat()
    for master in masters:
        records=query_canonical_rows('a_daily_basic',ts_code=master['symbol'],start_date=warm,end_date=end,limit=None,descending=False)
        values=[]
        for raw in records:
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Unexpected turnover role')
            val=number(raw.get('turnover_rate'));values.append(val);day=iso(raw['trade_date'])
            if not start<=day<=end:continue
            if val is None:raise ProductUnavailable('Turnover unavailable')
            row={**identity_row(master,'stock'),'date':day,'turnover':val}
            for label,n in [('10d',10),('1w',5),('2w',10),('4w',20),('13w',65),('26w',130),('52w',260)]:
                if len(values)>=n and None not in values[-n:]:row['turnoverAvg'+label]=sum(values[-n:])/n
            out.append(row)
    return out


TECH_PRODUCTS={'stock_trend','stock_oscillator','stock_pressure','stock_volume','index_trend','index_oscillator','index_pressure','hk_trend','hk_oscillator','hk_pressure'}
PRODUCTS=set(RAW_PRODUCTS)|TECH_PRODUCTS|{'stock_executive_changes','industry_financial_overview','industry_financial_ttm','industry_solvency','screen_trend','screen_pattern','screen_volume','flow_screen','market_distribution','market_limit_list','industry_rotation','industry_members_realtime','stock_realtime_merged','stock_adjustment_events','stock_factor_metrics','stock_signals','stock_performance','stock_limit_status','stock_valuation_factors','stock_core_managers','stock_industry_returns','stock_concepts','stock_margin_target','index_members','hk_income','hk_balance','hk_cashflow','hk_turnover','hk_valuation','entities','stock_realtime','stock_realtime_ext','index_realtime','industry_realtime','industry_daily','industry_valuation','industry_turnover','industry_stats','industry_excess','index_summary','index_master','index_daily','hk_adjusted','index_returns','hk_returns','stock_moneyflow','industries','concepts','stock_industry','stock_turnover'}
PRODUCTS|={'stock_special_notices','stock_unwind_details','stock_unwind_statistics','index_industry_exposure','stock_holding_statistics'}


def query(product, codes=(), start='2020-01-01', end=None, page=1, page_size=100, filters=None):
    end=iso(end or datetime.now(timezone(timedelta(hours=8))).date());start=iso(start);filters=filters or {}
    if product not in PRODUCTS or not 1<=page<=100000 or not 1<=page_size<=500:raise ValueError('Unsupported product or pagination')
    if start>end or ((date.fromisoformat(end)-date.fromisoformat(start)).days>3660 and product not in {'stock_names','stock_managers'}):raise ValueError('Window must be ordered and at most 3660 days')
    if end>datetime.now(timezone(timedelta(hours=8))).date().isoformat():raise ValueError('Future data is not supported')
    domain='index' if product.startswith('index_') else 'hk' if product.startswith('hk_') else 'stock'
    allowed_filters={'screen_trend':{'date','cycleType','signalCodes','matchMode','minTrendScore'},'screen_pattern':{'date','cycleType','patternCodes','statusCodes'},'screen_volume':{'date','cycleType','minVolumePriceScore','priceFeedbacks','signalCodes','matchMode'},'flow_screen':{'date','signalCodes','minAmount','maxAmount','matchMode'},'stock_signals':{'date','signalCodes','signalMatchMode'},'market_limit_list':{'limitFlag'},'stock_managers':{'positionStatus'},'stock_core_managers':{'positionStatus'},'industries':{'industryCode','industryName'},'concepts':{'conceptName'},'entities':{'input'},'industry_members_realtime':{'sortColumn','order'},'industry_realtime':{'sortColumn','order','industryLevel'},'stock_realtime_ext':{'sortColumn','order'}}.get(product,set())
    if product=='index_industry_exposure':allowed_filters={'queryDate','industryLevel','minIndustryWeight'}
    if set(filters)-allowed_filters:raise ValueError('Unsupported filters')
    validate_product_filters(product,filters)
    if 'positionStatus' in filters and filters['positionStatus'] not in {'0','1'}:raise ValueError('Unsupported manager status')
    global_product=product in {'industry_financial_overview','industry_financial_ttm','industry_solvency','screen_trend','screen_pattern','screen_volume','flow_screen','market_distribution','market_limit_list','market_margin','industries','concepts','entities'}
    industry_product_query=product.startswith('industry_')
    if industry_product_query:
        if not codes or len(codes)>20:raise ValueError('Provide one to twenty industry codes')
        masters=[]
    elif global_product:
        if codes:raise ValueError('This product has no security filter')
        masters=[]
    elif product=='index_members':
        if not codes or len(codes)>20:raise ValueError('Provide one to twenty SW index codes')
        masters=[]
        for code in codes:
            category=industry_master(code,end)
            if code not in {category['symbol'],category['symbol'].split('.')[0]}:raise ValueError('Only SW2021 index codes supported')
            masters.append(category)
    else:
        if not codes or len(codes)>20:raise ValueError('Provide one to twenty product codes')
        masters=[resolve(code,domain) for code in codes]
        if len({x['symbol'] for x in masters})!=len(masters):raise ValueError('Duplicate resolved roles')
    try:
        if product=='stock_holding_statistics':items=holding_statistics(masters,start,end)
        elif product=='index_industry_exposure':items=index_exposure(masters,iso(filters['queryDate']),filters)
        elif product.startswith('stock_unwind_'):
            from core.open_market_unwind import query as unwind_query
            items=unwind_query(product,masters,start,end)
        elif product=='stock_special_notices':items=special_notices(masters,start,end)
        elif product in {'industry_financial_overview','industry_financial_ttm','industry_solvency'}:items=industry_finance(product,codes,start,end)
        elif product.startswith('screen_'):
            from core.open_market_screening import query as screen_query
            items=screen_query(product,iso(filters.get('date') or current_exchange_clock()[1]),filters)
        elif product=='flow_screen':items=flow_screen(iso(filters.get('date') or current_exchange_clock()[1]),filters)
        elif product=='market_distribution':items=market_overview(end)
        elif product=='market_limit_list':items=market_limits(start,end,filters.get('limitFlag'))
        elif product=='stock_adjustment_events':items=adjustment_events(masters,start,end)
        elif product=='stock_executive_changes':items=executive_changes(masters,start,end)
        elif product in {'stock_factor_metrics','stock_signals'}:items=derived_factors(product,masters,start,end,filters)
        elif product=='stock_margin_target':items=margin_targets(masters,start,end)
        elif product in {'hk_income','hk_balance','hk_cashflow'}:items=hk_statement(product,masters,start,end)
        elif product=='industry_rotation':items=industry_rotation(codes,start,end)
        elif product=='industry_members_realtime':return industry_member_quotes(codes[0],end,page,page_size,filters)
        elif product=='stock_realtime_merged':items=merged_quote(masters,end)
        elif product=='entities':items=entity_recognition(filters.get('input'))
        elif product=='industry_realtime':items=realtime_product(product,[industry_master(code,end) for code in codes])
        elif product in {'stock_realtime','stock_realtime_ext','index_realtime'}:items=realtime_product(product,masters)
        elif industry_product_query:items=industry_product(product,codes,start,end)
        elif product=='index_summary':items=index_summary(masters,end)
        elif product=='index_master':items=index_master_product(masters,start,end)
        elif product=='index_members':items=index_members(masters,start,end)
        elif product=='stock_concepts':items=stock_concepts(masters,end)
        elif product=='stock_core_managers':items=core_managers(masters,start,end)
        elif product=='stock_valuation_factors':items=valuation_factors(masters,start,end)
        elif product in {'industry_financial_overview','industry_financial_ttm','industry_solvency','screen_trend','screen_pattern','screen_volume','flow_screen','market_distribution','market_limit_list','industry_rotation','industry_members_realtime','stock_realtime_merged','stock_adjustment_events','stock_factor_metrics','stock_signals','stock_performance','stock_limit_status'}:items=performance(masters,start,end,limits=product=='stock_limit_status')
        elif product=='stock_industry_returns':items=stock_industry_returns(masters,end)
        elif product in {'hk_turnover','hk_valuation'}:items=hk_metrics(product,masters,end)
        elif product in RAW_PRODUCTS:items=raw_product(product,masters,start,end)
        elif product in TECH_PRODUCTS:items=technical_product(product,masters,domain,start,end)
        elif product=='index_daily':items=daily_product(masters,domain,start,end)
        elif product=='hk_adjusted':items=daily_product(masters,domain,start,end,True)
        elif product in {'index_returns','hk_returns'}:items=return_product(masters,domain,end)
        elif product=='stock_moneyflow':items=moneyflow(masters,start,end)
        elif product in {'industries','concepts'}:items=dictionaries(product,start,end,filters)
        elif product=='stock_industry':items=stock_industry(masters,start,end)
        elif product=='stock_turnover':items=turnover(masters,start,end)
        else:raise ValueError('Unsupported product')
        # Fixed exact filters, never arbitrary SQL/column names.
        if filters.get('positionStatus') is not None:
            state=filters['positionStatus']
            if state not in {'0','1'}:raise ValueError('Candidate manager status is not present in source')
            items=[r for r in items if ('0' if (r.get('endDate') or r.get('currentTermEnd')) and (r.get('endDate') or r.get('currentTermEnd'))<end else '1')==state]
        if product=='industry_realtime':
            if filters.get('industryLevel') is not None:
                if filters['industryLevel'] not in (1,2,3):raise ValueError('Invalid industry level')
                levels={industry_master(code,end)['code']:industry_master(code,end)['level'] for code in codes}
                items=[row for row in items if levels[row['industryCode']]==filters['industryLevel']]
            column=filters.get('sortColumn','industryCode');order=filters.get('order','asc')
            if column not in {'industryCode','changeRatio','price'} or order not in {'asc','desc'}:raise ValueError('Unsupported ordering')
            items.sort(key=lambda row:(row.get(column),row['industryCode']),reverse=order=='desc')
        else:items.sort(key=lambda r:tuple(str(r.get(k,'')) for k in ('date','publishDate','announceDate','changeDate','startDate','stockCode','indexCode','industryCode','conceptCode'))+(json.dumps(r,sort_keys=True,ensure_ascii=False),))
        total=len(items);offset=(page-1)*page_size
        return {'source':'open_market_products','product':product,'methodology':'platform-recovery-breakout20-v1' if product.startswith('stock_unwind_') else TECH_VERSION if product in TECH_PRODUCTS or product=='stock_signals' else 'platform-daily-screen-v1' if product.startswith('screen_') else 'platform-industry-rotation-v1' if product=='industry_rotation' else 'platform-factor-v1' if product=='stock_factor_metrics' else 'industry-annual-complete-mean-v1' if product in {'industry_financial_overview','industry_financial_ttm','industry_solvency'} else 'audited-provider-facts-v1',
                'items':items[offset:offset+page_size],'total':total,'page':page,'page_size':page_size}
    except ProductUnavailable:
        raise
    except (ValueError,TypeError,KeyError) as exc:
        raise ProductContractError("Stored market product violates its contract") from exc



def industry_master(code,end):
    rows=[];has_snapshot_table=False
    conn=get_connection()
    try:
        cur=conn.cursor()
        cur.execute("SELECT COUNT(*) AS n FROM open_market_snapshot WHERE dataset='industry_tree'")
        has_snapshot_table=int((dict(cur.fetchone() or {})).get('n') or 0)>0
    except Exception as exc:
        if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
    finally:conn.close()
    if has_snapshot_table:
        rows=snapshot('industry_tree','*','2020-01-01',end)
        matches=[row for row in rows if code in {row.get('industry_code'),row.get('index_code')}]
    else:
        matches=[]
        conn=get_connection()
        try:
            from core.current_industry import CurrentIndustry,IndustryUnavailable
            try:
                nodes=list(CurrentIndustry(conn).dictionary().values())
                for node in nodes:
                    if code in {str(node.get('code')),str(node.get('index_code'))}:
                        matches.append({'industry_code':str(node['code']),'industry_name':node['name'],'index_code':node['index_code'],'level':f"L{node['level']}"})
            except IndustryUnavailable:
                pass
            if not matches:
                cur=conn.cursor()
                cur.execute(
                    "SELECT c.code AS industry_code, c.name AS industry_name, c.level, i.symbol AS index_code "
                    "FROM core_industry_classification c "
                    "JOIN core_instruments i ON i.name=c.name AND i.asset_type='SW_INDEX' AND i.is_index=1 AND i.governance_flag='active' "
                    "WHERE c.standard IN ('SW2021','SW') AND (c.code=%s OR i.symbol=%s OR i.code=%s) ORDER BY c.standard DESC LIMIT 2",
                    (code,code,code.split('.')[0]),
                )
                seen_ind=set()
                for item in cur.fetchall():
                    d=dict(item)
                    lvl=d.get('level')
                    d['level']=f"L{lvl}" if str(lvl) in {'1','2','3'} else str(lvl)
                    key_ind=(d['industry_code'],d['industry_name'],d['index_code'],d['level'])
                    if key_ind not in seen_ind:
                        seen_ind.add(key_ind)
                        matches.append(d)
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
            raise ProductUnavailable('No complete source snapshot') from exc
        finally:conn.close()
        if not matches:
            raise ProductUnavailable('No complete source snapshot')
    if len(matches)!=1:raise ValueError('Industry must resolve to one SW2021 category')
    row=matches[0]
    if not row.get('index_code') or str(row.get('level')) not in {'L1','L2','L3'}:
        raise ProductUnavailable('Unverified industry hierarchy')
    return {'symbol':row['index_code'],'code':row['industry_code'],'name':row['industry_name'],'level':int(row['level'][1])}


def industry_bars(master,start,end):
    from data_mirror._read_source import query_canonical_rows,query_mirror_rows
    rows=[]
    try:
        rows=query_canonical_rows('sw_sector_daily',ts_code=master['symbol'],start_date=start,end_date=end,limit=None,descending=False)
    except Exception as exc:
        if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
    if not rows:
        try:
            rows=query_mirror_rows('sw_sector_daily',ts_code=master['symbol'],start_date=start,end_date=end,limit=None,descending=False)
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
    if not rows:
        rows=snapshot('industry_daily',master['symbol'],start,end)
    out={}
    for raw in rows:
        day=iso(raw['trade_date'])
        if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different industry index')
        if not start<=day<=end:continue
        if day in out:raise ProductUnavailable('Duplicate industry observation')
        out[day]={**raw,'trade_date':day,**{k:number(raw.get(k)) for k in ('open','high','low','close','vol','amount','pe','pb')}}
    if not out:raise ProductUnavailable('No industry observations')
    return [out[key] for key in sorted(out)]


def member_rows(master,start,end):
    try:
        rows=snapshot('industry_members',master['symbol'],start,end)
    except ProductUnavailable:
        rows=[]
        conn=get_connection()
        try:
            cur=conn.cursor()
            cur.execute(
                "SELECT i.symbol AS ts_code, m.effective_date AS in_date, m.expire_date AS out_date "
                "FROM core_instrument_industry_map m "
                "JOIN core_industry_classification c ON c.id=m.industry_id "
                "JOIN core_instruments i ON i.id=m.instrument_id "
                "WHERE c.code=%s AND m.level=%s AND i.instrument_type='equity' "
                "AND i.governance_flag='active' AND i.is_index=0 AND i.market IN ('SH','SZ','BJ') AND i.currency='CNY' "
                "ORDER BY i.symbol LIMIT 2001",
                (master['code'],master['level']),
            )
            for item in cur.fetchall():
                d=dict(item)
                rows.append({'ts_code':d['ts_code'],'l'+str(master['level'])+'_code':master['symbol'],'in_date':d['in_date'],'out_date':d['out_date']})
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
        finally:conn.close()
        if not rows:raise
    selected=[]
    for raw in rows:
        if raw.get('l'+str(master['level'])+'_code')!=master['symbol']:
            raise ProductUnavailable('Different industry member scope')
        if not raw.get('ts_code') or not raw.get('in_date'):raise ProductUnavailable('Membership effective dates missing')
        selected.append({**raw,'in_date':iso(raw['in_date']),'out_date':iso(raw['out_date']) if raw.get('out_date') else None})
    return selected


def industry_metrics(master,start,end):
    if (date.fromisoformat(end)-date.fromisoformat(start)).days>93:
        raise ValueError('Industry aggregation window is bounded to94 calendar days')
    warm=(date.fromisoformat(start)-timedelta(days=30)).isoformat()
    members=member_rows(master,warm,end);symbols=sorted({row['ts_code'] for row in members})
    if not symbols or len(symbols)>2000:raise ProductUnavailable('Industry member universe unavailable')
    conn=get_connection()
    try:
        cur=conn.cursor();placeholders=','.join(['%s']*len(symbols))
        cur.execute('SELECT ci.symbol,b.trade_date,b.pe_ttm,b.pb,b.ps_ttm,b.turnover_rate,b.float_share '
                    'FROM market_daily_basic b JOIN core_instruments ci ON ci.id=b.instrument_id '
                    'WHERE ci.symbol IN ('+placeholders+') AND ci.instrument_type=%s AND ci.governance_flag=%s '
                    'AND ci.is_index=0 AND b.trade_date>=%s AND b.trade_date<=%s ORDER BY b.trade_date,ci.symbol LIMIT 200001',
                    (*symbols,'equity','active',warm,end))
        records=[dict(row) for row in cur.fetchall()]
    finally:conn.close()
    if len(records)>200000:raise ProductUnavailable('Industry aggregation exceeds bound')
    by_day={}
    for raw in records:
        day=iso(raw['trade_date']);by_day.setdefault(day,{})[raw['symbol']]=raw
    results=[];turnovers=[]
    for day in sorted(by_day):
        universe={r['ts_code'] for r in members if r['in_date']<=day and (r['out_date'] is None or r['out_date']>=day)}
        found=by_day[day]
        if not universe:continue
        if universe-set(found):raise ProductUnavailable('Industry component metric coverage incomplete')
        row={'industryCode':master['code'],'industryName':master['name'],'date':day}
        for target,col in [('peAvg','pe_ttm'),('pbAvg','pb'),('psAvg','ps_ttm')]:
            values=[number(found[s].get(col)) for s in universe]
            valid=[v for v in values if v is not None and v>0]
            if valid:row[target]=sum(valid)/len(valid)
        denominators=[number(found[s].get('float_share')) for s in universe]
        rates=[number(found[s].get('turnover_rate')) for s in universe]
        if all(v is not None and v>0 for v in denominators) and None not in rates:
            row['turnover']=sum(a*b for a,b in zip(denominators,rates))/sum(denominators)
            turnovers.append(row['turnover'])
            if len(turnovers)>=10:row['turnoverAvg10d']=sum(turnovers[-10:])/10
        else:turnovers=[]
        if day>=start:results.append(row)
    return results


def industry_product(product,codes,start,end):
    result=[]
    for code in codes:
        master=industry_master(code,end)
        if product in {'industry_valuation','industry_turnover'}:
            result.extend(industry_metrics(master,start,end));continue
        warm=(date.fromisoformat(end)-timedelta(days=2000)).isoformat() if product in {'industry_stats','industry_excess'} else start
        bars=industry_bars(master,warm,end)
        if product=='industry_daily':
            for raw in bars:
                row={'date':raw['trade_date'],'industryCode':master['code'],'industryName':master['name']}
                if raw.get('change') is not None:row['previousClosePrice']=raw['close']-number(raw['change'])
                for target,col in [('openPrice','open'),('highPrice','high'),('lowPrice','low'),('closePrice','close')]:
                    if raw.get(col) is not None:row[target]=raw[col]
                result.append(row)
        elif product=='industry_stats':
            last=bars[-1];row={'industryCode':master['code'],'industryName':master['name']}
            for label,n in [('1d',1),('1w',5),('1m',21),('3m',63),('6m',126),('1y',252),('3y',756)]:
                if len(bars)>n:row['return'+label]=(last['close']/bars[-n-1]['close']-1)*100
            if len(row)<=2:raise ProductUnavailable('Industry return baseline unavailable')
            result.append(row)
        elif product=='industry_excess':
            benchmark=resolve('000300.SH','index');base=local_series(benchmark,'index',warm,end)
            aligned={r['trade_date']:r for r in base};common=[r for r in bars if r['trade_date'] in aligned]
            for j,raw in enumerate(common):
                if not start<=raw['trade_date']<=end:continue
                row={'industryCode':master['code'],'industryName':master['name'],'publishDate':raw['trade_date']}
                for label,n in [('1d',1),('2d',2),('3d',3),('4d',4),('1w',5),('2w',10),('3w',15),('1m',21),('2m',42),('3m',63),('6m',126),('1y',252),('3y',756),('5y',1260)]:
                    if j>=n:
                        earlier=common[j-n];own=(raw['close']/earlier['close']-1)*100
                        benchmark_return=(aligned[raw['trade_date']]['close']/aligned[earlier['trade_date']]['close']-1)*100
                        row['return'+label]=own;row['excessHs300'+label]=own-benchmark_return
                if len(row)>3:result.append(row)
    return result


def index_summary(masters,end):
    from statistics import stdev,mean
    import math
    result=[];start=(date.fromisoformat(end)-timedelta(days=1600)).isoformat()
    for master in masters:
        bars=local_series(master,'index',start,end);row=identity_row(master,'index');row['date']=bars[-1]['trade_date']
        if len(bars)>=252:row.update(high52Week=max(b['high'] for b in bars[-252:]),low52Week=min(b['low'] for b in bars[-252:]))
        returns=[bars[j]['close']/bars[j-1]['close']-1 for j in range(1,len(bars))]
        for label,n in [('1M',21),('3M',63),('6M',126),('1Y',252),('3Y',756)]:
            if len(returns)<n:continue
            sample=returns[-n:];vol=stdev(sample)*math.sqrt(252)
            names={'1M':('sharpeRatio1M','latest1MAnnualVolatility','recent1MAnnualizedYield'),
                   '3M':('sharpeRatio3M','last3MAnnualVolatility','latest3MAnnualYield'),
                   '6M':('sharpeRatio6M','last6MAnnualVolatility','latest6MAnnualizedYield'),
                   '1Y':('sharpeRatio1Y','annualVolatility1Y','latest1YAnnualYield'),
                   '3Y':('sharpeRatio3Y','last3YAnnualVolatility','last3YAnnualizedYield')}[label]
            row[names[1]]=vol*100
            yield_val=((bars[-1]['close']/bars[-n-1]['close'])**(252/n)-1)*100
            row[names[2]]=str(yield_val) if names[2]=='latest6MAnnualizedYield' else yield_val
            if vol>0:row[names[0]]=mean(sample)*252/vol
        for name,n in [('oneDayReturn',1),('weeklyReturn',5),('oneMRETURNPct',21),('threeMonthReturn',63),('halfYearReturn',126),('oneYearReturn',252),('return3Y',756)]:
            if len(bars)>n:row[name]=(bars[-1]['close']/bars[-n-1]['close']-1)*100
        prior=[b for b in bars if b['trade_date']<bars[-1]['trade_date'][:4]+'-01-01']
        if prior:row['ytdReturn']=(bars[-1]['close']/prior[-1]['close']-1)*100
        if len(row)<=3:raise ProductUnavailable('Insufficient index history')
        result.append(row)
    return result


def entity_recognition(text):
    if not isinstance(text,str) or not text.strip() or len(text)>2000:raise ValueError('Input must be1..2000 characters')
    conn=get_connection()
    try:
        rows=conn.execute("SELECT code,name,symbol FROM core_instruments WHERE governance_flag=%s AND instrument_type=%s AND is_index=0 AND currency=%s AND market IN ('SH','SZ','BJ') ORDER BY symbol LIMIT 10001",('active','equity','CNY')).fetchall()
    finally:conn.close()
    if len(rows)>10000:raise ProductUnavailable('Entity dictionary exceeds reviewed bound')
    tokens=set(re.findall(r'(?<![0-9])[0-9]{6}(?![0-9])',text));entities=[]
    for raw in rows:
        if raw['code'] in tokens or raw['name'] and raw['name'] in text:
            entities.append({'code':raw['code'],'name':raw['name'],'type':'stock','source':'value','level':0,
                             'reason':'参数中股票代码精确匹配' if raw['code'] in tokens else '参数中股票简称文字匹配','correlation':'1.0'})
    if len(entities)>20:raise ValueError('Too many explicit stock entities')
    output={'type':'stock','source':'value','entities':entities}
    if len(entities)==1:output.update({**entities[0],'correlation':1.0})
    return [output]


def current_exchange_clock():
    current=datetime.now(timezone(timedelta(hours=8)));day=current.date().isoformat()
    conn=get_connection()
    try:
        cur=conn.cursor();cur.execute("SELECT trade_date,is_trade_day FROM core_trade_calendar WHERE market=%s AND trade_date<=%s ORDER BY trade_date DESC LIMIT 32",('SH',day))
        rows=[dict(r) for r in cur.fetchall()]
    finally:conn.close()
    today_row=next((r for r in rows if iso(r['trade_date'])==day),None)
    minute=current.hour*60+current.minute
    opened=[iso(r['trade_date']) for r in rows if str(r['is_trade_day']) in {'1','True'} and (iso(r['trade_date'])<day or minute>=570)]
    if today_row is None or not opened:raise ProductUnavailable('Exchange calendar coverage unavailable')
    minute=current.hour*60+current.minute
    intraday=str(today_row['is_trade_day']) in {'1','True'} and (570<=minute<=690 or 780<=minute<=900)
    return current,max(opened),intraday


def latest_snapshot(dataset,subject):
    conn=get_connection()
    try:
        cur=conn.cursor();cur.execute('SELECT start_date,end_date FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',(dataset,subject))
        header=cur.fetchone()
    finally:conn.close()
    if not header:raise ProductUnavailable('No realtime collection')
    return snapshot(dataset,subject,header['start_date'],header['end_date'])


def realtime_value(product,master,raw,current,last_session,intraday,*,max_age=180,check_age=True):
    if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different realtime role')
    observed=str(raw.get('trade_time') or '')
    try:
        stamp=datetime.fromisoformat(observed.replace('Z','+00:00'))
        if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone(timedelta(hours=8)))
    except ValueError as exc:raise ProductUnavailable('Realtime timestamp unavailable') from exc
    if stamp>current+timedelta(seconds=5) or (check_age and stamp.date().isoformat() not in {last_session,current.date().isoformat()}):raise ProductUnavailable('Realtime session mismatch')
    if check_age and intraday and (current-stamp).total_seconds()>max_age:raise ProductUnavailable('Realtime snapshot is stale')
    close,previous=number(raw.get('close')),number(raw.get('pre_close'))
    if (close is None or close<=0) and previous is not None and previous>0 and (not intraday or not number(raw.get('vol'))):
        close=previous
    if close is None or previous is None or min(close,previous)<=0:raise ProductUnavailable('Realtime price missing')
    if product=='industry_realtime':
        row={'industryCode':master['code'],'industryName':master['name'],'price':close,'changeRatio':close/previous-1,'dataTime':observed}
        if raw.get('vol') is not None:row['volume']=int(number(raw['vol'])) if number(raw['vol'])==int(number(raw['vol'])) else number(raw['vol'])
    else:
        is_index=product=='index_realtime';code='indexCode' if is_index else 'stockCode'
        row={code:master['code'],'industryName' if is_index else 'stockName':master['name'],
             'currentPrice':close,'closePriceYDay':previous,'changeRatio':close/previous-1,'dataTime':observed}
        for public,private in [('openPrice','open'),('highPrice','high'),('lowPrice','low'),('dealMoney','amount')]:
            if raw.get(private) is not None:
                val=number(raw[private])
                row[public]=str(val) if is_index and public=='dealMoney' else val
        # rt_idx_k volume is not documented consistently with the reference
        # shares field. Do not publish an unverified 100x unit conversion.
        if raw.get('vol') is not None and not is_index:
            value=number(raw['vol'])
            if value<0 or value!=int(value):raise ProductUnavailable('Invalid share quantity')
            row['dealStockAmount']=value/100 if product=='stock_realtime_ext' else int(value)
        if not is_index:row['marketType']=master['market'].lower()
    return row


def realtime_product(product,masters):
    current,last_session,intraday=current_exchange_clock();out=[]
    for master in masters:
        dataset='rt_industry' if product=='industry_realtime' else 'rt_index' if product=='index_realtime' else 'rt_stock'
        from core.open_market_realtime import latest_quotes
        raw=latest_quotes(dataset,[master['symbol']])[master['symbol']]
        out.append(realtime_value(product,master,raw,current,last_session,intraday,check_age=False))
    return out

NATIVE_TABLES={
 'stock_block':('flow_block_trade','ts_code','trade_date'),
 'stock_holders':('fundamental_shareholder_count','instrument_id','report_date'),
 'stock_float_holders':('fundamental_top_flow_holder','instrument_id','report_date'),
 'stock_dividend':('fina_dividend','ts_code','ann_date'),
 'stock_repurchase':('fina_repurchase','ts_code','ann_date'),
}


def native_product(product,masters,start,end):
    """Reuse verified existing stores, preserving their real identity conventions.

    In particular flow_block_trade.instrument_id is historically int(stockcode),
    not core_instruments.id. The indexed ts_code and raw identity are decisive.
    """
    if product not in NATIVE_TABLES:return None
    table,identity,day=NATIVE_TABLES[product];result=[];has_scope=False
    conn=get_connection()
    try:
        cur=conn.cursor()
        for master in masters:
            if identity=='instrument_id':
                cur.execute('SELECT id FROM core_instruments WHERE symbol=%s AND governance_flag=%s',(master['symbol'],'active'))
                match=cur.fetchone()
                if not match:raise ProductUnavailable('Native identity missing')
                key=match['id']
            else:key=master['symbol']
            cur.execute('SELECT 1 AS present FROM '+table+' WHERE '+identity+'=%s LIMIT 1',(key,))
            if not cur.fetchone():return None
            has_scope=True
            cur.execute('SELECT * FROM '+table+' WHERE '+identity+'=%s AND '+day+'>=%s AND '+day+'<=%s ORDER BY '+day+' LIMIT 20001',(key,start,end))
            records=[dict(r) for r in cur.fetchall()]
            if len(records)>20000:raise ProductUnavailable('Native product range exceeds bound')
            for raw in records:
                base=identity_row(master,'stock')
                if product=='stock_holders':
                    row=mapped(raw,{'publishDate':'public_date','endDate':'report_date','holderCount':('holder',1)})
                elif product=='stock_float_holders':
                    row=mapped(raw,{'announceDate':'public_date','endDate':'report_date','shareholderName':'holder_name','holdingShares':('hold_num',1),'holdingRatio':('hold_ratio',1),'shareholderRank':('rank',1)})
                else:
                    payload=json.loads(raw['raw_json']) if raw.get('raw_json') else dict(raw)
                    if not isinstance(payload,dict):
                        raise ProductUnavailable('Native raw security identity is unverified')
                    if payload.get('ts_code') is None:
                        payload['ts_code']=master['symbol']
                    if payload.get('ts_code')!=master['symbol']:
                        raise ProductUnavailable('Native raw security identity is unverified')
                    if product=='stock_block' and raw.get('source') not in {None,'','tushare'}:raise ProductUnavailable('Block trade source units unverified')
                    row=mapped(payload,RAW_PRODUCTS[product][1])
                    if product=='stock_block':row['currencyCode']='CNY'
                if not row:raise ProductUnavailable('No native facts')
                result.append({**base,**row})
        return result if has_scope else None
    except Exception as exc:
        # A new deployment can legitimately omit a legacy store; this does not
        # invoke any network fallback and still requires a completed snapshot.
        msg=str(exc).lower()
        if any(k in msg for k in ('no such table',"doesn't exist",'no such column','unknown column')):return None
        raise
    finally:conn.close()


def native_stock_industry(masters,end):
    from core.current_industry import CurrentIndustry,IndustryUnavailable,missing
    conn=get_connection();out=[]
    try:
        resolver=CurrentIndustry(conn)
        for master in masters:
            rows=resolver.levels(master['symbol'],end)
            if not rows:return None
            row=identity_row(master,'stock')
            for raw in rows:
                row['industryCodeSwL'+str(raw['level'])]=raw['code'];row['industryNameSwL'+str(raw['level'])]=raw['name']
            out.append(row)
        return out
    except IndustryUnavailable as exc:raise ProductUnavailable(str(exc)) from exc
    except Exception as exc:
        if missing(exc):return None
        raise
    finally:conn.close()


def native_industries(filters):
    from core.current_industry import CurrentIndustry,IndustryUnavailable,missing
    conn=get_connection()
    try:
        where='standard=%s';args=['SW']
        if filters.get('industryCode'):where+=' AND code=%s';args.append(filters['industryCode'])
        if filters.get('industryName'):where+=" AND name LIKE %s ESCAPE '!'";args.append('%'+filters['industryName'].replace('!','!!').replace('%','!%').replace('_','!_')+'%')
        rows=conn.execute('SELECT code,name,level FROM core_industry_classification WHERE '+where+' ORDER BY level,code LIMIT 2001',tuple(args)).fetchall()
        if len(rows)>2000:raise ProductUnavailable('Industry dictionary exceeds bound')
        if not rows:
            count=conn.execute("SELECT COUNT(*) AS n FROM core_industry_classification WHERE standard='SW2021'").fetchone()['n']
            if not count:return None
            rows=list(CurrentIndustry(conn).dictionary().values())
            if filters.get('industryCode'):rows=[r for r in rows if r['code']==filters['industryCode']]
            if filters.get('industryName'):rows=[r for r in rows if filters['industryName'] in r['name']]
        return [{'industryCode':r['code'],'industryName':r['name'],'industryLevel':str(r['level']),'industryType':'INDUS4_CL-申万行业体系'} for r in rows]
    except IndustryUnavailable as exc:raise ProductUnavailable(str(exc)) from exc
    except Exception as exc:
        if missing(exc):return None
        raise
    finally:conn.close()


# Existing native dashboard's reviewed broad-index universe, not inferred from
# stock-looking codes. These are roles; actual price/valuation still needs facts.
KNOWN_INDEX_ROLES={
 '000001.SH':('上证指数','SH'),'399001.SZ':('深证成指','SZ'),
 '399006.SZ':('创业板指','SZ'),'000688.SH':('科创50','SH'),
 '000300.SH':('沪深300','SH'),'000905.SH':('中证500','SH'),
 '000852.SH':('中证1000','SH'),'000016.SH':('上证50','SH'),
}


def index_master_product(masters,start,end):
    out=[]
    for master in masters:
        row={'indexCode':master['code'],'indexName':master['name'],'exchangeCode':master['market'],'currencyCode':'CNY'}
        try:
            records=snapshot('index_master',master['symbol'],start,end)
        except Exception as exc:
            if isinstance(exc,ProductUnavailable) or 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():records=[]
            else:raise
        if len(records)>1:raise ProductUnavailable('Ambiguous index master')
        for raw in records:
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different index master')
            row.update(mapped(raw,{'indexNameFull':'fullname','publisherName':'publisher','baseDate':'base_date','basePoint':('base_point',1),'launchDate':'list_date','weightingMethod':'weight_rule','indexDescription':'desc'}))
        out.append(row)
    return out


def native_index_valuation(masters,start,end):
    out=[];conn=get_connection();has_scope=False
    try:
        cur=conn.cursor()
        for master in masters:
            cur.execute('SELECT 1 AS present FROM index_valuation_daily WHERE ts_code=%s LIMIT 1',(master['symbol'],))
            if not cur.fetchone():return None
            has_scope=True
            cur.execute('SELECT ts_code,trade_date,pe_ttm,pb,total_mv,turnover_rate FROM index_valuation_daily WHERE ts_code=%s AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date LIMIT 10001',(master['symbol'],start,end))
            rows=[dict(r) for r in cur.fetchall()]
            if len(rows)>10000:raise ProductUnavailable('Index valuation range exceeds bound')
            for raw in rows:
                if raw['ts_code']!=master['symbol']:raise ProductUnavailable('Index valuation identity mismatch')
                out.append({**identity_row(master,'index'),**mapped(raw,RAW_PRODUCTS['index_valuation'][1])})
        return out if has_scope else None
    except Exception as exc:
        if 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():return None
        raise
    finally:conn.close()


def core_managers(masters,start,end):
    result=[]
    for row in raw_product('stock_managers',masters,start,end):
        title=row.get('positionTitle')
        if title not in {'董事长','总经理','总裁'}:continue
        category=1 if title=='董事长' else 10
        output={'stockCode':row['stockCode'],'stockName':row['stockName'],'personName':row.get('managerName'),
                'positionName':title,'positionCode':category,'currentTermStart':row.get('startDate'),
                'currentTermEnd':row.get('endDate'),'positionStatus':2 if row.get('endDate') and row['endDate']<end else 1}
        result.append({k:v for k,v in output.items() if v is not None})
    return result


def performance(masters,start,end,*,limits=False):
    output=[];warm=(date.fromisoformat(start)-timedelta(days=500)).isoformat()
    for master in masters:
        bars=local_series(master,'stock',warm,end);last_sign=None;days=0;known=False
        by_day={}
        if limits:
            for raw in snapshot('stock_limits',master['symbol'],warm,end):
                if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different limit role')
                day=iso(raw['trade_date'])
                if day in by_day:raise ProductUnavailable('Duplicate limit observation')
                by_day[day]=raw
        for raw in bars:
            day=raw['trade_date'];close=raw['close'];previous=raw.get('pre_close');row={**identity_row(master,'stock'),'date':day}
            if limits:
                observed=by_day.get(day)
                if not observed:raise ProductUnavailable('Limit-price window incomplete')
                up,down=number(observed.get('up_limit')),number(observed.get('down_limit'))
                if up is None or down is None:raise ProductUnavailable('Limit-price observation missing')
                sign=1 if abs(close-up)<1e-6 else -1 if abs(close-down)<1e-6 else 0
                row['limitFlag']=sign
                if previous is not None:row['prevClosePriceAdj']=previous # Original label says raw previous close.
            else:
                if previous is None:continue
                sign=1 if close>previous else -1 if close<previous else 0
                if sign:row['changeStatus']=1 if sign>0 else 0
            if sign!=last_sign:
                known=last_sign is not None
                days=1 if sign else 0
            elif sign:days+=1
            else:days=0;known=True
            if known:
                if limits:
                    row['keepLimitUpDays']=days if sign==1 else 0
                    row['keepLimitDownDays']=days if sign==-1 else 0
                else:row['consecutiveChangeDays']=days
            last_sign=sign
            if start<=day<=end and len(row)>3:output.append(row)
    return output


def stock_industry_returns(masters,end):
    output=return_product(masters,'stock',end)
    for master,row in zip(masters,output):
        classified=stock_industry([master],'2020-01-01',end)
        if len(classified)!=1:raise ProductUnavailable('SW classification unavailable')
        code=classified[0].get('industryCodeSwL1');name=classified[0].get('industryNameSwL1')
        if code:row.update(industryL1Code=code,industryL1Name=name)
        # Index returns require an explicit source index_code/classification
        # bridge, never a guessed code or equal-name join.
        if code:
            try:
                industry=industry_master(code,end);data=industry_bars(industry,(date.fromisoformat(end)-timedelta(days=500)).isoformat(),end)
            except Exception as exc:
                if isinstance(exc,ProductUnavailable) or 'no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower():continue
                raise
            last=data[-1];base=date.fromisoformat(last['trade_date'])
            for label,delta in [('1d',1),('1w',7),('1m',30),('3m',91),('6m',182),('1y',365)]:
                candidates=data[:-1] if label=='1d' else [r for r in data if r['trade_date']<=(base-timedelta(days=delta)).isoformat()]
                if candidates:row['industryL1Return'+label+'Pct']=(last['close']/candidates[-1]['close']-1)*100
            prior=[r for r in data if r['trade_date']<base.replace(month=1,day=1).isoformat()]
            if prior:row['industryL1ReturnYtdPct']=(last['close']/prior[-1]['close']-1)*100
    return output


def hk_metrics(product,masters,end):
    output=[];warm=(date.fromisoformat(end)-timedelta(days=220)).isoformat()
    for master in masters:
        rows=snapshot('hk_metrics',master['symbol'],warm,end);by_day={}
        for raw in rows:
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different HK metrics role')
            day=iso(raw['trade_date'])
            if not warm<=day<=end:continue
            if day in by_day:raise ProductUnavailable('Duplicate HK metrics observation')
            by_day[day]=raw
        if not by_day:raise ProductUnavailable('No HK metrics')
        rows=[by_day[day] for day in sorted(by_day)];last=rows[-1];row=identity_row(master,'hk')
        if product=='hk_turnover':
            row['date']=iso(last['trade_date'])
            rates=[number(r.get('turnover_ratio')) for r in rows]
            # Provider sample arithmetic attests percentage points and total
            # capital denominator; periods are cumulative actual-day turnover.
            if rates[-1] is not None:row['turnover']=rates[-1]
            for label,n in [('1w',5),('1m',21),('3m',63),('6m',126)]:
                if len(rates)>=n and all(value is not None for value in rates[-n:]):row['turnover'+label]=sum(rates[-n:])
        else:
            for public,private in [('sharesTotal','total_share'),('sharesFloat','free_share'),('marketCap','total_mv'),('marketCapFloat','free_mv')]:
                value=number(last.get(private))
                if value is not None:row[public]=value
        if len(row)<=2:raise ProductUnavailable('No verified HK metrics fields')
        output.append(row)
    return output


def valuation_factors(masters,start,end):
    symbols=[row['symbol'] for row in masters];conn=get_connection()
    try:
        cur=conn.cursor();cur.execute(
            "SELECT ci.symbol,ci.code,ci.name,m.trade_date,m.pe,m.pe_ttm,m.ps,m.ps_ttm,m.pb "
            "FROM market_daily_basic m JOIN core_instruments ci ON ci.id=m.instrument_id "
            "WHERE ci.symbol IN ("+','.join(['%s']*len(symbols))+") AND ci.instrument_type='equity' "
            "AND ci.governance_flag='active' AND ci.is_index=0 AND ci.currency='CNY' "
            "AND ci.market IN ('SH','SZ','BJ') AND m.trade_date>=%s AND m.trade_date<=%s "
            "ORDER BY m.trade_date,ci.symbol LIMIT 200001",(*symbols,start,end))
        records=[dict(row) for row in cur.fetchall()]
    finally:conn.close()
    if len(records)>200000:raise ProductUnavailable('Valuation range exceeds bound')
    seen=set();output=[]
    for raw in records:
        day=iso(raw['trade_date']);identity=(raw['symbol'],day)
        if raw['symbol'] not in symbols or identity in seen:raise ProductUnavailable('Invalid valuation role/date')
        seen.add(identity)
        row={'stockCode':raw['code'],'stockName':raw['name'],'publishDate':day+' 00:00:00'}
        for public,private in [('peMry','pe'),('peTtm','pe_ttm'),('psMry','ps'),('psTtm','ps_ttm'),('pb','pb')]:
            value=number(raw.get(private))
            if value is not None:row[public]=value
        if len(row)>3:output.append(row)
    if not output:raise ProductUnavailable('Valuation fields unavailable')
    return output


def stock_concepts(masters,end):
    # Membership source explicitly has no historical inclusion dates. Preserve
    # current relation only; do not label retrieval time as selectionDate.
    dictionary={r['ts_code']:r['name'] for r in snapshot('concept_tree','*','2020-01-01',end)}
    output=[]
    for master in masters:
        for raw in snapshot('stock_concepts',master['symbol'],'2020-01-01',end):
            if raw.get('con_code')!=master['symbol']:raise ProductUnavailable('Different concept membership role')
            code=raw.get('ts_code')
            # ths_member also returns non-N sector/region/history indices.
            # Only current type=N dictionary members are this product's domain.
            if code not in dictionary:continue
            output.append({**identity_row(master,'stock'),'conceptCode':code,'conceptName':dictionary[code]})
    return output


def special_notices(masters,start,end):
    """Only explicit ST additions/removals from official namechange history."""
    output=[]
    for master in masters:
        for raw in snapshot('stock_names',master['symbol'],'1900-01-01',end):
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Special notice identity mismatch')
            reason=str(raw.get('change_reason') or '');name=str(raw.get('name') or '')
            removed=reason in {'撤销ST','撤销*ST','撤销特别处理','撤销退市风险警示','撤销其他风险警示'}
            st=3 if name.startswith(('*ST','S*ST')) else 2 if name.startswith(('ST','SST')) else None
            if st is None and not removed:continue
            if not raw.get('start_date'):raise ProductContractError('ST history effective date absent')
            day=iso(raw['start_date'])
            if not start<=day<=end:continue
            row={**identity_row(master,'stock'),'stockName':name,'changeDate':day,'changeReason':reason,
                 'stStatus':1 if removed and st is None else st,'listStatus':'7' if removed and st is None else '6'}
            if raw.get('ann_date'):row['publishDate']=iso(raw['ann_date'])
            output.append(row)
    return output


def index_exposure(masters,day,filters):
    """Sum actual index weights only on their observed day, across all members."""
    level=filters.get('industryLevel',1);minimum=number(filters.get('minIndustryWeight',0))
    if level!=1 or minimum is None or not 0<=minimum<=100:raise ValueError('Unsupported exposure filter')
    output=[]
    for master in masters:
        raw=[r for r in snapshot('index_weights',master['symbol'],day,day) if iso(r['trade_date'])==day]
        if not raw:raise ProductUnavailable('Index weight observation absent on relationship day')
        weights={}
        for row in raw:
            code=row.get('con_code');value=number(row.get('weight'))
            if row.get('index_code')!=master['symbol'] or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',str(code)) or code in weights or value is None or not 0<=value<=100:raise ProductContractError('Invalid index constituent weight')
            weights[code]=value
        if abs(sum(weights.values())-100)>.05:raise ProductUnavailable('Index weight population is not complete to 100 percent')
        conn=get_connection()
        try:
            from core.current_industry import CurrentIndustry,IndustryUnavailable
            resolver=CurrentIndustry(conn);classifications={}
            for symbol in weights:
                rows=[row for row in resolver.levels(symbol,day,1) if row['level']==1]
                if len(rows)!=1:raise ProductUnavailable('Not every actual index member has a verified relationship-day SW1 role')
                classifications[symbol]=rows[0]
            if set(classifications)!=set(weights):raise ProductUnavailable('Not every actual index member has an as-of governed SW1 role')
        finally:conn.close()
        totals={}
        for symbol,weight in weights.items():
            entry=classifications[symbol];identity=(entry['code'],entry['name']);totals[identity]=totals.get(identity,0)+weight
        for (code,name),weight in sorted(totals.items()):
            if weight>=minimum:output.append({'startDate':day,'endDate':day,'indexCode':master['code'],'indexName':master['name'],
                         'industryCode':code,'industryName':name,'industryLevel':1,'industrySystemInt':4,'industryWeight':weight})
    return output


def holding_statistics(masters,start,end):
    """Actual top-ten tables only, never relabel them all institutional holdings."""
    output=[]
    for master in masters:
        periods={}
        for dataset,sharefield,ratiofields in [
            ('stock_major_holders','top10HoldingShares',{'hold_ratio':'top10HoldingRatio'}),
            ('stock_float_holders','top10UnrestrictedHoldingShares',{'hold_ratio':'top10UnrestrictedHoldingRatioToTotalCapital','hold_float_ratio':'top10UnrestrictedHoldingRatioToUnrestrictedCapital'})]:
            groups={}
            for raw in snapshot(dataset,master['symbol'],'1900-01-01',end):
                if raw.get('ts_code')!=master['symbol'] or not raw.get('holder_name') or not raw.get('end_date') or not raw.get('ann_date'):raise ProductContractError('Unverified top-ten holding identity/publication')
                period=iso(raw['end_date']);announced=iso(raw['ann_date'])
                if not start<=period<=end or announced>datetime.now(timezone(timedelta(hours=8))).date().isoformat():continue
                if announced<period:raise ProductContractError('Top-ten publication precedes period')
                group=groups.setdefault((period,announced),{})
                name=raw['holder_name']
                if name in group and group[name]!=raw:raise ProductContractError('Ambiguous top-ten holding revision')
                group[name]=raw
            latest={}
            for (period,published),holders in groups.items():
                if not 1<=len(holders)<=10:raise ProductContractError('Invalid top-ten disclosure population')
                if period in latest and latest[period][0]>published:continue
                latest[period]=(published,list(holders.values()))
            for period,(_,rows) in latest.items():
                amounts=[number(row.get('hold_amount')) for row in rows]
                if any(value is None or value<0 for value in amounts):raise ProductUnavailable('Top-ten holding amount incomplete')
                entry=periods.setdefault(period,{**identity_row(master,'stock'),'date':period,'infoSource':'Tushare披露十大股东及十大流通股东表'})
                entry[sharefield]=sum(amounts)
                for private,public in ratiofields.items():
                    values=[number(row.get(private)) for row in rows]
                    if any(value is None for value in values):continue
                    if any(not 0<=value<=100 for value in values) or sum(values)>100.05:raise ProductContractError('Invalid top-ten holding percentage')
                    entry[public]=sum(values)
        output.extend(periods.values())
    return output


def concept_membership_evidence(codes,end):
    """Internal current-THS coverage proof, including genuinely empty members.

    A complete subject snapshot is mandatory; an uncollected stock is never an
    empty membership. The retained source observation must be at most 48 hours
    old. Latest authority is selected before expiry is checked, so old data
    cannot revive when a newer observation is stale or incomplete.
    """
    masters=[resolve(code,'stock') for code in codes]
    if not masters or len(masters)>20 or len({m['symbol'] for m in masters})!=len(masters):raise ValueError('Invalid concept membership roles')
    conn=get_connection();items=[];proof=[]
    try:
        from core.db_config import is_mysql
        conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        cur=conn.cursor();now=datetime.now(timezone.utc)
        cur.execute("SELECT snapshot_id,row_count,captured_at,provider FROM open_market_snapshot WHERE dataset='concept_tree' AND subject='*' AND "+LATEST_WINDOW,latest_window_params('2020-01-01',end))
        dictionary_header=cur.fetchone()
        if not dictionary_header or dictionary_header['provider']!='tushare':raise ProductUnavailable('Current THS N dictionary unavailable')
        stamp=datetime.fromisoformat(str(dictionary_header['captured_at']).replace('Z','+00:00'))
        if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
        if now-stamp<timedelta(0):raise ProductUnavailable('THS N dictionary observed in the future')
        cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key',(dictionary_header['snapshot_id'],))
        dictionary_records=cur.fetchall()
        if len(dictionary_records)!=dictionary_header['row_count'] or not 1<=len(dictionary_records)<=20000 or sum(len(r['payload'].encode()) for r in dictionary_records)>MAX_SNAPSHOT_BYTES:raise ProductUnavailable('THS N dictionary incomplete')
        dictionary={}
        for record in dictionary_records:
            row=verified_payload(dictionary_header['snapshot_id'],record);code=row.get('ts_code')
            if not re.fullmatch(r'[0-9]{6}\.TI',str(code)) or code in dictionary or not isinstance(row.get('name'),str):raise ProductContractError('Malformed current THS N dictionary')
            dictionary[code]=row['name']
        for master in masters:
            cur.execute("SELECT snapshot_id,row_count,captured_at,provider FROM open_market_snapshot WHERE dataset='stock_concepts' AND subject=%s AND "+LATEST_WINDOW,(master['symbol'],*latest_window_params('2020-01-01',end)))
            header=cur.fetchone()
            if not header or header['provider']!='tushare':raise ProductUnavailable('Uncollected concept membership')
            stamp=datetime.fromisoformat(str(header['captured_at']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
            if now-stamp<timedelta(0):raise ProductUnavailable('Concept membership observed in the future')
            cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key',(header['snapshot_id'],))
            raw=cur.fetchall()
            if type(header['row_count']) is not int or len(raw)!=header['row_count'] or len(raw)>20000 or sum(len(r['payload'].encode()) for r in raw)>MAX_SNAPSHOT_BYTES:raise ProductUnavailable('Concept membership snapshot incomplete')
            seen=set()
            for record in raw:
                row=verified_payload(header['snapshot_id'],record)
                if row.get('con_code')!=master['symbol'] or not re.fullmatch(r'[0-9A-Z]{6,12}\.TI',str(row.get('ts_code',''))) or row['ts_code'] in seen:raise ProductContractError('Concept membership source role mismatch')
                seen.add(row['ts_code'])
                if row['ts_code'] in dictionary:items.append({'stockCode':master['code'],'stockName':master['name'],'conceptCode':row['ts_code'],'conceptName':dictionary[row['ts_code']]})
            proof.append({'symbol':master['symbol'],'snapshotId':header['snapshot_id'],'observedAt':stamp.isoformat(),'rowCount':len(raw),
                          'conceptRowCount':len(seen&dictionary.keys()),'excludedNonCurrentNCount':len(seen-dictionary.keys())})
        return {'source':'open_market_products','product':'concept_memberships','conceptSource':'THS',
                'requestedSymbols':[m['symbol'] for m in masters],'coveredSymbols':[m['symbol'] for m in masters],
                'completeSubjectSnapshots':True,'subjectSnapshots':proof,'items':items,'total':len(items),
                'dictionarySnapshotId':dictionary_header['snapshot_id'],'dictionaryRowCount':len(dictionary),'conceptType':'N',
                'methodology':'current-ths-membership-v1','historicalPointInTime':False}
    finally:conn.close()


def fund_role_evidence(codes):
    """Exact governed exchange-fund roles; not a name-based ETF classifier."""
    if not codes or len(codes)>20 or any(not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?',code) for code in codes):raise ValueError('Invalid fund role request')
    conn=get_connection();roles=[]
    try:
        for code in codes:
            column='symbol' if '.' in code else 'code';cur=conn.cursor()
            cur.execute('SELECT symbol,asset_type FROM core_instruments WHERE '+column+"=%s AND governance_flag='active' AND asset_type IN ('ETF','LOF','REIT') AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') LIMIT 2",(code,))
            rows=cur.fetchall()
            if len(rows)!=1:raise ProductUnavailable('Exchange fund role unverified')
            roles.append({'symbol':rows[0]['symbol'],'assetType':rows[0]['asset_type'],'isETF':rows[0]['asset_type']=='ETF'})
        symbols=[row['symbol'] for row in roles]
        if len(set(symbols))!=len(symbols):raise ValueError('Duplicate governed fund role')
        return {'source':'open_market_products','product':'etf_roles','methodology':'governed-exchange-fund-role-v1',
                'requestedSymbols':symbols,'coveredSymbols':symbols,'completeSubjectRoles':True,'roles':roles}
    finally:conn.close()


def index_members(masters,start,end):
    output=[]
    for master in masters:
        records=member_rows(master,start,end)
        symbols=sorted({raw['ts_code'] for raw in records})
        if len(symbols)>2000:raise ProductUnavailable('Member range exceeds bound')
        names={}
        if symbols:
            conn=get_connection()
            try:
                cur=conn.cursor();cur.execute("SELECT symbol,code,name FROM core_instruments WHERE symbol IN ("+','.join(['%s']*len(symbols))+") AND instrument_type='equity' AND governance_flag='active' AND currency='CNY' AND is_index=0 AND market IN ('SH','SZ','BJ')",symbols)
                names={r['symbol']:dict(r) for r in cur.fetchall()}
            finally:conn.close()
            if set(names)!=set(symbols):raise ProductUnavailable('Member identity governance incomplete')
        for raw in records:
            if not start<=raw['in_date']<=end:continue
            role=names[raw['ts_code']]
            row={'indexCode':master['symbol'].split('.')[0],'indexName':master['name'],'stockCode':role['code'],'stockName':role['name'],'addDate':raw['in_date']}
            if raw['out_date']:row['delDate']=raw['out_date']
            output.append(row)
    return output


def governed_market():
    conn=get_connection()
    try:
        cur=conn.cursor();cur.execute("SELECT symbol,code,name,market FROM core_instruments WHERE governance_flag='active' AND instrument_type='equity' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ') ORDER BY symbol LIMIT 10001")
        rows=[dict(row) for row in cur.fetchall()]
    finally:conn.close()
    if len(rows)>10000 or not rows:raise ProductUnavailable('Governed market master unavailable')
    return {row['symbol']:row for row in rows}


def market_day(day):
    bars=snapshot('market_daily','*',day,day);limits=snapshot('market_limits','*',day,day)
    roles=governed_market();by_code={};thresholds={}
    for raw in limits:
        if iso(raw['trade_date'])!=day:continue
        symbol=raw['ts_code']
        if symbol in thresholds:raise ProductUnavailable('Duplicate market limit')
        thresholds[symbol]=raw
    for raw in bars:
        if iso(raw['trade_date'])!=day:continue
        symbol=raw['ts_code']
        # Tushare daily contains B shares; explicitly exclude only known B-role
        # prefixes, never count them as A-shares by suffix alone.
        if symbol.startswith(('900','200')):continue
        if symbol not in roles:raise ProductUnavailable('Market instrument governance incomplete')
        if symbol in by_code:raise ProductUnavailable('Duplicate market bar')
        close=number(raw.get('close'));previous=number(raw.get('pre_close'))
        if close is None or previous is None or min(close,previous)<=0:raise ProductUnavailable('Invalid market price')
        limit=thresholds.get(symbol)
        if not limit:raise ProductUnavailable('Market limit coverage incomplete')
        up,down=number(limit.get('up_limit')),number(limit.get('down_limit'))
        if up is None or down is None:raise ProductUnavailable('Market limit price missing')
        flag=1 if abs(close-up)<1e-6 else -1 if abs(close-down)<1e-6 else 0
        by_code[symbol]={'master':roles[symbol],'price':close,'previous':previous,'pct':number(raw.get('pct_chg')) if raw.get('pct_chg') is not None else (close/previous-1)*100,'flag':flag}
    if not by_code:raise ProductUnavailable('No complete traded-market scope')
    return by_code


def market_overview(end):
    # This is a completed closing-session distribution, not a fabricated live
    # market feed; its dataTime states the exact underlying observation.
    _,day,intraday=current_exchange_clock()
    if intraday:raise ProductUnavailable('Closing market snapshot not ready during session')
    rows=market_day(day);row={'dataTime':day+' 15:00:00'}
    fields=['upAmount','downAmount','upTopAmount','upOver8Amount','upBx68Amount','upBx26Amount','upBx02Amount','bxAmount','downBx02Amount','downBx26Amount','downBx68Amount','downOver8Amount','downTopAmount']
    row.update({field:0 for field in fields})
    for fact in rows.values():
        pct=round(fact['pct'],8)
        if pct>0:row['upAmount']+=1
        if pct<0:row['downAmount']+=1
        if fact['flag']==1:row['upTopAmount']+=1
        if fact['flag']==-1:row['downTopAmount']+=1
        bucket=('upOver8Amount' if pct>8 else 'upBx68Amount' if pct>6 else 'upBx26Amount' if pct>2 else 'upBx02Amount' if pct>0 else 'bxAmount' if pct==0 else 'downBx02Amount' if pct>=-2 else 'downBx26Amount' if pct>=-6 else 'downBx68Amount' if pct>=-8 else 'downOver8Amount')
        row[bucket]+=1
    return [row]


def market_limits(start,end,flag):
    if flag not in (-1,0,1):raise ValueError('limitFlag must be -1,0,1')
    if (date.fromisoformat(end)-date.fromisoformat(start)).days>31:raise ValueError('Whole-market limit query maximum31 days')
    conn=get_connection()
    try:
        cur=conn.cursor();cur.execute("SELECT trade_date FROM core_trade_calendar WHERE market='SH' AND is_trade_day=1 AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date LIMIT 33",(start,end));days=[iso(row['trade_date']) for row in cur.fetchall()]
    finally:conn.close()
    if not days:raise ProductUnavailable('Calendar query coverage incomplete')
    output=[]
    for day in days:
        for fact in market_day(day).values():
            if fact['flag']!=flag:continue
            output.append({**identity_row(fact['master'],'stock'),'date':day,'limitFlag':flag,'prevClosePriceAdj':fact['previous']})
    # No invented consecutive counts without a verified pre-window sequence.
    return output


def merged_quote(masters,end):
    output=[]
    for master in masters:
        stock=realtime_product('stock_realtime',[master])[0]
        row={'stockRealQuote':stock}
        classified=stock_industry([master],'2020-01-01',end)
        if len(classified)==1 and classified[0].get('industryCodeSwL1'):
            industry=industry_master(classified[0]['industryCodeSwL1'],end)
            row['industryRealQuote']=realtime_product('industry_realtime',[industry])[0]
        output.append(row)
    return output


HK_STATEMENT_MAP={
 'hk_income':{'totalOperatingRevenue':'营运收入','turnover':'营业额','grossProfit':'毛利','financeCosts':'融资成本','interestIncome':'利息收入','operatingProfitLoss':'经营溢利','profitBeforeTax':'除税前溢利','profitAfterTax':'除税后溢利','minorityProfitLoss':'少数股东损益','profitAttributableToShareholders':'股东应占溢利','eps':'每股基本盈利'},
 'hk_balance':{'totalAssets':'总资产','currentAssets':'流动资产合计','tradeReceivables':'应收帐款','inventory':'存货','fixedAssets':'物业厂房及设备','intangibleAssets':'无形资产','goodwill':'商誉','investmentProperty':'投资物业','totalNoncurrentAssets':'非流动资产合计','totalLiabilities':'总负债','currentLiabilities':'流动负债合计','accountsPayable':'应付帐款','totalNoncurrentLiab':'非流动负债合计','totalEquity':'总权益','shareholdersEquity':'股东权益','minorityInterest':'少数股东权益','shareCapital':'股本'},
 'hk_cashflow':{'operatingCashFlowAmount':'经营产生现金','cashFlowFromOperations':'经营业务现金净额','cashFlowFromInvesting':'投资业务现金净额','interestReceived':'已收利息(投资)','interestPaid':'已付利息(融资)','dividendPaid':'已付股息(融资)','newLoans':'新增借款','loanRepayment':'偿还借款','saleFixedAssets':'处置固定资产','cashEquivalentsBegin':'期初现金','cashEquivalentsEnd':'期末现金','changeInCashEquivalents':'现金及现金等价物净增加额','fxEffect':'汇率变动影响'}
}


def hk_statement(product,masters,start,end):
    # Official documents389/390/391 explicitly define the long-table monetary
    # values as CNY yuan, not the listing/trading currency HKD. No FX conversion.
    output=[]
    for master in masters:
        grouped={}
        for raw in snapshot(product,master['symbol'],start,end):
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different HK statement identity')
            period=iso(raw['end_date'])
            if not start<=period<=end:continue
            if raw.get('currency') not in (None,'','CNY','RMB'):raise ProductUnavailable('Statement currency contradicts reviewed provider contract')
            name=raw.get('ind_name');value=number(raw.get('ind_value'))
            facts=grouped.setdefault(period,{})
            if name in facts:raise ProductUnavailable('Duplicate/revised statement item needs explicit version selection')
            if name and value is not None:facts[name]=value
        for period,facts in grouped.items():
            row={**identity_row(master,'hk'),'reportDate':period,'currencyCode':'CNY'}
            for public,private in HK_STATEMENT_MAP[product].items():
                if private in facts:row[public]=facts[private]
            if len(row)<=4:raise ProductUnavailable('No reviewed statement line item')
            output.append(row)
    return output


def margin_targets(masters,start,end):
    output=[]
    for master in masters:
        for raw in snapshot('stock_margin_target',master['symbol'],'2020-01-01',end):
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Different margin target role')
            kind={'B':'1','S':'2'}.get(raw.get('mg_type'))
            if kind is None:raise ProductUnavailable('Unreviewed margin target type')
            row={**identity_row(master,'stock'),'targetType':kind}
            if raw.get('in_date'):row['entryDate']=iso(raw['in_date'])
            if raw.get('out_date'):row['exitDate']=iso(raw['out_date'])
            output.append(row)
    return output


def cross(now,previous,left,right):
    a,b,c,d=now.get(left),now.get(right),previous.get(left),previous.get(right)
    if None in (a,b,c,d):return None
    return 1 if a>b and c<=d else -1 if a<b and c>=d else None


def derived_factors(product,masters,start,end,filters):
    from math import sqrt
    if product=='stock_signals':
        if filters.get('signalCodes') not in (None,[]):raise ValueError('Unspecified reference signal-code mapping; only unfiltered indicators supported')
        chosen=filters.get('date') or current_exchange_clock()[1]
        if chosen>end:raise ValueError('Future signal date')
        start=end=iso(chosen)
    warm=(date.fromisoformat(start)-timedelta(days=800)).isoformat();output=[]
    for master in masters:
        bars=adjusted_bars(master,'stock',warm,end,required_start=start);computed=calculate(bars)
        for j,(bar,metrics) in enumerate(zip(bars,computed)):
            day=bar['trade_date']
            if not start<=day<=end:continue
            row={**identity_row(master,'stock'),'date':day}
            if product=='stock_factor_metrics':
                previous=bars[j-1]['close'] if j else None
                if previous:row['closePriceReturn']=bar['close']/previous-1
                if bar['high']!=bar['low']:row['closePosition']=(2*bar['close']-bar['high']-bar['low'])/(bar['high']-bar['low'])
                window=bars[max(0,j-19):j+1]
                if len(window)==20 and all(r.get('vol') is not None for r in window):
                    x=[r['vol'] for r in window];y=[r['open'] for r in window];mx,my=sum(x)/20,sum(y)/20
                    xx=sum((v-mx)**2 for v in x);yy=sum((v-my)**2 for v in y)
                    if xx>0 and yy>0:row['volumeOpenPriceCorr']=sum((a-mx)*(b-my) for a,b in zip(x,y))/sqrt(xx*yy)
            else:
                mapping={'dif':'macdDiff','dea':'macdDea','macd':'macd','rsi5':'rsi5d','rsi14':'rsi14d','kdjK':'kdjK','kdjD':'kdjD','kdjJ':'kdjJ','bollUp':'bollUpper','bollMid':'bollMid','bollLow':'bollLower','atr':'atr','bias':'bias','bias6':'bias6d','bias24':'bias24d'}
                row.update({public:metrics[private] for public,private in mapping.items() if metrics.get(private) is not None})
                if all(metrics.get(k) is not None for k in ('ma5d','ma20d','ma60d')):
                    if metrics['ma5d']>metrics['ma20d']>metrics['ma60d']:row['maArrange']=1
                    elif metrics['ma5d']<metrics['ma20d']<metrics['ma60d']:row['maArrange']=-1
                if j:
                    prior=computed[j-1]
                    for public,left,right in [('macdCross','macdDiff','macdDea'),('ma5CrossMa20','ma5d','ma20d'),('kdjCross','kdjK','kdjD')]:
                        value=cross(metrics,prior,left,right)
                        if value:row[public]=value
            if len(row)>3:output.append(row)
    if not output:raise ProductUnavailable('Derived factor warm-up unavailable')
    return output


def flow_screen(day,filters):
    from core.open_market_screening import match
    rows=snapshot('market_moneyflow','*',day,day);roles=governed_market();output=[];seen=set()
    for raw in rows:
        if iso(raw['trade_date'])!=day:continue
        symbol=raw['ts_code']
        if symbol.startswith(('900','200')):continue
        if symbol not in roles or symbol in seen:raise ProductUnavailable('Moneyflow market identity incomplete')
        seen.add(symbol);nets={}
        for size in ('sm','md','lg','elg'):
            buy,sell=number(raw.get('buy_'+size+'_amount')),number(raw.get('sell_'+size+'_amount'))
            if buy is None or sell is None:raise ProductUnavailable('Moneyflow amount missing')
            nets[size]=buy-sell
        main=nets['lg']+nets['elg'];mid_small=nets['sm']+nets['md'];large=nets['lg'];sup=nets['elg']
        signals=[]
        tests={'101':main>0,'102':main<0,'201':large>0,'202':large<0,'203':sup>0,'204':sup<0,'205':large>0 and sup>0,'206':large<0 and sup<0,'301':main>0 and mid_small<0,'302':main<0 and mid_small>0,'303':sup>0 and large<0,'304':sup<0 and large>0}
        signals=[code for code,condition in tests.items() if condition]
        if not match(','.join(signals),filters.get('signalCodes'),filters.get('matchMode',1)):continue
        if abs(main)<filters.get('minAmount',0) or abs(main)>filters.get('maxAmount',float('inf')):continue
        output.append({**identity_row(roles[symbol],'stock'),'date':day,'mainNetAmt':main,'largeNetAmt':large,'superNetAmt':sup,'midSmallNetAmt':mid_small,**({'totalNetAmt':number(raw['net_mf_amount'])} if raw.get('net_mf_amount') is not None else {})})
    return output


def validate_product_filters(product,filters):
    for key,value in filters.items():
        if key in {'signalCodes','patternCodes','statusCodes','priceFeedbacks'}:
            if not isinstance(value,list) or any(not isinstance(v,str) for v in value) or len(value)>20 or len(value)!=len(set(value)):raise ValueError('Invalid filter list')
        elif key in {'industryLevel','limitFlag','cycleType','signalMatchMode'}:
            if type(value) is not int:raise ValueError('Integer filter required')
        elif key in {'minAmount','maxAmount','minVolumePriceScore','minIndustryWeight'}:
            if number(value) is None or number(value)<0:raise ValueError('Invalid numeric filter')
        elif not isinstance(value,str) and key!='matchMode':raise ValueError('String filter required')
    if filters.get('cycleType',1) not in CYCLE_VALUES:raise ValueError('Unsupported cycle')
    if str(filters.get('matchMode',1)) not in {'1','2'}:raise ValueError('Unsupported match mode')
    allowed_signals={'screen_trend':set('123456'),'screen_volume':set('1234'),'flow_screen':{'101','102','201','202','203','204','205','206','301','302','303','304'},'stock_signals':set()}
    if set(filters.get('signalCodes',[]))-allowed_signals.get(product,set()):raise ValueError('Unsupported native signal')
    if set(filters.get('patternCodes',[]))-{'5','6'} or set(filters.get('statusCodes',[]))-{'2'}:raise ValueError('Unsupported price pattern/status')
    if not 0<=float(filters.get('minTrendScore',0))<=100 or not 0<=float(filters.get('minVolumePriceScore',0))<=100:raise ValueError('Invalid score')
    if filters.get('minAmount',0)>filters.get('maxAmount',float('inf')):raise ValueError('Amount bounds')

CYCLE_VALUES={1,2,3}


def industry_finance(product,codes,start,end):
    from financial_products.industry import load,active
    output=[];conn=get_connection()
    try:
        for code in codes:
            groups,mappings,data=load(conn,None,code,start,end)
            if len(groups)!=1:raise ProductUnavailable('Industry financial classification ambiguous')
            group=groups[0]
            # Annual cumulative and TTM financial ratio periods coincide. Do not
            # rename cumulative interim margins as TTM. All published averages
            # require complete effective-member denominators for that field.
            for period in sorted({period for _,period in data if period.endswith('12-31')}):
                cohort={row['instrument_id'] for row in mappings if row['industry_id']==group['id'] and active(row,period)}
                if not cohort:continue
                def average(key):
                    values=[number(data.get((identifier,period),{}).get(key)) for identifier in cohort]
                    return sum(values)/len(values) if None not in values else None
                row={'industryCode':group['code'],'industryName':group['name']}
                mapping=({'latest4QuartersGrossMarginPct':'grossprofit_margin','latest4QuarterSalesNetProfitRate':'netprofit_margin','latest4QuarterRoePct':'roe','latestAssetLiabilityRatio':'debt_to_assets'} if product=='industry_financial_overview' else
                         {'grossMarginPct':'grossprofit_margin','netProfitMargin':'netprofit_margin','returnOnEquityPct':'roe','debtRatio':'debt_to_assets'} if product=='industry_financial_ttm' else {'debtRatio':'debt_to_assets'})
                for public,private in mapping.items():
                    value=average(private)
                    if value is not None:row[public]=value
                if len(row)<=2:continue
                if product=='industry_financial_overview':row.update(latestQuarterAnnual=period[:4],latestQuarterlyRep='0112',indSystem='申万行业体系')
                else:row['reportPeriodEnd']=period
                if product=='industry_solvency':row['publishDate']=max(data[(identifier,period)]['publish_date'] for identifier in cohort)
                output.append(row)
    finally:conn.close()
    if not output:raise ProductUnavailable('Complete industry financial denominators unavailable')
    if product=='industry_financial_overview':
        latest={}
        for row in output:latest[row['industryCode']]=row
        return list(latest.values())
    return output


def adjustment_events(masters,start,end):
    output=[]
    for master in masters:
        conn=get_connection();records=None
        try:
            cur=conn.cursor();cur.execute('SELECT 1 AS present FROM fina_dividend WHERE ts_code=%s LIMIT 1',(master['symbol'],))
            if cur.fetchone():
                cur.execute('SELECT * FROM fina_dividend WHERE ts_code=%s AND ex_date>=%s AND ex_date<=%s ORDER BY ex_date LIMIT 20001',(master['symbol'],start,end))
                native=[dict(r) for r in cur.fetchall()]
                if len(native)>20000:raise ProductUnavailable('Corporate-action range exceeds bound')
                records=[json.loads(r['raw_json']) if r.get('raw_json') else r for r in native]
        except Exception as exc:
            if not ('no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower()):raise
        finally:conn.close()
        if records is None:records=snapshot('stock_dividend',master['symbol'],'1900-01-01',end)
        for raw in records:
            if raw.get('ts_code')!=master['symbol']:raise ProductUnavailable('Corporate-action identity mismatch')
            if not raw.get('ex_date') or not start<=iso(raw['ex_date'])<=end:continue
            row={**identity_row(master,'stock'),'exDate':iso(raw['ex_date'])}
            for public,private in [('cashDividendPerShare','cash_div_tax'),('stockDividendRatio','stk_bo_rate'),('stockTransferRatio','stk_co_rate')]:
                value=number(raw.get(private))
                if value is not None:row[public]=value if public=='cashDividendPerShare' else str(value)
            if len(row)<=3:raise ProductUnavailable('No reviewed corporate-action facts')
            output.append(row)
    return output


def industry_member_quotes(code,end,page,page_size,filters):
    current,session,intraday=current_exchange_clock();master=industry_master(code,end)
    members=member_rows(master,'2020-01-01',end)
    symbols={r['ts_code'] for r in members if r['in_date']<=session and (r['out_date'] is None or r['out_date']>=session)}
    roles=governed_market()
    if not symbols or len(symbols)>2000 or not symbols<=set(roles):raise ProductUnavailable('Industry constituent governance incomplete')
    # All industries reuse the same governed stock batches; no per-industry
    # provider fetch can multiply the whole A-share feed.
    from core.open_market_realtime import latest_quotes
    by_symbol=latest_quotes('rt_stock',sorted(symbols))
    quotes=[realtime_value('stock_realtime',roles[symbol],by_symbol[symbol],current,session,intraday,check_age=False) for symbol in sorted(symbols)]
    industry=realtime_product('industry_realtime',[master])[0]
    industry.update(industryAmount=len(symbols),stockAmount=len(symbols),stockUpAmount=sum(row['changeRatio']>0 for row in quotes),stockDownAmount=sum(row['changeRatio']<0 for row in quotes),stockBxAmount=sum(row['changeRatio']==0 for row in quotes))
    leader=min(quotes,key=lambda row:(-row['changeRatio'],row['stockCode']))
    industry.update(leadUpStockCode=leader['stockCode'],leadUpStockName=leader.get('stockName'))
    sort=filters.get('sortColumn','changeRatio');order=filters.get('order','desc')
    if sort not in {'stockCode','changeRatio','currentPrice'} or order not in {'asc','desc'}:raise ValueError('Unsupported constituent order')
    quotes.sort(key=lambda row:(row[sort],row['stockCode']),reverse=order=='desc')
    return {'source':'open_market_products','product':'industry_members_realtime','industry':industry,'items':quotes[(page-1)*page_size:page*page_size],'total':len(quotes),'page':page,'page_size':page_size,'methodology':'complete-effective-industry-shared-stock-rt-v2'}


def industry_rotation(codes,start,end):
    from math import sqrt
    if (date.fromisoformat(end)-date.fromisoformat(start)).days>31:raise ValueError('Rotation query maximum31 days')
    warm=(date.fromisoformat(start)-timedelta(days=60)).isoformat();breadth={};output=[]
    for code in codes:
        master=industry_master(code,end);bars=industry_bars(master,warm,end)
        for j,bar in enumerate(bars):
            day=bar['trade_date']
            if not start<=day<=end or j<20:continue
            if day not in breadth:
                market=market_day(day);breadth[day]=sum(fact['pct']>0 for fact in market.values())/len(market)*100
            # Explicit platform recipe: 20-day Pearson(H,L) multiplied by
            # 20-trading-day momentum. It is not a closed supplier factor.
            window=bars[j-19:j+1];high=[r['high'] for r in window];low=[r['low'] for r in window];mh,ml=sum(high)/20,sum(low)/20
            hh=sum((v-mh)**2 for v in high);ll=sum((v-ml)**2 for v in low)
            row={'industryCode':master['code'],'industryName':master['name'],'date':day,'marketSentiment':breadth[day]}
            if hh>0 and ll>0:row['hlStyleCorrXMomentum']=sum((h-mh)*(l-ml) for h,l in zip(high,low))/sqrt(hh*ll)*(bar['close']/bars[j-20]['close']-1)
            output.append(row)
    if not output:raise ProductUnavailable('Rotation source warm-up incomplete')
    return output
