"""W5 child identities and shared points use real InnoDB, never production."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
import unittest
from unittest.mock import patch

import test_gateway_mysql as gateway_fixture
from app.db import transaction_scope
from app.mybot_turn_budget import TurnBudgetLimits,TurnBudgetExceeded
from invstbot_api.harness.children import ChildStore,child_schema
from invstbot_api.harness.store import EngineConflict
from invstbot_api.harness.authority import resolve_execution
from invstbot_api.agent_gateway.contract import controller,digest,plan_snapshot_body
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger,LedgerConflict
from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'requires disposable socket-only MariaDB')
class ChildMysqlTests(unittest.TestCase):
    connect=classmethod(gateway_fixture.GatewayMysqlTests.connect.__func__)
    tearDownClass=classmethod(gateway_fixture.GatewayMysqlTests.tearDownClass.__func__)
    @classmethod
    def setUpClass(cls):
        gateway_fixture.GatewayMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(child_schema(mysql=True))

    def setUp(self):
        gateway_fixture.GatewayMysqlTests.setUp(self)
        p=patch('invstbot_api.harness.children.get_conn',side_effect=self.connect);p.start();self.addCleanup(p.stop)
        with self.connect() as conn:
            conn.execute('DELETE FROM invstbot_harness_child')
            conn.execute('UPDATE user_point_account SET balance=10000000 WHERE user_id=1')
        definition={'schema_version':1,'goal':'Gather facts','must_answer':['user_request'],'input_ids':['initial'],'tasks':[{
            'task_id':'facts','task_revision':1,'supersedes_task_id':'respond','title':'Gather facts','kind':'evidence','question_ids':['user_request'],'depends_on':[],'required':True,'acceptance':['real source']}]}
        self.ctrl.revise_plan(definition,expected_plan_version=1,goal_revision=1,reason='research')
        self.binding=self.ctrl.start_task('facts',expected_plan_version=2);self.claims['plan_version']=2
        limits=gateway_fixture.fixture('limits')
        self.ledger=ModelAttemptLedger()
        self.ledger.observe_final_projection(self.ctrl,execution_id='exec-100',model_key='synthetic',final_input_tokens=100,
            limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__}))
        caps=self.store.get_snapshot(self.claims,'caps-test')['body'];caps['profile']='subagent_slice'
        p=patch.object(PlatformToolAdapter,'describe',lambda _self,name:copy.deepcopy(next(t for t in caps['tools'] if t['name']==name)));p.start();self.addCleanup(p.stop)
        local={**limits,'input_tokens':1000,'output_tokens':500,'model_steps':3,'api_attempts':4,'tool_calls':2,'parallel_reads':2,
            'active_seconds':300,'final_seconds':30,'expires_seconds':600,'final_input_tokens':100,'final_output_tokens':50,
            'max_children':0,'max_parallel_children':0,'max_child_depth':0}
        plan=plan_snapshot_body(self.ctrl.snapshot());inputs=gateway_fixture.fixture('input');inputs.update(text='Facts',origin='child')
        # MySQL Gateway fixture policy's instruction ref was not materialized.
        instruction=self.store.publish_blob(1,10,100,'artifact',b'read only')
        self.store.grant_ref('exec-100',instruction['object_id'],'blob')
        policy=gateway_fixture.fixture('policy');policy['instruction_ref']=instruction
        policy_ref=self.store.publish_snapshot(1,10,100,'policy',policy)['ref'];self.store.grant_ref('exec-100',policy_ref)
        with self.connect() as conn:conn.execute('UPDATE invstbot_harness_binding SET policy_ref=? WHERE execution_id=?',(policy_ref,'exec-100'))
        self.claims['policy_ref']=policy_ref
        self.refs={}
        for kind,body in [('input',inputs),('plan',plan),('capabilities',caps),('limits',local)]:
            self.refs[kind+'_ref']=self.store.publish_snapshot(1,10,100,kind,body)['ref']
        self.refs.update(policy_ref=policy_ref,model_binding_ref='model-test')
        self.children=ChildStore();self.child=self.admit('child_a');self.child=self.children.claim_for_control(self.child['execution_id'],'monitor')

    def admit(self,name):
        return self.children.admit(self.ctrl,parent_execution_id='exec-100',child_id=name,task_binding=self.binding,request_hash=digest(name),**self.refs)

    def reserve(self,name='attempt_a',child=None,**kwargs):
        row=child or self.child
        values=dict(http_attempt_id=name,model_step_id='same_step',model_call_id='same_call',execution_id=row['execution_id'],request_sha256=digest(name),model_key='synthetic',input_tokens=100,max_output_tokens=50,final_input_tokens=100,budget_phase='research',stage='child')
        values.update(kwargs)
        return self.ledger.reserve(controller(row['identity']),**values)

    def test_replicas_dispatch_and_attempt_are_exactly_once(self):
        with ThreadPoolExecutor(max_workers=6) as pool:rows=list(pool.map(lambda _:self.admit('same_command'),range(18)))
        self.assertEqual(len({r['execution_id'] for r in rows}),1)
        with ThreadPoolExecutor(max_workers=6) as pool:tickets=list(pool.map(lambda _:self.reserve(),range(18)))
        self.assertEqual(len({r['http_attempt_id'] for r in tickets}),1)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_model_attempt').fetchone()['n'],1)
            grant=resolve_execution(conn,self.child['execution_id']);self.assertTrue(grant.active)
            before=dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone())
        self.assertTrue(self.ledger.begin_send(controller(self.child['identity']),'attempt_a'))
        self.ledger.mark_unknown('attempt_a');self.children.cancel(self.child['execution_id'])
        with self.connect() as conn:
            self.assertEqual(dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone()),before)
            self.assertEqual(conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()['status'],'unknown')
        self.ledger.settle('attempt_a',input_tokens=80,output_tokens=10,cached_input_tokens=0,receipt_sha256='a'*64,provider_request_id='provider')
        self.ledger.settle('attempt_a',input_tokens=80,output_tokens=10,cached_input_tokens=0,receipt_sha256='a'*64,provider_request_id='provider')
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM user_point_transaction').fetchone()['n'],1)
            self.assertEqual(conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()['reserved'],before['held_points'])

    def test_two_children_same_wire_step_share_root_but_local_tokens_hold(self):
        second=self.admit('child_b');second=self.children.claim_for_control(second['execution_id'],'monitor_b')
        self.reserve('attempt_a',input_tokens=600)
        with self.assertRaises(TurnBudgetExceeded):self.reserve('attempt_b',input_tokens=600)
        self.reserve('attempt_c',child=second,input_tokens=600)
        with self.connect() as conn:
            state=json.loads(conn.execute('SELECT budget_json FROM mybot_turn_state WHERE run_id=100').fetchone()['budget_json'])
            self.assertEqual(len(state['proxy_model_steps']),2)
            self.assertGreater(state['limits']['input_tokens'],1000)
        with transaction_scope() as conn:
            conn.execute("UPDATE mybot_turn_state SET phase='finalizing' WHERE run_id=100")
        with self.assertRaises(EngineConflict):self.ledger.begin_send(controller(self.child['identity']),'attempt_a')
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM invstbot_model_attempt WHERE http_attempt_id='attempt_a'").fetchone()['status'],'reserved')

    def test_borrowed_transaction_rolls_back_child_and_grants(self):
        try:
            with transaction_scope():
                row=self.admit('rollback')
                raise RuntimeError('rollback')
        except RuntimeError:pass
        with self.connect() as conn:
            self.assertIsNone(self.children.get_by_command(conn,1,10,100,'rollback'))
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_gateway_grant WHERE execution_id=?',(row['execution_id'],)).fetchone()['n'],0)

    def test_parent_task_update_and_read_committed_guard_block_stale_child(self):
        with self.connect() as conn:
            conn.execute('START TRANSACTION')
            self.assertTrue(self.children.guard(conn,self.child['execution_id'],locking=False)['active'])
            with self.connect() as other:other.execute("UPDATE mybot_turn_task SET task_state_version=task_state_version+1 WHERE run_id=100 AND task_id='facts'")
            try:self.children.guard(conn,self.child['execution_id'],locking=True)
            except EngineConflict:pass
            except Exception as exc:
                # MariaDB may force a full-transaction retry when upgrading an
                # old RR consistent view to a current locking read. It must
                # never return stale active authority; no other SQL error fits.
                self.assertEqual(exc.args[0],1020)
            else:self.fail('stale task was authorized')
