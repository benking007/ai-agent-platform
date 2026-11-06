"""Complete official listed-ETF denominator, checked against governed roles."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from open_products.supplementary_cache import _rows

router = APIRouter(prefix='/api/open-data/v1', tags=['open-data-source'])


def canonical_role(row):
    """Only an explicit same-row official exchange can resolve an OF alias."""
    raw = row.get('ts_code', '')
    match = re.fullmatch(r'([0-9]{6})\.(SH|SZ|OF)', raw)
    if not match:
        raise LookupError('A listed ETF has an unresolved public role')
    exchange = row.get('exchange')
    if match[2] == 'OF':
        if exchange not in {'SH', 'SZ'}:
            raise LookupError('OF alias lacks its explicit official exchange')
        return match[1]+'.'+exchange
    if exchange not in (None, '', match[2]):
        raise LookupError('Official ETF symbol/exchange contradict each other')
    return raw


def directory():
    """Newest original full etf_basic observation wins before expiry checks."""
    conn = get_connection()
    try:
        snapshots = _rows(conn, "SELECT * FROM open_base_snapshot WHERE dataset='etf_basic' AND scope_key='CN' "
                          'ORDER BY observed_at DESC,batch_id DESC LIMIT 1')
        if not snapshots:
            raise LookupError('Complete ETF directory not collected')
        snapshot = snapshots[0]
        now = time.time()
        if (any(type(snapshot.get(field)) not in (int, float) or not math.isfinite(snapshot[field])
                for field in ('observed_at', 'valid_until')) or snapshot['valid_until'] <= now
                or snapshot['observed_at'] > now+60):
            raise LookupError('Latest complete ETF directory expired')
        raw = snapshot['payload_json'].encode()
        if len(raw) > 24000000 or hashlib.sha256(raw).hexdigest() != snapshot['payload_hash']:
            raise LookupError('Official directory bytes/hash mismatch')
        source = json.loads(raw)
        if (not isinstance(source, list) or type(snapshot['row_count']) is not int
                or len(source) != snapshot['row_count'] or len(source) > 15000):
            raise LookupError('Official directory row count mismatch')
        identities, listed = set(), {}
        for row in source:
            symbol, status = row.get('ts_code'), row.get('list_status')
            if not isinstance(symbol, str) or symbol in identities or status not in {'L', 'D', 'P'}:
                raise LookupError('Official ETF identity/status not verified')
            identities.add(symbol)
            if status == 'L':
                canonical = canonical_role(row)
                previous = listed.get(canonical)
                if previous is not None:
                    left = {key: value for key, value in previous.items() if key != 'ts_code'}
                    right = {key: value for key, value in row.items() if key != 'ts_code'}
                    if left != right:
                        raise LookupError('Canonical ETF aliases contain conflicting source facts')
                    if row['ts_code'] != canonical:
                        continue
                listed[canonical] = row
        if not listed:
            raise LookupError('No established listed ETF denominator')
        symbols = sorted(listed)
        governed = {}
        for offset in range(0, len(symbols), 500):
            chunk = symbols[offset:offset+500]
            rows = _rows(conn, 'SELECT symbol,code,name,market,asset_type,governance_flag,currency,is_index '
                         'FROM core_instruments WHERE symbol IN ('+','.join('%s' for _ in chunk)+')', chunk)
            for row in rows:
                symbol = row['symbol']
                if (symbol in governed or row['code'] != symbol[:6] or row['market'] != symbol[-2:]
                        or row['asset_type'] != 'ETF' or row['governance_flag'] != 'active'
                        or row['currency'] != 'CNY' or row['is_index'] not in (0, False)):
                    raise LookupError('ETF governance differs from the official listed role')
                governed[symbol] = row
        if set(governed) != set(listed):
            raise LookupError('ETF denominator governance is physically incomplete')
        items = []
        for symbol in symbols:
            raw_date = listed[symbol].get('setup_date')
            found = None
            if raw_date:
                stamp = str(raw_date)
                found = date.fromisoformat(stamp[:4]+'-'+stamp[4:6]+'-'+stamp[6:8]).isoformat()
            items.append({'fund_code': symbol[:6], 'symbol': symbol, 'name': governed[symbol]['name'],
                          'found_date': found})
        if len({item['fund_code'] for item in items}) != len(items):
            raise LookupError('Bare public fund code is ambiguous across exchanges')
        version = hashlib.sha256(json.dumps(items, ensure_ascii=False, sort_keys=True,
                                           separators=(',', ':')).encode()).hexdigest()
        return {'source': 'fin_data_etf_directory', 'product': 'listed_etfs', 'complete': True,
                'directory_version': version, 'source_snapshot': snapshot['batch_id'],
                'source_row_count': snapshot['row_count'], 'listed_count': len(items),
                'observed_at': snapshot['observed_at'], 'valid_until': snapshot['valid_until'],
                'method_version': 'official-full-etf-basic-listed-governed-v1', 'items': items}
    finally:
        conn.close()


@router.get('/etf-directory')
def read_directory(request: Request):
    """Enclosing fin-data service-token middleware protects this internal read."""
    if request.query_params:
        return JSONResponse(status_code=400, content={'error': 'invalid_request'})
    try:
        return directory()
    except Exception:
        return JSONResponse(status_code=503, content={'error': 'product_window_incomplete'})
