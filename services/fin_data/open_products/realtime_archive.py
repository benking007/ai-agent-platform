"""Every superseded realtime generation, kept whole and compressed.

The current-value tables stay small for fast reads. Each generation they
replace is appended here once, before the replacement, so no observed tick is
deleted. Call ``ensure`` before opening the publishing transaction: DDL commits
implicitly on MySQL.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import zlib

from .supplementary_cache import canonical, _rows

ZONE = timezone(timedelta(hours=8))
MAX_READ_GENERATIONS = 2000
DDL = '''CREATE TABLE IF NOT EXISTS open_realtime_archive(
 archive_id VARCHAR(64) PRIMARY KEY,feed VARCHAR(64) NOT NULL,generation_id VARCHAR(128) NOT NULL,
 session_date VARCHAR(10) NOT NULL,captured_at DOUBLE NOT NULL,row_count INTEGER NOT NULL,
 payload LONGBLOB NOT NULL,payload_hash VARCHAR(64) NOT NULL)'''


def ensure(conn):
    from core.db_config import is_mysql
    conn.execute(DDL)
    if is_mysql():
        if not _rows(conn, "SHOW INDEX FROM open_realtime_archive WHERE Key_name=%s", ('ix_realtime_archive_feed',)):
            conn.execute('CREATE INDEX ix_realtime_archive_feed ON open_realtime_archive(feed,captured_at)')
    else:
        conn.execute('CREATE INDEX IF NOT EXISTS ix_realtime_archive_feed ON open_realtime_archive(feed,captured_at)')
    conn.commit()


def archive(conn, feed, generation_id, captured_at, rows, header=None):
    """Append one generation inside the caller's transaction; a repeat is a no-op."""
    from core.db_config import is_mysql
    encoded = canonical({'header': header or {}, 'rows': rows})
    archive_id = hashlib.sha256((feed + '\n' + str(generation_id)).encode()).hexdigest()
    session = datetime.fromtimestamp(float(captured_at), ZONE).date().isoformat()
    conn.execute(('INSERT IGNORE' if is_mysql() else 'INSERT OR IGNORE') + ' INTO open_realtime_archive VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                 (archive_id, feed, str(generation_id), session, float(captured_at), len(rows),
                  zlib.compress(encoded.encode(), 6), hashlib.sha256(encoded.encode()).hexdigest()))


def read(conn, feed, start, end):
    """Archived generations of ``feed`` captured in [start, end] (epoch seconds), oldest first."""
    found = _rows(conn, 'SELECT * FROM open_realtime_archive WHERE feed=%s AND captured_at>=%s AND captured_at<=%s ORDER BY captured_at,archive_id LIMIT %s',
                  (feed, float(start), float(end), MAX_READ_GENERATIONS + 1))
    if len(found) > MAX_READ_GENERATIONS:
        raise ValueError('Split realtime archive window')
    result = []
    for row in found:
        encoded = zlib.decompress(bytes(row['payload'])).decode()
        if hashlib.sha256(encoded.encode()).hexdigest() != row['payload_hash']:
            raise LookupError('Realtime archive generation corrupt')
        body = json.loads(encoded)
        if len(body['rows']) != row['row_count']:
            raise LookupError('Realtime archive generation count')
        result.append({'generation_id': row['generation_id'], 'captured_at': row['captured_at'],
                       'session_date': row['session_date'], **body})
    return result
