"""Separate hubs share SQL cursors, while terminal events join root commit."""
import asyncio

import pytest

from app import config
from app.db import get_conn,init_db,transaction_scope
from app.mybot_events import SqlUserEventHub,iter_user_sse
from app.mybot_user_event_store import event_schema,persist_finished


@pytest.fixture
def store(tmp_path,monkeypatch):
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    monkeypatch.setattr(config,"DB_ENGINE","sqlite");monkeypatch.setattr(config,"DB_PATH",str(tmp_path/"events.db"))
    init_db()
    with get_conn() as conn:
        conn.executescript(event_schema())
        uid=int(conn.execute("INSERT INTO user(username,password_hash) VALUES('events','unused')").lastrowid)
        bid=int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'events')",(uid,)).lastrowid)
        rid=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message) VALUES(?,?,'running','private')",(uid,bid)).lastrowid)
    return uid,bid,rid


def test_control_and_two_api_hubs_share_monotonic_event_ids_and_owner_filter(store):
    uid,bid,rid=store;control=SqlUserEventHub();api_one=SqlUserEventHub();api_two=SqlUserEventHub()
    started=control.publish(uid,"run_started",bot_id=bid,run_id=rid)
    assert api_one.open_batch(uid,0)[0]==[started]
    ended=control.publish(uid,"run_finished",bot_id=bid,run_id=rid,status="succeeded")
    assert api_two.events_after(uid,started["seq"])==[ended]
    assert ended["seq"]>started["seq"]
    assert api_one.events_after(uid+100,0)==[]
    assert not any("private" in str(item) for item in api_two.history(uid))


def test_atomic_terminal_projection_rolls_back_and_deduplicates(store):
    uid,bid,rid=store
    with pytest.raises(RuntimeError):
        with transaction_scope() as conn:
            conn.execute("UPDATE mybot_run SET status='failed' WHERE id=?",(rid,))
            persist_finished(conn,user_id=uid,bot_id=bid,run_id=rid,status="failed")
            raise RuntimeError("crash before commit")
    assert SqlUserEventHub().history(uid)==[]
    with transaction_scope() as conn:
        conn.execute("UPDATE mybot_run SET status='succeeded' WHERE id=?",(rid,))
        persist_finished(conn,user_id=uid,bot_id=bid,run_id=rid,status="succeeded")
    callback=SqlUserEventHub().publish(uid,"run_finished",bot_id=bid,run_id=rid,status="succeeded")
    assert callback and len(SqlUserEventHub().history(uid))==1


def test_bounded_resume_does_not_jump_over_unseen_events_to_future_inflight(store):
    uid,bid,rid=store;hub=SqlUserEventHub()
    first=hub.publish(uid,"run_started",bot_id=bid,run_id=rid)
    with get_conn() as conn:
        for offset in range(1100):
            conn.execute("INSERT INTO invstbot_user_event(user_id,bot_id,run_id,kind,source,status,created_at,title) VALUES(?,?,?,'run_finished','','succeeded','','')",(uid,bid,rid+offset+1))
        future=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message) VALUES(?,?,'running','future')",(uid,bid)).lastrowid)
    latest=hub.publish(uid,"run_started",bot_id=bid,run_id=future)
    batch,cursor,_=hub.open_batch(uid,first["seq"])
    assert len(batch)<=1025 and cursor<latest["seq"]
    assert max(row["seq"] for row in batch)==cursor
    assert hub.events_after(uid,cursor)[-1]["seq"]==latest["seq"]
