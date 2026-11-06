"""Operator-only source conflicts; never returned as financial observations."""
from __future__ import annotations
import hashlib
import time
from .supplementary_cache import canonical


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS open_tail_source_issue(
      issue_id VARCHAR(64) PRIMARY KEY,source_name VARCHAR(80) NOT NULL,security_code VARCHAR(32) NOT NULL,
      observation_date VARCHAR(10) NOT NULL,reason VARCHAR(100) NOT NULL,observed_at DOUBLE NOT NULL,
      evidence_json LONGTEXT NOT NULL,checksum VARCHAR(64) NOT NULL)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS open_tail_provider_page(
      page_id VARCHAR(64) PRIMARY KEY,observed_at DOUBLE NOT NULL,body_json LONGTEXT NOT NULL,checksum VARCHAR(64) NOT NULL)''')
    conn.commit()


def page(conn,identity,body=None):
    """Two-hour bounded restart checkpoint; never a new successful observation."""
    from core.db_config import is_mysql
    if body is None:
        cur=conn.cursor();cur.execute('SELECT * FROM open_tail_provider_page WHERE page_id=%s',(identity,));row=cur.fetchone();close=getattr(cur,'close',None)
        if close is not None:close()
        if not row or not 0<=time.time()-row['observed_at']<7200:return None
        if hashlib.sha256(row['body_json'].encode()).hexdigest()!=row['checksum']:raise ValueError('provider page integrity')
        import json
        return json.loads(row['body_json']),row['observed_at']
    encoded=canonical(body)
    if len(encoded.encode())>3000000:raise ValueError('provider page byte budget')
    stamp=time.time();conn.execute('DELETE FROM open_tail_provider_page WHERE page_id=%s',(identity,))
    conn.execute('INSERT INTO open_tail_provider_page VALUES(%s,%s,%s,%s)',(identity,stamp,encoded,hashlib.sha256(encoded.encode()).hexdigest()))
    conn.execute('DELETE FROM open_tail_provider_page WHERE observed_at<%s',(stamp-86400,));conn.commit()
    return stamp


def record(conn, source, when, issues):
    from core.db_config import is_mysql
    for issue in issues:
        body=canonical(issue)
        if len(body.encode())>100000:
            raise ValueError('source conflict evidence byte limit')
        identity=hashlib.sha256(canonical([source,when,issue['code'],issue['reason'],body]).encode()).hexdigest()
        prefix='INSERT IGNORE' if is_mysql() else 'INSERT OR IGNORE'
        conn.execute(prefix+' INTO open_tail_source_issue VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
            (identity,source,issue['code'],when,issue['reason'],time.time(),body,hashlib.sha256(body.encode()).hexdigest()))
    conn.commit()
