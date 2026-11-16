"""Read-only bounded diagnostics on actual SQL, including older schemas."""
import asyncio
from contextlib import contextmanager
import json
import sqlite3
import threading

import pytest

from app.db import get_conn
from invstbot_api.harness.diagnostics import collect_snapshot,collect_async,DiagnosticsUnavailable,main
from test_harness_engine import engine


def account_schema(conn):
    conn.executescript('''
CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER,reserved INTEGER);
CREATE TABLE invstbot_model_attempt(http_attempt_id TEXT PRIMARY KEY,user_id INTEGER,status TEXT,held_points INTEGER);
CREATE INDEX attempt_owner_status ON invstbot_model_attempt(user_id,status);
CREATE TABLE invstbot_model_root_hold(run_id INTEGER PRIMARY KEY,user_id INTEGER,status TEXT,held_points INTEGER);
CREATE INDEX hold_owner ON invstbot_model_root_hold(user_id);
''')


def memory():
    conn=sqlite3.connect(':memory:');conn.row_factory=sqlite3.Row
    return conn


def test_real_current_schema_snapshot_never_reads_bodies_or_writes(engine):
    e=engine
    with get_conn() as conn:
        statements=[];conn.set_trace_callback(statements.append)
        changes=conn.total_changes
        snapshot=collect_snapshot(conn,limit=5)
        assert conn.total_changes==changes
        assert snapshot['windows']['executions']['accepted']['sampled']==1
        assert snapshot['windows']['root_outbox']['pending']['kinds']=={'create':1}
        assert snapshot['schema']['invstbot_harness_child']=='not_installed'
        assert snapshot['capacity']['allocated_database_bytes']>0
        assert snapshot['capacity']['gateway_object_sample']['declared_bytes']>0
        assert not snapshot['gc_safety']['deletion_authorized']
        assert all(sql.lstrip().upper().startswith(('SELECT ','PRAGMA ')) for sql in statements)
        assert not any('SELECT *' in sql or 'payload_json' in sql or 'body FROM' in sql or 'FOR UPDATE' in sql for sql in statements)
        rendered=json.dumps(snapshot)
        assert '你好' not in rendered and 'Bearer ' not in rendered and e['prepared']['body']['input_ref'] not in rendered


def test_n_minus_one_missing_optional_tables_are_visible_not_implicitly_installed():
    conn=memory()
    report=collect_snapshot(conn)
    assert set(report['schema'].values())=={'not_installed'}
    assert report['windows']=={} and report['accounts']=={'available':False}
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]==0


def test_partial_old_columns_report_incompatible_instead_of_healthy_zero():
    conn=memory();conn.execute('CREATE TABLE invstbot_harness_binding(execution_id TEXT)')
    report=collect_snapshot(conn)
    assert report['schema']['invstbot_harness_binding']=='incompatible'
    assert 'SCHEMA_INCOMPATIBLE' in report['warnings']


@pytest.mark.parametrize('failure',[sqlite3.OperationalError(1142,'SELECT denied secret'),sqlite3.OperationalError(2006,'server lost secret'),RuntimeError('unexpected secret')])
def test_permission_and_connection_failures_are_not_missing_or_success(failure):
    class Broken:
        def execute(self,*args):raise failure
    with pytest.raises(DiagnosticsUnavailable) as exc:collect_snapshot(Broken())
    assert str(exc.value)=='DATABASE_UNAVAILABLE' and 'secret' not in str(exc.value)


def test_reservations_conservation_unknown_retention_and_extra_legacy_hold():
    conn=memory();account_schema(conn)
    conn.executemany('INSERT INTO user_point_account VALUES(?,10000,?)',[(1,70),(2,90)])
    conn.executemany('INSERT INTO invstbot_model_attempt VALUES(?,?,?,?)',[
        ('a',1,'unknown',30),('b',1,'sending',10),('c',1,'settled',0),('d',2,'reserved',20)])
    conn.executemany('INSERT INTO invstbot_model_root_hold VALUES(?,?,?,?)',[(1,1,'held',40),(2,2,'held',10)])
    report=collect_snapshot(conn)['accounts']
    assert report['shortfall_accounts']==1 and report['shortfall_points']==10
    assert report['unknown_attempts_sampled']==1 and report['unknown_held_points_sampled']==30
    assert report['durable_points_lower_bound']==110 and report['reserved_points']==160
    assert report['unattributed_points_upper_bound']==60  # May be legacy, never auto-refund.
    assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()[0]==70


def test_bounded_account_windows_and_metadata_exposure_lower_bound():
    conn=memory();account_schema(conn)
    conn.executemany('INSERT INTO user_point_account VALUES(?,10000,1000)',[(i,) for i in range(1,7)])
    conn.executemany('INSERT INTO invstbot_model_attempt VALUES(?,1,\'unknown\',10)',[(str(i),) for i in range(20)])
    first=collect_snapshot(conn,limit=2)['accounts']
    assert first['sampled']==2 and first['truncated'] and first['next_user_id']==2
    assert first['exposure_truncated_accounts']==1 and first['durable_points_lower_bound']==30
    assert first['unknown_attempts_sampled']==3
    second=collect_snapshot(conn,limit=2,after_user_id=first['next_user_id'])['accounts']
    assert second['next_user_id']==4 and second['durable_points_lower_bound']==0


