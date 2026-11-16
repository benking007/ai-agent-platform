"""Bounded, transactional snapshot publication without repeated JSON copies.

Immutable windows use a content identity (a multiset, including multiplicity).
Realtime windows are current state, not an intraday archive: one mutable slot
per dataset/subject/session. The entire feed is locked and published together.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json


_PENDING = '0001-01-01T00:00:00+00:00'
_CHUNK = 500
MAX_BATCH_BYTES = 64 * 1024 * 1024


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str)


def _epoch(value):
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def snapshot_timestamp(value=None):
    """Fixed UTC representation keeps SQL ordering consistent across offsets."""
    stamp = datetime.now(timezone.utc) if value is None else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat(timespec='microseconds')


def begin_snapshot_read(conn):
    from core.db_config import is_mysql
    if is_mysql():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        conn.execute('START TRANSACTION READ ONLY')
    else:
        conn.execute('BEGIN')


def _prepare(store, entry, captured):
    allowed = {'dataset', 'subject', 'start', 'end', 'rows', 'provider', 'metadata_only'}
    if not isinstance(entry, dict) or set(entry) - allowed:
        raise ValueError('Invalid snapshot entry')
    dataset, subject = entry['dataset'], entry['subject']
    start, end = store.iso(entry['start']), store.iso(entry['end'])
    provider, watermark = entry.get('provider', 'tushare'), entry.get('metadata_only', False)
    rows = entry['rows']
    if (dataset not in store.DATASETS or not isinstance(subject, str) or not 1 <= len(subject) <= 64
            or not isinstance(rows, list) or len(rows) > 200000 or start > end
            or type(watermark) is not bool or provider != store.expected_provider(dataset)):
        raise ValueError('Invalid snapshot')
    encoded, size = [], 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Expected provider objects')
        raw = _json(row)
        size += len(raw.encode())
        if len(raw) > 200000 or size > store.MAX_SNAPSHOT_BYTES:
            raise ValueError('Source snapshot exceeds bounded size')
        encoded.append(raw)
    # Sorting changes no public row order guarantee; it makes source pagination
    # order irrelevant while retaining multiple identical business rows.
    encoded.sort()
    content = hashlib.sha256(_json(encoded).encode()).hexdigest()
    mutable = (dataset.startswith('rt_') or dataset == 'cls_plate') and not watermark
    descriptor = dict(publisher='market-publish-v2', dataset=dataset, subject=subject,
                      start=start, end=end, provider=provider, watermark=watermark,
                      api=store.DATASETS[dataset][0], units=store.DATASET_UNITS.get(dataset, {}))
    identity = hashlib.sha256(_json({**descriptor, 'content': None if mutable else content}).encode()).hexdigest()
    records = []
    for index, raw in enumerate(encoded):
        key = hashlib.sha256((str(index) + ':' + raw).encode()).hexdigest()
        records.append((identity, key, raw, hashlib.sha256((identity + '\n' + key + '\n' + raw).encode()).hexdigest()))
    coverage = dict(start=start, end=end, scope=subject,
                    complete_provider_window=not dataset.startswith('issuer_event_'),
                    historical_point_in_time=False, content_sha256=content,
                    publisher='market-publish-v2')
    if dataset.startswith('issuer_event_'):
        coverage['complete_local_governed_announcement_catalog_window'] = True
    if watermark:
        coverage['storage_mode'] = 'canonical_watermark'
    if mutable:
        coverage['storage_mode'] = 'session_latest'
    schema = 'market-watermark-v1' if watermark else 'market-snapshot-v1'
    return dict(identity=identity, dataset=dataset, subject=subject, start=start, end=end,
                provider=provider, watermark=watermark, mutable=mutable,
                count=len(encoded), size=size, content=content, records=records,
                captured=captured, meta=(identity, store.DATASETS[dataset][0],
                                        _json(store.DATASET_UNITS.get(dataset, {})), _json(coverage), schema))


def _chunks(values, size=_CHUNK):
    for index in range(0, len(values), size):
        yield values[index:index + size]


def _existing_intact(store, cur, item):
    """Do not renew a corrupt immutable snapshot merely because its PK exists."""
    from core.db_config import is_mysql
    tail = ' FOR UPDATE' if is_mysql() else ''
    cur.execute('SELECT provider_api,unit_spec,coverage_spec,schema_version FROM open_market_snapshot_meta WHERE snapshot_id=%s' + tail,
                (item['identity'],))
    row = cur.fetchone()
    if not row:
        raise store.ProductUnavailable('Snapshot metadata missing')
    row = dict(row)
    if (row['provider_api'] != item['meta'][1] or row['unit_spec'] != item['meta'][2]
            or row['schema_version'] != item['meta'][4]):
        raise store.ProductUnavailable('Snapshot metadata mismatch')
    try:
        coverage = json.loads(row['coverage_spec'])
    except (TypeError, ValueError) as exc:
        raise store.ProductUnavailable('Snapshot metadata mismatch') from exc
    if coverage.get('content_sha256') != item['content']:
        raise store.ProductUnavailable('Snapshot content identity mismatch')
    if item['watermark']:
        return
    # Current locking read, including when a borrowed MySQL RR transaction had
    # an older view before a competing publisher committed the same identity.
    length = 'LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
    cur.execute('SELECT record_key,' + length + ' AS payload_bytes FROM open_market_record '
                'WHERE snapshot_id=%s ORDER BY record_key LIMIT ' + str(item['count'] + 1) + tail,
                (item['identity'],))
    inventory = cur.fetchall()
    if len(inventory) != item['count'] or sum(row['payload_bytes'] for row in inventory) > store.MAX_SNAPSHOT_BYTES:
        raise store.ProductUnavailable('Snapshot row count or byte bound mismatch')
    cur.execute('SELECT record_key,payload,payload_hash FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key '
                'LIMIT ' + str(item['count'] + 1) + tail,
                (item['identity'],))
    rows = cur.fetchall()
    if len(rows) != item['count']:
        raise store.ProductUnavailable('Snapshot row count mismatch')
    found = []
    for record in rows:
        store.verified_payload(item['identity'], record)
        found.append(record['payload'])
    if hashlib.sha256(_json(sorted(found)).encode()).hexdigest() != item['content']:
        raise store.ProductUnavailable('Snapshot content identity mismatch')


def _bounded_repair(store, cur, item, mysql):
    """A verified publisher may rebuild its own content ID, within old limits."""
    length = 'LENGTH(payload)' if mysql else 'LENGTH(CAST(payload AS BLOB))'
    cur.execute('SELECT record_key,' + length + ' AS payload_bytes FROM open_market_record '
                'WHERE snapshot_id=%s ORDER BY record_key LIMIT 200001' + (' FOR UPDATE' if mysql else ''),
                (item['identity'],))
    rows = cur.fetchall()
    if len(rows) > 200000 or sum(row['payload_bytes'] for row in rows) > store.MAX_SNAPSHOT_BYTES:
        raise store.ProductUnavailable('Snapshot repair exceeds bounded size')


def save_snapshots(store, entries, *, conn=None, commit=True, captured_at=None):
    if not isinstance(entries, list) or not 1 <= len(entries) <= 20001:
        raise ValueError('Snapshot batch must contain 1..20001 entries')
    if not commit and conn is None:
        raise ValueError('External transaction requires a connection')
    captured = snapshot_timestamp(captured_at)
    observed = _epoch(captured)
    items, batch_bytes = [], 0
    for entry in entries:
        item = _prepare(store, entry, captured)
        batch_bytes += item['size']
        if batch_bytes > MAX_BATCH_BYTES:
            raise ValueError('Snapshot publication batch exceeds bounded size')
        items.append(item)
    if len({item['identity'] for item in items}) != len(items):
        raise ValueError('Duplicate snapshot identity in publication')
    ordered = sorted(items, key=lambda item: item['identity'])
    owned = conn is None
    conn = conn or store.get_connection()
    from core.db_config import is_mysql
    mysql = is_mysql()
    try:
        if commit:
            conn.execute('BEGIN' if mysql else 'BEGIN IMMEDIATE')
        cur = conn.cursor()
        # Claim every identity in one deterministic order. Concurrent same-body
        # publishers wait on the unique PK; failed publication rolls it all back.
        headers = [(item['identity'], item['dataset'], item['subject'], item['start'],
                    item['end'], _PENDING, 0, item['provider']) for item in ordered]
        for batch in _chunks(headers):
            cur.executemany('INSERT INTO open_market_snapshot '
                           '(snapshot_id,dataset,subject,start_date,end_date,captured_at,row_count,provider) '
                           'VALUES (%s,%s,%s,%s,%s,%s,%s,%s) '
                           'ON CONFLICT(snapshot_id) DO UPDATE SET snapshot_id=excluded.snapshot_id', batch)
        current = {}
        for batch in _chunks([item['identity'] for item in ordered]):
            marks = ','.join('%s' for _ in batch)
            cur.execute('SELECT * FROM open_market_snapshot WHERE snapshot_id IN (' + marks + ') '
                        'ORDER BY snapshot_id' + (' FOR UPDATE' if mysql else ''), tuple(batch))
            current.update((row['snapshot_id'], dict(row)) for row in cur.fetchall())
        # A late realtime generation cannot update only half of a newer feed.
        if any(item['mutable'] and current[item['identity']]['captured_at'] != _PENDING
               and _epoch(current[item['identity']]['captured_at']) > observed for item in ordered):
            raise ValueError('Realtime observation precedes the published generation')
        write, renew = [], []
        for item in ordered:
            header = current[item['identity']]
            if (header['dataset'], header['subject'], header['start_date'], header['end_date'], header['provider']) != (
                    item['dataset'], item['subject'], item['start'], item['end'], item['provider']):
                raise store.ProductUnavailable('Snapshot identity collision')
            if header['captured_at'] == _PENDING or item['mutable']:
                item['write_captured'] = captured
                write.append(item)
            else:
                try:
                    if header['row_count'] != item['count']:
                        raise store.ProductUnavailable('Snapshot row count mismatch')
                    _existing_intact(store, cur, item)
                except store.ProductUnavailable:
                    # The supplied complete facts deterministically identify the
                    # same immutable body. Restore them, never just mark a corrupt
                    # old body as freshly observed. Any failure rolls it all back.
                    _bounded_repair(store, cur, item, mysql)
                    item['repair'] = True
                    item['write_captured'] = captured if observed > _epoch(header['captured_at']) else header['captured_at']
                    write.append(item)
                else:
                    if observed > _epoch(header['captured_at']):
                        renew.append((captured, item['identity']))
        # Current-state payload replacement is bounded and committed together
        # with every member/header and the feed audit; readers see a whole version.
        mutable = [item['identity'] for item in write if item['mutable'] or item.get('repair')]
        for batch in _chunks(mutable):
            marks = ','.join('%s' for _ in batch)
            cur.execute('DELETE FROM open_market_record WHERE snapshot_id IN (' + marks + ')', tuple(batch))
        facts = []
        for item in write:
            if not item['watermark']:
                facts.extend(item['records'])
        for batch in _chunks(facts, store.RECORD_INSERT_BATCH):
            cur.executemany(store.RECORD_INSERT_SQL, batch)
        for batch in _chunks([item['identity'] for item in write]):
            marks = ','.join('%s' for _ in batch)
            cur.execute('DELETE FROM open_market_snapshot_meta WHERE snapshot_id IN (' + marks + ')', tuple(batch))
        for batch in _chunks([item['meta'] for item in write]):
            cur.executemany('INSERT INTO open_market_snapshot_meta '
                           '(snapshot_id,provider_api,unit_spec,coverage_spec,schema_version) VALUES (%s,%s,%s,%s,%s)', batch)
        for batch in _chunks([(item['write_captured'], item['count'], item['identity']) for item in write]):
            cur.executemany('UPDATE open_market_snapshot SET captured_at=%s,row_count=%s WHERE snapshot_id=%s', batch)
        for batch in _chunks(renew):
            cur.executemany('UPDATE open_market_snapshot SET captured_at=%s WHERE snapshot_id=%s', batch)
        if commit:
            conn.commit()
    except BaseException:
        if commit:
            conn.rollback()
        raise
    finally:
        if owned:
            conn.close()
    return [item['identity'] for item in items]
