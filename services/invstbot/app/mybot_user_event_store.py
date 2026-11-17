"""Durable, owner-scoped lightweight events for split API/Control processes."""
from __future__ import annotations

from .db import get_conn


def event_schema(mysql=False):
    ident="BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY" if mysql else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tail=" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    key=", KEY idx_invstbot_user_event_cursor(user_id,seq)" if mysql else ""
    sql=f"""CREATE TABLE IF NOT EXISTS invstbot_user_event (
 seq {ident}, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL, run_id BIGINT NOT NULL,
 kind VARCHAR(24) NOT NULL, source VARCHAR(32) NOT NULL, status VARCHAR(24) NOT NULL,
 created_at VARCHAR(40) NOT NULL, title VARCHAR(128) NOT NULL,
 UNIQUE(user_id,run_id,kind){key}
){tail};"""
    if not mysql:sql+="\nCREATE INDEX IF NOT EXISTS idx_invstbot_user_event_cursor ON invstbot_user_event(user_id,seq);"
    return sql


def enabled():
    from .service_role import current_role
    return current_role() in {"api","control","gateway"}


def _public(row):
    event={key:row[key] for key in ("seq","kind","bot_id","run_id","status")}
    if row["kind"]=="run_started":event.update(source=row["source"],created_at=row["created_at"])
    elif row["title"]:event["title"]=row["title"]
    return event


def publish(user_id,kind,*,bot_id,run_id,source="",created_at="",status="",title="",_return_existing=False):
    if kind not in {"run_started","run_finished"}:return None
    with get_conn() as conn:
        cur=conn.execute("INSERT OR IGNORE INTO invstbot_user_event(user_id,bot_id,run_id,kind,source,status,created_at,title) VALUES(?,?,?,?,?,?,?,?)",
            (int(user_id),int(bot_id),int(run_id),kind,str(source or "message")[:32],str(status or "running")[:24],str(created_at or "")[:40],str(title or "")[:128]))
        row=conn.execute("SELECT * FROM invstbot_user_event WHERE user_id=? AND run_id=? AND kind=?",(int(user_id),int(run_id),kind)).fetchone()
        if kind=="run_finished" and cur.rowcount==0 and not _return_existing:return None
        return _public(row) if row else None


def persist_finished(conn,*,user_id,bot_id,run_id,status):
    """Join the authoritative finalization transaction; callbacks are optional."""
    if not enabled():return
    row=conn.execute("SELECT a.name FROM mybot_run r LEFT JOIN automation_task a ON a.id=r.schedule_task_id AND a.user_id=r.user_id WHERE r.id=? AND r.user_id=?",(int(run_id),int(user_id))).fetchone()
    title=" ".join(str(row["name"] or "").split())[:80] if row else ""
    publish(user_id,"run_finished",bot_id=bot_id,run_id=run_id,status=status,title=title)


def latest(user_id):
    with get_conn() as conn:
        return int(conn.execute("SELECT COALESCE(MAX(seq),0) FROM invstbot_user_event WHERE user_id=?",(int(user_id),)).fetchone()[0])


def history(user_id,after=0,limit=256):
    with get_conn() as conn:
        rows=conn.execute("SELECT * FROM invstbot_user_event WHERE user_id=? AND seq>? ORDER BY seq LIMIT ?",(int(user_id),max(0,int(after)),min(1024,max(1,int(limit))))).fetchall()
    return [_public(row) for row in rows]


def open_batch(user_id,after=0):
    with get_conn() as conn:
        cursor=int(conn.execute("SELECT COALESCE(MAX(seq),0) FROM invstbot_user_event WHERE user_id=?",(int(user_id),)).fetchone()[0])
        after=max(0,int(after));gap=after>cursor
        active=conn.execute("SELECT e.* FROM invstbot_user_event e JOIN mybot_run r ON r.id=e.run_id AND r.user_id=e.user_id WHERE e.user_id=? AND e.kind='run_started' AND r.status IN ('queued','running') ORDER BY e.seq",(int(user_id),)).fetchall()
        if after<=0 or gap:return [_public(row) for row in active],cursor,gap
        replay=conn.execute("SELECT * FROM invstbot_user_event WHERE user_id=? AND seq>? ORDER BY seq LIMIT 1024",(int(user_id),after)).fetchall()
        started={row["run_id"] for row in replay if row["kind"]=="run_started"}
        # A large backlog streams in bounded batches; do not acknowledge unseen
        # rows by jumping directly to the latest database high-water mark.
        through=int(replay[-1]["seq"]) if replay else cursor
        return [_public(row) for row in active if row["run_id"] not in started and row["seq"]<=after]+[_public(row) for row in replay],through,False
