"""Bounded keyset assembly of retained market history windows.

The batch count is not the history limit. Rolling correction windows can span
many pages; only uncovered windows load facts, and complete coverage stops the
scan. Independent input/output budgets keep malformed or excessive histories
from creating an unbounded request.
"""
from __future__ import annotations

import json


MAX_SCANNED_HEADERS = 20_000
MAX_DECODED_ROWS = 800_000
MAX_DECODED_BYTES = 64 * 1024 * 1024


def _headers(store, cur, dataset, subject, start, end, page_size):
    after = None
    scanned = 0
    while True:
        limit = min(page_size, MAX_SCANNED_HEADERS - scanned + 1)
        tail = '' if after is None else ' AND (captured_at<%s OR (captured_at=%s AND snapshot_id<%s))'
        params = (dataset, subject, end, start)
        if after is not None:
            params += (after[0], after[0], after[1])
        cur.execute('SELECT snapshot_id,row_count,provider,start_date,end_date,captured_at FROM open_market_snapshot '
                    'WHERE dataset=%s AND subject=%s AND start_date<=%s AND end_date>=%s' + tail +
                    ' ORDER BY captured_at DESC,snapshot_id DESC LIMIT ' + str(limit), params)
        page = [dict(row) for row in cur.fetchall()]
        for header in page:
            scanned += 1
            if scanned > MAX_SCANNED_HEADERS:
                raise store.ProductUnavailable('Requested history exceeds bounded scan; split the window')
            yield header
        if len(page) < limit:
            return
        after = (page[-1]['captured_at'], page[-1]['snapshot_id'])


def assemble(store, cur, dataset, subject, start, end, field, *, page_size, max_rows):
    start, end = store.iso(start), store.iso(end)
    if type(page_size) is not int or page_size < 1:
        raise ValueError('History page size must be positive')
    # Dates already answered by newer facts. Empty/gapped canonical windows
    # remain open so older retained JSON still has the same recovery semantics.
    covered, rows, attested, empty = [], [], [], []
    input_rows = input_bytes = 0
    for header in _headers(store, cur, dataset, subject, start, end, min(page_size, 400)):
        if header['provider'] != store.expected_provider(dataset):
            continue
        window = (store.iso(header['start_date']), store.iso(header['end_date']))
        gaps = store._uncovered(window, covered)
        if not gaps:
            continue
        count = header['row_count']
        if type(count) is not int or not 0 <= count <= 200000:
            raise store.ProductUnavailable('Invalid snapshot manifest size')
        if input_rows + count > MAX_DECODED_ROWS:
            raise store.ProductUnavailable('Requested history exceeds bounded size')
        watermark = store._is_watermark(cur, header['snapshot_id'])
        canonical = dataset in store.CANONICAL_BACKED_DATASETS and watermark
        measured_bytes = None
        if not canonical:
            from core.db_config import is_mysql
            length = 'LENGTH(payload)' if is_mysql() else 'LENGTH(CAST(payload AS BLOB))'
            cur.execute('SELECT COALESCE(SUM(' + length + '),0) AS bytes FROM open_market_record WHERE snapshot_id=%s',
                        (header['snapshot_id'],))
            measured_bytes = dict(cur.fetchone())['bytes']
            if input_bytes + measured_bytes > MAX_DECODED_BYTES:
                raise store.ProductUnavailable('Requested history exceeds bounded size')
        try:
            piece = store._snapshot_rows(cur, dataset, subject, header)
        except store.ProductUnavailable as exc:
            if 'Canonical authority missing attested watermark rows' not in str(exc):
                raise
            continue
        actual_bytes = measured_bytes if measured_bytes is not None else sum(
            len(json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False, default=str).encode()) for row in piece)
        input_rows += len(piece)
        input_bytes += actual_bytes
        if input_rows > MAX_DECODED_ROWS or input_bytes > MAX_DECODED_BYTES:
            raise store.ProductUnavailable('Requested history exceeds bounded size')
        dated = [row for row in piece if store._in_windows(row.get(field), gaps)]
        if not dated:
            if count == 0:
                empty.append(window)
            continue
        rows.extend(dated)
        if len(rows) > max_rows:
            raise store.ProductUnavailable('Requested history exceeds bounded size')
        if watermark:
            held = []
            for row in dated:
                try:
                    day = store.iso(row.get(field))
                except (TypeError, ValueError):
                    continue
                held.append((day, day))
            covered = store._merge_windows([*covered, *held])
        else:
            covered = store._merge_windows([*covered, window])
        attested.append(window)
        if not store._uncovered((start, end), covered):
            return rows

    def inside(windows):
        return store._merge_windows([(max(a, start), min(b, end)) for a, b in windows if a <= end and b >= start])

    # Preserve the existing collected-tail and completed-empty contracts.
    found = inside(attested)
    if found and found[0][0] == start and len(found) == 1:
        return rows
    blank = inside(empty)
    if not rows and blank and blank[0][0] == start and len(blank) == 1:
        return []
    raise store.ProductUnavailable('No complete source snapshot')
