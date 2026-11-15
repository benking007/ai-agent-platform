"""Private child inbox/outbox transactions on the socket-only disposable InnoDB."""
import asyncio
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch

import test_harness_children_mysql as child_fixture
from app.db import transaction_scope
from app.time_semantics import parse_timestamp,utc_now
from invstbot_api.harness.child_runtime_store import ChildRuntimeStore,ChildRuntimeConflict,child_runtime_schema
from invstbot_api.harness.child_worker import ChildSupervisor
from invstbot_api.harness.client import HarnessTransportError
from invstbot_api.harness.contracts import digest,utc_millis


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'requires disposable socket-only MariaDB')
class ChildRuntimeMysqlTests(unittest.TestCase):
    connect=classmethod(child_fixture.ChildMysqlTests.connect.__func__)
    tearDownClass=classmethod(child_fixture.ChildMysqlTests.tearDownClass.__func__)
    admit=child_fixture.ChildMysqlTests.admit

    @classmethod
    def setUpClass(cls):
        child_fixture.ChildMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(child_runtime_schema(mysql=True))

    def setUp(self):
        child_fixture.ChildMysqlTests.setUp(self)
        for target in ('invstbot_api.harness.child_runtime_store.get_conn','invstbot_api.harness.child_worker.get_conn'):
            p=patch(target,side_effect=self.connect);p.start();self.addCleanup(p.stop)
        with self.connect() as conn:
            for table in ('invstbot_child_event','invstbot_child_delivery','invstbot_child_runtime'):conn.execute('DELETE FROM '+table)
            # The older ledger fixture uses exec-100 internally. Its child
            # transport test must use the canonical wire execution identity.
            parent='00000000-0000-4000-8000-000000000100'
            conn.execute('UPDATE invstbot_harness_binding SET execution_id=? WHERE execution_id=?',(parent,'exec-100'))
            conn.execute('UPDATE invstbot_harness_child SET parent_execution_id=? WHERE parent_execution_id=?',(parent,'exec-100'))
            self.child=self.children.guard(conn,self.child['execution_id'])
        self.runtime=ChildRuntimeStore(self.children)
        row=self.child
        wire={key:str(row[key]) for key in ('user_id','bot_id','run_id','execution_id','session_id','execution_owner','parent_run_id','parent_execution_id','child_id','root_budget_ref','task_slice_ref')}
        wire.update(protocol_version=1,expected_session_revision=0,fencing_token=1,
            goal_revision=row['goal_revision'],plan_version=row['plan_version'],parent_fencing_token=row['parent_fencing_token'],depth=1,
            lease_until=utc_millis(parse_timestamp(row['lease_until'])),absolute_expires_at=utc_millis(parse_timestamp(row['absolute_expires_at'])),resume_checkpoint=None,
            **{kind+'_ref':row[kind+'_ref'] for kind in ('input','plan','capabilities','policy','limits','model_binding')})
        self.wire=wire
        with transaction_scope() as conn:
            child=self.children.guard(conn,row['execution_id'])
            self.runtime.prepare(conn,child,wire)

    def event(self):
        wire=self.wire
        return {'v':1,'execution_id':wire['execution_id'],'run_id':wire['run_id'],'fencing_token':1,'plan_version':wire['plan_version'],
            'event_seq':1,'event_id':wire['execution_id']+':1','ts':utc_millis(utc_now()),'type':'execution.closed',
            'data':{'outcome':'candidate','engine_outcome':'success','stop_reason':None,'checkpoint_id':None,'error_code':None,
                'candidate':{'proposed_outcome':'succeeded','answer_revision':1,'answer_text':'Synthetic private candidate','answer_ref':None,'evidence_refs':[],'unresolved_task_ids':[]}}}

    def terminal(self,conn,row,data,active):
        self.children.terminal(conn,row['execution_id'],'closed' if active else 'cancelled',candidate=data if active else None,error_code=None if active else 'PARENT_REVOKED')

    def apply(self,event=None,terminal=None):
        return self.runtime.apply_event(event or self.event(),live=lambda conn,row:row['active'],terminal=terminal or self.terminal)

    def test_replicas_collect_same_terminal_once_and_ack_survives_process_restart(self):
        event=self.event()
        with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(lambda _:self.apply(event),range(12)))
        self.assertEqual(sum(not result['duplicate'] for result in results),1)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_child_event').fetchone()['n'],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_child_delivery WHERE kind='ack'").fetchone()['n'],1)
            row=self.children.get(conn,self.child['execution_id'])
            self.assertEqual(row['status'],'closed');self.assertEqual(row['candidate_live'],1)
            self.assertEqual(conn.execute("SELECT status FROM mybot_turn_task WHERE task_id='facts'").fetchone()['status'],'in_progress')
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM mybot_run').fetchone()['n'],2)
        restarted=ChildRuntimeStore(self.children)
        pending=restarted.deliveries()
        self.assertIn('child-ack:'+self.child['execution_id']+':1',[row['message_id'] for row in pending])

    def test_terminal_failure_rolls_back_candidate_private_inbox_and_ack(self):
        def broken(conn,row,data,active):
            self.terminal(conn,row,data,active)
            raise RuntimeError('crash before commit')
        with self.assertRaisesRegex(RuntimeError,'crash before commit'):self.apply(terminal=broken)
        with self.connect() as conn:
            self.assertEqual(self.children.get(conn,self.child['execution_id'])['status'],'accepted')
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_child_event').fetchone()['n'],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_child_delivery WHERE kind='ack'").fetchone()['n'],0)
            self.assertEqual(conn.execute('SELECT event_seq FROM invstbot_child_runtime').fetchone()['event_seq'],0)

    def test_late_result_after_parent_finalizing_is_private_audit_without_acceptance(self):
        with self.connect() as conn:conn.execute("UPDATE mybot_turn_state SET phase='finalizing' WHERE run_id=100")
        worker=ChildSupervisor(SimpleNamespace(heartbeat_seconds=0),None,children=self.children,runtime=self.runtime,clients={})
        result=worker._apply_event(self.event());self.assertFalse(result['active'])
        worker._revoke(self.child['execution_id'],'PARENT_REVOKED')
        with self.connect() as conn:
            row=self.children.get(conn,self.child['execution_id'])
            self.assertEqual(row['candidate_live'],0);self.assertIsNone(row['candidate_json'])
            self.assertEqual(row['status'],'cancelled');self.assertEqual(row['fencing_token'],2)
            self.assertEqual(conn.execute('SELECT accepted_live FROM invstbot_child_event').fetchone()['accepted_live'],0)
            self.assertEqual(conn.execute('SELECT native_status FROM invstbot_child_runtime').fetchone()['native_status'],'closed')
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_child_delivery WHERE kind='control'").fetchone()['n'],0)
            self.assertEqual(conn.execute('SELECT status FROM invstbot_model_root_hold').fetchone()['status'],'held')
        changed=copy.deepcopy(self.event());changed['data']['candidate']['answer_text']='conflicting replay'
        with self.assertRaisesRegex(ChildRuntimeConflict,'EVENT_INTEGRITY'):self.apply(changed)

    def test_private_delivery_lease_cannot_be_stolen_by_another_control(self):
        message='child-create:'+self.child['execution_id']
        def claim(i):return self.runtime.claim_delivery(message,'control_'+str(i))
        with ThreadPoolExecutor(max_workers=6) as pool:claimed=list(pool.map(claim,range(12)))
        winner=next(row for row in claimed if row)
        self.assertEqual(sum(row is not None for row in claimed),1)
        self.assertFalse(self.runtime.finish_delivery(message,'other'))
        self.assertTrue(self.runtime.finish_delivery(message,winner['lease_owner']))
        self.assertIsNone(self.runtime.claim_delivery(message,'later'))

    def heartbeat_close_race(self,*,expired):
        if expired:
            with self.connect() as conn:conn.execute("UPDATE invstbot_harness_child SET active_deadline='2020-01-01T00:00:00.000Z' WHERE execution_id=?",(self.child['execution_id'],))
        wire=self.wire
        proof={key:wire[key] for key in ('protocol_version','run_id','execution_id','session_id','execution_owner','fencing_token','goal_revision','plan_version','lease_until','absolute_expires_at')}
        proof.update(session_revision=0,checkpoint=None,acked_seq=0,status='closed',outcome='candidate',engine_outcome='success',stop_reason=None,
            terminal_candidate=self.event()['data']['candidate'],snapshot_through_seq=1,last_event_seq=1,replay_floor_seq=1,
            answer_revision=1,answer_text='Synthetic private candidate')
        proof['snapshot_sha256']=digest(proof)
        client=Mock(renew=AsyncMock(side_effect=HarnessTransportError('LEASE_EXPIRED',status=409)),snapshot=AsyncMock(return_value=proof))
        worker=ChildSupervisor(SimpleNamespace(heartbeat_seconds=0),None,children=self.children,runtime=self.runtime,clients={})
        worker.owner='monitor';monitor=Mock(cancel=Mock())
        asyncio.run(worker._heartbeat(wire['execution_id'],client,wire,monitor))
        monitor.cancel.assert_called_once()
        with self.connect() as conn:
            row=self.children.get(conn,wire['execution_id'])
            self.assertEqual(row['status'],'cancelled' if expired else 'closed')
            self.assertEqual(row['fencing_token'],2 if expired else 1)
            self.assertEqual(row['candidate_live'],0 if expired else 1)
            if expired:self.assertIsNone(row['candidate_json'])
            else:
                self.assertEqual(json.loads(row['candidate_json'])['candidate']['answer_text'],'Synthetic private candidate')
                self.assertIsNone(row['error_code'])
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_child_delivery WHERE kind='control'").fetchone()['n'],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_child_delivery WHERE kind='ack'").fetchone()['n'],1)
            self.assertEqual(conn.execute("SELECT status FROM mybot_turn_task WHERE task_id='facts'").fetchone()['status'],'in_progress')
            self.assertEqual(conn.execute('SELECT status FROM invstbot_model_root_hold').fetchone()['status'],'held')

    def test_renew_rejection_racing_native_close_collects_candidate_and_ack(self):
        self.heartbeat_close_race(expired=False)

    def test_renew_rejection_never_accepts_a_truly_expired_child_candidate(self):
        self.heartbeat_close_race(expired=True)