def test_status_inventory_uses_existing_queue_index_and_explicit_truncation():
    conn=memory()
    from invstbot_api.harness.store import engine_schema
    conn.executescript(engine_schema())
    for i in range(4):
        conn.execute("INSERT INTO invstbot_engine_delivery VALUES(?,?,?,?,?,?,?,?,'sending',3,?,?,?,?,?,?)",
            (str(i),i,1,1,'e','ack','sensitive payload','h','2000-01-01T00:00:00.000Z',None,'2000-01-01T00:00:00.000Z',None,'now','now'))
    report=collect_snapshot(conn,limit=2)
    window=report['windows']['root_outbox']['sending']
    assert window['sampled']==2 and window['truncated'] and window['expired_leases']==2 and window['kinds']=={'ack':2}
    plan=conn.execute("EXPLAIN QUERY PLAN SELECT status,kind,lease_until,attempts FROM invstbot_engine_delivery WHERE status='sending' ORDER BY next_attempt_at LIMIT 3").fetchall()
    assert any('idx_engine_delivery_queue' in row[3] for row in plan)


@pytest.mark.asyncio
async def test_async_collection_uses_worker_thread_not_event_loop():
    main_thread=threading.get_ident();threads=[]
    @contextmanager
    def connection():
        threads.append(threading.get_ident())
        with memory() as conn:yield conn
    report=await collect_async(connection_factory=connection)
    assert report['read_only'] and threads and threads[0]!=main_thread


@pytest.mark.parametrize('limit,cursor',[(0,0),(101,0),(True,0),(2,-1)])
def test_invalid_window_rejected_before_sql(limit,cursor):
    with pytest.raises(ValueError):collect_snapshot(None,limit=limit,after_user_id=cursor)


def test_cli_prints_safe_failure_without_sql_or_environment_values(monkeypatch,capsys):
    import invstbot_api.harness.diagnostics as module
    async def fail(**kwargs):raise DiagnosticsUnavailable('DATABASE_UNAVAILABLE')
    monkeypatch.setattr(module,'collect_async',fail)
    assert main([])==2
    assert json.loads(capsys.readouterr().out)=={'schema_version':1,'read_only':True,'error':'DIAGNOSTICS_UNAVAILABLE'}


def test_cli_never_creates_missing_sqlite_database(tmp_path,monkeypatch,capsys):
    from app import config
    target=tmp_path/'absent.sqlite'
    monkeypatch.setattr(config,'DB_ENGINE','sqlite');monkeypatch.setattr(config,'DB_PATH',str(target))
    assert main([])==2 and not target.exists()
    assert json.loads(capsys.readouterr().out)['error']=='DIAGNOSTICS_UNAVAILABLE'


def test_default_sqlite_connection_is_enforced_read_only(tmp_path,monkeypatch):
    from app import config
    from invstbot_api.harness.diagnostics import _connection
    target=tmp_path/'existing.sqlite'
    with sqlite3.connect(target) as conn:conn.execute('CREATE TABLE sample(id INTEGER)')
    monkeypatch.setattr(config,'DB_ENGINE','sqlite');monkeypatch.setattr(config,'DB_PATH',str(target))
    with _connection() as conn:
        assert collect_snapshot(conn)['read_only']
        with pytest.raises(sqlite3.OperationalError,match='readonly'):conn.execute('INSERT INTO sample VALUES(1)')


def test_gc_metadata_is_sampled_without_opening_retired_payload_or_anchor(engine):
    from invstbot_api.retention import retention_schema
    from invstbot_api.harness.children import child_schema
    with get_conn() as conn:
        conn.executescript(child_schema()+retention_schema())
        conn.execute('INSERT INTO invstbot_retention_tombstone VALUES(?,?,?,?,?,?,?,?,?)',
            ('blob','hidden-object',engine['uid'],engine['bid'],engine['rid'],'a'*64,2048,'private metadata must remain private','now'))
        conn.execute('INSERT INTO invstbot_retention_session(session_id,user_id,bot_id,generation_key,session_revision,anchor_json,control_id,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('hidden-session',engine['uid'],engine['bid'],'a'*64,1,'private anchor must remain private','hidden-control','retiring','now','now','now'))
        report=collect_snapshot(conn,limit=2)
        assert report['windows']['session_retirement']['retiring']['sampled']==1
        assert report['gc_safety']['retired_payload_sample']=={'sampled':1,'truncated':False,'bytes':2048}
        assert 'private' not in json.dumps(report) and 'hidden-object' not in json.dumps(report)
