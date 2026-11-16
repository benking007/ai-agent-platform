"""Disposable InnoDB proof/GC/grant races; no application credentials or TCP."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
import threading
import time
import unittest
import uuid
from unittest.mock import patch

import test_gateway_mysql as fixture
from app.db import transaction_scope
from app.time_semantics import utc_now,format_utc_storage
from invstbot_api.agent_gateway.microapp_tools import microapp_schema
from invstbot_api.agent_gateway.contract import GatewayError
from invstbot_api.harness.store import engine_schema,EngineStore
from invstbot_api.harness.children import child_schema
from invstbot_api.harness.child_runtime_store import child_runtime_schema
from invstbot_api.retention import RetentionStore,RetentionPolicy,retention_schema,RETIRED_BODY


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'requires disposable socket-only QA MariaDB')
class RetentionMysqlTests(unittest.TestCase):
    connect=classmethod(fixture.GatewayMysqlTests.connect.__func__)
    tearDownClass=classmethod(fixture.GatewayMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        fixture.GatewayMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(engine_schema(True)+child_schema(True)+child_runtime_schema(True)+microapp_schema(True)+retention_schema(True))

    def setUp(self):
        fixture.GatewayMysqlTests.setUp(self)
        p=patch('invstbot_api.retention.get_conn',side_effect=self.connect);p.start();self.addCleanup(p.stop)
        with self.connect() as conn:
            for table in ('invstbot_retention_tombstone','invstbot_retention_cursor','invstbot_retention_session','invstbot_micro_workspace','invstbot_micro_action','invstbot_harness_child','invstbot_child_runtime','invstbot_child_delivery','invstbot_child_event','invstbot_engine_session','invstbot_engine_delivery','invstbot_engine_event'):
                conn.execute('DELETE FROM '+table)
            self.eid=str(uuid.uuid4())
            conn.execute("UPDATE invstbot_harness_binding SET execution_id=? WHERE execution_id='exec-100'",(self.eid,))
            conn.execute("UPDATE invstbot_gateway_grant SET execution_id=? WHERE execution_id='exec-100'",(self.eid,))
            conn.execute("UPDATE mybot_turn_state SET phase='completed' WHERE run_id=100")
            conn.execute("UPDATE mybot_run SET status='succeeded' WHERE id=100")
            conn.execute("UPDATE invstbot_harness_binding SET status='closed',event_seq=3 WHERE run_id=100")
            stamp=format_utc_storage()
            conn.execute("INSERT INTO invstbot_engine_session(session_id,user_id,bot_id,generation_key,runtime_pin,instance_id,session_revision,updated_at) VALUES('session-100',1,10,?,'test','shard-1',0,?)",('a'*64,stamp))
            conn.execute("INSERT INTO invstbot_engine_delivery(message_id,run_id,user_id,bot_id,execution_id,kind,payload_json,payload_sha256,status,next_attempt_at,created_at,updated_at) VALUES('terminal-ack',100,1,10,?,'ack',?,?,'acked',?,?,?)",(self.eid,json.dumps({'execution_id':self.eid,'acked_seq':3}),'b'*64,stamp,stamp,stamp))
        self.claims['execution_id']=self.eid
        self.raw=self.store.publish_blob(1,10,100,'model_payload',b'raw model body '*100,key='same-body')
        self.store.grant_ref(self.eid,self.raw['object_id'],'blob')
        self.gc=RetentionStore(RetentionPolicy(enabled=True),clock=lambda:utc_now()+timedelta(days=60))

    def retire(self):
        rows=self.gc.claim_retirements('gc',eligible_instances={'shard-1'})
        self.assertEqual(len(rows),1)
        row=rows[0]
        self.assertTrue(self.gc.finish_retirement(row['session_id'],'gc',row['control_id'],{'execution_id':self.eid,'control_id':row['control_id'],'accepted':True}))
        return row

    def reader(self):
        with self.connect() as conn:
            row=dict(conn.execute('SELECT * FROM invstbot_harness_binding WHERE execution_id=?',(self.eid,)).fetchone())
            row.update(execution_id=str(uuid.uuid4()),run_id=999,session_id='active-history-reader',status='running')
            conn.execute('INSERT INTO invstbot_harness_binding('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
            return row['execution_id']

    def body(self):
        with self.connect() as conn:return self.store.raw(conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(self.raw['object_id'],)).fetchone())

    def test_native_ack_is_not_session_retirement_and_cleanup_is_durable(self):
        self.assertEqual(self.gc.sweep()['objects'],0)
        self.retire()
        self.assertEqual(self.gc.sweep()['objects'],1)
        self.assertEqual(self.gc.sweep()['objects'],0)
        with self.assertRaisesRegex(GatewayError,'OBJECT_RETIRED'):self.body()
        with self.assertRaisesRegex(GatewayError,'OBJECT_RETIRED'):self.store.grant_ref(self.eid,self.raw['object_id'],'blob')
        with self.connect() as conn:
            tomb=conn.execute("SELECT * FROM invstbot_retention_tombstone WHERE target_type='object'").fetchone()
            self.assertEqual(tomb['sha256'],self.raw['sha256'])
            self.assertEqual((tomb['user_id'],tomb['bot_id'],tomb['run_id']),(1,10,100))
            self.assertEqual(conn.execute('SELECT balance,reserved FROM user_point_account WHERE user_id=1').fetchone()['balance'],1000)

    def test_committed_historical_grant_wins_and_protects_before_gc(self):
        self.retire();reader=self.reader();inserted=threading.Event();release=threading.Event()
        def grant():
            with transaction_scope():
                self.store.grant_ref(reader,self.raw['object_id'],'blob')
                inserted.set()
                if not release.wait(4):raise AssertionError('test grant release timeout')
        with ThreadPoolExecutor(max_workers=2) as pool:
            writer=pool.submit(grant);self.assertTrue(inserted.wait(4));collector=pool.submit(self.gc.sweep)
            time.sleep(.05);release.set();writer.result(timeout=6);result=collector.result(timeout=8)
        self.assertEqual(result['objects'],0)
        self.assertTrue(self.body().startswith(b'raw model body'))

    def test_gc_wins_and_later_grant_is_explicitly_retired_without_dangling_pin(self):
        self.retire();reader=self.reader();locked=threading.Event();release=threading.Event();started=threading.Event()
        original=self.gc._object_safe
        def pause(conn,object_id):
            safe=original(conn,object_id)
            if object_id==self.raw['object_id']:
                locked.set()
                if not release.wait(4):raise AssertionError('test GC release timeout')
            return safe
        def grant():
            started.set()
            try:self.store.grant_ref(reader,self.raw['object_id'],'blob')
            except GatewayError as exc:return exc.code
            return 'granted'
        self.gc._object_safe=pause
        with ThreadPoolExecutor(max_workers=2) as pool:
            collector=pool.submit(self.gc.sweep);self.assertTrue(locked.wait(4));writer=pool.submit(grant);self.assertTrue(started.wait(4))
            time.sleep(.05);release.set();result=collector.result(timeout=8);outcome=writer.result(timeout=8)
        self.assertEqual(result['objects'],1);self.assertEqual(outcome,'OBJECT_RETIRED')
        with self.connect() as conn:self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_gateway_grant WHERE execution_id=? AND object_id=?',(reader,self.raw['object_id'])).fetchone()['n'],0)

    def test_two_collectors_write_exactly_one_tombstone_and_keep_body_identity(self):
        self.retire()
        with ThreadPoolExecutor(max_workers=2) as pool:rows=list(pool.map(lambda _:self.gc.sweep(),range(2)))
        self.assertEqual(sum(r['objects'] for r in rows),1)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_retention_tombstone').fetchone()['n'],1)
            obj=conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(self.raw['object_id'],)).fetchone()
            self.assertEqual(obj['sha256'],self.raw['sha256']);self.assertEqual(obj['bytes_count'],self.raw['bytes'])
