"""Refresh only a correction tail once a long trade-date history is present."""
from __future__ import annotations

from datetime import date, timedelta
import json


def refresh_window(store, dataset, subject, start, end, *, correction_days=31):
    """Use bounded oldest/newest headers and physically verified source windows.

    Initial/backfill requests remain full. This never interprets a missing
    table, an empty batch, a watermark or an unverified header as old history.
    Both probes use the existing (dataset,subject,captured_at) index. Older
    facts stay in their original snapshots and remain readable by assembly.
    """
    start, end = store.iso(start), store.iso(end)
    spec = store.DATASETS[dataset]
    if (spec[1] != 'trade_date' or spec[2] not in (True, 'daily')
            or (date.fromisoformat(end) - date.fromisoformat(start)).days <= 180):
        return start, end
    # Store's injectable factory keeps this helper in the caller's isolated DB.
    conn = store.get_connection()
    try:
        store.begin_snapshot_read(conn)
        headers = {}
        for direction in ('ASC', 'DESC'):
            cur = conn.cursor()
            cur.execute('SELECT s.snapshot_id,s.start_date,s.end_date,s.row_count,s.provider,'
                        'm.schema_version,m.coverage_spec FROM open_market_snapshot s '
                        'JOIN open_market_snapshot_meta m ON m.snapshot_id=s.snapshot_id '
                        'WHERE s.dataset=%s AND s.subject=%s ORDER BY s.captured_at ' + direction + ' LIMIT 16',
                        (dataset, subject))
            headers.update((row['snapshot_id'], dict(row)) for row in cur.fetchall())
        windows = []
        # Prefer the longest reach; stop once the proven prefix reaches the
        # newest available endpoint instead of rereading duplicate old bodies.
        candidates = sorted(headers.values(), key=lambda h: h['end_date'], reverse=True)
        max_end = min(end, max((h['end_date'] for h in candidates), default=start))
        verified_bytes = 0
        for header in candidates:
            if header['provider'] != store.expected_provider(dataset) or header['schema_version'] != 'market-snapshot-v1' or header['row_count'] <= 0:
                continue
            try:
                coverage = json.loads(header['coverage_spec'])
                if (not isinstance(coverage, dict) or coverage.get('complete_provider_window') is not True or coverage.get('storage_mode')
                        or coverage.get('history_archive') or coverage.get('scope') != subject):
                    continue
                if not store._uncovered((header['start_date'], header['end_date']), windows):
                    continue
                rows = store._snapshot_rows(conn.cursor(), dataset, subject, header)
                verified_bytes += sum(len(json.dumps(row, ensure_ascii=False, default=str).encode()) for row in rows)
                if verified_bytes > 32_000_000:
                    return start, end
                for row in rows:
                    if (not isinstance(row, dict) or not header['start_date'] <= store.iso(row['trade_date']) <= header['end_date']):
                        raise ValueError('Invalid trade-date history')
            except (store.ProductUnavailable, TypeError, ValueError, KeyError):
                continue
            windows.append((store.iso(header['start_date']), store.iso(header['end_date'])))
            if any(left <= start <= right and right >= max_end for left, right in store._merge_windows(windows)):
                break
        for left, right in store._merge_windows(windows):
            if left <= start <= right:
                tail = date.fromisoformat(min(right, end)) - timedelta(days=correction_days)
                return max(start, tail.isoformat()), end
        return start, end
    finally:
        conn.close()
