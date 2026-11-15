"""Real InnoDB Gateway storage/concurrency on a fresh socket-only QA DB."""
import copy
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'services/myfund'),str(ROOT/'services/myfund/tests'),str(ROOT/'services/invstbot')]
import test_agim_model_ledger_mysql as ledger_fixture
from app.db import get_conn
from invstbot_api.agent_gateway.contract import GatewayError,digest
from invstbot_api.agent_gateway.store import GatewayStore
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.agent_gateway.ledger import _pricing


def fixture(kind):return copy.deepcopy(json.loads((ROOT/'contracts/harness/v1/fixtures'/('snapshot.'+kind+'.json')).read_text())['body'])


@unittest.skipUnless(os.environ.get('MYBOT_RESEARCH_MYSQL_SOCKET'),'disposable socket QA instance not configured')
class GatewayMysqlTests(unittest.TestCase):
    connect=classmethod(ledger_fixture.ModelLedgerMysqlTests.connect.__func__)
    tearDownClass=classmethod(ledger_fixture.ModelLedgerMysqlTests.tearDownClass.__func__)
    @classmethod
    def setUpClass(cls):
        ledger_fixture.ModelLedgerMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:conn.executescript_native(gateway_schema(mysql=True))

    def setUp(self):
        ledger_fixture.ModelLedgerMysqlTests.setUp(self)
        for target in ('invstbot_api.agent_gateway.store.get_conn','invstbot_api.agent_gateway.model_proxy.get_conn'):
            p=patch(target,side_effect=self.connect);p.start();self.addCleanup(p.stop)
        with self.connect() as conn:
            for table in ('invstbot_gateway_command','invstbot_gateway_stream','invstbot_gateway_call','invstbot_gateway_permit','invstbot_gateway_grant','invstbot_gateway_model_price','invstbot_gateway_object'):
                conn.execute('DELETE FROM '+table)
        self.store=GatewayStore()
        self.claims={'user_id':'1','bot_id':'10','run_id':'100','execution_id':'exec-100','execution_owner':self.ctrl.owner,'fencing_token':self.ctrl.fencing_token,
            'session_id':'session-100','goal_revision':1,'plan_version':1,'capabilities_ref':'caps-test','policy_ref':'policy-test','limits_ref':'limits-test'}
        caps=fixture('capabilities');caps['profile']='chat';caps['tools']=[{'name':'echo','schema_version':'1','description':'Echo','parameters':{'type':'object','properties':{},'additionalProperties':False},'read_only':True,'parallel_safe':True,'approval_required':False}]
        with self.connect() as conn:pricing=_pricing(conn,'synthetic',1)
        model=fixture('model_binding');model.update(model='synthetic',price_version=pricing['version'],billing_mode='platform')
        for kind,ref,body in (('capabilities','caps-test',caps),('policy','policy-test',fixture('policy')),('limits','limits-test',{**fixture('limits'),'parallel_reads':3}),('model_binding','model-test',model)):
            self.store.publish_snapshot(1,10,100,kind,body,ref=ref);self.store.grant_ref('exec-100',ref)
        self.store.register_model_pricing('model-test',pricing)

    def descriptor(self,i):
        return {'action_id':'action_'+str(i),'tool_call_id':'tool_'+str(i),'model_step_id':None,'tool':'echo','schema_version':'1',
            'task_binding':{'task_id':'respond','task_revision':1,'task_state_version':1},'arguments':{},'budget_phase':'research','stage':'main'}

    def test_ddl_ready_rerun_and_integer_price_snapshot_integrity(self):
        with self.connect() as conn:conn.executescript_native(gateway_schema(mysql=True))
        self.store.ready()
        price=self.store.model_pricing(self.claims,'model-test')
        self.assertEqual(price['input_price'],2000.0)
        self.assertEqual(price['output_price'],0.0)
        with self.connect() as conn:conn.execute("UPDATE model SET price_per_1k_input=9999")
        self.assertEqual(self.store.model_pricing(self.claims,'model-test'),price)
        with self.connect() as conn:
            ddl=conn.execute('SHOW CREATE TABLE invstbot_gateway_call').fetchone()['Create Table']
            self.assertIn('ENGINE=InnoDB',ddl)
            self.assertIn('utf8mb4_bin',ddl)

    def test_two_replicas_same_permit_and_call_are_single_consumption(self):
        call=self.descriptor(1);request={'kind':'tool','request_sha256':digest(call),'call':call}
        def issue(_):return GatewayStore().issue_permit(self.claims,request,'same-key')
        with ThreadPoolExecutor(max_workers=6) as pool:permits=list(pool.map(issue,range(18)))
        self.assertTrue(all(p==permits[0] for p in permits))
        call.update(permit_id=permits[0]['permit_id'],nonce=permits[0]['nonce'])
        def accept(i):return GatewayStore().accept_call(self.claims,'tool',call,'worker_'+str(i))[1]
        with ThreadPoolExecutor(max_workers=6) as pool:created=list(pool.map(accept,range(18)))
        self.assertEqual(sum(created),1)
        with self.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) AS n FROM invstbot_gateway_call').fetchone()['n'],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_gateway_permit WHERE status='consumed'").fetchone()['n'],1)

    def test_parallel_read_slots_are_shared_by_gateway_replicas(self):
        calls=[]
        for i in range(8):
            call=self.descriptor(i);permit=self.store.issue_permit(self.claims,{'kind':'tool','request_sha256':digest(call),'call':call},'permit_'+str(i))
            calls.append({**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']})
        def admit(call):
            try:return GatewayStore().accept_call(self.claims,'tool',call,'worker_'+call['action_id'])[1]
            except GatewayError as exc:
                self.assertEqual(exc.code,'CONCURRENCY_LIMIT');return False
        with ThreadPoolExecutor(max_workers=8) as pool:outcomes=list(pool.map(admit,calls))
        self.assertEqual(sum(outcomes),3)

    def test_concurrent_blob_quota_and_cross_run_explicit_grants(self):
        with self.connect() as conn:count=conn.execute('SELECT COUNT(*) AS n FROM invstbot_gateway_object').fetchone()['n']
        store=GatewayStore(max_run_objects=count+2)
        def put(i):
            raw=('blob'+str(i)).encode()
            try:return store.put_blob(self.claims,'artifact',raw,hashlib.sha256(raw).hexdigest(),'upload_'+str(i))
            except GatewayError as exc:
                self.assertEqual(exc.code,'OBJECT_QUOTA');return None
        with ThreadPoolExecutor(max_workers=8) as pool:objects=list(pool.map(put,range(8)))
        self.assertEqual(len([x for x in objects if x]),2)
        alien=self.store.publish_blob(1,11,101,'artifact',b'other bot private')
        with self.assertRaises(GatewayError):self.store.grant_ref('exec-100',alien['object_id'],'blob')

    def test_caller_transaction_rolls_back_refs_and_pricing_together(self):
        from app.db import transaction_scope
        try:
            with transaction_scope():
                blob=self.store.publish_blob(1,10,100,'artifact',b'rolled back',ref='rollback_object')
                self.store.grant_ref('exec-100',blob['object_id'],'blob')
                raise RuntimeError('intentional rollback')
        except RuntimeError:pass
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_gateway_object WHERE object_id='rollback_object'").fetchone()['n'],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_gateway_grant WHERE object_id='rollback_object'").fetchone()['n'],0)

    def test_binary_blob_roundtrip_preserves_all_bytes_through_mysql_adapter(self):
        raw=bytes(range(256))*32
        ref=self.store.put_blob(self.claims,'artifact',raw,hashlib.sha256(raw).hexdigest(),'binary_upload')
        self.assertEqual(self.store.get_blob(self.claims,ref),raw)
